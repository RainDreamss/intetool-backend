# app/models/cloud_account.py
from sqlalchemy import Column, Integer, String, Text
from app import db
import json

class CloudAccount(db.Model):
    __tablename__ = 'cloud_access_key'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    cn_name = Column(String, nullable=False)
    en_name = Column(String, unique=True, nullable=False)
    ak = Column(String, nullable=False)      # 建议后续加密存储
    sk = Column(String, nullable=False)      # 建议后续加密存储
    # cloud_account_id = Column(String)
    cloud_provider = Column(String)
    allowed_roles = Column(Text, nullable=False, default='["admin"]')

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