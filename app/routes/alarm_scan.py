# app/routes/alarm_scan.py
"""告警扫描接口：/api/scans（扫描任务与结果）、/api/scan-profiles（过滤配置
CRUD）、/api/alarm-ns-type-map（Namespace↔资源类型映射元数据管理）。

单蓝图挂三组前缀（url_prefix='/api'，沿用 user.py 先例）。
事务边界说明同 cloud_resource 路由：start/cancel 的 commit 由 service 显式
控制（后台线程启动前必须先落库任务行）。
"""
from flask import Blueprint, request, send_file

from app.exceptions import ValidationError
from app.schemas.alarm_scan_schema import (FindingListQuery,
                                           NsTypeMapCreateRequest,
                                           NsTypeMapUpdateRequest, ScanExportQuery,
                                           ScanListQuery, ScanProfileListQuery,
                                           ScanProfileCreateRequest,
                                           ScanProfileResolveQuery,
                                           ScanProfileUpdateRequest,
                                           ScanScheduleCreateRequest,
                                           ScanScheduleListQuery,
                                           ScanScheduleUpdateRequest,
                                           ScanShieldCreateRequest,
                                           ScanShieldListQuery,
                                           ScanShieldUpdateRequest,
                                           ScanStartRequest)
from app.services.alarm_scan_service import (AlarmScanService,
                                             ScanShieldService)
from app.services.auth_service import require_auth, require_role
from app.utils.api_response import api_response, api_response_pagination
from app.utils.transaction import with_transaction

bp = Blueprint('alarm_scan', __name__, url_prefix='/api')


# ---------------------------------------------------------------------------
# 扫描任务与结果
# ---------------------------------------------------------------------------

