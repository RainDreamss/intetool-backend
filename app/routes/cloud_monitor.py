# app/routes/cloud_monitor.py
# 云监控（共享带宽包）接口：POST /api/cloud-monitor/bandwidth-rank 带宽排行、POST /api/cloud-monitor/packages 带宽包列表。
from flask import Blueprint, request
from app.services.cloud_monitor_service import CloudMonitorService
from app.services.auth_service import get_user_roles_from_request, require_auth
from app.schemas.cloud_monitor_schema import (
    BandwidthQueryRequest,
    BandwidthPackageListRequest,
)

bp = Blueprint('cloud_monitor', __name__, url_prefix='/api/cloud-monitor')

@bp.route('/bandwidth-rank', methods=['POST'])
@require_auth
def query_bandwidth_rank():
    request_data = request.json or {}
    query_params = BandwidthQueryRequest(**request_data)
    user_roles = get_user_roles_from_request()

    return CloudMonitorService.query_bandwidth_rank(
        account=query_params.account,
        bwp_id=query_params.id,
        direction=query_params.direction,
        query_time=query_params.get_query_time(),
        display_size=query_params.display_size,
        statistics_approach=query_params.statistics_approach,
        region_id=query_params.region_id
    )


@bp.route('/packages', methods=['POST'])
@require_auth
def list_bandwidth_packages():
    """
    获取带宽包列表（供前端/用户选择带宽包ID，无需手动输入）
    - 阿里云：需传 region_id，返回该地域下全部共享带宽包（CBWP）
    - 华为云：无需 region_id，一次性返回全部全球带宽包（GBWP）
    返回统一结构：bandwidth_spec / id / name / isp / region
    """
    request_data = request.json or {}
    query_params = BandwidthPackageListRequest(**request_data)

    return CloudMonitorService.list_bandwidth_packages(
        account=query_params.account,
        region_id=query_params.region_id
    )
