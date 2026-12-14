# app/dao/alarm_rule_dao.py
"""告警规则 DAO：只做 CRUD，不 commit（事务边界由 service 控制）。

规则与关联展开为 per 账号 delete-and-replace 语义：replace_* 方法内先
Core DELETE（立即执行，避免与后续 INSERT 在同一 flush 内产生唯一约束冲突）
再分批 add/flush，整体处于调用方开启的同一事务中——要么整替成功要么回滚，
不会出现"删了旧的没插新的"的中间态。
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select

from app import db
from app.models.alarm_rule import AlarmRule, AlarmRuleResource, AlarmRuleSync
from app.utils.time_util import to_iso_utc

_BATCH_SIZE = 500
_TEXT_WIDTHS = {"alarm_name": 512, "namespace": 128, "product_category": 64,
                "rule_type_raw": 64, "alarm_id": 255, "resource_id": 255,
                "tag_key": 256, "tag_value": 512, "instance_group_id": 64,
                "object_region": 64, "scope": 20}


def _clip(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    width = _TEXT_WIDTHS.get(field)
    return value[:width] if width and len(value) > width else value


class AlarmRuleSyncDAO:
    @staticmethod
    def create(account_en_name: str, provider: str,
               created_by: Optional[int] = None) -> AlarmRuleSync:
        sync = AlarmRuleSync(account_en_name=account_en_name, provider=provider,
                             status='pending', created_by=created_by)
        db.session.add(sync)
        db.session.flush()
        return sync

    @staticmethod
    def get_by_id(sync_id: int) -> Optional[AlarmRuleSync]:
        return db.session.get(AlarmRuleSync, sync_id)

    @staticmethod
    def get_latest_usable(account_en_name: str) -> Optional[AlarmRuleSync]:
        stmt = (
            select(AlarmRuleSync)
            .where(AlarmRuleSync.account_en_name == account_en_name,
                   AlarmRuleSync.status == 'success')
            .order_by(AlarmRuleSync.id.desc())
            .limit(1)
        )
        return db.session.execute(stmt).scalars().first()

    @staticmethod
    def list_syncs(account_en_name: Optional[str] = None,
                   page: int = 1, per_page: int = 20,
                   status: Optional[str] = None) -> Tuple[List[AlarmRuleSync], int]:
        query = AlarmRuleSync.query
        if account_en_name:
            query = query.filter_by(account_en_name=account_en_name)
        if status:
            query = query.filter_by(status=status)
        query = query.order_by(AlarmRuleSync.id.desc())
        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def has_unfinished(account_en_name: str) -> bool:
        stmt = (
            select(func.count()).select_from(AlarmRuleSync)
            .where(AlarmRuleSync.account_en_name == account_en_name,
                   AlarmRuleSync.status.in_(('pending', 'running')))
        )
        return (db.session.execute(stmt).scalar() or 0) > 0

    @staticmethod
    def serialize(sync: AlarmRuleSync) -> Dict[str, Any]:
        return {
            "id": sync.id,
            "account_en_name": sync.account_en_name,
            "provider": sync.provider,
            "status": sync.status,
            "phase": sync.phase,
            "progress": sync.progress,
            "rule_count": sync.rule_count,
            "assoc_count": sync.assoc_count,
            "scope_counts": json.loads(sync.scope_counts_json) if sync.scope_counts_json else None,
            "error": sync.error,
            "warning": sync.warning,
            "cancel_requested": bool(sync.cancel_requested),
            "created_by": sync.created_by,
            "created_at": to_iso_utc(sync.created_at),
            "started_at": to_iso_utc(sync.started_at),
            "finished_at": to_iso_utc(sync.finished_at),
        }


class AlarmRuleDAO:
    @staticmethod
    def replace_account_rules(account_en_name: str, provider: str, sync_id: int,
                              rows: List[Dict[str, Any]]) -> int:
        """整替账号规则表。rows 为 cid_data_service 归一化规则行。返回写入行数。"""
        db.session.execute(
            db.delete(AlarmRule).where(AlarmRule.account_en_name == account_en_name))
        pending: List[AlarmRule] = []
        for row in rows:
            pending.append(AlarmRule(
                account_en_name=account_en_name,
                provider=provider,
                sync_id=sync_id,
                alarm_id=_clip(row["alarm_id"], "alarm_id"),
                alarm_name=_clip(row.get("alarm_name"), "alarm_name"),
                namespace=_clip(row.get("namespace"), "namespace"),
                product_category=_clip(row.get("product_category"), "product_category"),
                enabled=row.get("enabled"),
                rule_type_raw=_clip(row.get("rule_type_raw"), "rule_type_raw"),
                regions_json=json.dumps(row.get("regions") or [], ensure_ascii=False),
                raw_json=json.dumps(row.get("raw") or {}, ensure_ascii=False, default=str),
            ))
            if len(pending) >= _BATCH_SIZE:
                db.session.add_all(pending)
                db.session.flush()
                pending = []
        if pending:
            db.session.add_all(pending)
            db.session.flush()
        return len(rows)

    @staticmethod
    def list_rules(account_en_name: str, *, namespace: Optional[str] = None,
                   keyword: Optional[str] = None, enabled: Optional[bool] = None,
                   page: int = 1, per_page: int = 20) -> Tuple[List[AlarmRule], int]:
        query = AlarmRule.query.filter_by(account_en_name=account_en_name)
        if namespace:
            query = query.filter_by(namespace=namespace)
        if enabled is not None:
            query = query.filter_by(enabled=enabled)
        if keyword:
            like = f"%{keyword}%"
            query = query.filter(
                db.or_(AlarmRule.alarm_id.ilike(like), AlarmRule.alarm_name.ilike(like)))
        total = query.count()
        items = query.order_by(AlarmRule.id).paginate(page=page, per_page=per_page,
                                                      error_out=False).items
        return items, total

    @staticmethod
    def serialize(rule: AlarmRule) -> Dict[str, Any]:
        return {
            "id": rule.id,
            "account_en_name": rule.account_en_name,
            "provider": rule.provider,
            "sync_id": rule.sync_id,
            "alarm_id": rule.alarm_id,
            "alarm_name": rule.alarm_name,
            "namespace": rule.namespace,
            "product_category": rule.product_category,
            "enabled": rule.enabled,
            "rule_type_raw": rule.rule_type_raw,
            "regions": json.loads(rule.regions_json) if rule.regions_json else [],
        }


class AlarmRuleResourceDAO:
    @staticmethod
    def replace_account_associations(account_en_name: str, provider: str, sync_id: int,
                                     rows: List[Dict[str, Any]]) -> int:
        """整替账号关联展开表。rows 为 cid_data_service 归一化关联行。返回写入行数。"""
        db.session.execute(
            db.delete(AlarmRuleResource)
            .where(AlarmRuleResource.account_en_name == account_en_name))
        pending: List[AlarmRuleResource] = []
        for row in rows:
            pending.append(AlarmRuleResource(
                account_en_name=account_en_name,
                provider=provider,
                sync_id=sync_id,
                alarm_id=_clip(row["alarm_id"], "alarm_id"),
                resource_id=_clip(row.get("resource_id"), "resource_id"),
                scope=_clip(row["scope"], "scope"),
                namespace=_clip(row.get("namespace"), "namespace"),
                tag_key=_clip(row.get("tag_key"), "tag_key"),
                tag_value=_clip(row.get("tag_value"), "tag_value"),
                instance_group_id=_clip(row.get("instance_group_id"), "instance_group_id"),
                object_region=_clip(row.get("object_region"), "object_region"),
                policy_regions_json=(json.dumps(row["policy_regions"], ensure_ascii=False)
                                     if row.get("policy_regions") else None),
                raw_json=(json.dumps(row["raw"], ensure_ascii=False, default=str)
                          if row.get("raw") else None),
            ))
            if len(pending) >= _BATCH_SIZE:
                db.session.add_all(pending)
                db.session.flush()
                pending = []
        if pending:
            db.session.add_all(pending)
            db.session.flush()
        return len(rows)

    @staticmethod
    def count_by_scope(account_en_name: str) -> Dict[str, int]:
        stmt = (
            select(AlarmRuleResource.scope, func.count())
            .where(AlarmRuleResource.account_en_name == account_en_name)
            .group_by(AlarmRuleResource.scope)
        )
        return {scope: count for scope, count in db.session.execute(stmt)}
