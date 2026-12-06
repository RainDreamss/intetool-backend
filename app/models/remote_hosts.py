# app/models/remote_hosts.py

from app import db
from app.models.base import DateTime6
from datetime import datetime, timezone
from sqlalchemy import Index
from app.utils.crypto import encrypt, decrypt  # 假设你有这个工具模块（见下方说明）

class RemoteHost(db.Model):
    __tablename__ = 'remote_hosts'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True)
    host = db.Column(db.String(255), nullable=False, comment="IP 地址或域名")
    username = db.Column(db.String(100), nullable=False)
    _password = db.Column("password", db.String(256), nullable=False, comment="加密后的密码")
    remark = db.Column(db.Text, nullable=True)
    created_at = db.Column(DateTime6, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(
        DateTime6,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )

    # 可选：添加唯一约束（防止重复录入相同主机+用户）
    __table_args__ = (
        Index('ix_remote_hosts_host', 'host'),
        # 如果需要唯一性：db.UniqueConstraint('host', 'username', name='uq_host_username')
    )

    def __repr__(self):
        return f"<RemoteHost {self.username}@{self.host}>"

    @property
    def password(self):
        """解密并返回明文密码（仅在需要时使用，切勿暴露到 API）"""
        return decrypt(self._password)

    @password.setter
    def password(self, value):
        """设置密码时自动加密"""
        self._password = encrypt(value)