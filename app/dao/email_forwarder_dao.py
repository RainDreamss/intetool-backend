# app/dao/email_forwarder_dao.py
from app.utils.time_util import to_iso_utc
from app import db
from app.models.email_forwarder import MailboxAccount, ForwardRule, ShieldRule, NotificationBot
from typing import List, Dict, Optional, Tuple
from datetime import datetime, timezone

# 列表搜索的 LIKE 转义：用户输入的 % / _ / 反斜杠按字面量匹配
# （与 ScanFindingDAO.list_findings 同一先例，配合 escape='\\' 使用）
_SHIELD_SEARCH_FIELDS = (
    'from_contain', 'from_not_contain',
    'to_contain', 'to_not_contain',
    'cc_contain', 'cc_not_contain',
    'subject_contain', 'subject_not_contain',
    'body_contain', 'body_not_contain',
)


def _escape_like(s: str) -> str:
    """转义 LIKE 用户输入中的通配符（配合 escape='\\\\'）。"""
    return s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


# ======================
# MailboxAccount DAO
# ======================
class MailboxAccountDAO:
    @staticmethod
    def list_mailboxes(
        *,
        email_address: Optional[str] = None,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[Dict], int]:
        query = MailboxAccount.query

        if email_address:
            query = query.filter(MailboxAccount.email_address.ilike(f"%{email_address}%"))
        if is_active is not None:
            query = query.filter(MailboxAccount.is_active == is_active)

        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return [MailboxAccountDAO._serialize_mailbox(m) for m in items], total

    @staticmethod
    def get_mailbox_by_id(mailbox_id: int) -> Optional[Dict]:
        mailbox = MailboxAccount.query.get(mailbox_id)
        return MailboxAccountDAO._serialize_mailbox(mailbox) if mailbox else None

    @staticmethod
    def get_mailbox_by_email(email: str) -> Optional[Dict]:
        mailbox = MailboxAccount.query.filter_by(email_address=email).first()
        return MailboxAccountDAO._serialize_mailbox(mailbox) if mailbox else None

    @staticmethod
    def create_mailbox(data: dict) -> Dict:
        """
        创建邮箱账户，仅 add + flush，不 commit。
        """
        mailbox = MailboxAccount(**data)
        db.session.add(mailbox)
        db.session.flush()  # 获取 id
        return MailboxAccountDAO._serialize_mailbox(mailbox)

    @staticmethod
    def update_mailbox(mailbox_id: int, update_data: dict) -> Optional[Dict]:
        """
        更新邮箱账户（白名单字段），不 commit。
        """
        mailbox = MailboxAccount.query.get(mailbox_id)
        if not mailbox:
            return None

        allowed = {'description', 'email_address', 'imap_server', 'imap_username', 'imap_password', 'is_active'}
        # 凭据变更判定：密码列是 Fernet 密文（随机 IV），不能按密文比较，
        # 用模型 property 解密后的明文与新值比对；用户名/服务器直接明文比对。
        # 任一项实际变更（排除 no-op 提交相同值）即清零认证退避，下一轮立即重试。
        credentials_changed = False
        for k, v in update_data.items():
            if k not in allowed:
                continue
            if k == 'imap_password':
                if v != mailbox.imap_password:
                    credentials_changed = True
            elif k in ('imap_username', 'imap_server'):
                if v != getattr(mailbox, k):
                    credentials_changed = True
            setattr(mailbox, k, v)
        if credentials_changed:
            mailbox.auth_fail_count = 0
            mailbox.next_retry_at = None

        mailbox.updated_at = datetime.now(timezone.utc)
        db.session.add(mailbox)
        return MailboxAccountDAO._serialize_mailbox(mailbox)

    @staticmethod
    def delete_mailbox(mailbox_id: int) -> Optional[Dict]:
        """
        硬删除邮箱账户，不 commit。
        """
        mailbox = MailboxAccount.query.get(mailbox_id)
        if not mailbox:
            return None
        db.session.delete(mailbox)
        return MailboxAccountDAO._serialize_mailbox(mailbox)

    # --- 内部方法 ---
    @staticmethod
    def _get_mailbox_model_by_id(mailbox_id: int) -> Optional[MailboxAccount]:
        return MailboxAccount.query.get(mailbox_id)

    @staticmethod
    def _serialize_mailbox(mailbox: MailboxAccount) -> Optional[Dict]:
        if not mailbox:
            return None
        return {
            "id": mailbox.id,
            "email_address": mailbox.email_address,
            "description": mailbox.description,
            "imap_server": mailbox.imap_server,
            "imap_username": mailbox.imap_username,
            # 注意：不返回密码！
            "is_active": mailbox.is_active,
            "last_check_at": to_iso_utc(mailbox.last_check_at),
            "last_error": mailbox.last_error,
            "auth_fail_count": mailbox.auth_fail_count,
            "next_retry_at": to_iso_utc(mailbox.next_retry_at),
            "created_at": to_iso_utc(mailbox.created_at),
            "updated_at": to_iso_utc(mailbox.updated_at),
        }


