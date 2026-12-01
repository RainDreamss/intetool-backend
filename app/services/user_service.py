# app/services/user_service.py
from typing import Optional
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.dao.user_dao import UserDAO
from app.schemas.user_schema import (
    AdminCreateUserRequest,
    UserUpdateProfileRequest,
    UserResetPasswordRequest,
    AdminResetPasswordRequest,
    AdminUpdateProfileRequest,
    UserResponse
)
from app.utils.audit_logger import log_user_action
from app.exceptions import ConflictError, ResourceNotFoundError


class UserService:
    @staticmethod
    def authenticate_user(username: str, password: str):
        user_obj = UserDAO._get_user_model_by_username(username)
        if not user_obj or not user_obj.is_active or not user_obj.verify_password(password):
            return None
        return UserResponse(**UserDAO._serialize_user(user_obj))

    @staticmethod
    def get_active_user_by_id(user_id: int):
        user_obj = UserDAO._get_user_model_by_id(user_id)
        if user_obj and user_obj.is_active:
            return UserResponse(**UserDAO._serialize_user(user_obj))
        return None

    @staticmethod
    def list_users(username=None, usernick=None, role=None, is_active=None, page=1, per_page=20):
        user_dicts, total = UserDAO.list_users(
            username=username,
            usernick=usernick,
            role=role,
            is_active=is_active,
            page=page,
            per_page=per_page
        )
        users = [UserResponse(**d) for d in user_dicts]
        return users, total

    # ===== 带审计的操作 =====

    @staticmethod
    def create_user(
        operator_id: int,
        user_in: AdminCreateUserRequest
    ) -> UserResponse:
        """管理员创建用户 —— 依赖 DB 唯一约束，不提前查重"""
        try:
            user_dict = UserDAO.create_user(
                username=user_in.username,
                usernick=user_in.usernick,
                password=user_in.password,
                role=user_in.role,
                email=user_in.email,
                descript=user_in.descript
            )
        except IntegrityError:
            log_user_action(
                action='admin_create_user',
                operator_id=operator_id,
                status='failed',
                error='Username or email already exists'
            )
            raise ConflictError("Username or email already exists")
        except SQLAlchemyError as e:
            log_user_action(
                action='admin_create_user',
                operator_id=operator_id,
                status='failed',
                error=f'Database error: {str(e)}'
            )
            raise

        log_user_action(
            action='admin_create_user',
            operator_id=operator_id,
            target_type='user',
            target_id=user_dict['id'],
        )
        print(user_dict)
        return UserResponse(**user_dict)

    @staticmethod
    def get_user_by_id(user_id: int) -> Optional[UserResponse]:
        user_dict = UserDAO.get_user_by_id(user_id)
        if not user_dict:
            raise ResourceNotFoundError("User", user_id)
        return UserResponse(**user_dict)

    @staticmethod
    def get_user_by_username(username: str) -> Optional[UserResponse]:
        user_dict = UserDAO.get_user_by_username(username)
        if not user_dict:
            raise ResourceNotFoundError("User", username)
        return UserResponse(**user_dict)

    @staticmethod
    def delete_user(
        operator_id: int,
        user_id: int
    ) -> Optional[UserResponse]:
        try:
            user_dict = UserDAO.delete_user(user_id)
        except SQLAlchemyError as e:
            log_user_action(
                action='admin_delete_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        if not user_dict:
            log_user_action(
                action='admin_delete_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='User not found or already deleted'
            )
            raise ResourceNotFoundError("User", user_id)

        log_user_action(
            action='admin_delete_user',
            operator_id=operator_id,
            target_type='user',
            target_id=user_id,
        )
        return UserResponse(**user_dict)

    @staticmethod
    def change_own_password(
        user_id: int,
        request: UserResetPasswordRequest
    ) -> UserResponse:
        user_obj = UserDAO._get_user_model_by_id(user_id)
        if not user_obj:
            log_user_action(
                action='change_own_password',
                operator_id=user_id,
                status='failed',
                error='User not found'
            )
            raise ResourceNotFoundError("User", user_id)

        if not user_obj.verify_password(request.old_password):
            log_user_action(
                action='change_own_password',
                operator_id=user_id,
                status='failed',
                error='Old password incorrect'
            )
            raise ConflictError("Old password is incorrect")

        if not (8 <= len(request.new_password) <= 128):
            log_user_action(
                action='change_own_password',
                operator_id=user_id,
                status='failed',
                error='New password length invalid'
            )
            raise ConflictError("New password length must be between 8 and 128 characters")

        try:
            UserDAO.update_password(user_id, request.new_password)
        except IntegrityError:
            log_user_action(
                action='change_own_password',
                operator_id=user_id,
                status='failed',
                error='Database integrity error during password update'
            )
            raise ConflictError("Operation failed due to data conflict")
        except SQLAlchemyError as e:
            log_user_action(
                action='change_own_password',
                operator_id=user_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='change_own_password',
            operator_id=user_id,
        )
        return UserResponse(**UserDAO._serialize_user(user_obj))

    @staticmethod
    def admin_reset_password(
        operator_id: int,
        user_id: int,
        new_password: str
    ) -> UserResponse:
        if not new_password:
            log_user_action(
                action='admin_reset_password',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='New password is empty'
            )
            raise ConflictError("New password is required")

        user_obj = UserDAO._get_user_model_by_id(user_id)
        if not user_obj:
            log_user_action(
                action='admin_reset_password',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='Target user not found'
            )
            raise ResourceNotFoundError("User", user_id)

        try:
            UserDAO.update_password(user_id, new_password)
        except IntegrityError:
            log_user_action(
                action='admin_reset_password',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='Password reset caused integrity conflict'
            )
            raise ConflictError("Operation failed due to data conflict")
        except SQLAlchemyError as e:
            log_user_action(
                action='admin_reset_password',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='admin_reset_password',
            operator_id=operator_id,
            target_type='user',
            target_id=user_id,
        )
        return UserResponse(**UserDAO._serialize_user(user_obj))

    @staticmethod
    def update_own_profile(
        user_id: int,
        request: UserUpdateProfileRequest
    ) -> UserResponse:
        user_obj = UserDAO._get_user_model_by_id(user_id)
        if not user_obj:
            log_user_action(
                action='update_own_profile',
                operator_id=user_id,
                status='failed',
                error='User not found'
            )
            raise ResourceNotFoundError("User", user_id)

        update_data = request.model_dump(exclude_unset=True)
        if not update_data:
            log_user_action(
                action='update_own_profile',
                operator_id=user_id,
                details={'updated_fields': []}
            )
            return UserResponse(**UserDAO._serialize_user(user_obj))

        try:
            user_dict = UserDAO.update_user(user_id, update_data)
        except IntegrityError:
            log_user_action(
                action='update_own_profile',
                operator_id=user_id,
                status='failed',
                error='Update caused uniqueness conflict (e.g., duplicate email)'
            )
            raise ConflictError("Profile update conflicts with existing data")
        except SQLAlchemyError as e:
            log_user_action(
                action='update_own_profile',
                operator_id=user_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        if not user_dict:
            log_user_action(
                action='update_own_profile',
                operator_id=user_id,
                status='failed',
                error='Update failed (user may have been deleted)'
            )
            raise ResourceNotFoundError("User", user_id)

        log_user_action(
            action='update_own_profile',
            operator_id=user_id,
            details={'updated_fields': list(update_data.keys())}
        )
        return UserResponse(**user_dict)

    @staticmethod
    def admin_update_user_profile(
        operator_id: int,
        user_id: int,
        request: AdminUpdateProfileRequest
    ) -> UserResponse:
        user_obj = UserDAO._get_user_model_by_id(user_id)
        if not user_obj:
            log_user_action(
                action='admin_update_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='Target user not found'
            )
            raise ResourceNotFoundError("User", user_id)

        update_data = request.model_dump(exclude_unset=True)
        clean_data = {k: v for k, v in update_data.items() if v is not None}

        if not clean_data:
            log_user_action(
                action='admin_update_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                details={'updated_fields': []}
            )
            return UserResponse(**UserDAO._serialize_user(user_obj))

        try:
            user_dict = UserDAO.update_user(user_id, clean_data)
        except IntegrityError:
            log_user_action(
                action='admin_update_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='Update caused uniqueness conflict'
            )
            raise ConflictError("User profile update conflicts with existing data")
        except SQLAlchemyError as e:
            log_user_action(
                action='admin_update_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        if not user_dict:
            log_user_action(
                action='admin_update_user',
                operator_id=operator_id,
                target_type='user',
                target_id=user_id,
                status='failed',
                error='Update failed'
            )
            raise ResourceNotFoundError("User", user_id)

        log_user_action(
            action='admin_update_user',
            operator_id=operator_id,
            target_type='user',
            target_id=user_id,
            details={'updated_fields': list(clean_data.keys())}
        )
        return UserResponse(**user_dict)