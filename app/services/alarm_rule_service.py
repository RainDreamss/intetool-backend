# app/services/alarm_rule_service.py
"""告警规则 service：同步（后台任务，规则清单+关联展开）+ 查询。

事务与线程模型与 cloud_resource_service 相同（见其模块 docstring）：
start_sync 建 pending 行后**提前 commit** 再启动线程；任务线程内自管
commit/rollback，规则与关联展开在**同一事务内整替**（delete-and-replace），
不会出现"删了旧的没插新的"的中间态。

一致性说明：规则侧没有独立的概览计数可对比，因此无 partial 状态；CID
strict 模式下云侧错误显式上抛 CIDError、任务直接 failed（不落库）；0 规则
与 PARSE_ERROR 行仍以 warning 列显式提示，前端应展示。
"""
import json
import logging
from typing import List, Optional, Tuple

from flask import current_app
from cloudinstancehandler.common.exceptions import CIDError

from app import db
from app.dao.alarm_rule_dao import (AlarmRuleDAO, AlarmRuleResourceDAO,
                                    AlarmRuleSyncDAO)
from app.dao.cloud_account_dao import CloudAccountDAO
from app.dao.cloud_resource_dao import CloudResourceDAO
from app.exceptions import ConflictError, ResourceNotFoundError, ValidationError
from app.models.alarm_rule import AlarmRuleSync, _utcnow
from app.schemas.alarm_rule_schema import (AlarmRuleResponse,
                                           AlarmRuleSyncResponse)
from app.services import cid_data_service
from app.utils.audit_logger import log_user_action
from app.utils.task_runner import TaskAlreadyRunning, submit_task

logger = logging.getLogger("app.alarm_rule")

_ERROR_TEXT_LIMIT = 2000
_WARNING_TEXT_LIMIT = 1000
_TASK_KIND = "alarm_rule_sync"

# 华为规则按地域管理，而地域清单只能来自该账号已同步的资产
_HUAWEI_REGION_REQUIRED_MESSAGE = (
    "华为云告警规则按地域管理，地域清单来自该账号已同步的资产；"
    "请先完成资产同步（POST /api/resources/sync）再同步规则。"
)


