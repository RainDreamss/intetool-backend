# app/routes/alarm_rule.py
"""告警规则接口（/api/alarm-rules）：同步（后台任务）、同步历史、规则查询。

事务边界说明同 cloud_resource 路由：start/cancel 的 commit 由 service 显式
控制（后台线程启动前必须先落库任务行），不用 @with_transaction。
"""
from flask import Blueprint, request

from app.exceptions import ValidationError
from app.schemas.alarm_rule_schema import (AlarmRuleListQuery,
                                           AlarmSyncListQuery,
                                           AlarmSyncStartRequest)
from app.services.alarm_rule_service import AlarmRuleService
from app.services.auth_service import require_auth, require_role
from app.utils.api_response import api_response, api_response_pagination

bp = Blueprint('alarm_rule', __name__, url_prefix='/api/alarm-rules')


@bp.route('/sync', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def start_sync():
    """发起规则+关联展开同步（后台任务，202 返回任务行，轮询 GET /syncs/<id>）。"""
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('Body required')
    req = AlarmSyncStartRequest(**data)
    current = request.current_user
    sync = AlarmRuleService.start_sync(
        account_en_name=req.account,
        operator_id=current['id'],
        page_size=req.page_size,
        sleep_seconds=req.sleep_seconds,
    )
    return api_response(status=202, data=sync.model_dump(mode="json"))


@bp.route('/syncs', methods=['GET'])
@require_auth
def list_syncs():
    query = AlarmSyncListQuery(**request.args)
    items, total = AlarmRuleService.list_syncs(
        account_en_name=query.account, page=query.page, per_page=query.per_page,
        status=query.status)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/syncs/<int:sync_id>', methods=['GET'])
@require_auth
def get_sync(sync_id):
    sync = AlarmRuleService.get_sync(sync_id)
    return api_response(data=sync.model_dump(mode="json"))


@bp.route('/syncs/<int:sync_id>/cancel', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def cancel_sync(sync_id):
    """协作式取消：任务在下一个检查点收尾（云端拉取进行中无法立即中断）。"""
    current = request.current_user
    sync = AlarmRuleService.cancel_sync(sync_id, operator_id=current['id'])
    return api_response(data=sync.model_dump(mode="json"))


@bp.route('', methods=['GET'])
@require_auth
def list_rules():
    query = AlarmRuleListQuery(**request.args)
    items, total = AlarmRuleService.list_rules(
        query.account,
        namespace=query.namespace,
        keyword=query.keyword,
        enabled=query.enabled,
        page=query.page,
        per_page=query.per_page,
    )
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)
