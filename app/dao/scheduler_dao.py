# app/dao/scheduler_dao.py
"""调度器配置 DAO：只操作 session，不 commit（事务边界由 route/service 控制）。"""
from datetime import datetime, timezone
from typing import Dict, Optional

from app import db
from app.models.scheduler import SchedulerSettings
from app.utils.time_util import to_iso_utc

SETTINGS_ROW_ID = 1


class SchedulerSettingsDAO:
    @staticmethod
    def get_settings() -> Optional[SchedulerSettings]:
        """读取唯一的配置行；无行返回 None（GET 不落库）。"""
        return db.session.get(SchedulerSettings, SETTINGS_ROW_ID)

    @staticmethod
    def get_or_create(*, default_enabled: bool = True,
                      default_interval: int = 60) -> SchedulerSettings:
        """取单行配置；不存在时按默认值新建，add + flush 但不 commit。"""
        settings = db.session.get(SchedulerSettings, SETTINGS_ROW_ID)
        if settings is None:
            settings = SchedulerSettings(
                id=SETTINGS_ROW_ID,
                email_poll_enabled=default_enabled,
                email_poll_interval_seconds=default_interval,
            )
            db.session.add(settings)
            db.session.flush()
        return settings

    @staticmethod
    def update_settings(settings: SchedulerSettings, update_data: Dict) -> SchedulerSettings:
        """覆盖白名单字段并刷新 updated_at（naive UTC），不 commit。"""
        allowed = {'email_poll_enabled', 'email_poll_interval_seconds',
                   'error_notify_bot_id'}
        for key, value in update_data.items():
            if key in allowed:
                setattr(settings, key, value)
        settings.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add(settings)
        return settings

    @staticmethod
    def serialize(settings: Optional[SchedulerSettings]) -> Optional[Dict]:
        if settings is None:
            return None
        return {
            "email_poll_enabled": settings.email_poll_enabled,
            "email_poll_interval_seconds": settings.email_poll_interval_seconds,
            "error_notify_bot_id": settings.error_notify_bot_id,
            "updated_at": to_iso_utc(settings.updated_at),
        }