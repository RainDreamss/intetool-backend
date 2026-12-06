# app/routes/cloud_resource.py
"""云资产清单接口（/api/resources）：刷新同步（后台任务）、同步历史、概览、资产分页。

写接口的事务边界说明：start/cancel 未用 @with_transaction——start_sync 必须先
commit 任务行再启动后台线程（线程独立 session 看不到未提交数据），事务由
service 内显式控制，属「写接口一律 @with_transaction」的既定例外
（见 backup/plan/alarm_scan_implementation.md 1.2 节）。
"""
from flask import Blueprint, request

from app.exceptions import ValidationError
from app.schemas.cloud_resource_schema import (ResourceListQuery,
                                               ResourceSyncStartRequest,
                                               SummaryQuery, SyncListQuery)
from app.services.auth_service import require_auth, require_role
from app.services.cloud_resource_service import CloudResourceService
from app.utils.api_response import api_response, api_response_pagination

bp = Blueprint('cloud_resource', __name__, url_prefix='/api/resources')

# 多值筛选参数（IN 语义，重复同名参数取全量；逗号分隔由 schema validator 拆分）
_MULTI_VALUE_KEYS = ('resource_type', 'region')


def _query_args(args):
    """MultiDict → dict：多值键用 getlist 保留全部同名参数，其余取单值。

    `**request.args` 直接展开只会拿到每个键的首值，多值筛选必须显式提取。
    """
    flat = args.to_dict()
    for key in _MULTI_VALUE_KEYS:
        values = args.getlist(key)
        if values:
            flat[key] = values
    return flat


@bp.route('/sync', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def start_sync():
    """发起资产刷新（后台任务，立即返回任务行，前端轮询 GET /syncs/<id>）。"""
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('Body required')
    req = ResourceSyncStartRequest(**data)
    current = request.current_user
    sync = CloudResourceService.start_sync(
        account_en_name=req.account,
        operator_id=current['id'],
        page_size=req.page_size,
        sleep_seconds=req.sleep_seconds,
    )
    return api_response(status=202, data=sync.model_dump(mode="json"))


@bp.route('/syncs', methods=['GET'])
@require_auth
def list_syncs():
    query = SyncListQuery(**request.args)
    items, total = CloudResourceService.list_syncs(
        account_en_name=query.account, page=query.page, per_page=query.per_page)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/syncs/<int:sync_id>', methods=['GET'])
@require_auth
def get_sync(sync_id):
    sync = CloudResourceService.get_sync(sync_id)
    return api_response(data=sync.model_dump(mode="json"))


@bp.route('/syncs/<int:sync_id>/cancel', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def cancel_sync(sync_id):
    """协作式取消：任务在下一个检查点收尾（云端拉取进行中无法立即中断）。"""
    current = request.current_user
    sync = CloudResourceService.cancel_sync(sync_id, operator_id=current['id'])
    return api_response(data=sync.model_dump(mode="json"))


@bp.route('/summary', methods=['GET'])
@require_auth
def get_summary():
    query = SummaryQuery(**_query_args(request.args))
    summary = CloudResourceService.get_summary(
        query.account,
        resource_types=query.resource_type,
        regions=query.region,
        keyword=query.keyword,
        status=query.status,
    )
    return api_response(data=summary.model_dump(mode="json"))


@bp.route('', methods=['GET'])
@require_auth
def list_resources():
    query = ResourceListQuery(**_query_args(request.args))
    items, total = CloudResourceService.list_resources(
        query.account,
        resource_types=query.resource_type,
        regions=query.region,
        keyword=query.keyword,
        status=query.status,
        page=query.page,
        per_page=query.per_page,
    )
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)
