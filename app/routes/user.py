# app/routes/user.py
from flask import request, Blueprint
from app.schemas.user_schema import (
    UserLoginRequest,
    UserResetPasswordRequest,
    AdminCreateUserRequest,
    AdminResetPasswordRequest,
    AdminUpdateProfileRequest,
    UserUpdateProfileRequest,
)
from app.schemas.common_schema import PaginationQuery
from app.services.user_service import UserService
from app.services.auth_service import require_auth, require_role, require_permission
from app.utils.api_response import api_response, api_response_pagination
from app.utils.transaction import with_transaction
from app.exceptions import ValidationError

bp = Blueprint('user', __name__, url_prefix='/api')


# ========== 只读接口（无需事务） ==========

@bp.route('/admin/users', methods=['GET'])
@require_auth
@require_permission()
def list_users():
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)

    ### TODO: 这里可以用一个 ListUsersRequest(PaginationQuery) 来统一验证参数，甚至把 username/usernick/role/is_active也放里面统一验证 ###
    username = request.args.get('username')
    usernick = request.args.get('usernick')
    role = request.args.get('role')
    is_active = request.args.get('is_active')

    if is_active is not None:
        if is_active.lower() in ('true', '1'):
            is_active = True
        elif is_active.lower() in ('false', '0'):
            is_active = False
        else:
            raise ValidationError('is_active must be true/false or 1/0')
    #################################################################################################################################

    users, total = UserService.list_users(
        username=username,
        usernick=usernick,
        role=role,
        is_active=is_active,
        page=pagination.page,
        per_page=pagination.per_page
    )
    return api_response_pagination(items=users, total=total, page=pagination.page, per_page=pagination.per_page)


@bp.route('/me', methods=['GET'])
@require_auth
def get_current_user():
    user_id = request.current_user['id']
    user = UserService.get_user_by_id(user_id)  # 若不存在 → 抛 ResourceNotFoundError → 全局返回 404
    return api_response(data=user.model_dump(mode="json"))


@bp.route('/users/<int:user_id>', methods=['GET'])
@require_auth
def get_user_by_id(user_id):
    user = UserService.get_user_by_id(user_id)  # 同上
    return api_response(data=user.model_dump(mode="json"))


# ========== 写操作接口（需事务） ==========

@bp.route('/me', methods=['PUT'])
@require_auth
@with_transaction
def update_self():
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')
    schema = UserUpdateProfileRequest(**data)  # 验证失败 → 全局返回 400
    updated = UserService.update_own_profile(
        user_id=request.current_user['id'],
        request=schema
    )
    return api_response(data=updated.model_dump(mode="json"))


@bp.route('/me/password', methods=['PUT'])
@require_auth
@with_transaction
def change_own_password():
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')
    schema = UserResetPasswordRequest(**data)
    updated = UserService.change_own_password(
        user_id=request.current_user['id'],
        request=schema
    )
    return api_response(data=updated.model_dump(mode="json"))


@bp.route('/admin/users', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def admin_create_user():
    # 事务边界由 UserService 显式控制：先 commit 用户行，再 best-effort 发凭据邮件
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')
    schema = AdminCreateUserRequest(**data)
    current_user = request.current_user
    created, note = UserService.create_user(
        operator_id=current_user['id'],
        user_in=schema
    )
    data = created.model_dump(mode="json")
    if note is not None:
        data['email_notification'] = note
    return api_response(data=data, status=201)


@bp.route('/admin/users/<int:user_id>', methods=['PUT'])
@require_auth
@require_role(['admin'])
@with_transaction
def admin_update_user(user_id):
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')
    schema = AdminUpdateProfileRequest(**data)
    current_user = request.current_user
    updated = UserService.admin_update_user_profile(
        operator_id=current_user['id'],
        user_id=user_id,
        request=schema
    )
    return api_response(data=updated.model_dump(mode="json"))  # 若用户不存在 → 抛异常 → 全局 404


@bp.route('/admin/users/<int:user_id>/password', methods=['PUT'])
@require_auth
@require_role(['admin'])
def admin_reset_password(user_id):
    # 事务边界由 UserService 显式控制：先 commit 新密码，再 best-effort 发凭据邮件
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')
    schema = AdminResetPasswordRequest(**data)
    current_user = request.current_user
    updated, note = UserService.admin_reset_password(
        operator_id=current_user['id'],
        user_id=user_id,
        new_password=schema.new_password,
        notify_email=schema.notify_email
    )
    data = updated.model_dump(mode="json")
    if note is not None:
        data['email_notification'] = note
    return api_response(data=data)


@bp.route('/admin/users/<int:user_id>', methods=['DELETE'])
@require_auth
@require_role(['admin'])
@with_transaction
def admin_permanent_delete(user_id):
    current_user = request.current_user
    deleted = UserService.delete_user(
        operator_id=current_user['id'],
        user_id=user_id
    )
    return api_response(message='User permanently deleted')