# app/routes/cloud_tool.py
from flask import request, Blueprint, current_app
from app.schemas.cloud_tool_schema import BatchQueryRAMUsersRequest, QueryIPInstanceInfoRequest, BatchQueryIPLocationRequest, BatchQueryIPLocationWithDetailsRequest
from app.services.cloud_tool_service import batch_query_users_by_account_ids_async, query_ip_instance_info, batch_query_ip_location_by_accounts_async, batch_query_ip_location_with_details, query_volcengine_regions
from app.utils.api_response import api_response
from app.services.auth_service import require_auth, require_role
from app.exceptions import ResourceNotFoundError, ValidationError
from app.utils.aliyun_regions import read_aliyun_regions

bp = Blueprint('cloud_tool', __name__, url_prefix='/api/cloud-tools')

@bp.route('/aliyun/regions', methods=['GET'])
def get_aliyun_regions():
    """
    获取阿里云支持的地域列表
    """
    regions_data = read_aliyun_regions(current_app)
    return api_response(data=regions_data)

@bp.route('/volcengine/regions', methods=['GET'])
@require_auth
def get_volcengine_regions():
    """
    获取火山云支持的地域列表（动态调用火山云 DescribeRegions）

    Query 参数:
        account (可选): 云账号英文名。地域为火山云全局数据，与账号无关；
                        不传则自动使用系统中第一个火山云账号的凭证。
    返回:
        data: [{'region_id': 'cn-beijing'}, ...]（按 region_id 排序，火山云无地域显示名）
    """
    account = request.args.get('account')
    regions = query_volcengine_regions(account=account)
    return api_response(data=regions)

@bp.route('/ram/users/batch', methods=['POST'])
@require_auth
@require_role(['admin','oper'])
def batch_query_ram_users():
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')

    schema = BatchQueryRAMUsersRequest(**data)
    current = request.current_user

    results = batch_query_users_by_account_ids_async(
        operator_id=current['id'],
        account_ids=schema.account_ids,
        user_names=schema.user_names
    )
    return api_response(data=results)

@bp.route('/ip/instances', methods=['POST'])
@require_auth
def query_ip_instances():
    """
    查询 IP (EIP/IPv6) 实例详细信息
    """
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')

    schema = QueryIPInstanceInfoRequest(**data)
    current = request.current_user


    result = query_ip_instance_info(
        operator_id=current['id'],
        account_id=schema.account_id,
        ip_version=schema.ip_version,
        region_id=schema.region_id,
        instance_ids=schema.instance_ids,
        ip_addresses=schema.ip_addresses
    )
    return api_response(data=result)

@bp.route('/ip/location/batch', methods=['POST'])
@require_auth
def batch_query_ip_location():
    """
    批量查询多个账号下 IP 的地理位置信息（只返回定位信息）
    用于快速定位 IP 所属账号和地域，最多支持 10 个 IP 同时查询
    返回结果中包含 InstanceId, InstanceType, InternetIp, Region 信息
    """
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')

    schema = BatchQueryIPLocationRequest(**data)
    current = request.current_user

    results = batch_query_ip_location_by_accounts_async(
        operator_id=current['id'],
        account_ids=schema.account_ids,
        ip_addresses=schema.ip_addresses
    )
    return api_response(data=results)


@bp.route('/ip/location/batch-with-details', methods=['POST'])
@require_auth
def batch_query_ip_loc_with_details():
    """
    批量查询多个账号下 IP 的地理位置并自动获取详细信息
    此接口会先定位 IP 所属账号和地域，然后自动调用详细查询接口获取完整信息
    返回结果中包含完整的 EIP/IPv6 详细信息 + 绑定实例信息
    """
    data = request.get_json()
    if not data:
        raise ValidationError('Body required')

    schema = BatchQueryIPLocationWithDetailsRequest(**data)
    current = request.current_user

    results = batch_query_ip_location_with_details(
        operator_id=current['id'],
        account_ids=schema.account_ids,
        ip_addresses=schema.ip_addresses
    )
    return api_response(data=results)