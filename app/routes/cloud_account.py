# app/routes/cloud_account.py
from flask import request, Blueprint
from app.schemas.cloud_account_schema import (
    CloudAccountCreateRequest,
    CloudAccountUpdateRequest
)
from app.schemas.common_schema import PaginationQuery
from app.services.cloud_account_service import CloudAccountService
from app.utils.api_response import api_response, api_response_pagination
from app.utils.transaction import with_transaction
from app.services.auth_service import require_auth, require_role
from app.exceptions import ValidationError

bp = Blueprint('cloud_account', __name__, url_prefix='/api/cloud-accounts')

@bp.route('', methods=['GET'])
@require_auth
def list_accounts():
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)

    en_name = request.args.get('en_name')
    cloud_provider = request.args.get('cloud_provider')

    accounts, total = CloudAccountService.list_accounts(
        en_name=en_name,
        cloud_provider=cloud_provider,
        page=pagination.page,
        per_page=pagination.per_page
    )
    return api_response_pagination(
        items=accounts,
        total=total,
        page=pagination.page,
        per_page=pagination.per_page
    )

@bp.route('/<int:account_id>', methods=['GET'])
@require_auth
@require_role(['admin', 'oper'])
def get_account(account_id):
    account = CloudAccountService.get_account_by_id(account_id)
    return api_response(data=account.model_dump(mode="json"))

@bp.route('', methods=['POST'])
@require_auth
@require_role(['admin'])
@with_transaction
def create_account():
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')
    schema = CloudAccountCreateRequest(**data)
    current = request.current_user
    account = CloudAccountService.create_account(
        operator_id=current['id'],
        request=schema
    )
    return api_response(data=account.model_dump(mode="json"), status=201)

@bp.route('/<int:account_id>', methods=['PUT'])
@require_auth
@require_role(['admin'])
@with_transaction
def update_account(account_id):
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')
    schema = CloudAccountUpdateRequest(**data)
    current = request.current_user
    account = CloudAccountService.update_account(
        operator_id=current['id'],
        account_id=account_id,
        request=schema
    )
    return api_response(data=account.model_dump(mode="json"))

@bp.route('/<int:account_id>', methods=['DELETE'])
@require_auth
@require_role(['admin'])
@with_transaction
def delete_account(account_id):
    current = request.current_user
    CloudAccountService.delete_account(
        operator_id=current['id'],
        account_id=account_id
    )
    return api_response(message="Cloud account deleted")