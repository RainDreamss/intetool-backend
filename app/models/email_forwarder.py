# app/models/email_forwarder.py
from app import db
from datetime import datetime, timezone
from sqlalchemy.dialects.mysql import JSON  # 添加导入

def utcnow():
    return datetime.now(timezone.utc)

class NotificationBot(db.Model):
    __tablename__ = 'notification_bots'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(100), nullable=False, comment='Human-readable bot name')
    bot_type = db.Column(db.String(50), nullable=False, default='dingtalk',
                         comment='Type of bot: dingtalk, feishu, wecom, etc.')
    url = db.Column(db.String(500), unique=True, nullable=False, comment='Webhook URL')
    secret = db.Column(db.String(200), nullable=True, comment='Signing secret (optional per platform)')
    max_message_bytes = db.Column(db.Integer,nullable=False,default=2500,comment='Max message payload size in bytes (UTF-8 encoded JSON), e.g., DingTalk safe limit ~12000')
    created_at = db.Column(db.DateTime, default=utcnow)

    # 反向关系：一个机器人可被多个转发规则使用
    forward_rules = db.relationship("ForwardRule", back_populates="bot")

    def __repr__(self):
        return f"<NotificationBot(id={self.id}, name='{self.name}', type='{self.bot_type}')>"


class ShieldRule(db.Model):
    __tablename__ = 'shield_rules'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    end_time = db.Column(db.DateTime, nullable=False)
    from_contain = db.Column(db.Text)
    from_not_contain = db.Column(db.Text)
    to_contain = db.Column(db.Text)
    to_not_contain = db.Column(db.Text)
    cc_contain = db.Column(db.Text)
    cc_not_contain = db.Column(db.Text)
    subject_contain = db.Column(db.Text)
    subject_not_contain = db.Column(db.Text)
    body_contain = db.Column(db.Text)
    body_not_contain = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    mailbox_id = db.Column(db.Integer, db.ForeignKey('mailbox_accounts.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.Index('ix_shield_rules_mailbox_id', 'mailbox_id'),
    )

    def __repr__(self):
        return f"<ShieldRule(id={self.id}, active={self.is_active})>"


class ForwardRule(db.Model):
    __tablename__ = 'forward_rules'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    rule_name = db.Column(db.String(100), nullable=False)

    # 匹配条件字段
    from_contain = db.Column(db.Text)
    from_not_contain = db.Column(db.Text)
    to_contain = db.Column(db.Text)
    to_not_contain = db.Column(db.Text)
    cc_contain = db.Column(db.Text)
    cc_not_contain = db.Column(db.Text)
    subject_contain = db.Column(db.Text)
    subject_not_contain = db.Column(db.Text)
    body_contain = db.Column(db.Text)
    body_not_contain = db.Column(db.Text)

    # 行为控制
    is_break = db.Column(db.Boolean, default=False)
    is_active = db.Column(db.Boolean, default=True)
    
    at_mobiles = db.Column(JSON, nullable=True, comment='List of mobile numbers to @ in notifications')
    enable_translator = db.Column(db.Boolean,nullable=False,default=False,comment='Whether to translate email body before sending notification')
    
    # 执行顺序：数值越小越先执行，必须唯一，(mailbox_id, exec_order) 联合唯一
    mailbox_id = db.Column(db.Integer, db.ForeignKey('mailbox_accounts.id'), nullable=False)
    exec_order = db.Column(db.Integer, nullable=False)

    __table_args__ = (
        db.UniqueConstraint('mailbox_id', 'exec_order', name='uq_mailbox_exec_order'),
        # 可选：加速按 mailbox 查询
        db.Index('ix_forward_rules_mailbox_id', 'mailbox_id'),
    )

    # 通知目标
    bot_id = db.Column(db.Integer, db.ForeignKey('notification_bots.id'), nullable=False)
    bot = db.relationship("NotificationBot", back_populates="forward_rules")

    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<ForwardRule(id={self.id}, name='{self.rule_name}', order={self.exec_order})>"


class MailboxAccount(db.Model):
    __tablename__ = 'mailbox_accounts'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    
    # 邮箱标识
    email_address = db.Column(db.String(256), unique=True, nullable=False, comment='邮箱地址')
    description = db.Column(db.String(256), nullable=True, comment='描述，如“财务邮箱”')
    
    # IMAP 连接信息
    imap_server = db.Column(db.String(256), nullable=False, comment='IMAP 服务器地址，如 imap.exmail.qq.com')
    imap_username = db.Column(db.String(256), nullable=False, comment='IMAP 登录用户名')
    imap_password = db.Column(db.String(512), nullable=False, comment='IMAP 密码')
    
    # 状态控制
    is_active = db.Column(db.Boolean, default=True, comment='是否启用该邮箱监控')
    last_check_at = db.Column(db.DateTime, nullable=True, comment='上次检查时间')
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<MailboxAccount(id={self.id}, email='{self.email_address}', server='{self.imap_server}')>"

# 如何优化局部重排的性能问题？
# 如何避免重复计算？
# 多用户场景如何避免冲突？