# app/dao/cloud_resource_dao.py
"""云资产清单 DAO：只做 CRUD，不 commit（事务边界由 service/route 控制）。"""
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select

from app import db
from app.models.cloud_resource import CloudResource, ResourceSync, _utcnow
from app.utils.time_util import to_iso_utc

# 各云字段长度不可控（如超长资源名），落库前按列宽截断，防 MySQL 严格模式报错
_COL_WIDTHS = {
    "resource_id": 255, "resource_name": 512, "resource_type": 128,
    "region": 64, "zone": 64, "status_native": 64,
}


def _clip(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    width = _COL_WIDTHS.get(field)
    return value[:width] if width and len(value) > width else value


class ResourceSyncDAO:
    @staticmethod
    def create(account_en_name: str, provider: str, created_by: Optional[int] = None) -> ResourceSync:
        sync = ResourceSync(
            account_en_name=account_en_name,
            provider=provider,
            status='pending',
            created_by=created_by,
        )
        db.session.add(sync)
        db.session.flush()  # 拿到 id（任务线程以 sync_id 定位实体行）
        return sync

    @staticmethod
    def get_by_id(sync_id: int) -> Optional[ResourceSync]:
        return db.session.get(ResourceSync, sync_id)

    @staticmethod
    def get_latest_usable(account_en_name: str) -> Optional[ResourceSync]:
        """最近一次可用（success/partial）的同步——扫描/概览的数据基线。"""
        stmt = (
            select(ResourceSync)
            .where(ResourceSync.account_en_name == account_en_name,
                   ResourceSync.status.in_(('success', 'partial')))
            .order_by(ResourceSync.id.desc())
            .limit(1)
        )
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def list_syncs(account_en_name: Optional[str] = None,
                   page: int = 1, per_page: int = 20) -> Tuple[List[ResourceSync], int]:
        query = ResourceSync.query
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        query = query.order_by(ResourceSync.id.desc())
        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def has_unfinished(account_en_name: str) -> bool:
        """DB 层重复提交防护（task_runner 的进程内去重之外的双保险）。"""
        stmt = (
            select(func.count()).select_from(ResourceSync)
            .where(ResourceSync.account_en_name == account_en_name,
                   ResourceSync.status.in_(('pending', 'running')))
        )
        return (db.session.execute(stmt).scalar() or 0) > 0

    @staticmethod
    def serialize(sync: ResourceSync) -> Dict[str, Any]:
        return {
            "id": sync.id,
            "account_en_name": sync.account_en_name,
            "provider": sync.provider,
            "status": sync.status,
            "phase": sync.phase,
            "progress": sync.progress,
            "expected_total": sync.expected_total,
            "fetched_total": sync.fetched_total,
            "upserted_count": sync.upserted_count,
            "gone_count": sync.gone_count,
            "summary_by_type": json.loads(sync.summary_by_type) if sync.summary_by_type else None,
            "summary_by_region": json.loads(sync.summary_by_region) if sync.summary_by_region else None,
            "error": sync.error,
            "cancel_requested": bool(sync.cancel_requested),
            "created_by": sync.created_by,
            "created_at": to_iso_utc(sync.created_at),
            "started_at": to_iso_utc(sync.started_at),
            "finished_at": to_iso_utc(sync.finished_at),
        }


class CloudResourceDAO:
    @staticmethod
    def upsert_account_resources(account_en_name: str, provider: str,
                                 rows: List[Dict[str, Any]], sync_id: int,
                                 batch_size: int = 500) -> Dict[str, int]:
        """现役资产 upsert：新行插入（first_seen），既有行整字段覆盖（last_seen）。

        rows 为 cid_data_service 归一化行；只 add/flush 不 commit。
        返回 {'inserted', 'updated', 'skipped'}。
        """
        now = _utcnow()
        stmt = select(CloudResource).where(CloudResource.account_en_name == account_en_name)
        existing = {r.resource_id: r for r in db.session.execute(stmt).scalars()}

        inserted = updated = skipped = 0
        for row in rows:
            rid = row.get("resource_id")
            if not rid:
                skipped += 1
                continue
            obj = existing.get(rid)
            if obj is None:
                obj = CloudResource(
                    account_en_name=account_en_name,
                    resource_id=_clip(rid, "resource_id"),
                    first_seen_sync_id=sync_id,
                    first_seen_at=now,
                )
                db.session.add(obj)
                existing[obj.resource_id] = obj  # 同批重复 rid 防御
                inserted += 1
            else:
                updated += 1
            obj.provider = provider
            obj.resource_name = _clip(row.get("resource_name"), "resource_name")
            obj.resource_type = _clip(row.get("resource_type"), "resource_type")
            obj.region = _clip(row.get("region"), "region")
            obj.zone = _clip(row.get("zone"), "zone")
            obj.status_native = _clip(row.get("status_native"), "status_native")
            obj.created_at_resource = row.get("created_at_resource")
            obj.tags_json = json.dumps(row.get("tags") or [], ensure_ascii=False)
            obj.raw_json = json.dumps(row.get("raw") or {}, ensure_ascii=False, default=str)
            obj.status = 'active'
            obj.last_seen_sync_id = sync_id
            obj.last_seen_at = now
            if (inserted + updated) % batch_size == 0:
                db.session.flush()
        db.session.flush()
        return {"inserted": inserted, "updated": updated, "skipped": skipped}

    @staticmethod
    def mark_gone(account_en_name: str, sync_id: int) -> int:
        """本轮同步未再出现的 active 行标记为 gone（软删）。返回标记行数。"""
        stmt = (
            db.update(CloudResource)
            .where(CloudResource.account_en_name == account_en_name,
                   CloudResource.status == 'active',
                   CloudResource.last_seen_sync_id != sync_id)
            .values(status='gone')
        )
        return db.session.execute(stmt).rowcount or 0

    @staticmethod
    def _filter_conditions(account_en_name: str, *,
                           resource_types: Optional[List[str]] = None,
                           regions: Optional[List[str]] = None,
                           keyword: Optional[str] = None,
                           status: Optional[str] = 'active') -> List:
        """列表与概览聚合共用的筛选条件（多值 = IN；status='all'/None 不过滤）。

        注意 IN 对 NULL 列的语义：resource_type/region 为 NULL 的行在指定对应
        筛选时不命中（与单值等值匹配时代的 filter_by 行为一致）。
        """
        conditions = [CloudResource.account_en_name == account_en_name]
        if status and status != 'all':
            conditions.append(CloudResource.status == status)
        if resource_types:
            conditions.append(CloudResource.resource_type.in_(resource_types))
        if regions:
            conditions.append(CloudResource.region.in_(regions))
        if keyword:
            like = f"%{keyword}%"
            conditions.append(
                db.or_(CloudResource.resource_id.ilike(like),
                       CloudResource.resource_name.ilike(like))
            )
        return conditions

    @staticmethod
    def list_resources(account_en_name: str, *,
                       resource_types: Optional[List[str]] = None,
                       regions: Optional[List[str]] = None,
                       keyword: Optional[str] = None,
                       status: Optional[str] = 'active',
                       page: int = 1, per_page: int = 20) -> Tuple[List[CloudResource], int]:
        query = CloudResource.query.filter(*CloudResourceDAO._filter_conditions(
            account_en_name, resource_types=resource_types, regions=regions,
            keyword=keyword, status=status))
        total = query.count()
        items = query.order_by(CloudResource.id).paginate(page=page, per_page=per_page,
                                                          error_out=False).items
        return items, total

    @staticmethod
    def count_by_group(account_en_name: str, group_by: str,
                       status: Optional[str] = 'active', *,
                       resource_types: Optional[List[str]] = None,
                       regions: Optional[List[str]] = None,
                       keyword: Optional[str] = None) -> List[Dict[str, Any]]:
        """资产表本地聚合：group_by 取 'resource_type' | 'region'，可叠加筛选。"""
        column = {'resource_type': CloudResource.resource_type,
                  'region': CloudResource.region}[group_by]
        stmt = (
            select(column.label('group_name'), func.count().label('count'))
            .where(*CloudResourceDAO._filter_conditions(
                account_en_name, resource_types=resource_types, regions=regions,
                keyword=keyword, status=status))
            .group_by(column)
            .order_by(func.count().desc())
        )
        return [{"group_name": g, "count": c} for g, c in db.session.execute(stmt)]

    @staticmethod
    def count_by_status(account_en_name: str, *,
                        resource_types: Optional[List[str]] = None,
                        regions: Optional[List[str]] = None,
                        keyword: Optional[str] = None) -> Dict[str, int]:
        """按 status 拆分计数（本身即状态维度聚合，不叠加 status 筛选）。"""
        stmt = (
            select(CloudResource.status, func.count())
            .where(*CloudResourceDAO._filter_conditions(
                account_en_name, resource_types=resource_types, regions=regions,
                keyword=keyword, status='all'))
            .group_by(CloudResource.status)
        )
        result = {"active": 0, "gone": 0}
        for status, count in db.session.execute(stmt):
            result[status] = count
        return result

    @staticmethod
    def serialize(r: CloudResource) -> Dict[str, Any]:
        """资产行出参。raw_json 不回显（含 Uin/AccountId/IP 等敏感与冗余字段）。"""
        try:
            tags = json.loads(r.tags_json) if r.tags_json else []
        except (json.JSONDecodeError, TypeError):
            tags = []
        return {
            "id": r.id,
            "account_en_name": r.account_en_name,
            "provider": r.provider,
            "resource_id": r.resource_id,
            "resource_name": r.resource_name,
            "resource_type": r.resource_type,
            "region": r.region,
            "zone": r.zone,
            "status_native": r.status_native,
            "created_at_resource": to_iso_utc(r.created_at_resource),
            "tags": tags,
            "status": r.status,
            "first_seen_at": to_iso_utc(r.first_seen_at),
            "last_seen_at": to_iso_utc(r.last_seen_at),
        }