# ======================
# ForwardRule DAO
# ======================
class ForwardRuleDAO:
    @staticmethod
    def list_rules_by_mailbox(
        mailbox_id: int,
        *,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20,
        rule_name: Optional[str] = None
    ) -> Tuple[List[Dict], int]:
        query = ForwardRule.query.filter_by(mailbox_id=mailbox_id)
        if is_active is not None:
            query = query.filter_by(is_active=is_active)
        if rule_name:
            like = f"%{_escape_like(rule_name)}%"
            query = query.filter(ForwardRule.rule_name.like(like, escape='\\'))

        total = query.count()
        items = query.order_by(ForwardRule.exec_order).paginate(
            page=page, per_page=per_page, error_out=False
        ).items
        return [ForwardRuleDAO._serialize_rule(r) for r in items], total

    @staticmethod
    def get_rule_by_id(rule_id: int) -> Optional[Dict]:
        rule = ForwardRule.query.get(rule_id)
        return ForwardRuleDAO._serialize_rule(rule) if rule else None

    @staticmethod
    def _get_next_exec_order(mailbox_id: int) -> int:
        max_order = db.session.query(db.func.max(ForwardRule.exec_order)) \
                             .filter_by(mailbox_id=mailbox_id).scalar()
        return (max_order or 990) + 10

    @staticmethod
    def create_rule(data: dict) -> Dict:
        """
        创建转发规则，自动处理 exec_order，仅 flush，不 commit。
        """
        mailbox_id = data['mailbox_id']
        if data.get('exec_order') is None:
            data['exec_order'] = ForwardRuleDAO._get_next_exec_order(mailbox_id)

        rule = ForwardRule(**data)
        db.session.add(rule)
        db.session.flush()
        return ForwardRuleDAO._serialize_rule(rule)

    @staticmethod
    def update_rule(rule_id: int, update_data: dict) -> Optional[Dict]:
        """
        更新规则（白名单字段），不 commit。
        """
        rule = ForwardRule.query.get(rule_id)
        if not rule:
            return None

        allowed = {
            'rule_name', 'from_contain', 'from_not_contain',
            'to_contain', 'to_not_contain', 'cc_contain', 'cc_not_contain', "at_mobiles", 
            'subject_contain', 'subject_not_contain', 'body_contain', 'body_not_contain',
            'is_break', 'is_active', 'exec_order', 'bot_id', 'enable_translator'
        }
        for k, v in update_data.items():
            if k in allowed:
                setattr(rule, k, v)

        rule.updated_at = datetime.now(timezone.utc)
        db.session.add(rule)
        return ForwardRuleDAO._serialize_rule(rule)

    @staticmethod
    def delete_rule(rule_id: int) -> Optional[Dict]:
        rule = ForwardRule.query.get(rule_id)
        if not rule:
            return None
        db.session.delete(rule)
        return ForwardRuleDAO._serialize_rule(rule)

    # --- 内部方法 ---
    @staticmethod
    def _get_rule_model_by_id(rule_id: int) -> Optional[ForwardRule]:
        return ForwardRule.query.get(rule_id)

    @staticmethod
    def _get_active_rules_by_mailbox(mailbox_id: int) -> List[ForwardRule]:
        return ForwardRule.query.filter_by(
            mailbox_id=mailbox_id, is_active=True
        ).order_by(ForwardRule.exec_order).all()

    @staticmethod
    def _serialize_rule(rule: ForwardRule) -> Optional[Dict]:
        if not rule:
            return None
        return {
            "id": rule.id,
            "rule_name": rule.rule_name,
            "mailbox_id": rule.mailbox_id,
            "exec_order": rule.exec_order,
            "is_break": rule.is_break,
            "is_active": rule.is_active,
            "bot_id": rule.bot_id,
            "from_contain": rule.from_contain,
            "from_not_contain": rule.from_not_contain,
            "to_contain": rule.to_contain,
            "to_not_contain": rule.to_not_contain,
            "cc_contain": rule.cc_contain,
            "cc_not_contain": rule.cc_not_contain,
            "subject_contain": rule.subject_contain,
            "subject_not_contain": rule.subject_not_contain,
            "body_contain": rule.body_contain,
            "body_not_contain": rule.body_not_contain,
            "at_mobiles": rule.at_mobiles,
            "enable_translator": rule.enable_translator,
            "created_at": to_iso_utc(rule.created_at),
            "updated_at": to_iso_utc(rule.updated_at),
        }


