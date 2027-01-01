# app/models/email_forwarder.py
from app import db
from app.models.base import DateTime6
from datetime import datetime, timezone
from sqlalchemy.dialects.mysql import JSON  # 添加导入
from app.utils.crypto import encrypt, decrypt

def utcnow():
    return datetime.now(timezone.utc)

class NotificationBot(db.Model):
    __tablename__ = 'notification_bots'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(100), nullable=False, comment='Human-readable bot name')
    bot_type = db.Column(db.String(50), nullable=False, default='dingtalk',
                         comment='Type of bot: dingtalk, feishu, wecom, etc.')
    # url/secret 存 Fernet 密文。列宽按 schema 上限的密文尺寸预留：
    # url 明文 ≤500 → 密文 ≤760；secret 明文 ≤256 → 密文 ≤420。
    # url 的库级 unique 已移除：Fernet 密文含随机 IV，同明文每次密文不同，
    # 唯一约束永不命中；查重改为 service 层 get_bot_by_url 解密比对。
    _url = db.Column("url", db.String(1000), nullable=False, comment='Webhook URL（加密存储）')
    _secret = db.Column("secret", db.String(512), nullable=True, comment='Signing secret（加密存储，可选）')
    max_message_bytes = db.Column(db.Integer,nullable=False,default=2500,comment='Max message payload size in bytes (UTF-8 encoded JSON), e.g., DingTalk safe limit ~12000')
    created_at = db.Column(DateTime6, default=utcnow)

    # 反向关系：一个机器人可被多个转发规则使用
    forward_rules = db.relationship("ForwardRule", back_populates="bot")

    def __repr__(self):
        return f"<NotificationBot(id={self.id}, name='{self.name}', type='{self.bot_type}')>"

    @property
    def url(self):
        """解密并返回明文 webhook URL（含 access_token，勿写入日志）"""
        return decrypt(self._url)

    @url.setter
    def url(self, value):
        self._url = encrypt(value)

    @property
    def secret(self):
        """解密并返回明文签名密钥；未设置时返回 None"""
        return decrypt(self._secret) if self._secret else None

    @secret.setter
    def secret(self, value):
        self._secret = encrypt(value) if value else None


class ShieldRule(db.Model):
    __tablename__ = 'shield_rules'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    end_time = db.Column(DateTime6, nullable=False)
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
    created_at = db.Column(DateTime6, default=utcnow)
    updated_at = db.Column(DateTime6, default=utcnow, onupdate=utcnow)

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

    created_at = db.Column(DateTime6, default=utcnow)
    updated_at = db.Column(DateTime6, default=utcnow, onupdate=utcnow)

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
    # 存 Fernet 密文：明文 ≤256（schema 校验）→ 密文 ≤420，512 够用
    _imap_password = db.Column("imap_password", db.String(512), nullable=False, comment='IMAP 密码（加密存储）')

    # 状态控制
    is_active = db.Column(db.Boolean, default=True, comment='是否启用该邮箱监控')
    last_check_at = db.Column(DateTime6, nullable=True, comment='上次检查时间')
    last_error = db.Column(db.Text, nullable=True, comment='最近一轮轮询错误摘要；成功轮询后清空')
    # 认证类失败退避（持久化跨重启）：仅 IMAP 登录/认证阶段被拒绝才累加，
    # 成功登录清零；next_retry_at 为 naive UTC，now < next_retry_at 时轮询跳过该邮箱
    auth_fail_count = db.Column(db.Integer, nullable=False, default=0,
                                comment='连续 IMAP 认证失败次数（退避计数）')
    next_retry_at = db.Column(DateTime6, nullable=True,
                              comment='认证失败退避的下一可重试时间（UTC）')
    created_at = db.Column(DateTime6, default=utcnow)
    updated_at = db.Column(DateTime6, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<MailboxAccount(id={self.id}, email='{self.email_address}', server='{self.imap_server}')>"

    @property
    def imap_password(self):
        """解密并返回明文 IMAP 密码（仅供转发脚本使用，绝不回显 API）"""
        return decrypt(self._imap_password)

    @imap_password.setter
    def imap_password(self, value):
        self._imap_password = encrypt(value)

# 如何优化局部重排的性能问题？
# 如何避免重复计算？
# 多用户场景如何避免冲突？