class AlarmRuleService:
    # ------------------------------------------------------------------
    # 发起同步（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def start_sync(cls, account_en_name: str, operator_id: Optional[int],
                   page_size: Optional[int] = None,
                   sleep_seconds: Optional[float] = None) -> AlarmRuleSyncResponse:
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("云账号", account_en_name)
        provider = account.cloud_provider
        if provider not in cid_data_service.ALARM_SYNC_SUPPORTED_PROVIDERS:
            raise ValidationError(
                f"provider '{provider}' 暂不支持告警规则同步"
                f"（支持：{', '.join(cid_data_service.ALARM_SYNC_SUPPORTED_PROVIDERS)}）"
            )
        if provider == 'huaweicloud' and not cls._huaweicloud_regions(account_en_name):
            # 华为规则按地域管理，地域清单来自资产侧（同老脚本语义）；这是
            # 业务前置条件（依赖 DB 状态，不是入参格式校验），故放 service。
            raise ValidationError(_HUAWEI_REGION_REQUIRED_MESSAGE)
        if AlarmRuleSyncDAO.has_unfinished(account_en_name):
            raise ConflictError("该账号已有等待中或运行中的规则同步任务")

        sync = AlarmRuleSyncDAO.create(account_en_name, provider, created_by=operator_id)
        # 提前 commit：后台线程的独立 session 必须能看到这一行
        db.session.commit()
        log_user_action(action='start_alarm_rule_sync', operator_id=operator_id,
                        target_type='alarm_rule_sync', target_id=sync.id)

        cfg = current_app.config
        try:
            submit_task(
                cls._run_sync,
                kind=_TASK_KIND,
                dedup_key=account_en_name,
                fn_kwargs={
                    "sync_id": sync.id,
                    "page_size": page_size or cfg.get("SYNC_DEFAULT_PAGE_SIZE", 100),
                    "sleep_seconds": sleep_seconds if sleep_seconds is not None else 0.0,
                },
                on_crash=lambda: cls._mark_crashed(sync.id),
            )
        except TaskAlreadyRunning:
            sync.status = 'failed'
            sync.error = 'superseded by a concurrent submission'
            sync.finished_at = _utcnow()
            db.session.commit()
            raise ConflictError("该账号已有运行中的规则同步任务")
        return AlarmRuleSyncResponse(**AlarmRuleSyncDAO.serialize(sync))

    # ------------------------------------------------------------------
    # 任务线程入口
    # ------------------------------------------------------------------
    @classmethod
    def _run_sync(cls, sync_id: int, page_size: int, sleep_seconds: float) -> None:
        sync = AlarmRuleSyncDAO.get_by_id(sync_id)
        if sync is None or sync.status != 'pending':
            return  # 已被崩溃恢复标 failed 或被并发取代
        account = CloudAccountDAO.get_by_en_name(sync.account_en_name)
        if account is None:
            cls._finish(sync, 'failed',
                        error=f"cloud account '{sync.account_en_name}' no longer exists")
            return

        try:
            sync.status = 'running'
            sync.started_at = _utcnow()
            sync.phase = 'fetch'
            sync.progress = 10
            db.session.commit()

            if cls._cancelled(sync):
                cls._finish(sync, 'failed', error='cancelled by user')
                return

            fetch_kwargs = {"page_size": page_size, "sleep_time": sleep_seconds}
            if sync.provider == 'huaweicloud':
                # 任务执行时再取一次地域清单，避免 start 与执行之间资产变化
                regions = cls._huaweicloud_regions(sync.account_en_name)
                if not regions:
                    cls._finish(sync, 'failed',
                                error=_HUAWEI_REGION_REQUIRED_MESSAGE)
                    return
                fetch_kwargs["regions"] = regions
            data = cid_data_service.fetch_alarm_data(
                sync.provider, account.ak, account.sk, **fetch_kwargs)
            rules = data["rules"]
            associations = data["associations"]
            sync.progress = 60
            db.session.commit()

            if cls._cancelled(sync):
                cls._finish(sync, 'failed', error='cancelled by user')
                return

            sync.phase = 'persist'
            # 规则 + 关联展开同一事务整替（DAO 只 flush，_finish 统一 commit）
            rule_count = AlarmRuleDAO.replace_account_rules(
                sync.account_en_name, sync.provider, sync.id, rules)
            assoc_count = AlarmRuleResourceDAO.replace_account_associations(
                sync.account_en_name, sync.provider, sync.id, associations)
            scope_counts = AlarmRuleResourceDAO.count_by_scope(sync.account_en_name)
            sync.rule_count = rule_count
            sync.assoc_count = assoc_count
            sync.scope_counts_json = json.dumps(scope_counts, ensure_ascii=False)

            warnings = []
            if rule_count == 0:
                warnings.append(
                    "拉取到 0 条告警规则 —— 云 API 无法区分账号确实没有规则与权限不足导致的静默失败；"
                    "如非预期，请检查 CloudMonitor 只读授权")
            parse_errors = scope_counts.get(cid_data_service.SCOPE_PARSE_ERROR, 0)
            if parse_errors:
                warnings.append(
                    f"{parse_errors} 条关联记录解析失败"
                    f"（scope={cid_data_service.SCOPE_PARSE_ERROR}），已排除在覆盖判定之外，"
                    f"请人工检查来源规则")
            global_dimension = scope_counts.get(cid_data_service.SCOPE_GLOBAL_DIMENSION, 0)
            if global_dimension:
                warnings.append(
                    f"{global_dimension} 条关联记录为全局维度规则"
                    f"（scope={cid_data_service.SCOPE_GLOBAL_DIMENSION}），已排除在覆盖判定之外 —— "
                    f"请在过滤配置中为其覆盖的资源类型配置 types_covered_by_global_rules")
            cls._finish(sync, 'success', warning='; '.join(warnings) or None)
            logger.info(
                "alarm rule sync #%s finished: rules=%s assocs=%s scopes=%s",
                sync.id, rule_count, assoc_count, scope_counts)
        except CIDError as exc:
            # CID v2.4.0 strict 显式失败：结构化上下文落 error 列（英文紧凑单行）
            db.session.rollback()
            logger.exception("alarm rule sync #%s failed", sync_id,
                             extra={"cid_context": exc.to_dict()})
            sync = AlarmRuleSyncDAO.get_by_id(sync_id)
            if sync is not None:
                cls._finish(sync, 'failed',
                            error=cid_data_service.format_cid_error(exc))
        except Exception as exc:  # noqa: BLE001 —— 任务线程必须全兜底
            db.session.rollback()
            logger.exception("alarm rule sync #%s failed", sync_id)
            sync = AlarmRuleSyncDAO.get_by_id(sync_id)
            if sync is not None:
                cls._finish(sync, 'failed', error=f"{type(exc).__name__}: {exc}")

    @classmethod
    def _huaweicloud_regions(cls, account_en_name: str) -> List[str]:
        """华为告警规则的地域清单：该账号 active 资产的地域聚合。

        剔除 'global'（IAM 等全局资源不是有效 CES 地域）与 None/空值。
        资产未同步或全为全局资源时返回空列表。
        """
        regions: List[str] = []
        for item in CloudResourceDAO.count_by_group(account_en_name, 'region', 'active'):
            name = item.get('group_name')
            if name is None:
                continue
            name = str(name).strip()
            if not name or name == 'global':
                continue
            regions.append(name)
        return regions

    @classmethod
    def _cancelled(cls, sync: AlarmRuleSync) -> bool:
        db.session.refresh(sync)  # 读取请求线程可能刚写入的 cancel_requested
        return bool(sync.cancel_requested)

    @classmethod
    def _finish(cls, sync: AlarmRuleSync, status: str,
                error: Optional[str] = None, warning: Optional[str] = None) -> None:
        sync.status = status
        sync.progress = 100
        sync.phase = None
        if error:
            sync.error = error[:_ERROR_TEXT_LIMIT]
        if warning:
            sync.warning = warning[:_WARNING_TEXT_LIMIT]
        sync.finished_at = _utcnow()
        db.session.commit()

    @classmethod
    def _mark_crashed(cls, sync_id: int) -> None:
        """on_crash 兜底：_run_sync 自身裸抛时标 failed。"""
        try:
            sync = AlarmRuleSyncDAO.get_by_id(sync_id)
            if sync is not None and sync.status in ('pending', 'running'):
                sync.status = 'failed'
                sync.error = 'task thread crashed unexpectedly; see server log'
                sync.finished_at = _utcnow()
                db.session.commit()
        except Exception:
            db.session.rollback()
            logger.exception("failed to mark crashed alarm rule sync #%s", sync_id)

    # ------------------------------------------------------------------
    # 查询与取消（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def list_syncs(cls, account_en_name: Optional[str], page: int,
                   per_page: int, status: Optional[str] = None
                   ) -> Tuple[List[AlarmRuleSyncResponse], int]:
        syncs, total = AlarmRuleSyncDAO.list_syncs(account_en_name=account_en_name,
                                                   page=page, per_page=per_page,
                                                   status=status)
        return [AlarmRuleSyncResponse(**AlarmRuleSyncDAO.serialize(s)) for s in syncs], total

    @classmethod
    def get_sync(cls, sync_id: int) -> AlarmRuleSyncResponse:
        sync = AlarmRuleSyncDAO.get_by_id(sync_id)
        if not sync:
            raise ResourceNotFoundError("规则同步任务", sync_id)
        return AlarmRuleSyncResponse(**AlarmRuleSyncDAO.serialize(sync))

    @classmethod
    def cancel_sync(cls, sync_id: int, operator_id: Optional[int]) -> AlarmRuleSyncResponse:
        """协作式取消：置 cancel_requested，任务线程在检查点收尾。"""
        sync = AlarmRuleSyncDAO.get_by_id(sync_id)
        if not sync:
            raise ResourceNotFoundError("规则同步任务", sync_id)
        if sync.status not in ('pending', 'running'):
            raise ConflictError(f"任务已结束（状态：'{sync.status}'）")
        sync.cancel_requested = True
        db.session.commit()
        log_user_action(action='cancel_alarm_rule_sync', operator_id=operator_id,
                        target_type='alarm_rule_sync', target_id=sync.id)
        return AlarmRuleSyncResponse(**AlarmRuleSyncDAO.serialize(sync))

    @classmethod
    def list_rules(cls, account_en_name: str, *, namespace: Optional[str],
                   keyword: Optional[str], enabled: Optional[bool],
                   page: int, per_page: int) -> Tuple[List[AlarmRuleResponse], int]:
        cls._require_account(account_en_name)
        rules, total = AlarmRuleDAO.list_rules(
            account_en_name, namespace=namespace, keyword=keyword,
            enabled=enabled, page=page, per_page=per_page)
        return [AlarmRuleResponse(**AlarmRuleDAO.serialize(r)) for r in rules], total

    @classmethod
    def _require_account(cls, account_en_name: str):
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("云账号", account_en_name)
        return account
