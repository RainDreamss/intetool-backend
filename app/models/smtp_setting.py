# app/models/smtp_setting.py
from datetime import datetime, timezone

from app import db
from app.models.base import DateTime6
from app.utils.crypto import encrypt, decrypt


def utcnow():
    return datetime.now(timezone.utc)


class SmtpSetting(db.Model):
    """SMTP 发信账号配置（密码 Fernet 加密存储，任何响应不回显）。"""

    __tablename__ = 'smtp_settings'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), nullable=False, comment='显示名')
    host = db.Column(db.String(256), nullable=False, comment='SMTP 服务器地址')
    port = db.Column(db.Integer, nullable=False, default=465, comment='SMTP 端口')
    security_mode = db.Column(db.String(16), nullable=False, default='ssl',
                              comment='加密方式：ssl / starttls / none')
    username = db.Column(db.String(256), nullable=False,
                         comment='发件地址（同时也是登录用户名）')
    # 存 Fernet 密文：明文 ≤256（schema 校验）→ 密文 ≤420，512 够用
    _password = db.Column("password", db.String(512), nullable=False,
                          comment='SMTP 密码/授权码（加密存储）')
    from_name = db.Column(db.String(128), nullable=True, comment='发件显示名')
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, nullable=True)
    created_at = db.Column(DateTime6, default=utcnow)
    updated_at = db.Column(DateTime6, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<SmtpSetting(id={self.id}, name='{self.name}', host='{self.host}')>"

    @property
    def password(self):
        """解密并返回明文密码/授权码（仅供发信使用，绝不回显 API）"""
        return decrypt(self._password)

    @password.setter
    def password(self, value):
        self._password = encrypt(value)