@bp.route('/scans', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def start_scan():
    """发起扫描（后台任务，202 返回任务行；前置：账号已有可用的资产与规则同步）。"""
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = ScanStartRequest(**data)
    current = request.current_user
    scan = AlarmScanService.start_scan(
        account_en_name=req.account,
        operator_id=current['id'],
        profile_id=req.profile_id,
        scope=req.scope,
    )
    return api_response(status=202, data=scan.model_dump(mode="json"))


@bp.route('/scans', methods=['GET'])
@require_auth
def list_scans():
    query = ScanListQuery(**request.args)
    items, total = AlarmScanService.list_scans(
        account_en_name=query.account, page=query.page, per_page=query.per_page,
        status=query.status)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/scans/<int:scan_id>', methods=['GET'])
@require_auth
def get_scan(scan_id):
    scan = AlarmScanService.get_scan(scan_id)
    return api_response(data=scan.model_dump(mode="json"))


@bp.route('/scans/<int:scan_id>/cancel', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def cancel_scan(scan_id):
    current = request.current_user
    scan = AlarmScanService.cancel_scan(scan_id, operator_id=current['id'])
    return api_response(data=scan.model_dump(mode="json"))


@bp.route('/scans/<int:scan_id>/findings', methods=['GET'])
@require_auth
def list_findings(scan_id):
    query = FindingListQuery(**request.args)
    items, total = AlarmScanService.list_findings(
        scan_id,
        finding_type=query.finding_type,
        resource_type=query.resource_type,
        region=query.region,
        keyword=query.keyword,
        dispositions=query.disposition,
        page=query.page,
        per_page=query.per_page,
    )
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/scans/<int:scan_id>/export', methods=['GET'])
@require_auth
def export_scan(scan_id):
    """导出扫描结果 Excel（文件下载流，不走 JSON 响应外壳）。

    内存直出无落盘临时文件；文件名 {账号}_{日期}_未配告警资源.xlsx（沿老脚本约定）。
    """
    query = ScanExportQuery(**request.args)
    current = request.current_user
    buffer, filename = AlarmScanService.export_findings(
        scan_id, finding_type=query.finding_type, operator_id=current['id'],
        dispositions=query.disposition)
    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


# ---------------------------------------------------------------------------
# 扫描 profile
# ---------------------------------------------------------------------------

@bp.route('/scan-profiles', methods=['GET'])
@require_auth
def list_profiles():
    query = ScanProfileListQuery(**request.args)
    items, total = AlarmScanService.list_profiles(
        provider=query.provider, account_en_name=query.account,
        page=query.page, per_page=query.per_page)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/scan-profiles/resolve', methods=['GET'])
@require_auth
def resolve_profile():
    """账号当前实际生效的 profile 及来源（只读，同自动解析链）。"""
    query = ScanProfileResolveQuery(**request.args)
    result = AlarmScanService.resolve_profile_for_account(query.account)
    return api_response(data=result.model_dump(mode="json"))


@bp.route('/scan-profiles', methods=['POST'])
@require_auth
@require_role(['admin'])
def create_profile():
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = ScanProfileCreateRequest(**data)
    current = request.current_user
    profile = AlarmScanService.create_profile(req, operator_id=current['id'])
    return api_response(status=201, data=profile.model_dump(mode="json"))


@bp.route('/scan-profiles/<int:profile_id>', methods=['PUT'])
@require_auth
@require_role(['admin'])
def update_profile(profile_id):
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = ScanProfileUpdateRequest(**data)
    current = request.current_user
    profile = AlarmScanService.update_profile(profile_id, req, operator_id=current['id'])
    return api_response(data=profile.model_dump(mode="json"))


@bp.route('/scan-profiles/<int:profile_id>', methods=['DELETE'])
@require_auth
@require_role(['admin'])
def delete_profile(profile_id):
    current = request.current_user
    AlarmScanService.delete_profile(profile_id, operator_id=current['id'])
    return api_response(message="已删除")


# ---------------------------------------------------------------------------
# Namespace↔资源类型映射元数据
# ---------------------------------------------------------------------------

@bp.route('/alarm-ns-type-map', methods=['GET'])
@require_auth
def list_ns_maps():
    provider = request.args.get('provider')
    items = AlarmScanService.list_ns_maps(provider)
    return api_response(data={"items": [m.model_dump(mode="json") for m in items]})


@bp.route('/alarm-ns-type-map', methods=['POST'])
@require_auth
@require_role(['admin'])
def create_ns_map():
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = NsTypeMapCreateRequest(**data)
    current = request.current_user
    entry = AlarmScanService.create_ns_map(req, operator_id=current['id'])
    return api_response(status=201, data=entry.model_dump(mode="json"))


@bp.route('/alarm-ns-type-map/<int:map_id>', methods=['PUT'])
@require_auth
@require_role(['admin'])
def update_ns_map(map_id):
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = NsTypeMapUpdateRequest(**data)
    current = request.current_user
    entry = AlarmScanService.update_ns_map(map_id, req, operator_id=current['id'])
    return api_response(data=entry.model_dump(mode="json"))


@bp.route('/alarm-ns-type-map/<int:map_id>', methods=['DELETE'])
@require_auth
@require_role(['admin'])
def delete_ns_map(map_id):
    current = request.current_user
    AlarmScanService.delete_ns_map(map_id, operator_id=current['id'])
    return api_response(message="已删除")


# ---------------------------------------------------------------------------
# 定时扫描计划（调度器 tick 到点触发，见 app/utils/scheduler.py）
# ---------------------------------------------------------------------------

@bp.route('/scan-schedules', methods=['GET'])
@require_auth
def list_scan_schedules():
    query = ScanScheduleListQuery(**request.args)
    items, total = AlarmScanService.list_schedules(
        account_en_name=query.account, page=query.page, per_page=query.per_page)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/scan-schedules/<int:schedule_id>', methods=['GET'])
@require_auth
def get_scan_schedule(schedule_id):
    schedule = AlarmScanService.get_schedule(schedule_id)
    return api_response(data=schedule.model_dump(mode="json"))


@bp.route('/scan-schedules', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
def create_scan_schedule():
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = ScanScheduleCreateRequest(**data)
    current = request.current_user
    schedule = AlarmScanService.create_schedule(req, operator_id=current['id'])
    return api_response(status=201, data=schedule.model_dump(mode="json"))


@bp.route('/scan-schedules/<int:schedule_id>', methods=['PUT'])
@require_auth
@require_role(['admin', 'oper'])
def update_scan_schedule(schedule_id):
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体必须为 JSON')
    req = ScanScheduleUpdateRequest(**data)
    current = request.current_user
    schedule = AlarmScanService.update_schedule(
        schedule_id, req, operator_id=current['id'])
    return api_response(data=schedule.model_dump(mode="json"))


@bp.route('/scan-schedules/<int:schedule_id>', methods=['DELETE'])
@require_auth
@require_role(['admin', 'oper'])
def delete_scan_schedule(schedule_id):
    current = request.current_user
    AlarmScanService.delete_schedule(schedule_id, operator_id=current['id'])
    return api_response(message="已删除")


# ---------------------------------------------------------------------------
# 扫描屏蔽（处置闭环）：真豁免监控的资源按 (账号, 资源 ID) 入屏蔽表
# ---------------------------------------------------------------------------

@bp.route('/scan-shields', methods=['GET'])
@require_auth
def list_scan_shields():
    query = ScanShieldListQuery(**request.args)
    items, total = ScanShieldService.list_shields(
        account_en_name=query.account_en_name, status=query.status,
        page=query.page, per_page=query.per_page,
        resource_id=query.resource_id)
    return api_response_pagination(items=items, total=total,
                                   page=query.page, per_page=query.per_page)


@bp.route('/scan-shields', methods=['POST'])
@require_auth
@require_role(['admin', 'oper'])
@with_transaction
def create_scan_shield():
    """创建屏蔽（upsert：同账号+资源已有行时复活并覆盖字段）。"""
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体不能为空')
    req = ScanShieldCreateRequest(**data)
    current = request.current_user
    shield = ScanShieldService.create_shield(req, operator_id=current['id'])
    return api_response(status=201, data=shield.model_dump(mode="json"))


@bp.route('/scan-shields/<int:shield_id>', methods=['PUT'])
@require_auth
@require_role(['admin', 'oper'])
@with_transaction
def update_scan_shield(shield_id):
    data = request.get_json(silent=True)
    if not data:
        raise ValidationError('请求体不能为空')
    req = ScanShieldUpdateRequest(**data)
    current = request.current_user
    shield = ScanShieldService.update_shield(
        shield_id, req, operator_id=current['id'])
    return api_response(data=shield.model_dump(mode="json"))


@bp.route('/scan-shields/<int:shield_id>', methods=['DELETE'])
@require_auth
@require_role(['admin', 'oper'])
@with_transaction
def revoke_scan_shield(shield_id):
    """软删：置 revoked 保留行（已 revoked 幂等成功）。"""
    current = request.current_user
    ScanShieldService.revoke_shield(shield_id, operator_id=current['id'])
    return api_response(message="已解除")