# ======================
# ShieldRule DAO
# ======================
class ShieldRuleDAO:
    @staticmethod
    def list_shield_rules_by_mailbox(
        mailbox_id: int,
        *,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20,
        search: Optional[str] = None
    ) -> Tuple[List[Dict], int]:
        query = ShieldRule.query.filter_by(mailbox_id=mailbox_id)
        if is_active is not None:
            query = query.filter_by(is_active=is_active)
        if search:
            like = f"%{_escape_like(search)}%"
            query = query.filter(db.or_(*[
                getattr(ShieldRule, field).like(like, escape='\\')
                for field in _SHIELD_SEARCH_FIELDS
            ]))
        query = query.order_by(ShieldRule.created_at.desc())

        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return [ShieldRuleDAO._serialize_shield_rule(r) for r in items], total

    @staticmethod
    def get_shield_rule_by_id(rule_id: int) -> Optional[Dict]:
        rule = ShieldRule.query.get(rule_id)
        return ShieldRuleDAO._serialize_shield_rule(rule) if rule else None

    @staticmethod
    def create_shield_rule(data: dict) -> Dict:
        rule = ShieldRule(**data)
        db.session.add(rule)
        db.session.flush()
        return ShieldRuleDAO._serialize_shield_rule(rule)

    @staticmethod
    def update_shield_rule(rule_id: int, update_data: dict) -> Optional[Dict]:
        rule = ShieldRule.query.get(rule_id)
        if not rule:
            return None

        allowed = {
            'end_time', 'body_contain', 'subject_contain', 'from_contain',
            'to_contain', 'to_not_contain', 'cc_contain', 'cc_not_contain',
            'body_not_contain', 'subject_not_contain', 'from_not_contain',
            'is_active'
        }
        for k, v in update_data.items():
            if k in allowed:
                setattr(rule, k, v)

        rule.updated_at = datetime.now(timezone.utc)
        db.session.add(rule)
        return ShieldRuleDAO._serialize_shield_rule(rule)

    @staticmethod
    def delete_shield_rule(rule_id: int) -> Optional[Dict]:
        rule = ShieldRule.query.get(rule_id)
        if not rule:
            return None
        db.session.delete(rule)
        return ShieldRuleDAO._serialize_shield_rule(rule)
    
    @staticmethod
    def delete_expired_shield_rules() -> int:
        """
        删除所有 end_time <= 当前时间 的屏蔽规则。
        返回删除的数量。
        """
        now = datetime.now(timezone.utc)
        deleted_count = db.session.query(ShieldRule).filter(
            ShieldRule.end_time <= now
        ).delete(synchronize_session=False)
        return deleted_count

    # --- 内部方法 ---
    @staticmethod
    def _get_active_shield_rules_by_mailbox(mailbox_id: int) -> List[ShieldRule]:
        return ShieldRule.query.filter_by(
            mailbox_id=mailbox_id, is_active=True
        ).all()

    @staticmethod
    def _serialize_shield_rule(rule: ShieldRule) -> Optional[Dict]:
        if not rule:
            return None
        return {
            "id": rule.id,
            "mailbox_id": rule.mailbox_id,
            "end_time": to_iso_utc(rule.end_time),
            "is_active": rule.is_active,
            "from_contain": rule.from_contain,
            "from_not_contain": rule.from_not_contain,
            "subject_contain": rule.subject_contain,
            "subject_not_contain": rule.subject_not_contain,
            "body_contain": rule.body_contain,
            "body_not_contain": rule.body_not_contain,
            "created_at": to_iso_utc(rule.created_at),
            "updated_at": to_iso_utc(rule.updated_at),
        }


