# app/dao/alarm_scan_dao.py
"""告警扫描 DAO：profile / scan / finding / ns_type_map CRUD + 扫描候选集查询。

候选集查询是 L4 判定的 SQL 重活：profile 过滤 + scope 过滤 + 相关子查询
NOT EXISTS 排除 INSTANCE 覆盖；ALL/TAG/GROUP 与白名单通配语义由 service 层
在候选集上应用（规则集小，且避免 JSON 数组包含/LIKE 的 SQLite/MySQL 方言坑，
见 backup/plan/alarm_scan_implementation.md 1.6 节）。

SQL 注意：NOT IN / NOT LIKE 对 NULL 列会整行判 NULL 被过滤掉，所有排除型
条件必须写成 (col IS NULL OR col NOT IN/LIKE ...)；LIKE 通配符对用户输入转义。
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, func, literal, or_, select

from app import db
from app.models.alarm_rule import AlarmRule, AlarmRuleResource
from app.models.alarm_scan import (AlarmNsTypeMap, Scan, ScanFinding,
                                   ScanProfile, ScanSchedule, ScanShield,
                                   _utcnow)
from app.models.cloud_resource import CloudResource
from app.utils.time_util import to_iso_utc

_BATCH_SIZE = 500


def _escape_like(s: str) -> str:
    """转义 LIKE 用户输入中的通配符（配合 escape='\\\\'）。"""
    return s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


class ScanProfileDAO:
    @staticmethod
    def create(name: str, provider: str, account_en_name: Optional[str],
               config: dict, created_by: Optional[int],
               is_active: bool = True) -> ScanProfile:
        profile = ScanProfile(
            name=name, provider=provider, account_en_name=account_en_name,
            config_json=json.dumps(config, ensure_ascii=False),
            is_active=is_active, created_by=created_by)
        db.session.add(profile)
        db.session.flush()
        return profile

    @staticmethod
    def get_by_id(profile_id: int) -> Optional[ScanProfile]:
        return db.session.get(ScanProfile, profile_id)

    @staticmethod
    def get_by_scope_name(provider: str, account_en_name: Optional[str],
                          name: str) -> Optional[ScanProfile]:
        stmt = select(ScanProfile).where(
            ScanProfile.provider == provider, ScanProfile.name == name)
        stmt = (stmt.where(ScanProfile.account_en_name == account_en_name)
                if account_en_name else
                stmt.where(ScanProfile.account_en_name.is_(None)))
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def resolve(provider: str, account_en_name: str) -> Optional[ScanProfile]:
        """自动解析：账号级 active（按 id 取最早）→ 云级默认 active → None。"""
        stmt = (
            select(ScanProfile)
            .where(ScanProfile.provider == provider,
                   ScanProfile.account_en_name == account_en_name,
                   ScanProfile.is_active.is_(True))
            .order_by(ScanProfile.id)
            .limit(1)
        )
        profile = db.session.execute(stmt).scalars().first()
        if profile:
            return profile
        stmt = (
            select(ScanProfile)
            .where(ScanProfile.provider == provider,
                   ScanProfile.account_en_name.is_(None),
                   ScanProfile.is_active.is_(True))
            .order_by(ScanProfile.id)
            .limit(1)
        )
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def list_profiles(provider: Optional[str] = None,
                      account_en_name: Optional[str] = None,
                      page: int = 1, per_page: int = 20) -> Tuple[List[ScanProfile], int]:
        query = ScanProfile.query
        if provider:
            query = query.filter_by(provider=provider)
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        query = query.order_by(ScanProfile.id.desc())
        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def delete(profile: ScanProfile) -> None:
        db.session.delete(profile)

    @staticmethod
    def serialize(profile: ScanProfile) -> Dict[str, Any]:
        return {
            "id": profile.id,
            "name": profile.name,
            "provider": profile.provider,
            "account_en_name": profile.account_en_name,
            "config": json.loads(profile.config_json) if profile.config_json else {},
            "is_active": bool(profile.is_active),
            "created_by": profile.created_by,
            "created_at": to_iso_utc(profile.created_at),
            "updated_at": to_iso_utc(profile.updated_at),
        }


class ScanScheduleDAO:
    """定时扫描计划 CRUD。

    到期判定刻意不在 SQL 做（SQLite/MySQL 日期运算方言差异），由 service 在
    Python 端按 last_run_at + interval_minutes 计算；这里只提供启用行枚举。
    """
    _UPDATABLE_FIELDS = ('enabled', 'interval_minutes', 'profile_id', 'scope')

    @staticmethod
    def list_schedules(account_en_name: Optional[str] = None,
                       page: int = 1, per_page: int = 20
                       ) -> Tuple[List[ScanSchedule], int]:
        query = ScanSchedule.query
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        query = query.order_by(ScanSchedule.id)
        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def get_by_id(schedule_id: int) -> Optional[ScanSchedule]:
        return db.session.get(ScanSchedule, schedule_id)

    @staticmethod
    def get_by_account(account_en_name: str) -> Optional[ScanSchedule]:
        return ScanSchedule.query.filter_by(
            account_en_name=account_en_name).first()

    @staticmethod
    def create(account_en_name: str, interval_minutes: int, *,
               profile_id: Optional[int] = None,
               scope: Optional[Dict[str, Any]] = None,
               enabled: bool = True,
               created_by: Optional[int] = None) -> ScanSchedule:
        schedule = ScanSchedule(
            account_en_name=account_en_name,
            interval_minutes=interval_minutes,
            profile_id=profile_id,
            scope=scope,
            enabled=enabled,
            created_by=created_by)
        db.session.add(schedule)
        db.session.flush()
        return schedule

    @staticmethod
    def update(schedule: ScanSchedule, data: Dict[str, Any]) -> ScanSchedule:
        """按白名单更新字段（data 只含显式提供的键，None 表示清除）。"""
        for key in ScanScheduleDAO._UPDATABLE_FIELDS:
            if key in data:
                setattr(schedule, key, data[key])
        schedule.updated_at = _utcnow()
        db.session.add(schedule)
        return schedule

    @staticmethod
    def delete(schedule: ScanSchedule) -> None:
        db.session.delete(schedule)

    @staticmethod
    def list_enabled() -> List[ScanSchedule]:
        return (ScanSchedule.query
                .filter_by(enabled=True)
                .order_by(ScanSchedule.id)
                .all())

    @staticmethod
    def serialize(schedule: ScanSchedule) -> Dict[str, Any]:
        return {
            "id": schedule.id,
            "account_en_name": schedule.account_en_name,
            "enabled": bool(schedule.enabled),
            "interval_minutes": schedule.interval_minutes,
            "profile_id": schedule.profile_id,
            "scope": schedule.scope,
            "last_run_at": to_iso_utc(schedule.last_run_at),
            "last_status": schedule.last_status,
            "last_error": schedule.last_error,
            "created_at": to_iso_utc(schedule.created_at),
            "updated_at": to_iso_utc(schedule.updated_at),
        }


def _shield_join_condition(account_en_name: str):
    """finding ↔ shield 的联查条件（账号 + 资源 ID；不分 provider）。"""
    return and_(ScanShield.account_en_name == account_en_name,
                ScanShield.resource_id == ScanFinding.resource_id)


def _disposition_conditions(now: Any) -> Dict[str, Any]:
    """finding disposition 的 SQL 判定条件（三态互斥且完备）。

    - new：无屏蔽行，或屏蔽已解除/撤销
    - shielded：active 且未到期（expires_at 为 NULL = 永久）
    - expired：active 且已到期（读取时派生态，不落库）
    """
    no_shield = ScanShield.id.is_(None)
    inactive_shield = ScanShield.status.in_(('released', 'revoked'))
    active = ScanShield.status == 'active'
    not_expired = or_(ScanShield.expires_at.is_(None),
                      ScanShield.expires_at > now)
    expired = and_(ScanShield.expires_at.is_not(None),
                   ScanShield.expires_at <= now)
    return {
        "new": or_(no_shield, inactive_shield),
        "shielded": and_(active, not_expired),
        "expired": and_(active, expired),
    }


class ScanShieldDAO:
    """资源屏蔽 CRUD（只 add/flush，不 commit）。

    分页筛选支持派生 expired 语义（不落库）：
    - active：status=active 且未到期
    - expired：status=active 且 expires_at 非空且 <= now
    - released / revoked：status 精确匹配
    - all：不按 status 过滤
    """
    _UPDATABLE_FIELDS = ('resource_name', 'reason', 'expires_at', 'status',
                         'created_by')

    @staticmethod
    def get_by_id(shield_id: int) -> Optional[ScanShield]:
        return db.session.get(ScanShield, shield_id)

    @staticmethod
    def get_by_key(account_en_name: str,
                   resource_id: str) -> Optional[ScanShield]:
        return ScanShield.query.filter_by(
            account_en_name=account_en_name, resource_id=resource_id).first()

    @staticmethod
    def create(account_en_name: str, resource_id: str, reason: str, *,
               resource_name: Optional[str] = None,
               expires_at: Optional[Any] = None,
               created_by: Optional[int] = None,
               status: str = 'active') -> ScanShield:
        shield = ScanShield(
            account_en_name=account_en_name,
            resource_id=resource_id,
            resource_name=resource_name,
            reason=reason,
            expires_at=expires_at,
            status=status,
            created_by=created_by)
        db.session.add(shield)
        db.session.flush()
        return shield

    @staticmethod
    def update(shield: ScanShield, data: Dict[str, Any]) -> ScanShield:
        """按白名单更新（data 只含显式提供的键；expires_at=None 表示永久）。"""
        for key in ScanShieldDAO._UPDATABLE_FIELDS:
            if key in data:
                setattr(shield, key, data[key])
        shield.updated_at = _utcnow()
        db.session.add(shield)
        return shield

    @staticmethod
    def list_shields(account_en_name: Optional[str] = None,
                     status: str = 'all',
                     page: int = 1, per_page: int = 20,
                     resource_id: Optional[str] = None
                     ) -> Tuple[List[ScanShield], int]:
        now = _utcnow()
        query = ScanShield.query
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        if resource_id:
            query = query.filter_by(resource_id=resource_id)
        if status == 'active':
            query = query.filter(
                ScanShield.status == 'active',
                or_(ScanShield.expires_at.is_(None),
                    ScanShield.expires_at > now))
        elif status == 'expired':
            query = query.filter(
                ScanShield.status == 'active',
                ScanShield.expires_at.is_not(None),
                ScanShield.expires_at <= now)
        elif status in ('released', 'revoked'):
            query = query.filter(ScanShield.status == status)
        query = query.order_by(ScanShield.id.desc())
        total = query.count()
        items = query.paginate(page=page, per_page=per_page,
                               error_out=False).items
        return items, total

    @staticmethod
    def get_by_resource_ids(account_en_name: str,
                            resource_ids: List[str]) -> Dict[str, ScanShield]:
        if not resource_ids:
            return {}
        stmt = select(ScanShield).where(
            ScanShield.account_en_name == account_en_name,
            ScanShield.resource_id.in_(resource_ids))
        return {s.resource_id: s for s in db.session.execute(stmt).scalars()}

    @staticmethod
    def count_dispositions(scan_id: int,
                           account_en_name: str) -> Dict[str, int]:
        """按 finding 派生态计数（扫描详情三桶）。"""
        now = _utcnow()
        base = (
            select(func.count())
            .select_from(ScanFinding)
            .outerjoin(ScanShield, _shield_join_condition(account_en_name))
            .where(ScanFinding.scan_id == scan_id)
        )
        result: Dict[str, int] = {}
        for name, cond in _disposition_conditions(now).items():
            result[name] = (db.session.execute(
                base.where(cond)).scalar() or 0)
        return result

    @staticmethod
    def list_orphan_shields(account_en_name: str) -> List[ScanShield]:
        """active 屏蔽中，资源已不在该账号当前（active）资产清单的行。

        NOT EXISTS 相关子查询（SQLite/MySQL 双方言一致）；gone 行视为已释放。
        """
        resource_exists = (
            select(literal(1))
            .where(CloudResource.account_en_name == ScanShield.account_en_name,
                   CloudResource.resource_id == ScanShield.resource_id,
                   CloudResource.status == 'active')
            .exists()
        )
        stmt = (
            select(ScanShield)
            .where(ScanShield.account_en_name == account_en_name,
                   ScanShield.status == 'active',
                   ~resource_exists)
            .order_by(ScanShield.id)
        )
        return list(db.session.execute(stmt).scalars())

    @staticmethod
    def get_active_resource(account_en_name: str,
                            resource_id: str) -> Optional[CloudResource]:
        """当前在库的 active 资源行（创建屏蔽的存在性校验 + 名称快照兜底）。"""
        stmt = select(CloudResource).where(
            CloudResource.account_en_name == account_en_name,
            CloudResource.resource_id == resource_id,
            CloudResource.status == 'active')
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def effective_status(shield: ScanShield, now: Optional[Any] = None) -> str:
        """库内 status + expires_at 派生对外的 effective_status。"""
        if shield.status == 'active':
            if shield.expires_at is not None and shield.expires_at <= (now or _utcnow()):
                return 'expired'
            return 'active'
        return shield.status

    @staticmethod
    def serialize(shield: ScanShield,
                  now: Optional[Any] = None) -> Dict[str, Any]:
        return {
            "id": shield.id,
            "account_en_name": shield.account_en_name,
            "resource_id": shield.resource_id,
            "resource_name": shield.resource_name,
            "reason": shield.reason,
            "expires_at": to_iso_utc(shield.expires_at),
            "status": shield.status,
            "effective_status": ScanShieldDAO.effective_status(shield, now),
            "created_by": shield.created_by,
            "created_at": to_iso_utc(shield.created_at),
            "updated_at": to_iso_utc(shield.updated_at),
        }


class ScanDAO:
    @staticmethod
    def create(account_en_name: str, provider: str, resource_sync_id: int,
               alarm_sync_id: int, profile_id: Optional[int], scope: dict,
               created_by: Optional[int]) -> Scan:
        scan = Scan(
            account_en_name=account_en_name, provider=provider,
            resource_sync_id=resource_sync_id, alarm_sync_id=alarm_sync_id,
            profile_id=profile_id,
            scope_json=json.dumps(scope, ensure_ascii=False),
            status='pending', created_by=created_by)
        db.session.add(scan)
        db.session.flush()
        return scan

    @staticmethod
    def get_by_id(scan_id: int) -> Optional[Scan]:
        return db.session.get(Scan, scan_id)

    @staticmethod
    def list_scans(account_en_name: Optional[str] = None,
                   page: int = 1, per_page: int = 20,
                   status: Optional[str] = None) -> Tuple[List[Scan], int]:
        query = Scan.query
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        if status:
            query = query.filter_by(status=status)
        query = query.order_by(Scan.id.desc())
        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def has_unfinished(account_en_name: str) -> bool:
        stmt = (
            select(func.count()).select_from(Scan)
            .where(Scan.account_en_name == account_en_name,
                   Scan.status.in_(('pending', 'running')))
        )
        return (db.session.execute(stmt).scalar() or 0) > 0

    @staticmethod
    def serialize(scan: Scan) -> Dict[str, Any]:
        return {
            "id": scan.id,
            "account_en_name": scan.account_en_name,
            "provider": scan.provider,
            "resource_sync_id": scan.resource_sync_id,
            "alarm_sync_id": scan.alarm_sync_id,
            "profile_id": scan.profile_id,
            "scope": json.loads(scan.scope_json) if scan.scope_json else None,
            "status": scan.status,
            "phase": scan.phase,
            "progress": scan.progress,
            "error": scan.error,
            "warning": scan.warning,
            "cancel_requested": bool(scan.cancel_requested),
            "stats": json.loads(scan.stats_json) if scan.stats_json else None,
            "created_by": scan.created_by,
            "created_at": to_iso_utc(scan.created_at),
            "started_at": to_iso_utc(scan.started_at),
            "finished_at": to_iso_utc(scan.finished_at),
        }


class ScanFindingDAO:
    @staticmethod
    def bulk_insert(scan_id: int, rows: List[Dict[str, Any]]) -> int:
        """批量落 finding 行（只 add/flush 不 commit）。rows 为 service 组装的 dict。"""
        pending: List[ScanFinding] = []
        count = 0
        for row in rows:
            pending.append(ScanFinding(
                scan_id=scan_id,
                resource_id=row["resource_id"][:255],
                resource_name=(row.get("resource_name") or "")[:512] or None,
                resource_type=(row.get("resource_type") or "")[:128] or None,
                region=(row.get("region") or "")[:64] or None,
                finding_type=row["finding_type"],
                suspect_reason=(json.dumps(row["suspect_reason"], ensure_ascii=False)
                                if row.get("suspect_reason") else None),
            ))
            count += 1
            if len(pending) >= _BATCH_SIZE:
                db.session.add_all(pending)
                db.session.flush()
                pending = []
        if pending:
            db.session.add_all(pending)
            db.session.flush()
        return count

    @staticmethod
    def list_findings(scan_id: int, *, finding_type: Optional[str] = None,
                      resource_type: Optional[str] = None,
                      region: Optional[str] = None,
                      keyword: Optional[str] = None,
                      account_en_name: Optional[str] = None,
                      dispositions: Optional[List[str]] = None,
                      page: int = 1,
                      per_page: int = 20) -> Tuple[List[ScanFinding], int]:
        """扫描结果分页。

        account_en_name + dispositions 同时提供时联查 shields 并按派生态过滤
        （new / shielded / expired）；不提供则保持原有行为（全部 finding）。
        """
        query = ScanFinding.query.filter_by(scan_id=scan_id)
        if finding_type:
            query = query.filter_by(finding_type=finding_type)
        if resource_type:
            query = query.filter_by(resource_type=resource_type)
        if region:
            query = query.filter_by(region=region)
        if keyword:
            like = f"%{_escape_like(keyword)}%"
            query = query.filter(
                db.or_(ScanFinding.resource_id.like(like, escape='\\'),
                       ScanFinding.resource_name.like(like, escape='\\')))
        if account_en_name and dispositions:
            conds = _disposition_conditions(_utcnow())
            query = query.outerjoin(
                ScanShield, _shield_join_condition(account_en_name))
            query = query.filter(or_(*[conds[d] for d in dispositions]))
        total = query.count()
        items = query.order_by(ScanFinding.id).paginate(
            page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def serialize(f: ScanFinding,
                  shield: Optional[ScanShield] = None,
                  now: Optional[Any] = None) -> Dict[str, Any]:
        """finding 出参；shield 为该账号+资源当前屏蔽行（无则 None）。

        disposition 三态：无屏蔽/已解除 = new；active 未到期 = shielded；
        active 已到期 = expired（读取时派生态）。
        """
        if shield is None or shield.status in ('revoked', 'released'):
            disposition = 'new'
        elif shield.status == 'active':
            now = now or _utcnow()
            disposition = ('expired'
                           if shield.expires_at is not None
                           and shield.expires_at <= now else 'shielded')
        else:
            disposition = 'new'
        return {
            "id": f.id,
            "scan_id": f.scan_id,
            "resource_id": f.resource_id,
            "resource_name": f.resource_name,
            "resource_type": f.resource_type,
            "region": f.region,
            "finding_type": f.finding_type,
            "suspect_reason": json.loads(f.suspect_reason) if f.suspect_reason else None,
            "disposition": disposition,
        }


class NsTypeMapDAO:
    @staticmethod
    def list_maps(provider: Optional[str] = None) -> List[AlarmNsTypeMap]:
        stmt = select(AlarmNsTypeMap)
        if provider:
            stmt = stmt.where(AlarmNsTypeMap.provider == provider)
        stmt = stmt.order_by(AlarmNsTypeMap.provider, AlarmNsTypeMap.namespace,
                             AlarmNsTypeMap.id)
        return list(db.session.execute(stmt).scalars())

    @staticmethod
    def get_by_id(map_id: int) -> Optional[AlarmNsTypeMap]:
        return db.session.get(AlarmNsTypeMap, map_id)

    @staticmethod
    def get_by_key(provider: str, namespace: str,
                   pattern: str) -> Optional[AlarmNsTypeMap]:
        stmt = select(AlarmNsTypeMap).where(
            AlarmNsTypeMap.provider == provider,
            AlarmNsTypeMap.namespace == namespace,
            AlarmNsTypeMap.resource_type_pattern == pattern)
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def create(provider: str, namespace: str, pattern: str,
               note: Optional[str] = None) -> AlarmNsTypeMap:
        entry = AlarmNsTypeMap(provider=provider, namespace=namespace,
                               resource_type_pattern=pattern, note=note)
        db.session.add(entry)
        db.session.flush()
        return entry

    @staticmethod
    def delete(entry: AlarmNsTypeMap) -> None:
        db.session.delete(entry)

    @staticmethod
    def seed_missing(entries: List[Dict[str, Any]]) -> int:
        """幂等灌入种子（按唯一键跳过已存在，不覆盖用户改动）。返回新增数。"""
        added = 0
        for e in entries:
            if not NsTypeMapDAO.get_by_key(e["provider"], e["namespace"],
                                           e["resource_type_pattern"]):
                NsTypeMapDAO.create(e["provider"], e["namespace"],
                                    e["resource_type_pattern"], e.get("note"))
                added += 1
        if added:
            db.session.commit()
        return added

    @staticmethod
    def serialize(m: AlarmNsTypeMap) -> Dict[str, Any]:
        return {
            "id": m.id,
            "provider": m.provider,
            "namespace": m.namespace,
            "resource_type_pattern": m.resource_type_pattern,
            "note": m.note,
        }


# ---------------------------------------------------------------------------
# 扫描候选集查询（L4 的 SQL 部分）
# ---------------------------------------------------------------------------

def _build_filter_conditions(account_en_name: str, cfg: Dict[str, Any],
                             scope: Dict[str, Any]) -> List[Any]:
    """profile 过滤 + resource_scope 过滤 → SQLAlchemy 条件列表。

    所有排除型条件必须 NULL 安全（NOT IN/NOT LIKE 遇 NULL 整行判 NULL 会被
    误过滤）。LIKE 为 ASCII 大小写不敏感（SQLite 与 MySQL ci collation 行为
    一致），对排除语义无害。
    """
    conds: List[Any] = [
        CloudResource.account_en_name == account_en_name,
        CloudResource.status == 'active',     # gone 资产不参与扫描
    ]

    # --- profile：资源类型黑/白名单 ---
    types = list(cfg.get("resource_types") or [])
    mode = cfg.get("resource_type_mode", "exclude")
    if types:
        if mode == "include":
            conds.append(CloudResource.resource_type.in_(types))
        else:
            conds.append(or_(CloudResource.resource_type.is_(None),
                             CloudResource.resource_type.notin_(types)))
    # 全局规则覆盖类型（火山老脚本"临时黑名单"语义）恒排除
    global_types = list(cfg.get("types_covered_by_global_rules") or [])
    if global_types:
        conds.append(or_(CloudResource.resource_type.is_(None),
                         CloudResource.resource_type.notin_(global_types)))

    regions_excluded = list(cfg.get("regions_excluded") or [])
    if regions_excluded:
        conds.append(or_(CloudResource.region.is_(None),
                         CloudResource.region.notin_(regions_excluded)))

    status_excluded = list(cfg.get("status_excluded") or [])
    if status_excluded:
        conds.append(or_(CloudResource.status_native.is_(None),
                         CloudResource.status_native.notin_(status_excluded)))

    ids_excluded = list(cfg.get("resource_ids_excluded") or [])
    if ids_excluded:
        conds.append(CloudResource.resource_id.notin_(ids_excluded))

    for prefix in cfg.get("name_prefixes_excluded") or []:
        conds.append(or_(
            CloudResource.resource_name.is_(None),
            ~CloudResource.resource_name.like(f"{_escape_like(prefix)}%", escape='\\')))

    for sub in cfg.get("tag_substrings_excluded") or []:
        conds.append(or_(
            CloudResource.tags_json.is_(None),
            ~CloudResource.tags_json.like(f"%{_escape_like(sub)}%", escape='\\')))

    # --- resource_scope ---
    scope_mode = scope.get("mode", "all")
    if scope_mode == "filtered":
        if scope.get("resource_types"):
            conds.append(CloudResource.resource_type.in_(scope["resource_types"]))
        if scope.get("regions"):
            conds.append(CloudResource.region.in_(scope["regions"]))
        if scope.get("keyword"):
            like = f"%{_escape_like(scope['keyword'])}%"
            conds.append(or_(
                CloudResource.resource_id.like(like, escape='\\'),
                CloudResource.resource_name.like(like, escape='\\')))
    elif scope_mode == "selected":
        conds.append(CloudResource.resource_id.in_(scope.get("resource_ids") or []))
    # 例外项对 filtered/selected 两模式生效（all 模式携带已被 schemas 层 400 拦截）。
    # resource_id 列 NOT NULL，notin_ 无需 NULL 安全包装（区别于上方可空列的排除条件）
    excluded = scope.get("excluded_resource_ids") or []
    if excluded:
        conds.append(CloudResource.resource_id.notin_(excluded))
    return conds


class ScanCandidateDAO:
    @staticmethod
    def select_candidates(account_en_name: str, cfg: Dict[str, Any],
                          scope: Dict[str, Any],
                          require_rule_enabled: bool) -> Tuple[List[Dict[str, Any]], int]:
        """返回 (候选行, 过滤后资源总数)。

        候选行 = profile/scope 过滤后、未被任何 INSTANCE 关联覆盖的资源；
        总数 = 同过滤条件下全部资源（差值即 covered_instance 统计）。
        """
        conds = _build_filter_conditions(account_en_name, cfg, scope)
        total_filtered = db.session.execute(
            select(func.count()).select_from(CloudResource).where(*conds)).scalar() or 0

        assoc = db.aliased(AlarmRuleResource)
        exists_stmt = select(literal(1)).where(
            assoc.account_en_name == account_en_name,
            assoc.scope == 'INSTANCE',
            assoc.resource_id == CloudResource.resource_id,
        )
        if require_rule_enabled:
            # 嵌套 EXISTS 关联规则表（literal select 无左表，不能直接 join）
            rule = db.aliased(AlarmRule)
            rule_enabled_exists = select(literal(1)).where(
                rule.account_en_name == assoc.account_en_name,
                rule.alarm_id == assoc.alarm_id,
                rule.enabled.is_(True),
            ).exists()
            exists_stmt = exists_stmt.where(rule_enabled_exists)

        stmt = (
            select(CloudResource.resource_id, CloudResource.resource_name,
                   CloudResource.resource_type, CloudResource.region)
            .where(*conds, ~exists_stmt.exists())
            .order_by(CloudResource.id)
        )
        rows = [dict(r._mapping) for r in db.session.execute(stmt)]
        return rows, total_filtered

    @staticmethod
    def list_non_instance_associations(account_en_name: str,
                                       require_rule_enabled: bool = False
                                       ) -> List[Dict[str, Any]]:
        """ALL/TAG/GROUP 关联行（扫描判定的覆盖规则集，量级小）。"""
        stmt = (
            select(AlarmRuleResource.alarm_id, AlarmRuleResource.scope,
                   AlarmRuleResource.namespace, AlarmRuleResource.policy_regions_json,
                   AlarmRuleResource.tag_key, AlarmRuleResource.tag_value,
                   AlarmRuleResource.instance_group_id)
            .where(AlarmRuleResource.account_en_name == account_en_name,
                   AlarmRuleResource.scope.in_(('ALL', 'TAG', 'GROUP')))
        )
        if require_rule_enabled:
            stmt = stmt.join(
                AlarmRule,
                and_(AlarmRule.account_en_name == AlarmRuleResource.account_en_name,
                     AlarmRule.alarm_id == AlarmRuleResource.alarm_id)
            ).where(AlarmRule.enabled.is_(True))
        out = []
        for row in db.session.execute(stmt):
            item = dict(row._mapping)
            regions_json = item.pop("policy_regions_json", None)
            try:
                item["policy_regions"] = json.loads(regions_json) if regions_json else None
            except (json.JSONDecodeError, TypeError):
                item["policy_regions"] = None
            out.append(item)
        return out
