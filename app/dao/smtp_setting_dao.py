# app/dao/smtp_setting_dao.py
from typing import Dict, List, Optional, Tuple

from app import db
from app.models.smtp_setting import SmtpSetting
from app.utils.time_util import to_iso_utc


class SmtpSettingDAO:
    """SMTP 发信配置 CRUD：只 add/flush，不 commit（事务边界由路由控制）。"""

    _UPDATABLE_FIELDS = {
        'name', 'host', 'port', 'security_mode', 'username',
        'password', 'from_name', 'is_active',
    }

    @staticmethod
    def create_setting(data: dict) -> Dict:
        setting = SmtpSetting(
            name=data['name'],
            host=data['host'],
            port=data.get('port', 465),
            security_mode=data.get('security_mode', 'ssl'),
            username=data['username'],
            from_name=data.get('from_name'),
            is_active=data.get('is_active', True),
            created_by=data.get('created_by'),
        )
        setting.password = data['password']  # 触发 setter 自动加密
        db.session.add(setting)
        db.session.flush()  # 获取 id
        return SmtpSettingDAO.serialize(setting)

    @staticmethod
    def update_setting(setting_id: int, data: dict) -> Optional[Dict]:
        setting = SmtpSetting.query.get(setting_id)
        if not setting:
            return None

        for key, value in data.items():
            if key not in SmtpSettingDAO._UPDATABLE_FIELDS:
                continue
            # from_name 允许显式置 None（清空显示名）；其余字段 None 视为未提供
            if value is None and key != 'from_name':
                continue
            setattr(setting, key, value)  # password 经 property setter 加密

        db.session.add(setting)
        db.session.flush()  # 触发 updated_at onupdate
        return SmtpSettingDAO.serialize(setting)

    @staticmethod
    def delete_setting(setting_id: int) -> Optional[Dict]:
        """硬删除，不 commit。"""
        setting = SmtpSetting.query.get(setting_id)
        if not setting:
            return None
        serialized = SmtpSettingDAO.serialize(setting)
        db.session.delete(setting)
        db.session.flush()
        return serialized

    @staticmethod
    def get_setting_by_id(setting_id: int) -> Optional[Dict]:
        setting = SmtpSetting.query.get(setting_id)
        return SmtpSettingDAO.serialize(setting) if setting else None

    @staticmethod
    def _get_model_by_id(setting_id: int) -> Optional[SmtpSetting]:
        return SmtpSetting.query.get(setting_id)

    @staticmethod
    def list_settings(
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20,
    ) -> Tuple[List[Dict], int]:
        query = SmtpSetting.query
        if is_active is not None:
            query = query.filter(SmtpSetting.is_active == is_active)

        total = query.count()
        items = (query.order_by(SmtpSetting.id.asc())
                 .paginate(page=page, per_page=per_page, error_out=False).items)
        return [SmtpSettingDAO.serialize(item) for item in items], total

    @staticmethod
    def get_send_setting() -> Optional[SmtpSetting]:
        """发信账号选取规则：第一条 is_active=True，按 id 升序。"""
        return (SmtpSetting.query
                .filter(SmtpSetting.is_active.is_(True))
                .order_by(SmtpSetting.id.asc())
                .first())

    @staticmethod
    def serialize(setting: SmtpSetting) -> Dict:
        """序列化输出（绝不包含 password / 密文列）。"""
        return {
            'id': setting.id,
            'name': setting.name,
            'host': setting.host,
            'port': setting.port,
            'security_mode': setting.security_mode,
            'username': setting.username,
            'from_name': setting.from_name,
            'is_active': setting.is_active,
            'created_at': to_iso_utc(setting.created_at),
            'updated_at': to_iso_utc(setting.updated_at),
        }