# ======================
# NotificationBot DAO
# ======================
class NotificationBotDAO:
    @staticmethod
    def list_bots(
        *,
        bot_type: Optional[str] = None,
        name: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[Dict], int]:
        query = NotificationBot.query
        if bot_type:
            query = query.filter_by(bot_type=bot_type)
        if name:
            query = query.filter(NotificationBot.name.ilike(f"%{name}%"))

        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return [NotificationBotDAO._serialize_bot(b) for b in items], total

    @staticmethod
    def get_bot_by_id(bot_id: int) -> Optional[Dict]:
        bot = NotificationBot.query.get(bot_id)
        return NotificationBotDAO._serialize_bot(bot) if bot else None

    @staticmethod
    def get_bot_by_url(plain_url: str, exclude_id: Optional[int] = None) -> Optional[Dict]:
        """按明文 url 查重。url 列为 Fernet 密文（随机 IV），无法 SQL 等值查询；
        机器人表规模小（个人工具量级），全量解密比对。exclude_id 用于更新时排除自身。"""
        for bot in NotificationBot.query.all():
            if exclude_id is not None and bot.id == exclude_id:
                continue
            if bot.url == plain_url:
                return NotificationBotDAO._serialize_bot(bot)
        return None

    @staticmethod
    def create_bot(data: dict) -> Dict:
        bot = NotificationBot(**data)
        db.session.add(bot)
        db.session.flush()
        return NotificationBotDAO._serialize_bot(bot)

    @staticmethod
    def update_bot(bot_id: int, update_data: dict) -> Optional[Dict]:
        bot = NotificationBot.query.get(bot_id)
        if not bot:
            return None

        allowed = {'name', 'bot_type', 'url', 'secret','max_message_bytes'}
        for k, v in update_data.items():
            if k in allowed:
                setattr(bot, k, v)

        db.session.add(bot)
        return NotificationBotDAO._serialize_bot(bot)

    @staticmethod
    def delete_bot(bot_id: int) -> Optional[Dict]:
        bot = NotificationBot.query.get(bot_id)
        if not bot:
            return None
        db.session.delete(bot)
        return NotificationBotDAO._serialize_bot(bot)

    # --- 内部方法 ---
    @staticmethod
    def _get_bot_model_by_id(bot_id: int) -> Optional[NotificationBot]:
        return NotificationBot.query.get(bot_id)

    @staticmethod
    def _serialize_bot(bot: NotificationBot) -> Optional[Dict]:
        if not bot:
            return None
        return {
            "id": bot.id,
            "name": bot.name,
            "bot_type": bot.bot_type,
            "url": bot.url,
            # 注意：secret 可能敏感，根据需求决定是否返回
            # 这里暂不返回 secret，前端如需编辑可单独接口或标记“已设置”
            "has_secret": bool(bot.secret),
            "max_message_bytes": bot.max_message_bytes,
            "created_at": to_iso_utc(bot.created_at),
        }
