# app/models/cloud_account.py
from datetime import datetime, timezone

from sqlalchemy import Column, Integer, String, Text
from app import db
from app.models.base import DateTime6
from app.utils.crypto import encrypt, decrypt
import json


def _utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class CloudAccount(db.Model):
    __tablename__ = 'cloud_access_key'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 列宽与 schema 校验对齐（en_name 3-64 / cn_name 1-64 / ak,sk 8-128）；
    # ak/sk 存 Fernet 密文：128 字节明文的密文约 248 字符，255 够用
    cn_name = Column(String(64), nullable=False)
    en_name = Column(String(64), unique=True, nullable=False)
    _ak = Column("ak", String(255), nullable=False, comment="加密后的 AccessKey ID")
    _sk = Column("sk", String(255), nullable=False, comment="加密后的 AccessKey Secret")
    # cloud_account_id = Column(String)
    cloud_provider = Column(String(32))
    allowed_roles = Column(Text, nullable=False, default='["admin"]')
    # 2027-01-01 补列：此前的存量行无创建时间，活库 ALTER 后为 NULL（诚实缺省）
    created_at = Column(DateTime6, default=_utcnow_naive, comment="创建时间（naive UTC）")

    @property
    def ak(self):
        """解密并返回明文 AK（仅供 service 调云 SDK 时取用，绝不回显 API）"""
        return decrypt(self._ak)

    @ak.setter
    def ak(self, value):
        self._ak = encrypt(value)

    @property
    def sk(self):
        """解密并返回明文 SK（仅供 service 调云 SDK 时取用，绝不回显 API）"""
        return decrypt(self._sk)

    @sk.setter
    def sk(self, value):
        self._sk = encrypt(value)

    def get_allowed_roles(self):
        """安全地解析 allowed_roles 为 list"""
        try:
            roles = json.loads(self.allowed_roles)
            if isinstance(roles, list):
                return [str(r) for r in roles]  # 确保是字符串列表
        except (json.JSONDecodeError, TypeError):
            pass
        return ["admin"]  # 默认回退

    def set_allowed_roles(self, roles: list[str]):
        """设置 allowed_roles（自动转为 JSON 字符串）"""
        self.allowed_roles = json.dumps(roles, ensure_ascii=False)

    def __repr__(self):
        return f"<CloudAccessKey(en_name='{self.en_name}', allowed_roles={self.get_allowed_roles()})>"

    def can_be_used_by(self, user_roles: list[str]) -> bool:
        """判断当前凭证是否可被指定角色使用"""
        if not user_roles:  # 匿名用户
            effective_roles = {"anonymous"}
        else:
            effective_roles = set(user_roles)
        
        allowed = set(self.get_allowed_roles())
        return bool(effective_roles & allowed)