# app/services/cloud_resource_service.py
"""云资产清单 service：刷新同步（后台任务）+ 查询。

事务与线程模型：
- start_sync 在请求线程内建 pending 行并**提前 commit**，随后才把任务交给
  task_runner——后台线程用的是独立 session，看不到未提交的行。这是
  「写接口一律 @with_transaction」约定的唯一例外，原因即此。
- 任务线程内自行管理 commit/rollback：分段提交（进度对外可见），异常整段
  rollback 后把实体标 failed（错误摘要截断入库，堆栈只进日志）。
- CID 调用一律经 cid_data_service（每次新建客户端、用返回值不用属性）。
"""
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from flask import current_app
from cloudinstancehandler.common.exceptions import CIDError

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.dao.cloud_resource_dao import CloudResourceDAO, ResourceSyncDAO
from app.exceptions import ConflictError, ResourceNotFoundError, ValidationError
from app.models.cloud_resource import CloudResource, ResourceSync, _utcnow
from app.schemas.cloud_resource_schema import (CloudResourceResponse,
                                               ResourceSummaryResponse,
                                               ResourceSyncResponse)
from app.services import cid_data_service
from app.utils.audit_logger import log_user_action
from app.utils.task_runner import TaskAlreadyRunning, submit_task

logger = logging.getLogger("app.cloud_resource")

_ERROR_TEXT_LIMIT = 2000
_TASK_KIND = "resource_sync"


