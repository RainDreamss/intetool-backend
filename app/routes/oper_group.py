# app/routes/oper_group.py
from flask import request, Blueprint
from app.schemas.oper_group_schema import (
    OperGroupCreateRequest,
    OperGroupUpdateRequest
)
from app.services.oper_group_service import OperGroupService
from app.services.auth_service import require_auth, require_role
from app.utils.api_response import api_response
from app.exceptions import ValidationError
from app.utils.transaction import with_transaction

bp = Blueprint('oper_group', __name__, url_prefix='/api')


# ================== 公开接口（只读，无需事务） ==================

@bp.route('/oper-groups', methods=['GET'])
def list_oper_groups():
    # 查询参数校验：统一抛 ValidationError，由全局 handler 渲染为 400
    # 注意：这里**不能**复用 PaginationQuery —— 本接口的参数名是 page_size，
    # 而 PaginationQuery 用的是 per_page，替换会造成接口契约变更。
    # 原实现是「自抛自捕」：try 内 raise ValueError 又被自己的 except 捕获，
    # 现拆成两条独立路径，语义更清晰。
    try:
        page = int(request.args.get('page', 1))
        per_page = min(int(request.args.get('page_size', 20)), 100)
    except (ValueError, TypeError):
        raise ValidationError('page and page_size must be positive integers')
    if page < 1 or per_page < 1:
        raise ValidationError('page and page_size must be positive integers')

    op_group = request.args.get('op_group')
    owner = request.args.get('owner')
    backup_oper = request.args.get('backup_oper')

    groups, total = OperGroupService.list_oper_groups(
        op_group=op_group,
        owner=owner,
        backup_oper=backup_oper,
        page=page,
        per_page=per_page
    )
    return api_response(data={
        'oper_groups': [g.model_dump(mode="json") for g in groups],
        'total': total,
        'page': page,
        'per_page': per_page,
        'pages': (total + per_page - 1) // per_page
    })


@bp.route('/oper-groups/<int:gid>', methods=['GET'])
def get_oper_group(gid):
    # 直接调用，若不存在会抛 ResourceNotFoundError → 全局处理为 404
    group = OperGroupService.get_by_gid(gid)
    return api_response(data=group.model_dump(mode="json"))


# ================== 受保护接口（写操作，需事务） ==================

@bp.route('/oper-groups', methods=['POST'])
@require_auth
@require_role(['user', 'oper', 'admin'])
@with_transaction
def create_oper_group():
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')

    # Pydantic 验证失败 → 抛 pydantic.ValidationError → 全局返回 400
    schema = OperGroupCreateRequest(**data)

    created = OperGroupService.create_oper_group(
        operator_id=request.current_user['id'],
        data=schema.model_dump()
    )
    return api_response(data=created.model_dump(mode="json"), status=201)


@bp.route('/oper-groups/<int:gid>', methods=['PUT'])
@require_auth
@require_role(['user', 'oper', 'admin'])
@with_transaction
def update_oper_group(gid):
    data = request.get_json()
    if not data:
        raise ValidationError('Request body is required')

    # Pydantic 验证
    schema = OperGroupUpdateRequest(**data)

    update_data = schema.model_dump(exclude_unset=True)
    if not update_data:
        raise ValidationError('No updatable fields provided')

    updated = OperGroupService.update_oper_group(
        operator_id=request.current_user['id'],
        gid=gid,
        update_data=update_data
    )
    return api_response(data=updated.model_dump(mode="json"))


@bp.route('/oper-groups/<int:gid>', methods=['DELETE'])
@require_auth
@require_role(['user', 'oper', 'admin'])
@with_transaction
def delete_oper_group(gid):
    deleted = OperGroupService.delete_by_gid(
        operator_id=request.current_user['id'],
        gid=gid
    )
    return api_response(data=deleted.model_dump(mode="json"))