# app/services/email_forwarder_service.py
from app.utils.time_util import to_naive_utc
from typing import Optional, List, Tuple
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.exceptions import ValidationError

from app.dao.email_forwarder_dao import (
    MailboxAccountDAO,
    ForwardRuleDAO,
    ShieldRuleDAO,
    NotificationBotDAO
)
from app.schemas.email_forwarder_schema import (
    # Mailbox
    CreateMailboxRequest,
    UpdateMailboxRequest,
    MailboxResponse,

    # Forward Rule
    CreateForwardRuleRequest,
    UpdateForwardRuleRequest,
    ForwardRuleResponse,

    # Shield Rule
    CreateShieldRuleRequest,
    UpdateShieldRuleRequest,
    ShieldRuleResponse,

    # Bot
    CreateNotificationBotRequest,
    UpdateNotificationBotRequest,
    NotificationBotResponse,
)
from app.utils.audit_logger import log_user_action  # ← 复用这个函数
from app.exceptions import ConflictError, ResourceNotFoundError

# 审计日志 details 脱敏：这些字段绝不明文落日志（库内已加密，日志不能成为旁路泄漏）
_SENSITIVE_KEYS = {'imap_password', 'secret', 'password', 'ak', 'sk'}


def _mask_sensitive(data: dict) -> dict:
    return {k: ('***' if k in _SENSITIVE_KEYS and v is not None else v)
            for k, v in data.items()}


