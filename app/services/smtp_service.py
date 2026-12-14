# app/services/smtp_service.py
"""SMTP 发信配置（DB 管理）+ 触发式凭据邮件。

事务边界：CRUD 方法只 flush 不 commit，由路由 @with_transaction 控制；
send_credential_email 被 user_service 在用户行 commit 之后调用，best-effort 发信，
绝不向上抛异常（失败不影响用户操作本身的成功响应）。
"""
import logging
from html import escape
from typing import Dict, Optional, Tuple

from app.dao.smtp_setting_dao import SmtpSettingDAO
from app.exceptions import ResourceNotFoundError, ValidationError
from app.schemas.smtp_setting_schema import (
    SmtpSettingCreateRequest,
    SmtpSettingResponse,
    SmtpSettingTestRequest,
    SmtpSettingUpdateRequest,
)
from app.utils.audit_logger import log_user_action
from app.utils.smtp_client import SmtpConfig, SmtpSendError, send_email

logger = logging.getLogger("app.smtp")

_DEFAULT_TEST_SUBJECT = "[InteTool] SMTP 测试邮件"
_DEFAULT_TEST_CONTENT = "这是一封来自 InteTool 平台的 SMTP 测试邮件，收到即表示发信配置可用。"

_CREDENTIAL_EVENTS = ('account_created', 'password_reset')


def _audit_details(data: dict) -> dict:
    """审计明细：先剔除 password，任何日志都不得出现密码明文。"""
    details = dict(data or {})
    details.pop('password', None)
    return details


def _config_from_model(setting) -> SmtpConfig:
    """ORM 行 → 发信配置（password 走 property 解密，仅内存态使用）。"""
    return SmtpConfig(
        host=setting.host,
        port=setting.port,
        security_mode=setting.security_mode,
        username=setting.username,
        password=setting.password,
        from_name=setting.from_name,
    )


