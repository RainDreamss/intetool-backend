# app/services/alarm_scan_service.py
"""告警扫描 service：profile CRUD + 扫描任务（后台线程）+ 结果查询 + 映射表管理。

L4 判定分工（计划文档 1.6 节）：
- SQL 重活（ScanCandidateDAO.select_candidates）：profile/scope 过滤 +
  NOT EXISTS 排除 INSTANCE 覆盖；
- service 纯函数（_evaluate_candidates）：对候选集应用白名单通配、ALL 覆盖
  （Namespace↔类型映射 + 腾讯 policy_regions 地域包含）、TAG/GROUP 疑似覆盖。
  覆盖规则集本身很小（几十条），Python 循环避免 LIKE/JSON 数组包含的
  SQLite/MySQL 方言坑；候选集最坏 = 全量资产，万级循环无压力。

统计口径：一律 distinct 资源数（修复老脚本火山"merge 行数当资源数"的 bug）。
"""
import fnmatch
import json
import logging
from collections import Counter
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from app import db
from app.dao.alarm_rule_dao import AlarmRuleResourceDAO, AlarmRuleSyncDAO
from app.dao.alarm_scan_dao import (NsTypeMapDAO, ScanCandidateDAO, ScanDAO,
                                    ScanFindingDAO, ScanProfileDAO,
                                    ScanScheduleDAO, ScanShieldDAO)
from app.dao.cloud_account_dao import CloudAccountDAO
from app.dao.cloud_resource_dao import ResourceSyncDAO
from app.exceptions import ConflictError, ResourceNotFoundError, ValidationError
from app.models.alarm_scan import Scan, _utcnow
from app.schemas.alarm_scan_schema import (NsTypeMapCreateRequest,
                                           NsTypeMapResponse,
                                           NsTypeMapUpdateRequest,
                                           ScanFindingResponse,
                                           ScanProfileCreateRequest,
                                           ScanProfileResolveResponse,
                                           ScanProfileResponse,
                                           ScanProfileUpdateRequest,
                                           ScanResponse, ScanScheduleCreateRequest,
                                           ScanScheduleResponse,
                                           ScanScheduleUpdateRequest,
                                           ScanScope,
                                           ScanShieldCreateRequest,
                                           ScanShieldResponse,
                                           ScanShieldUpdateRequest)
from app.utils.audit_logger import log_user_action
from app.utils.task_runner import TaskAlreadyRunning, submit_task
from app.utils.time_util import to_iso_utc, to_naive_utc

logger = logging.getLogger("app.alarm_scan")

_ERROR_TEXT_LIMIT = 2000
_WARNING_TEXT_LIMIT = 1000
_TASK_KIND = "alarm_scan"

FINDING_UNCOVERED = "UNCOVERED"
FINDING_SUSPECTED = "SUSPECTED_COVERED"

_SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "alarm_ns_type_map_seed.json"

# Excel 导出（Phase 4）：内存 BytesIO 直出，不落盘临时文件（无清理负担）
_EXPORT_PAGE = 1000
_EXPORT_HEADERS = ["判定", "资源ID", "资源名称", "资源类型", "地域", "疑似覆盖原因"]
_EXPORT_COLUMN_WIDTHS = [22, 30, 32, 28, 16, 50]
_FINDING_TYPE_LABELS = {
    FINDING_UNCOVERED: "未配置告警规则",
    FINDING_SUSPECTED: "疑似已覆盖(TAG/GROUP)",
}


def _like_pattern_to_fnmatch(pattern: str) -> str:
    """SQL LIKE 通配 → fnmatch 通配（% → *、_ → ?）。映射表模式仅这两种通配。"""
    return pattern.replace("%", "*").replace("_", "?")


def _format_suspect_reason(raw: Optional[str]) -> str:
    """suspect_reason JSON → Excel 单元格可读文本。"""
    if not raw:
        return ""
    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw
    parts = []
    for item in items if isinstance(items, list) else []:
        seg = f"{item.get('scope', '')}:{item.get('alarm_id', '')}"
        if item.get("tag_key"):
            seg += f"(tag {item['tag_key']}={item.get('tag_value') or ''})"
        if item.get("instance_group_id"):
            seg += f"(group {item['instance_group_id']})"
        parts.append(seg)
    return "; ".join(parts)


