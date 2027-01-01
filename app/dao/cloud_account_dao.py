# app/dao/cloud_account_dao.py
from app.models.cloud_account import CloudAccount
from app import db
from app.utils.time_util import to_iso_utc
from typing import Optional, List, Dict, Tuple
import json

class CloudAccountDAO:
    @staticmethod
    def get_by_id(account_id: int) -> Optional[CloudAccount]:
        return CloudAccount.query.get(account_id)

    @staticmethod
    def get_by_en_name(en_name: str) -> Optional[CloudAccount]:
        return CloudAccount.query.filter_by(en_name=en_name).first()

    @staticmethod
    def list_accounts(
        *,
        en_name: Optional[str] = None,
        cloud_provider: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[CloudAccount], int]:
        query = CloudAccount.query
        if en_name:
            query = query.filter(CloudAccount.en_name.ilike(f"%{en_name}%"))
        if cloud_provider:
            query = query.filter_by(cloud_provider=cloud_provider)

        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items
        return items, total

    @staticmethod
    def create_account(
        cn_name: str,
        en_name: str,
        ak: str,
        sk: str,
        cloud_provider: Optional[str],
        allowed_roles: List[str]
    ) -> CloudAccount:
        account = CloudAccount(
            cn_name=cn_name,
            en_name=en_name,
            ak=ak,
            sk=sk,
            cloud_provider=cloud_provider
        )
        account.set_allowed_roles(allowed_roles)
        db.session.add(account)
        db.session.flush()
        return account

    @staticmethod
    def update_account(account_id: int, update_data: dict) -> Optional[CloudAccount]:
        account = CloudAccount.query.get(account_id)
        if not account:
            return None

        allowed_fields = {'cn_name', 'ak', 'sk', 'cloud_provider'}
        for key, value in update_data.items():
            if key in allowed_fields and value is not None:
                setattr(account, key, value)
            elif key == 'allowed_roles' and value is not None:
                account.set_allowed_roles(value)

        db.session.add(account)
        return account

    @staticmethod
    def delete_account(account_id: int) -> Optional[CloudAccount]:
        account = CloudAccount.query.get(account_id)
        if not account:
            return None
        db.session.delete(account)
        return account

    @staticmethod
    def serialize(account: CloudAccount) -> Dict:
        return {
            "id": account.id,
            "cn_name": account.cn_name,
            "en_name": account.en_name,
            "cloud_provider": account.cloud_provider,
            "allowed_roles": account.get_allowed_roles(),
            "created_at": to_iso_utc(account.created_at),
            # 不包含 ak/sk
        }