class EmailForwarderService:

    # ========================
    # Mailbox Account CRUD
    # ========================

    @staticmethod
    def create_mailbox(
        operator_id: int,
        request: CreateMailboxRequest
    ) -> MailboxResponse:
        data = request.model_dump()
        try:
            mailbox_dict = MailboxAccountDAO.create_mailbox(data)
        except IntegrityError as e:
            log_user_action(
                action='create_mailbox',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'Integrity error: {str(e)}'
            )
            raise ConflictError("Mailbox with this email already exists")
        except SQLAlchemyError as e:
            log_user_action(
                action='create_mailbox',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_mailbox',
            operator_id=operator_id,
            target_type='mailbox',
            target_id=mailbox_dict['id'],
            details=mailbox_dict
        )
        return MailboxResponse(**mailbox_dict)

    @staticmethod
    def get_mailbox(mailbox_id: int) -> MailboxResponse:
        mailbox_dict = MailboxAccountDAO.get_mailbox_by_id(mailbox_id)
        if not mailbox_dict:
            raise ResourceNotFoundError("MailboxAccount", mailbox_id)
        return MailboxResponse(**mailbox_dict)

    @staticmethod
    def list_mailboxes(
        email_address: Optional[str] = None,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[MailboxResponse], int]:
        dicts, total = MailboxAccountDAO.list_mailboxes(
            email_address=email_address,
            is_active=is_active,
            page=page,
            per_page=per_page
        )
        return [MailboxResponse(**d) for d in dicts], total

    @staticmethod
    def update_mailbox(
        operator_id: int,
        mailbox_id: int,
        request: UpdateMailboxRequest
    ) -> MailboxResponse:
        update_data = request.model_dump(exclude_unset=True)
        # clean_data = {k: v for k, v in update_data.items() if v is not None}

        if not update_data:
            current = MailboxAccountDAO.get_mailbox_by_id(mailbox_id)
            if not current:
                raise ResourceNotFoundError("MailboxAccount", mailbox_id)
            log_user_action(
                action='update_mailbox',
                operator_id=operator_id,
                target_type='mailbox',
                target_id=mailbox_id,
                details={'updated_fields': []}
            )
            return MailboxResponse(**current)

        try:
            updated_dict = MailboxAccountDAO.update_mailbox(mailbox_id, update_data)
            if not updated_dict:
                raise ResourceNotFoundError("MailboxAccount", mailbox_id)
        except IntegrityError:
            log_user_action(
                action='update_mailbox',
                operator_id=operator_id,
                target_type='mailbox',
                target_id=mailbox_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error='Update caused uniqueness conflict'
            )
            raise ConflictError("Update conflicts with existing mailbox")
        except SQLAlchemyError as e:
            log_user_action(
                action='update_mailbox',
                operator_id=operator_id,
                target_type='mailbox',
                target_id=mailbox_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='update_mailbox',
            operator_id=operator_id,
            target_type='mailbox',
            target_id=mailbox_id,
            details=updated_dict
        )
        return MailboxResponse(**updated_dict)

    @staticmethod
    def delete_mailbox(
        operator_id: int,
        mailbox_id: int
    ) -> MailboxResponse:
        deleted_dict = MailboxAccountDAO.delete_mailbox(mailbox_id)
        if not deleted_dict:
            raise ResourceNotFoundError("MailboxAccount", mailbox_id)

        log_user_action(
            action='delete_mailbox',
            operator_id=operator_id,
            target_type='mailbox',
            target_id=mailbox_id,
            details=deleted_dict
        )
        return MailboxResponse(**deleted_dict)

    # ========================
    # Forward Rule CRUD
    # ========================

    @staticmethod
    def create_forward_rule(
        operator_id: int,
        request: CreateForwardRuleRequest
    ) -> ForwardRuleResponse:
        data = request.model_dump()
        bot = NotificationBotDAO._get_bot_model_by_id(data['bot_id'])
        if bot is None:
            raise ValidationError(f"Notification bot with id {data['bot_id']} does not exist")
        try:
            rule_dict = ForwardRuleDAO.create_rule(data)
        except IntegrityError as e:
            log_user_action(
                action='create_forward_rule',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'Integrity error: {str(e)}'
            )
            raise ConflictError("Forward rule creation failed due to DB constraint")
        except SQLAlchemyError as e:
            log_user_action(
                action='create_forward_rule',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_forward_rule',
            operator_id=operator_id,
            target_type='forward_rule',
            target_id=rule_dict['id'],
            details=rule_dict
        )
        return ForwardRuleResponse(**rule_dict)

    @staticmethod
    def get_forward_rule(rule_id: int) -> ForwardRuleResponse:
        rule_dict = ForwardRuleDAO.get_rule_by_id(rule_id)
        if not rule_dict:
            raise ResourceNotFoundError("ForwardRule", rule_id)
        return ForwardRuleResponse(**rule_dict)

    @staticmethod
    def list_forward_rules(
        mailbox_id: int,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20,
        rule_name: Optional[str] = None
    ) -> Tuple[List[ForwardRuleResponse], int]:
        dicts, total = ForwardRuleDAO.list_rules_by_mailbox(
            mailbox_id=mailbox_id,
            is_active=is_active,
            page=page,
            per_page=per_page,
            rule_name=rule_name
        )
        return [ForwardRuleResponse(**d) for d in dicts], total

    @staticmethod
    def update_forward_rule(
        operator_id: int,          # 操作者ID
        rule_id: int,
        request: UpdateForwardRuleRequest
    ) -> ForwardRuleResponse:
        update_data = request.model_dump(exclude_unset=True)
        # clean_data = {k: v for k, v in update_data.items() if v is not None}

        if not update_data:
            current = ForwardRuleDAO.get_rule_by_id(rule_id)
            if not current:
                raise ResourceNotFoundError("ForwardRule", rule_id)
            log_user_action(
                action='update_forward_rule',
                operator_id=operator_id,
                target_type='forward_rule',
                target_id=rule_id,
                details={'updated_fields': []}
            )
            return ForwardRuleResponse(**current)

        try:
            updated_dict = ForwardRuleDAO.update_rule(rule_id, update_data)
            if not updated_dict:
                raise ResourceNotFoundError("ForwardRule", rule_id)
        except IntegrityError:
            log_user_action(
                action='update_forward_rule',
                operator_id=operator_id,
                target_type='forward_rule',
                target_id=rule_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error='Update caused DB constraint violation'
            )
            raise ConflictError("Forward rule update failed due to constraint")
        except SQLAlchemyError as e:
            log_user_action(
                action='update_forward_rule',
                operator_id=operator_id,
                target_type='forward_rule',
                target_id=rule_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='update_forward_rule',
            operator_id=operator_id,
            target_type='forward_rule',
            target_id=rule_id,
            details=updated_dict
        )
        return ForwardRuleResponse(**updated_dict)

    @staticmethod
    def delete_forward_rule(
        operator_id: int,
        rule_id: int
    ) -> ForwardRuleResponse:
        deleted_dict = ForwardRuleDAO.delete_rule(rule_id)
        if not deleted_dict:
            raise ResourceNotFoundError("ForwardRule", rule_id)

        log_user_action(
            action='delete_forward_rule',
            operator_id=operator_id,
            target_type='forward_rule',
            target_id=rule_id,
            details=deleted_dict
        )
        return ForwardRuleResponse(**deleted_dict)

    # ========================
    # Shield Rule (Block) CRUD
    # ========================

    @staticmethod
    def create_shield_rule(
        operator_id: int,
        request: CreateShieldRuleRequest
    ) -> ShieldRuleResponse:
        data = request.model_dump()
        # 时间契约（2026-11-28）：用户提交的带时区 end_time 归一化为 naive UTC
        # 再写库，防止 naive 列剥偏移导致存错墙钟（回填/改期差 8 小时的根因）
        data['end_time'] = to_naive_utc(data['end_time'])
        try:
            rule_dict = ShieldRuleDAO.create_shield_rule(data)
        except SQLAlchemyError as e:
            log_user_action(
                action='create_shield_rule',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_shield_rule',
            operator_id=operator_id,
            target_type='shield_rule',
            target_id=rule_dict['id'],
            details=rule_dict
        )
        return ShieldRuleResponse(**rule_dict)

    @staticmethod
    def get_shield_rule(rule_id: int) -> ShieldRuleResponse:
        rule_dict = ShieldRuleDAO.get_shield_rule_by_id(rule_id)
        if not rule_dict:
            raise ResourceNotFoundError("ShieldRule", rule_id)
        return ShieldRuleResponse(**rule_dict)

    @staticmethod
    def list_shield_rules(
        mailbox_id: int,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20,
        search: Optional[str] = None
    ) -> Tuple[List[ShieldRuleResponse], int]:
        dicts, total = ShieldRuleDAO.list_shield_rules_by_mailbox(
            mailbox_id=mailbox_id,
            is_active=is_active,
            page=page,
            per_page=per_page,
            search=search
        )
        return [ShieldRuleResponse(**d) for d in dicts], total

    @staticmethod
    def update_shield_rule(
        operator_id: int,
        rule_id: int,
        request: UpdateShieldRuleRequest
    ) -> ShieldRuleResponse:
        update_data = request.model_dump(exclude_unset=True)
        # clean_data = {k: v for k, v in update_data.items() if v is not None}
        if 'end_time' in update_data:  # 时间契约：同 create_shield_rule
            update_data['end_time'] = to_naive_utc(update_data['end_time'])

        if not update_data:
            current = ShieldRuleDAO.get_shield_rule_by_id(rule_id)
            if not current:
                raise ResourceNotFoundError("ShieldRule", rule_id)
            log_user_action(
                action='update_shield_rule',
                operator_id=operator_id,
                target_type='shield_rule',
                target_id=rule_id,
                details={'updated_fields': []}
            )
            return ShieldRuleResponse(**current)

        try:
            updated_dict = ShieldRuleDAO.update_shield_rule(rule_id, update_data)
            if not updated_dict:
                raise ResourceNotFoundError("ShieldRule", rule_id)
        except SQLAlchemyError as e:
            log_user_action(
                action='update_shield_rule',
                operator_id=operator_id,
                target_type='shield_rule',
                target_id=rule_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='update_shield_rule',
            operator_id=operator_id,
            target_type='shield_rule',
            target_id=rule_id,
            details=updated_dict
        )
        return ShieldRuleResponse(**updated_dict)

    @staticmethod
    def delete_shield_rule(
        operator_id: int,
        rule_id: int
    ) -> ShieldRuleResponse:
        deleted_dict = ShieldRuleDAO.delete_shield_rule(rule_id)
        if not deleted_dict:
            raise ResourceNotFoundError("ShieldRule", rule_id)

        log_user_action(
            action='delete_shield_rule',
            operator_id=operator_id,
            target_type='shield_rule',
            target_id=rule_id,
            details=deleted_dict
        )
        return ShieldRuleResponse(**deleted_dict)
    
    @staticmethod
    def cleanup_expired_shield_rules(
        operator_id: int,
    ) -> dict:
        """
        一键删除所有已过期的屏蔽规则。
        返回 {'deleted_count': int}
        """
        try:
            deleted_count = ShieldRuleDAO.delete_expired_shield_rules()
        except SQLAlchemyError as e:
            log_user_action(
                action='cleanup_expired_shield_rules',
                operator_id=operator_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise 

        log_user_action(
            action='cleanup_expired_shield_rules',
            operator_id=operator_id,
            details={'deleted_count': deleted_count}
        )
        return {"deleted_count": deleted_count}

    # ========================
    # Notification Bot CRUD
    # ========================

    @staticmethod
    def create_notification_bot(
        operator_id: int,
        request: CreateNotificationBotRequest
    ) -> NotificationBotResponse:
        data = request.model_dump()
        if data['url']:
            data['url'] = str(data['url'])
        # url 列已加密（Fernet 随机 IV），库级 unique 约束无法查重，改为显式解密比对
        if NotificationBotDAO.get_bot_by_url(data['url']):
            log_user_action(
                action='create_notification_bot',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error='URL already exists'
            )
            raise ConflictError("Bot with this URL already exists")
        try:
            bot_dict = NotificationBotDAO.create_bot(data)
        except IntegrityError as e:
            log_user_action(
                action='create_notification_bot',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'Integrity error: {str(e)}'
            )
            raise ConflictError("Bot name or URL already exists")
        except SQLAlchemyError as e:
            log_user_action(
                action='create_notification_bot',
                operator_id=operator_id,
                details=_mask_sensitive(data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_notification_bot',
            operator_id=operator_id,
            target_type='notification_bot',
            target_id=bot_dict['id'],
            details=bot_dict
        )
        return NotificationBotResponse(**bot_dict)

    @staticmethod
    def get_notification_bot(bot_id: int) -> NotificationBotResponse:
        bot_dict = NotificationBotDAO.get_bot_by_id(bot_id)
        if not bot_dict:
            raise ResourceNotFoundError("NotificationBot", bot_id)
        return NotificationBotResponse(**bot_dict)

    @staticmethod
    def list_notification_bots(
        bot_type: Optional[str] = None,
        name: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[NotificationBotResponse], int]:
        dicts, total = NotificationBotDAO.list_bots(
            bot_type=bot_type,
            name=name,
            page=page,
            per_page=per_page
        )
        return [NotificationBotResponse(**d) for d in dicts], total

    @staticmethod
    def update_notification_bot(
        operator_id: int,
        bot_id: int,
        request: UpdateNotificationBotRequest
    ) -> NotificationBotResponse:
        update_data = request.model_dump(exclude_unset=True)
        # 必须用 .get()：exclude_unset=True 意味着**未传的字段不在 dict 里**，
        # 原先写 update_data['url'] 时，只要请求不同时带 url（例如只改 name）
        # 就会 KeyError -> 500。url 是 HttpUrl 类型，需要转回 str 才能入库。
        if update_data.get('url'):
            update_data['url'] = str(update_data['url'])
            # url 列已加密（随机 IV），库级 unique 无法查重，改为显式解密比对（排除自身）
            if NotificationBotDAO.get_bot_by_url(update_data['url'], exclude_id=bot_id):
                log_user_action(
                    action='update_notification_bot',
                    operator_id=operator_id,
                    target_type='notification_bot',
                    target_id=bot_id,
                    details=_mask_sensitive(update_data),
                    status='failed',
                    error='URL already exists'
                )
                raise ConflictError("Bot with this URL already exists")
        # clean_data = {k: v for k, v in update_data.items() if v is not None}

        if not update_data:
            current = NotificationBotDAO.get_bot_by_id(bot_id)
            if not current:
                raise ResourceNotFoundError("NotificationBot", bot_id)
            log_user_action(
                action='update_notification_bot',
                operator_id=operator_id,
                target_type='notification_bot',
                target_id=bot_id,
                details={'updated_fields': []}
            )
            return NotificationBotResponse(**current)

        try:
            updated_dict = NotificationBotDAO.update_bot(bot_id, update_data)
            if not updated_dict:
                raise ResourceNotFoundError("NotificationBot", bot_id)
        except IntegrityError:
            log_user_action(
                action='update_notification_bot',
                operator_id=operator_id,
                target_type='notification_bot',
                target_id=bot_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error='Update caused uniqueness conflict'
            )
            raise ConflictError("Bot update conflicts with existing record")
        except SQLAlchemyError as e:
            log_user_action(
                action='update_notification_bot',
                operator_id=operator_id,
                target_type='notification_bot',
                target_id=bot_id,
                details=_mask_sensitive(update_data),
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='update_notification_bot',
            operator_id=operator_id,
            target_type='notification_bot',
            target_id=bot_id,
            details=updated_dict
        )
        return NotificationBotResponse(**updated_dict)

    @staticmethod
    def delete_notification_bot(
        operator_id: int,
        bot_id: int
    ) -> NotificationBotResponse:
        deleted_dict = NotificationBotDAO.delete_bot(bot_id)
        if not deleted_dict:
            raise ResourceNotFoundError("NotificationBot", bot_id)

        log_user_action(
            action='delete_notification_bot',
            operator_id=operator_id,
            target_type='notification_bot',
            target_id=bot_id,
            details=deleted_dict
        )
        return NotificationBotResponse(**deleted_dict)