class AlarmScanService:
    # ------------------------------------------------------------------
    # Namespace↔类型映射：种子灌入（create_app 调用，幂等）
    # ------------------------------------------------------------------
    @classmethod
    def seed_ns_type_map(cls, app) -> int:
        try:
            entries = json.loads(_SEED_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            app.logger.exception("failed to load ns_type_map seed file")
            return 0
        with app.app_context():
            return NsTypeMapDAO.seed_missing(entries)

    # ------------------------------------------------------------------
    # profile CRUD（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def create_profile(cls, req: ScanProfileCreateRequest,
                       operator_id: Optional[int]) -> ScanProfileResponse:
        if req.account_en_name:
            account = CloudAccountDAO.get_by_en_name(req.account_en_name)
            if not account:
                raise ResourceNotFoundError("CloudAccount", req.account_en_name)
            if account.cloud_provider != req.provider:
                raise ValidationError(
                    f"provider '{req.provider}' does not match account "
                    f"'{req.account_en_name}' provider '{account.cloud_provider}'")
        if ScanProfileDAO.get_by_scope_name(req.provider, req.account_en_name, req.name):
            raise ConflictError(
                "a profile with this name already exists for the same provider/account scope")
        profile = ScanProfileDAO.create(
            name=req.name, provider=req.provider,
            account_en_name=req.account_en_name,
            config=req.config.model_dump(), created_by=operator_id,
            is_active=req.is_active)
        db.session.commit()
        log_user_action(action='create_scan_profile', operator_id=operator_id,
                        target_type='scan_profile', target_id=profile.id)
        return ScanProfileResponse(**ScanProfileDAO.serialize(profile))

    @classmethod
    def update_profile(cls, profile_id: int, req: ScanProfileUpdateRequest,
                       operator_id: Optional[int]) -> ScanProfileResponse:
        profile = ScanProfileDAO.get_by_id(profile_id)
        if not profile:
            raise ResourceNotFoundError("ScanProfile", profile_id)
        if req.name is not None and req.name != profile.name:
            if ScanProfileDAO.get_by_scope_name(profile.provider,
                                                profile.account_en_name, req.name):
                raise ConflictError(
                    "a profile with this name already exists for the same provider/account scope")
            profile.name = req.name
        if req.config is not None:
            profile.config_json = json.dumps(req.config.model_dump(), ensure_ascii=False)
        if req.is_active is not None:
            profile.is_active = req.is_active
        db.session.commit()
        log_user_action(action='update_scan_profile', operator_id=operator_id,
                        target_type='scan_profile', target_id=profile.id)
        return ScanProfileResponse(**ScanProfileDAO.serialize(profile))

    @classmethod
    def delete_profile(cls, profile_id: int, operator_id: Optional[int]) -> None:
        profile = ScanProfileDAO.get_by_id(profile_id)
        if not profile:
            raise ResourceNotFoundError("ScanProfile", profile_id)
        ScanProfileDAO.delete(profile)
        db.session.commit()
        log_user_action(action='delete_scan_profile', operator_id=operator_id,
                        target_type='scan_profile', target_id=profile_id)

    @classmethod
    def list_profiles(cls, provider: Optional[str], account_en_name: Optional[str],
                      page: int, per_page: int) -> Tuple[List[ScanProfileResponse], int]:
        profiles, total = ScanProfileDAO.list_profiles(
            provider=provider, account_en_name=account_en_name,
            page=page, per_page=per_page)
        return [ScanProfileResponse(**ScanProfileDAO.serialize(p)) for p in profiles], total

    @classmethod
    def resolve_profile(cls, provider: str, account_en_name: str,
                        profile_id: Optional[int]) -> Tuple[Optional[int], Dict[str, Any]]:
        """解析生效 profile → (profile_id|None, config dict)。

        显式 profile_id：校验存在性 + provider/账号归属；缺省：账号级 active →
        云级默认 → 空配置（全量扫描无过滤）。
        """
        if profile_id is not None:
            profile = ScanProfileDAO.get_by_id(profile_id)
            if not profile:
                raise ResourceNotFoundError("ScanProfile", profile_id)
            if profile.provider != provider:
                raise ValidationError(
                    f"profile #{profile_id} is for provider '{profile.provider}', "
                    f"but account provider is '{provider}'")
            if profile.account_en_name not in (None, account_en_name):
                raise ValidationError(
                    f"profile #{profile_id} belongs to account "
                    f"'{profile.account_en_name}', not '{account_en_name}'")
            config = json.loads(profile.config_json) if profile.config_json else {}
            return profile.id, config
        profile = ScanProfileDAO.resolve(provider, account_en_name)
        if profile:
            config = json.loads(profile.config_json) if profile.config_json else {}
            return profile.id, config
        return None, {}

    @classmethod
    def resolve_profile_for_account(cls, account_en_name: str) -> ScanProfileResolveResponse:
        """该账号当前实际生效的 profile 及来源（只读展示，与自动解析链同源）。

        直接复用 resolve_profile(profile_id=None)：账号级 active（id 最早）→
        云级默认 active（id 最早）→ 无配置。手动扫描/定时计划在 profile_id 为空
        时走的是同一路径。
        """
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("CloudAccount", account_en_name)
        resolved_id, _cfg = cls.resolve_profile(account.cloud_provider, account_en_name, None)
        profile = ScanProfileDAO.get_by_id(resolved_id) if resolved_id is not None else None
        if profile is None:
            source = 'none'
        elif profile.account_en_name:
            source = 'account'
        else:
            source = 'provider_default'
        return ScanProfileResolveResponse(
            account_en_name=account_en_name,
            provider=account.cloud_provider,
            resolved=(ScanProfileResponse(**ScanProfileDAO.serialize(profile))
                      if profile else None),
            source=source)

    # ------------------------------------------------------------------
    # 发起扫描（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def start_scan(cls, account_en_name: str, operator_id: Optional[int],
                   profile_id: Optional[int], scope: ScanScope) -> ScanResponse:
        account = CloudAccountDAO.get_by_en_name(account_en_name)
        if not account:
            raise ResourceNotFoundError("CloudAccount", account_en_name)
        provider = account.cloud_provider

        resource_sync = ResourceSyncDAO.get_latest_usable(account_en_name)
        if not resource_sync:
            raise ValidationError(
                "no usable resource snapshot for this account — run POST "
                "/api/resources/sync first (a 'partial' snapshot is usable with caution)")
        alarm_sync = AlarmRuleSyncDAO.get_latest_usable(account_en_name)
        if not alarm_sync:
            raise ValidationError(
                "no successful alarm rule sync for this account — run POST "
                "/api/alarm-rules/sync first")

        resolved_profile_id, _cfg = cls.resolve_profile(provider, account_en_name, profile_id)

        if ScanDAO.has_unfinished(account_en_name):
            raise ConflictError("A scan task is already pending/running for this account")

        scan = ScanDAO.create(
            account_en_name, provider,
            resource_sync_id=resource_sync.id, alarm_sync_id=alarm_sync.id,
            profile_id=resolved_profile_id,
            scope=scope.model_dump(exclude_none=True), created_by=operator_id)
        # 提前 commit：后台线程的独立 session 必须能看到这一行
        db.session.commit()
        log_user_action(action='start_alarm_scan', operator_id=operator_id,
                        target_type='scan', target_id=scan.id)

        try:
            submit_task(cls._run_scan, kind=_TASK_KIND, dedup_key=account_en_name,
                        fn_kwargs={"scan_id": scan.id, "config": _cfg},
                        on_crash=lambda: cls._mark_crashed(scan.id))
        except TaskAlreadyRunning:
            scan.status = 'failed'
            scan.error = 'superseded by a concurrent submission'
            scan.finished_at = _utcnow()
            db.session.commit()
            raise ConflictError("A scan task is already running for this account")
        return ScanResponse(**ScanDAO.serialize(scan))

    # ------------------------------------------------------------------
    # 任务线程入口
    # ------------------------------------------------------------------
    @classmethod
    def _run_scan(cls, scan_id: int, config: Dict[str, Any]) -> None:
        scan = ScanDAO.get_by_id(scan_id)
        if scan is None or scan.status != 'pending':
            return
        try:
            scan.status = 'running'
            scan.started_at = _utcnow()
            scan.phase = 'compute'
            scan.progress = 10
            db.session.commit()

            if cls._cancelled(scan):
                cls._finish(scan, 'failed', error='cancelled by user')
                return

            # 处置闭环：资源已释放 → 屏蔽自动失效（系统动作，不写用户审计）。
            # 不单独 commit，事务跟随扫描任务既有纪律（下一次进度 commit 落库）。
            released = cls.release_orphan_shields(scan.account_en_name)
            if released:
                logger.info("scan #%s released %s orphan shield(s) for account %s",
                            scan.id, released, scan.account_en_name)

            candidates, total_filtered = ScanCandidateDAO.select_candidates(
                scan.account_en_name, config,
                json.loads(scan.scope_json) if scan.scope_json else {},
                require_rule_enabled=bool(config.get("require_rule_enabled")))
            non_instance = ScanCandidateDAO.list_non_instance_associations(
                scan.account_en_name,
                require_rule_enabled=bool(config.get("require_rule_enabled")))
            ns_maps = NsTypeMapDAO.list_maps(scan.provider)
            scope_counts = AlarmRuleResourceDAO.count_by_scope(scan.account_en_name)
            scan.progress = 40
            db.session.commit()

            evaluation = cls._evaluate_candidates(
                candidates, non_instance,
                [(m.namespace, m.resource_type_pattern) for m in ns_maps],
                config)

            uncovered = evaluation["uncovered"]
            suspected = evaluation["suspected"]
            stats = {
                "total_filtered": total_filtered,
                "covered_instance": total_filtered - len(candidates),
                "covered_all": evaluation["covered_all"],
                "whitelisted": evaluation["whitelisted"],
                "uncovered": len(uncovered),
                "suspected_covered": len(suspected),
                "parse_error_rows": scope_counts.get("PARSE_ERROR", 0),
                "uncovered_by_type": dict(Counter(
                    r.get("resource_type") or "(unknown)" for r in uncovered)),
                "suspected_by_type": dict(Counter(
                    r.get("resource_type") or "(unknown)" for r in suspected)),
            }

            if cls._cancelled(scan):
                cls._finish(scan, 'failed', error='cancelled by user')
                return

            scan.phase = 'persist'
            scan.progress = 60
            db.session.commit()

            ScanFindingDAO.bulk_insert(scan.id, uncovered + suspected)
            scan.stats_json = json.dumps(stats, ensure_ascii=False)

            warning = None
            if stats["parse_error_rows"]:
                warning = (f"{stats['parse_error_rows']} association row(s) with "
                           f"scope=PARSE_ERROR were excluded from coverage judgement")
            cls._finish(scan, 'success', warning=warning)
            logger.info("scan #%s finished: %s", scan.id, stats)
        except Exception as exc:  # noqa: BLE001 —— 任务线程必须全兜底
            db.session.rollback()
            logger.exception("scan #%s failed", scan_id)
            scan = ScanDAO.get_by_id(scan_id)
            if scan is not None:
                cls._finish(scan, 'failed', error=f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    # L4 判定纯函数（单测直接覆盖，见 tests/test_alarm_scan.py）
    # ------------------------------------------------------------------
    @staticmethod
    def _evaluate_candidates(candidates: List[Dict[str, Any]],
                             non_instance_rules: List[Dict[str, Any]],
                             ns_map: List[Tuple[str, str]],
                             config: Dict[str, Any]) -> Dict[str, Any]:
        """对 SQL 候选集（已排除 INSTANCE 覆盖）应用剩余 scope 语义。

        Args:
            candidates: [{resource_id, resource_name, resource_type, region}]
            non_instance_rules: ALL/TAG/GROUP 关联行
                [{alarm_id, scope, namespace, policy_regions, tag_key, tag_value,
                  instance_group_id}]
            ns_map: [(namespace, like_pattern)]（alarm_ns_type_maps 表）
            config: profile 配置 dict

        Returns:
            {'uncovered': [finding 行], 'suspected': [finding 行],
             'covered_all': int, 'whitelisted': int}

        判定顺序（每资源）：白名单（视为已监控）→ ALL 覆盖 → TAG/GROUP 疑似
        覆盖 → UNCOVERED。ALL/TAG/GROUP 均需 Namespace↔类型映射命中；映射
        缺失时保守判 UNCOVERED（宁可多报不可漏报，运维经管理接口补映射）。
        腾讯 ALL/TAG 行带 policy_regions（策略覆盖地域数组）时，还要求资源
        region 在数组内；policy_regions 为空视为不限地域。
        """
        whitelist = list(config.get("resource_ids_treated_as_monitored") or [])
        exact_ids = {p for p in whitelist if not any(c in p for c in "*?[")}
        glob_patterns = [p for p in whitelist if p not in exact_ids]

        patterns_by_ns: Dict[str, List[str]] = {}
        for namespace, like_pattern in ns_map:
            patterns_by_ns.setdefault(namespace, []).append(
                _like_pattern_to_fnmatch(like_pattern))

        all_rules = [r for r in non_instance_rules if r.get("scope") == "ALL"]
        suspect_rules = [r for r in non_instance_rules if r.get("scope") in ("TAG", "GROUP")]

        def _matching_rules(rules, resource_type, region):
            if not resource_type:
                return []
            matched = []
            for r in rules:
                patterns = patterns_by_ns.get(r.get("namespace") or "")
                if not patterns:
                    continue
                if not any(fnmatch.fnmatchcase(resource_type, p) for p in patterns):
                    continue
                policy_regions = r.get("policy_regions")
                if policy_regions and region not in policy_regions:
                    continue
                matched.append(r)
            return matched

        uncovered: List[Dict[str, Any]] = []
        suspected: List[Dict[str, Any]] = []
        covered_all = whitelisted = 0

        for cand in candidates:
            rid = cand["resource_id"]
            if rid in exact_ids or any(fnmatch.fnmatchcase(rid, p) for p in glob_patterns):
                whitelisted += 1
                continue
            rtype = cand.get("resource_type")
            region = cand.get("region")
            if _matching_rules(all_rules, rtype, region):
                covered_all += 1
                continue
            hits = _matching_rules(suspect_rules, rtype, region)
            base = {
                "resource_id": rid,
                "resource_name": cand.get("resource_name"),
                "resource_type": rtype,
                "region": region,
            }
            if hits:
                suspected.append({
                    **base,
                    "finding_type": FINDING_SUSPECTED,
                    "suspect_reason": [{
                        "alarm_id": h.get("alarm_id"),
                        "scope": h.get("scope"),
                        "tag_key": h.get("tag_key"),
                        "tag_value": h.get("tag_value"),
                        "instance_group_id": h.get("instance_group_id"),
                    } for h in hits],
                })
            else:
                uncovered.append({**base, "finding_type": FINDING_UNCOVERED,
                                  "suspect_reason": None})

        return {"uncovered": uncovered, "suspected": suspected,
                "covered_all": covered_all, "whitelisted": whitelisted}

    @classmethod
    def _cancelled(cls, scan: Scan) -> bool:
        db.session.refresh(scan)
        return bool(scan.cancel_requested)

    @classmethod
    def _finish(cls, scan: Scan, status: str, error: Optional[str] = None,
                warning: Optional[str] = None) -> None:
        scan.status = status
        scan.progress = 100
        scan.phase = None
        if error:
            scan.error = error[:_ERROR_TEXT_LIMIT]
        if warning:
            scan.warning = warning[:_WARNING_TEXT_LIMIT]
        scan.finished_at = _utcnow()
        db.session.commit()

    @classmethod
    def _mark_crashed(cls, scan_id: int) -> None:
        try:
            scan = ScanDAO.get_by_id(scan_id)
            if scan is not None and scan.status in ('pending', 'running'):
                scan.status = 'failed'
                scan.error = 'task thread crashed unexpectedly; see server log'
                scan.finished_at = _utcnow()
                db.session.commit()
        except Exception:
            db.session.rollback()
            logger.exception("failed to mark crashed scan #%s", scan_id)

    @classmethod
    def release_orphan_shields(cls, account_en_name: str) -> int:
        """扫描 worker 入口：释放资源已消失的屏蔽（委托 ScanShieldService）。"""
        return ScanShieldService.release_orphan_shields(account_en_name)

    # ------------------------------------------------------------------
    # 查询与取消（请求线程）
    # ------------------------------------------------------------------
    @classmethod
    def list_scans(cls, account_en_name: Optional[str], page: int,
                   per_page: int, status: Optional[str] = None
                   ) -> Tuple[List[ScanResponse], int]:
        scans, total = ScanDAO.list_scans(account_en_name=account_en_name,
                                          page=page, per_page=per_page,
                                          status=status)
        return [ScanResponse(**ScanDAO.serialize(s)) for s in scans], total

    @classmethod
    def get_scan(cls, scan_id: int) -> ScanResponse:
        scan = ScanDAO.get_by_id(scan_id)
        if not scan:
            raise ResourceNotFoundError("Scan", scan_id)
        data = ScanDAO.serialize(scan)
        # additive：三桶计数随当前屏蔽状态与时间实时计算（不写回 stats_json）
        data["disposition_summary"] = ScanShieldDAO.count_dispositions(
            scan.id, scan.account_en_name)
        return ScanResponse(**data)

    @classmethod
    def cancel_scan(cls, scan_id: int, operator_id: Optional[int]) -> ScanResponse:
        scan = ScanDAO.get_by_id(scan_id)
        if not scan:
            raise ResourceNotFoundError("Scan", scan_id)
        if scan.status not in ('pending', 'running'):
            raise ConflictError(f"task already finished with status '{scan.status}'")
        scan.cancel_requested = True
        db.session.commit()
        log_user_action(action='cancel_alarm_scan', operator_id=operator_id,
                        target_type='scan', target_id=scan.id)
        return ScanResponse(**ScanDAO.serialize(scan))

    @classmethod
    def list_findings(cls, scan_id: int, *, finding_type: Optional[str],
                      resource_type: Optional[str], region: Optional[str],
                      keyword: Optional[str], dispositions: List[str],
                      page: int, per_page: int
                      ) -> Tuple[List[ScanFindingResponse], int]:
        scan = ScanDAO.get_by_id(scan_id)
        if not scan:
            raise ResourceNotFoundError("Scan", scan_id)
        findings, total = ScanFindingDAO.list_findings(
            scan_id, finding_type=finding_type, resource_type=resource_type,
            region=region, keyword=keyword,
            account_en_name=scan.account_en_name, dispositions=dispositions,
            page=page, per_page=per_page)
        shields = ScanShieldDAO.get_by_resource_ids(
            scan.account_en_name, [f.resource_id for f in findings])
        now = _utcnow()
        return [ScanFindingResponse(**ScanFindingDAO.serialize(
            f, shields.get(f.resource_id), now)) for f in findings], total

    # ------------------------------------------------------------------
    # Excel 导出
    # ------------------------------------------------------------------
    @classmethod
    def export_findings(cls, scan_id: int, finding_type: Optional[str],
                        operator_id: Optional[int],
                        dispositions: Optional[List[str]] = None
                        ) -> Tuple[BytesIO, str]:
        """生成扫描结果 Excel（内存 BytesIO 直出，不落盘临时文件）。

        文件名沿老脚本约定：{账号}_{日期}_未配告警资源.xlsx。
        Returns: (buffer, download_name)
        """
        scan = ScanDAO.get_by_id(scan_id)
        if not scan:
            raise ResourceNotFoundError("Scan", scan_id)
        if scan.status != 'success':
            raise ConflictError(
                f"scan #{scan_id} has not finished successfully "
                f"(status='{scan.status}'), nothing to export")

        wb = Workbook()
        ws = wb.active
        ws.title = '未配告警资源'
        ws.append(_EXPORT_HEADERS)
        for idx, width in enumerate(_EXPORT_COLUMN_WIDTHS, start=1):
            ws.column_dimensions[get_column_letter(idx)].width = width

        page, total_rows = 1, 0
        while True:
            findings, total = ScanFindingDAO.list_findings(
                scan_id, finding_type=finding_type,
                account_en_name=scan.account_en_name,
                dispositions=dispositions,
                page=page, per_page=_EXPORT_PAGE)
            for f in findings:
                ws.append([
                    _FINDING_TYPE_LABELS.get(f.finding_type, f.finding_type),
                    f.resource_id, f.resource_name, f.resource_type, f.region,
                    _format_suspect_reason(f.suspect_reason),
                ])
            total_rows += len(findings)
            if page * _EXPORT_PAGE >= total:
                break
            page += 1

        cls._append_stats_sheet(wb, scan)

        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        date_str = (scan.created_at or _utcnow()).strftime('%Y%m%d')
        filename = f"{scan.account_en_name}_{date_str}_未配告警资源.xlsx"
        log_user_action(action='export_alarm_scan', operator_id=operator_id,
                        target_type='scan', target_id=scan.id,
                        details={'finding_type': finding_type,
                                 'dispositions': dispositions,
                                 'rows': total_rows})
        return buffer, filename

    @staticmethod
    def _append_stats_sheet(wb: Workbook, scan: Scan) -> None:
        """第二个工作表：扫描统计与数据基线（导出文件自解释，脱离平台可读）。"""
        ws = wb.create_sheet('扫描统计')
        ws.append(['项', '值'])
        ws.column_dimensions['A'].width = 36
        ws.column_dimensions['B'].width = 24
        stats = json.loads(scan.stats_json) if scan.stats_json else {}
        for key in ('total_filtered', 'covered_instance', 'covered_all',
                    'whitelisted', 'uncovered', 'suspected_covered',
                    'parse_error_rows'):
            ws.append([key, stats.get(key)])
        for key in ('uncovered_by_type', 'suspected_by_type'):
            for type_name, count in (stats.get(key) or {}).items():
                ws.append([f'{key}:{type_name}', count])
        ws.append(['scan_id', scan.id])
        ws.append(['account', scan.account_en_name])
        ws.append(['provider', scan.provider])
        ws.append(['resource_sync_id', scan.resource_sync_id])
        ws.append(['alarm_sync_id', scan.alarm_sync_id])
        ws.append(['profile_id', scan.profile_id])

    # ------------------------------------------------------------------
    # Namespace↔类型映射管理（admin）
    # ------------------------------------------------------------------
    @classmethod
    def list_ns_maps(cls, provider: Optional[str]) -> List[NsTypeMapResponse]:
        return [NsTypeMapResponse(**NsTypeMapDAO.serialize(m))
                for m in NsTypeMapDAO.list_maps(provider)]

    @classmethod
    def create_ns_map(cls, req: NsTypeMapCreateRequest,
                      operator_id: Optional[int]) -> NsTypeMapResponse:
        if NsTypeMapDAO.get_by_key(req.provider, req.namespace, req.resource_type_pattern):
            raise ConflictError("this (provider, namespace, pattern) mapping already exists")
        entry = NsTypeMapDAO.create(req.provider, req.namespace,
                                    req.resource_type_pattern, req.note)
        db.session.commit()
        log_user_action(action='create_ns_type_map', operator_id=operator_id,
                        target_type='alarm_ns_type_map', target_id=entry.id)
        return NsTypeMapResponse(**NsTypeMapDAO.serialize(entry))

    @classmethod
    def update_ns_map(cls, map_id: int, req: NsTypeMapUpdateRequest,
                      operator_id: Optional[int]) -> NsTypeMapResponse:
        entry = NsTypeMapDAO.get_by_id(map_id)
        if not entry:
            raise ResourceNotFoundError("AlarmNsTypeMap", map_id)
        if req.namespace is not None:
            entry.namespace = req.namespace
        if req.resource_type_pattern is not None:
            entry.resource_type_pattern = req.resource_type_pattern
        if req.note is not None:
            entry.note = req.note
        duplicate = NsTypeMapDAO.get_by_key(entry.provider, entry.namespace,
                                            entry.resource_type_pattern)
        if duplicate and duplicate.id != entry.id:
            raise ConflictError("this (provider, namespace, pattern) mapping already exists")
        db.session.commit()
        log_user_action(action='update_ns_type_map', operator_id=operator_id,
                        target_type='alarm_ns_type_map', target_id=entry.id)
        return NsTypeMapResponse(**NsTypeMapDAO.serialize(entry))

    @classmethod
    def delete_ns_map(cls, map_id: int, operator_id: Optional[int]) -> None:
        entry = NsTypeMapDAO.get_by_id(map_id)
        if not entry:
            raise ResourceNotFoundError("AlarmNsTypeMap", map_id)
        NsTypeMapDAO.delete(entry)
        db.session.commit()
        log_user_action(action='delete_ns_type_map', operator_id=operator_id,
                        target_type='alarm_ns_type_map', target_id=map_id)

    # ------------------------------------------------------------------
    # 定时扫描计划（每账号一条）
    # ------------------------------------------------------------------
    @classmethod
    def create_schedule(cls, req: ScanScheduleCreateRequest,
                        operator_id: Optional[int]) -> ScanScheduleResponse:
        if not CloudAccountDAO.get_by_en_name(req.account):
            raise ResourceNotFoundError("CloudAccount", req.account)
        if req.profile_id is not None and not ScanProfileDAO.get_by_id(req.profile_id):
            raise ValidationError(
                f"ScanProfile with ID {req.profile_id} not found")
        if ScanScheduleDAO.get_by_account(req.account):
            # 用户可见 message 中文（新代码约定；存量英文 message 统一化另立批次）
            raise ConflictError("该账号已存在定时扫描计划（每账号最多一条）")
        schedule = ScanScheduleDAO.create(
            account_en_name=req.account,
            interval_minutes=req.interval_minutes,
            profile_id=req.profile_id,
            scope=req.scope.model_dump(exclude_none=True) if req.scope else None,
            enabled=req.enabled,
            created_by=operator_id)
        db.session.commit()
        log_user_action(action='create_scan_schedule', operator_id=operator_id,
                        target_type='scan_schedule', target_id=schedule.id)
        return ScanScheduleResponse(**ScanScheduleDAO.serialize(schedule))

    @classmethod
    def update_schedule(cls, schedule_id: int, req: ScanScheduleUpdateRequest,
                        operator_id: Optional[int]) -> ScanScheduleResponse:
        schedule = ScanScheduleDAO.get_by_id(schedule_id)
        if not schedule:
            raise ResourceNotFoundError("ScanSchedule", schedule_id)
        updates: Dict[str, Any] = {}
        # NOT NULL 列的显式 null 视为未提供（可清除的只有 profile_id / scope，见下）
        for key in ('enabled', 'interval_minutes'):
            if key in req.model_fields_set and getattr(req, key) is not None:
                updates[key] = getattr(req, key)
        if 'profile_id' in req.model_fields_set:
            if req.profile_id is not None and not ScanProfileDAO.get_by_id(req.profile_id):
                raise ValidationError(
                    f"ScanProfile with ID {req.profile_id} not found")
            updates['profile_id'] = req.profile_id
        if 'scope' in req.model_fields_set:
            updates['scope'] = (
                req.scope.model_dump(exclude_none=True) if req.scope else None)
        ScanScheduleDAO.update(schedule, updates)
        db.session.commit()
        log_user_action(action='update_scan_schedule', operator_id=operator_id,
                        target_type='scan_schedule', target_id=schedule.id)
        return ScanScheduleResponse(**ScanScheduleDAO.serialize(schedule))

    @classmethod
    def delete_schedule(cls, schedule_id: int,
                        operator_id: Optional[int]) -> None:
        schedule = ScanScheduleDAO.get_by_id(schedule_id)
        if not schedule:
            raise ResourceNotFoundError("ScanSchedule", schedule_id)
        ScanScheduleDAO.delete(schedule)
        db.session.commit()
        log_user_action(action='delete_scan_schedule', operator_id=operator_id,
                        target_type='scan_schedule', target_id=schedule_id)

    @classmethod
    def get_schedule(cls, schedule_id: int) -> ScanScheduleResponse:
        schedule = ScanScheduleDAO.get_by_id(schedule_id)
        if not schedule:
            raise ResourceNotFoundError("ScanSchedule", schedule_id)
        return ScanScheduleResponse(**ScanScheduleDAO.serialize(schedule))

    @classmethod
    def list_schedules(cls, account_en_name: Optional[str], page: int,
                       per_page: int) -> Tuple[List[ScanScheduleResponse], int]:
        schedules, total = ScanScheduleDAO.list_schedules(
            account_en_name=account_en_name, page=page, per_page=per_page)
        return [ScanScheduleResponse(**ScanScheduleDAO.serialize(s))
                for s in schedules], total

    @classmethod
    def run_due_schedules(cls) -> None:
        """调度器 tick 入口：触发所有已到期的启用计划（绝不外抛异常）。

        由 app/utils/scheduler.py 的 tick job 每 60s 调用一次（调度器文件负责
        注册，本函数只实现「查到期 → 触发」）。到期判定：last_run_at 为空，或
        last_run_at + interval_minutes*60 秒 <= 当前 naive UTC。

        每条计划独立 try/except（单条失败不影响其余），结果写回 last_run_at
        （无论 triggered / skipped_in_flight / error 都更新，防止 tick 重试风暴）
        与 last_status / last_error。定时触发复用 start_scan：运行中冲突记为
        skipped_in_flight（定时与手动天然互斥，不视为错误）。
        """
        try:
            now = _utcnow()
            for schedule in ScanScheduleDAO.list_enabled():
                schedule_id = schedule.id
                try:
                    last_run_at = schedule.last_run_at
                    if last_run_at is not None:
                        due_at = last_run_at + timedelta(
                            seconds=schedule.interval_minutes * 60)
                        if due_at > now:
                            continue

                    status, error = 'triggered', None
                    try:
                        cls.start_scan(
                            account_en_name=schedule.account_en_name,
                            operator_id=schedule.created_by,
                            profile_id=schedule.profile_id,
                            scope=ScanScope(**(schedule.scope or {})))
                    except ConflictError:
                        status, error = 'skipped_in_flight', None
                    except (ValidationError, ResourceNotFoundError) as exc:
                        status, error = 'error', str(exc)[:500]
                    except Exception as exc:  # noqa: BLE001 —— 单条计划全兜底
                        db.session.rollback()
                        logger.exception(
                            "scan schedule #%s failed unexpectedly", schedule_id)
                        status, error = 'error', str(exc)[:500]

                    schedule = ScanScheduleDAO.get_by_id(schedule_id)
                    if schedule is None:
                        continue
                    schedule.last_run_at = now
                    schedule.last_status = status
                    schedule.last_error = error
                    db.session.commit()
                except Exception:  # noqa: BLE001 —— 单条计划写入失败不影响其余
                    db.session.rollback()
                    logger.exception(
                        "failed to process scan schedule #%s", schedule_id)
        except Exception:  # noqa: BLE001 —— tick 入口绝不外抛
            db.session.rollback()
            logger.exception("scan schedule tick failed")


class ScanShieldService:
    """扫描屏蔽（处置闭环）：真豁免监控的资源按 (账号, 资源 ID) 屏蔽。

    写方法只 flush 不 commit（事务边界由路由 @with_transaction 控制）。
    """
    _AUDIT_TARGET = 'scan_shield'

    @classmethod
    def create_shield(cls, req: ScanShieldCreateRequest,
                      operator_id: Optional[int]) -> ScanShieldResponse:
        """创建屏蔽；POST 为 upsert：命中已有行（任何 status）则复活并覆盖字段。"""
        account = CloudAccountDAO.get_by_en_name(req.account_en_name)
        if not account:
            raise ResourceNotFoundError("CloudAccount", req.account_en_name)
        resource = ScanShieldDAO.get_active_resource(
            req.account_en_name, req.resource_id)
        if resource is None:
            raise ValidationError(
                f"资源不存在或已释放（id={req.resource_id}）")

        expires_at = to_naive_utc(req.expires_at)
        # 未显式提供名称时取当前资产名称作为快照（仅展示用）
        resource_name = (req.resource_name if req.resource_name is not None
                         else resource.resource_name)
        shield = ScanShieldDAO.get_by_key(req.account_en_name, req.resource_id)
        if shield is not None:
            shield = ScanShieldDAO.update(shield, {
                "reason": req.reason,
                "expires_at": expires_at,
                "resource_name": resource_name,
                "status": 'active',
                "created_by": operator_id,
            })
        else:
            shield = ScanShieldDAO.create(
                account_en_name=req.account_en_name,
                resource_id=req.resource_id,
                reason=req.reason,
                resource_name=resource_name,
                expires_at=expires_at,
                created_by=operator_id,
                status='active')

        log_user_action(
            action='scan_shield_create', operator_id=operator_id,
            target_type=cls._AUDIT_TARGET, target_id=shield.id,
            details={'account_en_name': shield.account_en_name,
                     'resource_id': shield.resource_id,
                     'expires_at': to_iso_utc(shield.expires_at)})
        return ScanShieldResponse(**ScanShieldDAO.serialize(shield))

    @classmethod
    def update_shield(cls, shield_id: int, req: ScanShieldUpdateRequest,
                      operator_id: Optional[int]) -> ScanShieldResponse:
        shield = ScanShieldDAO.get_by_id(shield_id)
        if not shield:
            # 404 沿用全仓英文模板类（同 ScanSchedule/Scan 先例），中文化随存量批次统一转
            raise ResourceNotFoundError("ScanShield", shield_id)
        if shield.status != 'active':
            raise ValidationError("该屏蔽已失效或已解除，请重新创建屏蔽")

        updates: Dict[str, Any] = {}
        if req.reason is not None:
            updates['reason'] = req.reason
        if 'expires_at' in req.model_fields_set:
            # 显式 null = 转永久
            updates['expires_at'] = to_naive_utc(req.expires_at)
        if 'resource_name' in req.model_fields_set:
            updates['resource_name'] = req.resource_name
        shield = ScanShieldDAO.update(shield, updates)

        log_user_action(
            action='scan_shield_update', operator_id=operator_id,
            target_type=cls._AUDIT_TARGET, target_id=shield.id,
            details={'account_en_name': shield.account_en_name,
                     'resource_id': shield.resource_id,
                     'expires_at': to_iso_utc(shield.expires_at)})
        return ScanShieldResponse(**ScanShieldDAO.serialize(shield))

    @classmethod
    def revoke_shield(cls, shield_id: int,
                      operator_id: Optional[int]) -> ScanShieldResponse:
        """软删：置 revoked 保留行；已 revoked 幂等成功。"""
        shield = ScanShieldDAO.get_by_id(shield_id)
        if not shield:
            raise ResourceNotFoundError("ScanShield", shield_id)
        if shield.status != 'revoked':
            shield = ScanShieldDAO.update(shield, {'status': 'revoked'})
        log_user_action(
            action='scan_shield_revoke', operator_id=operator_id,
            target_type=cls._AUDIT_TARGET, target_id=shield.id,
            details={'account_en_name': shield.account_en_name,
                     'resource_id': shield.resource_id,
                     'expires_at': to_iso_utc(shield.expires_at)})
        return ScanShieldResponse(**ScanShieldDAO.serialize(shield))

    @classmethod
    def list_shields(cls, account_en_name: Optional[str], status: str,
                     page: int, per_page: int
                     ) -> Tuple[List[ScanShieldResponse], int]:
        shields, total = ScanShieldDAO.list_shields(
            account_en_name=account_en_name, status=status,
            page=page, per_page=per_page)
        now = _utcnow()
        return [ScanShieldResponse(**ScanShieldDAO.serialize(s, now))
                for s in shields], total

    @classmethod
    def release_orphan_shields(cls, account_en_name: str) -> int:
        """资源已不在当前资产清单（active）→ 该账号 active 屏蔽置 released。

        扫描 worker 开头调用，findings 生成前完成；逐条 logger.info（系统动作，
        不写用户审计）。不 commit，事务跟随扫描任务既有纪律。返回释放条数。
        """
        orphans = ScanShieldDAO.list_orphan_shields(account_en_name)
        now = _utcnow()
        for shield in orphans:
            shield.status = 'released'
            shield.updated_at = now
            db.session.add(shield)
            logger.info(
                "scan shield #%s released: resource %s no longer active "
                "for account %s", shield.id, shield.resource_id,
                account_en_name)
        return len(orphans)
