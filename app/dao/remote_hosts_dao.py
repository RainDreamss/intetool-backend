# app/dao/remote_hosts_dao.py
from app.utils.time_util import to_iso_utc

from app.models.remote_hosts import RemoteHost
from app import db
from typing import List, Dict, Optional, Tuple


class RemoteHostDAO:
    @staticmethod
    def list_remote_hosts(
        *,
        host: Optional[str] = None,
        username: Optional[str] = None,
        remark: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[Dict], int]:
        """
        分页查询远程主机列表（不含密码）
        """
        query = RemoteHost.query

        if host:
            query = query.filter(RemoteHost.host.ilike(f"%{host}%"))
        if username:
            query = query.filter(RemoteHost.username.ilike(f"%{username}%"))
        if remark:
            query = query.filter(RemoteHost.remark.ilike(f"%{remark}%"))

        total = query.count()
        hosts = query.paginate(page=page, per_page=per_page, error_out=False).items

        return [RemoteHostDAO._serialize_remote_host(host) for host in hosts], total

    @staticmethod
    def get_remote_host_by_id(host_id: int) -> Optional[Dict]:
        """根据 ID 获取主机信息（不含密码）"""
        host = RemoteHost.query.get(host_id)
        if not host:
            return None
        return RemoteHostDAO._serialize_remote_host(host)

    @staticmethod
    def get_remote_host_by_host_and_username(host: str, username: str) -> Optional[Dict]:
        """根据 host + username 查询（用于防重或查找）"""
        remote = RemoteHost.query.filter_by(host=host, username=username).first()
        if not remote:
            return None
        return RemoteHostDAO._serialize_remote_host(remote)

    @staticmethod
    def create_remote_host(
        host: str,
        username: str,
        password: Optional[str],
        remark: Optional[str] = None,
        port: int = 22,
        auth_type: str = 'password',
        private_key: Optional[str] = None
    ) -> Dict:
        """
        创建远程主机记录，密码 / 私钥自动加密。
        仅 add 到 session，不 commit。
        """
        remote = RemoteHost(
            host=host,
            username=username,
            port=port,
            auth_type=auth_type,
            remark=remark
        )
        if password is not None:
            remote.password = password  # 触发 setter 自动加密
        if private_key is not None:
            remote.private_key = private_key  # 触发 setter 自动加密
        db.session.add(remote)
        db.session.flush()  # 获取 ID
        return RemoteHostDAO._serialize_remote_host(remote)

    @staticmethod
    def update_remote_host(host_id: int, update_data: dict) -> Optional[Dict]:
        """
        更新远程主机信息（支持 host, username, port, auth_type, password, private_key, remark）
        密码 / 私钥若提供则自动加密。
        不 commit。
        """
        remote = RemoteHost.query.get(host_id)
        if not remote:
            return None

        allowed_fields = {'host', 'username', 'port', 'auth_type', 'remark'}
        for key, value in update_data.items():
            if key in allowed_fields and value is not None:
                setattr(remote, key, value)

        # 特殊处理 password / private_key
        if 'password' in update_data and update_data['password'] is not None:
            remote.password = update_data['password']  # 自动加密
        if 'private_key' in update_data and update_data['private_key'] is not None:
            remote.private_key = update_data['private_key']  # 自动加密

        db.session.add(remote)
        return RemoteHostDAO._serialize_remote_host(remote)

    @staticmethod
    def delete_remote_host(host_id: int) -> Optional[Dict]:
        """
        删除远程主机记录（硬删除），不 commit。
        """
        remote = RemoteHost.query.get(host_id)
        if not remote:
            return None
        db.session.delete(remote)
        return RemoteHostDAO._serialize_remote_host(remote)

    # ===== 内部方法（供 Service 层使用） =====

    @staticmethod
    def _get_remote_host_model_by_id(host_id: int) -> Optional[RemoteHost]:
        """
        内部方法：返回 ORM 对象，用于需要访问 password 或执行 SSH 的场景。
        注意：调用方必须确保在应用上下文中（因 password 解密依赖 current_app）
        """
        return RemoteHost.query.get(host_id)

    @staticmethod
    def _get_all_remote_host_models() -> List[RemoteHost]:
        """内部方法：获取所有主机 ORM 对象（谨慎使用）"""
        return RemoteHost.query.all()

    # ===== 序列化方法（对外暴露的数据，绝不含密码） =====

    @staticmethod
    def _serialize_remote_host(remote: RemoteHost) -> Dict:
        """
        序列化 RemoteHost 对象为字典（安全，不含密码）
        """
        return {
            "id": remote.id,
            "host": remote.host,
            "username": remote.username,
            "port": remote.port or 22,
            "auth_type": remote.auth_type or 'password',
            "remark": remote.remark,
            "created_at": to_iso_utc(remote.created_at),
            "updated_at": to_iso_utc(remote.updated_at),
        }