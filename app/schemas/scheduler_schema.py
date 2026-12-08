# app/schemas/scheduler_schema.py
"""调度器配置请求/响应模型：校验只在这一层。"""
from typing import Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.common_schema import OptionalUTCDatetime


class UpdateSchedulerSettingsRequest(BaseModel):
    email_poll_enabled: Optional[bool] = None
    email_poll_interval_seconds: Optional[int] = Field(
        default=None, ge=5, le=3600,
        description="邮件轮询间隔（秒），下限 5 上限 3600")
    error_notify_bot_id: Optional[int] = Field(
        default=None,
        description="错误通知机器人 ID（须存在于 notification_bots）；显式 null=清除")

    @model_validator(mode='after')
    def _require_effective_field(self):
        # 至少一个有效字段：enabled/interval 非 null，或 error_notify_bot_id 显式出现
        # （显式 null 对它是「清除」这一有效操作，对另两者只是未提供）
        has_effect = (
            self.email_poll_enabled is not None
            or self.email_poll_interval_seconds is not None
            or 'error_notify_bot_id' in self.model_fields_set
        )
        if not has_effect:
            raise ValueError('至少提供一个配置字段')
        return self


class SchedulerSettingsResponse(BaseModel):
    email_poll_enabled: bool
    email_poll_interval_seconds: int
    error_notify_bot_id: Optional[int] = None
    updated_at: OptionalUTCDatetime = None