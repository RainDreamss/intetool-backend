# app/routes/scheduler.py
"""调度器配置接口（/api/scheduler/settings）。"""
from flask import Blueprint, request

from app.schemas.scheduler_schema import UpdateSchedulerSettingsRequest
from app.services.auth_service import require_auth, require_role
from app.services.scheduler_service import SchedulerSettingsService
from app.utils.api_response import api_response
from app.utils.transaction import with_transaction

bp = Blueprint('scheduler', __name__, url_prefix='/api')


@bp.route('/scheduler/settings', methods=['GET'])
@require_auth
@require_role(['admin', 'oper'])
def get_scheduler_settings():
    settings = SchedulerSettingsService.get_settings()
    return api_response(data=settings.model_dump(mode="json"))


@bp.route('/scheduler/settings', methods=['PUT'])
@require_auth
@require_role(['admin', 'oper'])
@with_transaction
def update_scheduler_settings():
    # 空 body / 全 null 由 Pydantic 校验拦截，统一走全局 400 + Validation_Error
    data = request.get_json(silent=True) or {}
    req = UpdateSchedulerSettingsRequest(**data)
    operator_id = getattr(request, 'current_user_id', None)
    settings = SchedulerSettingsService.update_settings(operator_id, req)
    return api_response(data=settings.model_dump(mode="json"))