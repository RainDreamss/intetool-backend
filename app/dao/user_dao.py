# app/dao/user_dao.py
from datetime import datetime, timezone

from app.utils.time_util import to_iso_utc, to_naive_utc
from app.models.user import User
from app import db
from typing import List, Dict, Optional, Tuple


class UserDAO:
    @staticmethod
    def list_users(
        *,
        username: Optional[str] = None,
        usernick: Optional[str] = None,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[Dict], int]:
        """
        返回 (用户字典列表, 总数)
        只读操作，无需事务控制
        """
        query = User.query

        if username:
            query = query.filter(User.username.ilike(f"%{username}%"))
        if usernick:
            query = query.filter(User.usernick.ilike(f"%{usernick}%"))
        if role:
            query = query.filter(User.role == role)
        if is_active is not None:
            query = query.filter(User.is_active == is_active)

        total = query.count()
        users = query.paginate(page=page, per_page=per_page, error_out=False).items

        return [UserDAO._serialize_user(user) for user in users], total

    @staticmethod
    def get_user_by_username(username: str) -> Optional[Dict]:
        user = User.query.filter_by(username=username).first()
        if not user:
            return None
        return UserDAO._serialize_user(user)

    @staticmethod
    def get_user_by_id(user_id: int) -> Optional[Dict]:
        user = User.query.get(user_id)
        if not user:
            return None
        return UserDAO._serialize_user(user)

    @staticmethod
    def create_user(
        username: str,
        usernick: str,
        password: str,
        role: str,
        email: Optional[str] = None,
        descript: Optional[str] = None
    ) -> Dict:
        """
        创建用户，仅添加到 session，不 commit。
        调用方需处理 commit/rollback。
        """
        user = User(
            username=username,
            usernick=usernick,
            email=email,
            descript=descript,
            role=role,
            is_active=True 
        )
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        return UserDAO._serialize_user(user)

    @staticmethod
    def update_user(user_id: int, update_data: dict) -> Optional[Dict]:
        """
        更新用户字段（白名单控制），不 commit。
        :return: 更新后的用户 dict，或 None（用户不存在）
        """
        user = User.query.get(user_id)
        if not user:
            return None

        allowed_fields = {'usernick', 'role', 'email', 'descript', 'is_active'}
        for key, value in update_data.items():
            if key in allowed_fields and value is not None:
                setattr(user, key, value)

        db.session.add(user)  # 显式 add（虽然通常不需要，但更安全）
        return UserDAO._serialize_user(user)

    @staticmethod
    def delete_user(user_id: int) -> Optional[Dict]:
        """
        删除用户（软删除？硬删除？此处为硬删除），不 commit。
        """
        user = User.query.get(user_id)
        if not user:
            return None
        db.session.delete(user)
        # 不 commit！
        return UserDAO._serialize_user(user)

    @staticmethod
    def update_password(user_id: int, new_password: str) -> bool:
        """
        更新用户密码，不返回序列化数据（因可能敏感），仅标记成功/失败。
        不 commit。
        :return: True if user exists and password set, else False
        """
        user = User.query.get(user_id)
        if not user:
            return False
        user.set_password(new_password)
        db.session.add(user)
        return True

    # ===== 内部辅助方法（供 Service/Auth 使用） =====

    @staticmethod
    def _get_user_model_by_username(username: str):
        """内部方法：返回 ORM 对象，仅用于 AuthService 验证密码"""
        return User.query.filter_by(username=username).first()

    @staticmethod
    def _get_user_model_by_id(user_id: int):
        """内部方法：根据 ID 返回 User ORM 对象，用于需要调用模型方法的场景"""
        return User.query.get(user_id)

    @staticmethod
    def touch_last_login(user_id: int) -> None:
        """登录成功后更新最后登录时间（naive UTC）。只 add/flush，commit 由调用方控制。"""
        user = User.query.get(user_id)
        if user:
            user.last_login_at = to_naive_utc(datetime.now(timezone.utc))
            db.session.add(user)
            db.session.flush()

    @staticmethod
    def _serialize_user(user) -> Dict:
        """统一序列化用户对象为 dict（不含敏感字段）"""
        return {
            "id": user.id,
            "username": user.username,
            "usernick": user.usernick,
            "role": user.role,
            "email": user.email,
            "descript": user.descript,
            "is_active": user.is_active,
            "created_at": to_iso_utc(user.created_at),
            "updated_at": to_iso_utc(user.updated_at),
            "last_login_at": to_iso_utc(user.last_login_at),
        }
    

# 学习示例
# dao/user_dao.py
# class UserDAO:
#     @staticmethod
#     def search_users(
#         role: Optional[str] = None,
#         min_id: Optional[int] = None,
#         page: int = 1,
#         per_page: int = 20,
#         order_by: str = "id"
#     ) -> Tuple[List[User], int]:  # 返回 (对象列表, 总数)
#         query = User.query
#         if role:
#             query = query.filter(User.role == role)
#         if min_id:
#             query = query.filter(User.id >= min_id)
        
#         total = query.count()
#         users = query.order_by(getattr(User, order_by)).offset((page-1)*per_page).limit(per_page).all()
#         return users, total  # 返回 ORM 对象列表 + 总数
#  这里 DAO 封装了分页、过滤、排序逻辑，Service 只需调用，无需写 SQL/Query。
# DAO：负责“怎么查”，返回原始数据（ORM 或 dict）；
# Service：负责“查什么 + 业务规则”，调用 DAO，再用 Pydantic 格式化；
# Pydantic：只做 校验 + 序列化，不碰数据库。