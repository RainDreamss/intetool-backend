# app/routes/smtp.py
from flask import Blueprint, request

from app.exceptions import ValidationError
from app.schemas.smtp_setting_schema import (
    SmtpSettingCreateRequest,
    SmtpSettingListQuery,
    SmtpSettingTestRequest,
    SmtpSettingUpdateRequest,
)
from app.services.auth_service import require_auth, require_role
from app.services.smtp_service import SmtpService
from app.utils.api_response import api_response, api_response_pagination
from app.utils.transaction import with_transaction

bp = Blueprint('smtp', __name__, url_prefix='/api')


def _operator_id() -> int:
    return request.current_user['id']


@bp.route('/smtp-settings', methods=['GET'])
@require_auth
@require_role(['admin'])
def list_smtp_settings():
    query = SmtpSettingListQuery(**request.args)
    settings, total = SmtpService.list_settings(
        is_active=query.is_active, page=query.page, per_page=query.per_page)
    return api_response_pagination(
        items=settings, total=total,
        page=query.page, per_page=query.per_page)


@bp.route('/smtp-settings', methods=['POST'])
@require_auth
@require_role(['admin'])
@with_transaction
def create_smtp_setting():
    data = request.get_json()
    if not data:
        raise ValidationError('请求体不能为空')
    req = SmtpSettingCreateRequest(**data)
    created = SmtpService.create_setting(_operator_id(), req)
    return api_response(data=created.model_dump(mode='json'), status=201)


@bp.route('/smtp-settings/<int:setting_id>', methods=['PUT'])
@require_auth
@require_role(['admin'])
@with_transaction
def update_smtp_setting(setting_id):
    data = request.get_json()
    if data is None:
        raise ValidationError('请求体不能为空')
    # {} 交给 schema 的「至少提供一个要修改的字段」validator
    req = SmtpSettingUpdateRequest(**data)
    updated = SmtpService.update_setting(_operator_id(), setting_id, req)
    return api_response(data=updated.model_dump(mode='json'))


@bp.route('/smtp-settings/<int:setting_id>', methods=['DELETE'])
@require_auth
@require_role(['admin'])
@with_transaction
def delete_smtp_setting(setting_id):
    SmtpService.delete_setting(_operator_id(), setting_id)
    return api_response(message="已删除")


@bp.route('/smtp-settings/<int:setting_id>/test', methods=['POST'])
@require_auth
@require_role(['admin'])
def test_smtp_setting(setting_id):
    # 无 DB 写（审计走文件日志），不需要 @with_transaction
    data = request.get_json()
    if not data:
        raise ValidationError('请求体不能为空')
    req = SmtpSettingTestRequest(**data)
    result = SmtpService.test_send(_operator_id(), setting_id, req)
    return api_response(data=result)