class CloudResourceService:
    # ------------------------------------------------------------------
    # 发起同步（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def start_sync(cls, account_en_name: str, operator_id: Optional[int],
                   page_size: Optional[int] = None,
                   sleep_seconds: Optional[float] = None) -> ResourceSyncResponse:
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("云账号", account_en_name)
        provider = account.cloud_provider
        if provider not in cid_data_service.RESOURCE_SYNC_SUPPORTED_PROVIDERS:
            raise ValidationError(
                f"provider '{provider}' 暂不支持资产清单同步"
                f"（支持：{', '.join(cid_data_service.RESOURCE_SYNC_SUPPORTED_PROVIDERS)}）"
            )
        if ResourceSyncDAO.has_unfinished(account_en_name):
            raise ConflictError("该账号已有等待中或运行中的资产同步任务")

        sync = ResourceSyncDAO.create(account_en_name, provider, created_by=operator_id)
        # 提前 commit：后台线程的独立 session 必须能看到这一行（见模块 docstring）
        db.session.commit()
        log_user_action(action='start_resource_sync', operator_id=operator_id,
                        target_type='resource_sync', target_id=sync.id)

        cfg = current_app.config
        try:
            submit_task(
                cls._run_sync,
                kind=_TASK_KIND,
                dedup_key=account_en_name,
                fn_kwargs={
                    "sync_id": sync.id,
                    "page_size": page_size or cfg.get("SYNC_DEFAULT_PAGE_SIZE", 100),
                    "sleep_seconds": sleep_seconds if sleep_seconds is not None
                    else cfg.get("SYNC_DEFAULT_SLEEP_SECONDS", 2.0),
                },
                on_crash=lambda: cls._mark_crashed(sync.id),
            )
        except TaskAlreadyRunning:
            # 并发双提交的进程内兜底（DB 检查与 submit 之间的窗口）
            sync.status = 'failed'
            sync.error = 'superseded by a concurrent submission'
            sync.finished_at = _utcnow()
            db.session.commit()
            raise ConflictError("该账号已有运行中的资产同步任务")
        return ResourceSyncResponse(**ResourceSyncDAO.serialize(sync))

    # ------------------------------------------------------------------
    # 任务线程入口
    # ------------------------------------------------------------------
    @classmethod
    def _run_sync(cls, sync_id: int, page_size: int, sleep_seconds: float) -> None:
        sync = ResourceSyncDAO.get_by_id(sync_id)
        if sync is None or sync.status != 'pending':
            return  # 已被崩溃恢复标 failed 或被并发取代
        account = CloudAccountDAO.get_by_en_name(sync.account_en_name)
        if account is None:
            cls._finish(sync, 'failed', error=f"cloud account '{sync.account_en_name}' no longer exists")
            return

        try:
            sync.status = 'running'
            sync.started_at = _utcnow()
            sync.phase = 'counts'
            sync.progress = 5
            db.session.commit()

            if cls._cancelled(sync):
                cls._finish(sync, 'failed', error='cancelled by user')
                return

            cls._precheck_provider(account)
            sync.progress = 10
            db.session.commit()

            inventory = cid_data_service.fetch_resource_inventory(
                sync.provider, account.ak, account.sk,
                page_size=page_size, sleep_time=sleep_seconds,
            )
            rows = inventory["rows"]
            sync.phase = 'details'
            sync.progress = 60
            sync.expected_total = inventory.get("expected_total")
            sync.fetched_total = len(rows)
            sync.summary_by_type = json.dumps(inventory.get("by_type") or [], ensure_ascii=False)
            sync.summary_by_region = json.dumps(inventory.get("by_region") or [], ensure_ascii=False)
            db.session.commit()

            if cls._cancelled(sync):
                cls._finish(sync, 'failed', error='cancelled by user')
                return

            result = CloudResourceDAO.upsert_account_resources(
                sync.account_en_name, sync.provider, rows, sync.id)
            sync.progress = 85
            db.session.commit()

            sync.gone_count = CloudResourceDAO.mark_gone(sync.account_en_name, sync.id)
            sync.upserted_count = result["inserted"] + result["updated"]

            status, error = cls._consistency_verdict(sync.expected_total, sync.fetched_total)
            cls._finish(sync, status, error=error)
            logger.info(
                "resource sync #%s finished: status=%s fetched=%s expected=%s upserted=%s gone=%s",
                sync.id, status, sync.fetched_total, sync.expected_total,
                sync.upserted_count, sync.gone_count)
        except CIDError as exc:
            # CID v2.4.0 strict 显式失败：结构化上下文落 error 列（英文紧凑单行）
            db.session.rollback()
            logger.exception("resource sync #%s failed", sync_id,
                             extra={"cid_context": exc.to_dict()})
            sync = ResourceSyncDAO.get_by_id(sync_id)
            if sync is not None:
                cls._finish(sync, 'failed',
                            error=cid_data_service.format_cid_error(exc))
        except Exception as exc:  # noqa: BLE001 —— 任务线程必须全兜底，绝不让实体卡 running
            db.session.rollback()
            logger.exception("resource sync #%s failed", sync_id)
            sync = ResourceSyncDAO.get_by_id(sync_id)
            if sync is not None:
                cls._finish(sync, 'failed', error=f"{type(exc).__name__}: {exc}")

    @classmethod
    def _precheck_provider(cls, account) -> None:
        """同步前置探测：把可明确诊断的失败在拉数据之前拦截，给可操作的错误文案。

        阿里/火山：状态探测函数内部已吞掉探测路径的 CIDError 并返回 {}（宽容
        探测，包含 strict 上抛与参数级/服务未开通异常），因此 status 为空即
        视为探测失败、不拦截，交给一致性校验兜底；未开通表现为正常 dict 的
        Disabled 状态，据此给出开通指引。

        腾讯（tencentcloud）不做前置探测：CID 没有 cloudrc 资源中心开通状态的
        探测 API。未开通时表现为拉取报错（strict 下显式 CIDError 进任务 failed）
        或空结果，由 _consistency_verdict 的 expected=None 分支兜底为 failed
        （fetched=0 即可疑）。

        华为（huaweicloud）同样无前置探测：RMS 是全局服务，没有需要开通的
        资源中心开关；summary 为服务端独立概览，失败由一致性校验兜底。
        """
        if account.cloud_provider == 'aliyun':
            status = cid_data_service.aliyun_resource_center_status(account.ak, account.sk)
            if not status:
                return  # 探测本身失败（网络/权限/参数等 CIDError 已吞为 {}）不拦截，交给一致性校验兜底
            if status.get('ServiceStatus') != 'Enabled':
                raise ValidationError(
                    "该账号未开通阿里云资源中心（ResourceCenter）。"
                    "开通为一次性免费操作，需主账号或为子用户额外授权 "
                    "(EnableResourceCenter + ram:CreateServiceLinkedRole)，开通后等待初始化完成再同步。"
                )
            initial = status.get('InitialStatus')
            if initial not in (None, 'Finished'):
                raise ValidationError(
                    f"阿里云资源中心正在初始化（InitialStatus={initial}），请稍后重试"
                )
            return
        if account.cloud_provider == 'volcengine':
            status = cid_data_service.volcengine_resource_center_status(account.ak, account.sk)
            if not status:
                return  # 探测失败（CIDError 已吞为 {}）不拦截，交给一致性校验兜底（同阿里）
            if status.get('service_status') != 'Enabled':
                raise ValidationError(
                    "火山引擎资源中心未开通，无法拉取资源清单。"
                    "开通为一次性免费操作，需在火山控制台开通（只读密钥无法代开通），"
                    "开通后重试同步。"
                )
            if status.get('init_status') == 'Pending':
                # 火山 Pending 期间清单查询已可用（与阿里 InitialStatus 语义不同），不阻塞
                logger.info(
                    "volcengine resource center for account '%s' is initializing "
                    "(init_status=Pending); inventory queries remain available",
                    account.en_name)

    @classmethod
    def _consistency_verdict(cls, expected: Optional[int],
                             fetched: Optional[int]) -> Tuple[str, Optional[str]]:
        """防"假 0/假全量"（空 ≠ 无资源）。

        CID strict 模式下权限/限流/服务端等错误显式上抛 CIDError、任务直接
        failed（显式失败为主）；一致性校验作为双保险，兜底云侧成功返回空/
        偏少结果（如只读权限过滤导致清单天然缺失）。
        """
        fetched = fetched or 0
        if expected is None:
            # 概览不可用（如腾讯 counts 为客户端聚合）：全空视为可疑失败
            if fetched == 0:
                return 'failed', ("fetched 0 resources and no independent overview count to verify; "
                                  "likely insufficient RAM permissions — not reporting as an empty account")
            return 'success', None
        if fetched == 0 and expected > 0:
            return 'failed', (f"fetched 0 resource details while overview reports {expected}; "
                              f"likely insufficient permissions on resource-list APIs")
        if expected == 0 and fetched == 0:
            return 'success', None
        tolerance = current_app.config.get("SYNC_CONSISTENCY_TOLERANCE", 0.05)
        if expected > 0 and fetched < expected * (1 - tolerance):
            return 'partial', (f"fetched {fetched} rows but overview reports {expected} "
                               f"(below {(1 - tolerance):.0%} tolerance); "
                               f"possible throttling or partial permission failure")
        return 'success', None

    @classmethod
    def _cancelled(cls, sync: ResourceSync) -> bool:
        db.session.refresh(sync)  # 读取请求线程可能刚写入的 cancel_requested
        return bool(sync.cancel_requested)

    @classmethod
    def _finish(cls, sync: ResourceSync, status: str, error: Optional[str] = None) -> None:
        sync.status = status
        sync.progress = 100 if status in ('success', 'partial', 'failed') else sync.progress
        sync.phase = None
        if error:
            sync.error = error[:_ERROR_TEXT_LIMIT]
        sync.finished_at = _utcnow()
        db.session.commit()

    @classmethod
    def _mark_crashed(cls, sync_id: int) -> None:
        """on_crash 兜底：_run_sync 自身裸抛（含 except 分支再出错）时标 failed。"""
        try:
            sync = ResourceSyncDAO.get_by_id(sync_id)
            if sync is not None and sync.status in ('pending', 'running'):
                sync.status = 'failed'
                sync.error = 'task thread crashed unexpectedly; see server log'
                sync.finished_at = _utcnow()
                db.session.commit()
        except Exception:
            db.session.rollback()
            logger.exception("failed to mark crashed resource sync #%s", sync_id)

    # ------------------------------------------------------------------
    # 查询与取消（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def list_syncs(cls, account_en_name: Optional[str], page: int,
                   per_page: int) -> Tuple[List[ResourceSyncResponse], int]:
        syncs, total = ResourceSyncDAO.list_syncs(account_en_name=account_en_name,
                                                  page=page, per_page=per_page)
        return [ResourceSyncResponse(**ResourceSyncDAO.serialize(s)) for s in syncs], total

    @classmethod
    def get_sync(cls, sync_id: int) -> ResourceSyncResponse:
        sync = ResourceSyncDAO.get_by_id(sync_id)
        if not sync:
            raise ResourceNotFoundError("资产同步任务", sync_id)
        return ResourceSyncResponse(**ResourceSyncDAO.serialize(sync))

    @classmethod
    def cancel_sync(cls, sync_id: int, operator_id: Optional[int]) -> ResourceSyncResponse:
        """协作式取消：置 cancel_requested，任务线程在检查点收尾（拉取中无法立即中断）。"""
        sync = ResourceSyncDAO.get_by_id(sync_id)
        if not sync:
            raise ResourceNotFoundError("资产同步任务", sync_id)
        if sync.status not in ('pending', 'running'):
            raise ConflictError(f"任务已结束（状态：'{sync.status}'）")
        sync.cancel_requested = True
        db.session.commit()
        log_user_action(action='cancel_resource_sync', operator_id=operator_id,
                        target_type='resource_sync', target_id=sync.id)
        return ResourceSyncResponse(**ResourceSyncDAO.serialize(sync))

    @classmethod
    def list_resources(cls, account_en_name: str, *,
                       resource_types: Optional[List[str]],
                       regions: Optional[List[str]],
                       keyword: Optional[str], status: str,
                       page: int, per_page: int) -> Tuple[List[CloudResourceResponse], int]:
        cls._require_account(account_en_name)
        resources, total = CloudResourceDAO.list_resources(
            account_en_name, resource_types=resource_types, regions=regions,
            keyword=keyword, status=status, page=page, per_page=per_page)
        return [CloudResourceResponse(**CloudResourceDAO.serialize(r)) for r in resources], total

    @classmethod
    def get_summary(cls, account_en_name: str, *,
                    resource_types: Optional[List[str]] = None,
                    regions: Optional[List[str]] = None,
                    keyword: Optional[str] = None,
                    status: str = 'active') -> ResourceSummaryResponse:
        """概览聚合，支持列表同语义筛选（前端分布图联动，聚合在服务端 SQL）。

        口径：active_count/gone_count 为 resource_type/region/keyword 筛选内
        按 status 的拆分（不受 status 参数影响）；by_type/by_region 为满足全部
        筛选（含 status，默认 active）的行聚合；latest_sync 为账号级最近可用
        同步，不受任何筛选影响。
        """
        account = cls._require_account(account_en_name)
        filters = {"resource_types": resource_types, "regions": regions, "keyword": keyword}
        status_counts = CloudResourceDAO.count_by_status(account_en_name, **filters)
        latest = ResourceSyncDAO.get_latest_usable(account_en_name)
        return ResourceSummaryResponse(
            account_en_name=account_en_name,
            provider=account.cloud_provider,
            active_count=status_counts.get('active', 0),
            gone_count=status_counts.get('gone', 0),
            by_type=CloudResourceDAO.count_by_group(account_en_name, 'resource_type',
                                                    status, **filters),
            by_region=CloudResourceDAO.count_by_group(account_en_name, 'region',
                                                      status, **filters),
            latest_sync=ResourceSyncResponse(**ResourceSyncDAO.serialize(latest)) if latest else None,
        )

    @classmethod
    def _require_account(cls, account_en_name: str):
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("云账号", account_en_name)
        return account