class SmtpService:
    # ------------------------------------------------------------------
    # CRUD（只 flush，不 commit）
    # ------------------------------------------------------------------
    @classmethod
    def create_setting(cls, operator_id: int,
                       req: SmtpSettingCreateRequest) -> SmtpSettingResponse:
        data = req.model_dump()
        data['created_by'] = operator_id
        setting_dict = SmtpSettingDAO.create_setting(data)

        log_user_action(
            action='smtp_setting_create',
            operator_id=operator_id,
            target_type='smtp_setting',
            target_id=setting_dict['id'],
            details=_audit_details(data),
        )
        return SmtpSettingResponse(**setting_dict)

    @classmethod
    def update_setting(cls, operator_id: int, setting_id: int,
                       req: SmtpSettingUpdateRequest) -> SmtpSettingResponse:
        existing = SmtpSettingDAO.get_setting_by_id(setting_id)
        if existing is None:
            raise ResourceNotFoundError("SmtpSetting", setting_id)

        update_data = req.model_dump(exclude_unset=True)
        # from_name 显式提供 null（schema 已把空串归一为 None）= 清空显示名
        clean_data = {k: v for k, v in update_data.items()
                      if v is not None or k == 'from_name'}
        # 空字符串密码视为未修改（同 remote_host_service 先例）
        if clean_data.get('password') == '':
            clean_data.pop('password')

        if not clean_data:
            return SmtpSettingResponse(**existing)

        updated_dict = SmtpSettingDAO.update_setting(setting_id, clean_data)
        if updated_dict is None:
            raise ResourceNotFoundError("SmtpSetting", setting_id)

        log_user_action(
            action='smtp_setting_update',
            operator_id=operator_id,
            target_type='smtp_setting',
            target_id=setting_id,
            details=_audit_details(clean_data),
        )
        return SmtpSettingResponse(**updated_dict)

    @classmethod
    def delete_setting(cls, operator_id: int, setting_id: int) -> SmtpSettingResponse:
        deleted_dict = SmtpSettingDAO.delete_setting(setting_id)
        if deleted_dict is None:
            raise ResourceNotFoundError("SmtpSetting", setting_id)

        log_user_action(
            action='smtp_setting_delete',
            operator_id=operator_id,
            target_type='smtp_setting',
            target_id=setting_id,
            details={'name': deleted_dict['name']},
        )
        return SmtpSettingResponse(**deleted_dict)

    @classmethod
    def list_settings(cls, is_active: Optional[bool], page: int,
                      per_page: int) -> Tuple[list, int]:
        setting_dicts, total = SmtpSettingDAO.list_settings(
            is_active=is_active, page=page, per_page=per_page)
        return [SmtpSettingResponse(**d) for d in setting_dicts], total

    @classmethod
    def get_setting(cls, setting_id: int) -> SmtpSettingResponse:
        setting_dict = SmtpSettingDAO.get_setting_by_id(setting_id)
        if setting_dict is None:
            raise ResourceNotFoundError("SmtpSetting", setting_id)
        return SmtpSettingResponse(**setting_dict)

    # ------------------------------------------------------------------
    # 测试发信
    # ------------------------------------------------------------------
    @classmethod
    def test_send(cls, operator_id: int, setting_id: int,
                  req: SmtpSettingTestRequest) -> Dict:
        setting = SmtpSettingDAO._get_model_by_id(setting_id)
        if setting is None:
            raise ResourceNotFoundError("SmtpSetting", setting_id)

        config = _config_from_model(setting)
        subject = req.subject or _DEFAULT_TEST_SUBJECT
        content = req.content or _DEFAULT_TEST_CONTENT

        try:
            send_email(config, [str(req.to)], subject, content)
        except SmtpSendError as exc:
            log_user_action(
                action='smtp_setting_test',
                operator_id=operator_id,
                target_type='smtp_setting',
                target_id=setting_id,
                status='failed',
                error=str(exc),
            )
            raise ValidationError(str(exc))
        except Exception:  # noqa: BLE001 — 统一兜底，避免泄漏内部细节
            logger.exception("SMTP test send failed for setting_id=%s", setting_id)
            log_user_action(
                action='smtp_setting_test',
                operator_id=operator_id,
                target_type='smtp_setting',
                target_id=setting_id,
                status='failed',
                error='unexpected error',
            )
            raise ValidationError("SMTP 发送失败，请检查服务器日志")

        log_user_action(
            action='smtp_setting_test',
            operator_id=operator_id,
            target_type='smtp_setting',
            target_id=setting_id,
            details={'to': str(req.to)},
        )
        return {'status': 'sent', 'to': str(req.to)}

    # ------------------------------------------------------------------
    # 触发式凭据邮件（best-effort，绝不 raise）
    # ------------------------------------------------------------------
    @classmethod
    def send_credential_email(cls, user_dict: dict, password: str,
                              event: str) -> dict:
        """向用户邮箱发送账号/密码通知。任何失败都降级为 dict，绝不 raise。"""
        try:
            email = (user_dict or {}).get('email')
            if not email:
                return {'status': 'skipped', 'reason': '用户未配置邮箱'}

            setting = SmtpSettingDAO.get_send_setting()
            if setting is None:
                return {'status': 'skipped', 'reason': '未配置启用的 SMTP 发信账号'}

            subject, text_body, html_body = cls._render_credential_email(
                user_dict, password, event)
            config = _config_from_model(setting)
            send_email(config, [str(email)], subject, text_body,
                       html_body=html_body)
            return {'status': 'sent'}
        except SmtpSendError as exc:
            logger.warning(
                "credential email failed user_id=%s event=%s: %s",
                (user_dict or {}).get('id'), event, exc)
            return {'status': 'failed', 'reason': str(exc)}
        except Exception:  # noqa: BLE001 — 发信失败绝不影响用户操作
            logger.exception(
                "credential email failed unexpectedly user_id=%s event=%s",
                (user_dict or {}).get('id'), event)
            return {'status': 'failed', 'reason': '邮件发送失败，请检查服务器日志'}

    @staticmethod
    def _render_credential_email(user_dict: dict, password: str,
                                 event: str) -> Tuple[str, str, str]:
        """返回 (subject, text_body, html_body)，HTML 为极简内联样式。"""
        raw_usernick = str(user_dict.get('usernick') or user_dict.get('username') or '')
        raw_username = str(user_dict.get('username') or '')
        raw_password = str(password)
        usernick = escape(raw_usernick)
        username = escape(raw_username)
        safe_password = escape(raw_password)

        if event == 'account_created':
            subject = "【InteTool】账号开通通知"
            text_body = (
                f"您好 {raw_usernick}，管理员已为您开通平台账号。"
                f"用户名：{raw_username}，初始密码：{raw_password}。"
                "请尽快登录并修改密码；如非本人操作请联系管理员。"
            )
            html_body = (
                '<div style="font-family:Arial,sans-serif;font-size:14px;'
                'color:#333;line-height:1.6;">'
                f'<p>您好 {usernick}，管理员已为您开通平台账号。</p>'
                f'<p>用户名：<strong>{username}</strong><br>'
                f'初始密码：<code>{safe_password}</code></p>'
                '<p>请尽快登录并修改密码；如非本人操作请联系管理员。</p>'
                '</div>'
            )
        elif event == 'password_reset':
            subject = "【InteTool】密码重置通知"
            text_body = (
                f"您好 {raw_usernick}，管理员已重置您账号 {raw_username} 的密码。"
                f"新密码：{raw_password}。"
                "请尽快登录并修改密码；如非本人操作请联系管理员。"
            )
            html_body = (
                '<div style="font-family:Arial,sans-serif;font-size:14px;'
                'color:#333;line-height:1.6;">'
                f'<p>您好 {usernick}，管理员已重置您账号 '
                f'<strong>{username}</strong> 的密码。</p>'
                f'<p>新密码：<code>{safe_password}</code></p>'
                '<p>请尽快登录并修改密码；如非本人操作请联系管理员。</p>'
                '</div>'
            )
        else:
            raise ValueError(f"unknown credential email event: {event}")
        return subject, text_body, html_body