# app/services/auth_service.py
from app.services.user_service import UserService
from app.schemas.user_schema import UserResponse
from datetime import datetime, timedelta, timezone
from flask import request, g, current_app
import jwt
from functools import wraps
from app.config.permissions import PERMISSION_MAP
from app.exceptions import AuthenticationError, AuthorizationError


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        if not token:
            raise AuthenticationError(
                error_code='Missing_Token',
                message='This operation needs authorization. Please log in first.'
            )

        if token.startswith('Bearer '):
            token = token[7:]

        user_id = AuthService.verify_token(token)
        if not user_id:
            raise AuthenticationError(
                error_code='Invalid_Token',
                message='This token is invalid or expired. Please log in again.'
            )

        user_response = UserService.get_active_user_by_id(user_id)
        if not user_response:
            raise AuthorizationError(
                error_code='Account_Disabled',
                message='Your account is disabled or deleted.'
            )

        # 注入字典数据
        user_dict = user_response.model_dump(mode="json")
        request.current_user_id = user_dict['id']
        request.current_user = user_dict  # 字典，非模型
        g.user_id = user_dict['id']
        return f(*args, **kwargs)
    return decorated

# Todo：频繁读取的信息由注册g来代替注入request，让日志模块、权限模块等可以获取到，进行统一管理
# def require_auth(f):
#     @wraps(f)
#     def decorated(*args, **kwargs):
#         token = request.headers.get('Authorization')
#         if not token:
#             raise AuthenticationError(
#                 error_code='Missing_Token',
#                 message='This operation needs authorization. Please log in first.'
#             )

#         if token.startswith('Bearer '):
#             token = token[7:]

#         user_id = AuthService.verify_token(token)
#         if not user_id:
#             raise AuthenticationError(
#                 error_code='Invalid_Token',
#                 message='This token is invalid or expired. Please log in again.'
#             )

#         user_response = UserService.get_active_user_by_id(user_id)
#         if not user_response:
#             raise AuthorizationError(
#                 error_code='Account_Disabled',
#                 message='Your account is disabled or deleted.'
#             )

#         # ✅ 全部注入到 g 中
#         user_dict = user_response.model_dump(mode="json")
#         g.current_user = user_dict          # 完整用户信息
#         g.user_id = user_dict['id']         # 高频访问字段（可选冗余）
#         g.current_user_id = user_dict['id'] # 如果已有大量代码用 current_user_id，可保留

#         return f(*args, **kwargs)
#     return decorated

def require_permission():
    """
    权限装饰器：根据 request.endpoint 查 PERMISSION_MAP，
    判断当前用户角色是否有权访问。
    必须放在 @require_auth 之后使用！
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            # 防御性检查：确保已认证
            if not hasattr(request, 'current_user') or not request.current_user:
                raise AuthenticationError(
                    error_code='Unauthorized',
                    message='Authentication required'
                )

            current_role = request.current_user.get('role')
            if not current_role:
                raise AuthorizationError(
                    error_code='Invalid_User',
                    message='User role not found'
                )

            endpoint = request.endpoint
            if not endpoint:
                raise AuthorizationError(
                    error_code='Forbidden',
                    message='Unable to determine endpoint'
                )

            allowed_roles = PERMISSION_MAP.get(endpoint)
            if allowed_roles is None:
                raise AuthorizationError(
                    error_code='Permission_Not_Configured',
                    message=f'Permission not configured for endpoint: {endpoint}'
                )

            if current_role not in allowed_roles:
                raise AuthorizationError(
                    error_code='Insufficient_Permission',
                    message=f'Role "{current_role}" is not authorized to access this resource.'
                )

            return f(*args, **kwargs)
        return decorated_function
    return decorator


def require_role(allowed_roles):
    """
    角色限制装饰器，必须配合 @require_auth 使用！
    """
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            user_dict = getattr(request, 'current_user', None)
            if not user_dict:
                raise RuntimeError('@require_auth is missing on this endpoint.')

            if user_dict['role'] not in allowed_roles:
                raise AuthorizationError(
                    error_code='Insufficient_Permissions',
                    message=f'Required roles: {allowed_roles}'
                )
            return f(*args, **kwargs)
        return decorated
    return decorator


class AuthService:
    @staticmethod
    def _secret_key() -> str:
        # 运行时读 current_app.config，勿改回 import 时的类属性快照：
        # 快照会把密钥固化为首次导入时的值，与按 app 注入（pytest 多 app、密钥轮换）脱节
        return current_app.config["SECRET_KEY"]

    @classmethod
    def login(cls, username: str, password: str):
        user_obj = UserService.authenticate_user(username, password)
        if not user_obj:
            raise AuthenticationError(
                error_code='Login_Failed',
                message='Invalid credentials'
            )
        
        expire_hours = current_app.config["JWT_EXPIRE_HOURS"]
        exp = datetime.now(timezone.utc) + timedelta(hours=expire_hours)
        token = jwt.encode({
            'user_id': user_obj.id,
            'exp': exp
        }, cls._secret_key(), algorithm='HS256')

        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": expire_hours * 3600,
            "user": UserResponse.model_validate(user_obj).model_dump(mode="json")
        }

    @classmethod
    def verify_token(cls, token):
        try:
            payload = jwt.decode(token, cls._secret_key(), algorithms=['HS256'])
            return payload.get('user_id')
        except Exception:
            return None

def get_user_roles_from_request():
    if hasattr(request, 'current_user') and request.current_user:
        role = request.current_user.get('role')
        if role:
            return [str(role)]
    return ["anonymous"]