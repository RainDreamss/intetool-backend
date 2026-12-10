# app/services/scheduler_service.py
"""调度器配置业务层：读取/更新单行配置，并在提交后应用调度器生效值。"""
from typing import Optional

from flask import current_app

from app import db
from app.dao.email_forwarder_dao import NotificationBotDAO
from app.dao.scheduler_dao import SchedulerSettingsDAO
from app.exceptions import ValidationError
from app.schemas.scheduler_schema import (
    SchedulerSettingsResponse,
    UpdateSchedulerSettingsRequest,
)
from app.utils.audit_logger import log_user_action
from app.utils.scheduler import apply_email_poll_settings


def _default_interval() -> int:
    """表无行时的出厂默认（settings.py 配置，缺省 60）。"""
    return current_app.config.get('EMAIL_POLL_DEFAULT_INTERVAL_SECONDS', 60)


class SchedulerSettingsService:

    @staticmethod
    def get_settings() -> SchedulerSettingsResponse:
        """读取配置；行不存在时返回默认值且不落库（GET 无副作用）。"""
        settings = SchedulerSettingsDAO.get_settings()
        if settings is None:
            return SchedulerSettingsResponse(
                email_poll_enabled=True,
                email_poll_interval_seconds=_default_interval(),
                error_notify_bot_id=None,
                updated_at=None,
            )
        return SchedulerSettingsResponse(**SchedulerSettingsDAO.serialize(settings))

    @staticmethod
    def update_settings(
        operator_id: Optional[int],
        request: UpdateSchedulerSettingsRequest,
    ) -> SchedulerSettingsResponse:
        """校验 → get_or_create 单行 → 覆盖给出的字段 → 提交 → 应用调度器配置 → 审计。"""
        # 显式 null 视为未提供；唯一例外 error_notify_bot_id（显式 null=清除）
        update_data = {}
        for key, value in request.model_dump(exclude_unset=True).items():
            if value is not None or key == 'error_notify_bot_id':
                update_data[key] = value

        # 跨模块引用校验（与 email_forwarder 规则校验同风格）：机器人必须存在
        bot_id = update_data.get('error_notify_bot_id')
        if bot_id is not None and NotificationBotDAO.get_bot_by_id(bot_id) is None:
            # 用户可见 message 中文（新代码约定；存量英文 message 统一化另立批次）
            raise ValidationError(f"错误通知机器人不存在（id={bot_id}）")

        settings = SchedulerSettingsDAO.get_or_create(
            default_enabled=True, default_interval=_default_interval())
        SchedulerSettingsDAO.update_settings(settings, update_data)

        # 契约要求「提交成功后再应用调度器配置」。@with_transaction 的 commit
        # 发生在视图返回之后，无法在其后执行副作用，故此处显式提交；
        # 路由层 @with_transaction 随后的提交对已提交 session 是空操作（兜底）。
        db.session.commit()

        response = SchedulerSettingsResponse(**SchedulerSettingsDAO.serialize(settings))

        # 任何调度器状态下调用都安全：未启动/job 未注册时只记日志，
        # 配置在下次注册/启动时由注册方读取库内行生效。
        apply_email_poll_settings(
            enabled=response.email_poll_enabled,
            interval_seconds=response.email_poll_interval_seconds,
        )

        log_user_action(
            action='update_scheduler_settings',
            operator_id=operator_id,
            details={
                'email_poll_enabled': response.email_poll_enabled,
                'email_poll_interval_seconds': response.email_poll_interval_seconds,
                'error_notify_bot_id': response.error_notify_bot_id,
            },
        )
        return response