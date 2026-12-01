# app/routes/remote_host.py
from flask import request, Blueprint
from app.services.remote_host_service import RemoteHostService
from app.services.auth_service import require_auth, require_role
from app.utils.api_response import api_response
from app.schemas.remote_host_schema import (
    RemoteHostCreateRequest,
    RemoteHostUpdateRequest
)
# SSH 异常（SSHAuthError / SSHConnectionError）不再在此捕获，
# 由全局 handler 统一渲染为 400 SSH_Auth_Failed / 503 Service_Unavailable
from app.exceptions import ValidationError

bp = Blueprint('remote_host', __name__, url_prefix='/api')


def _safe_int(value, default=1, min_val=1, max_val=500):
    try:
        val = int(value)
        return max(min_val, min(val, max_val))
    except (TypeError, ValueError):
        return default


# ==================== REMOTE HOST METADATA CRUD ====================

@bp.route('/remotehosts', methods=['GET'])
def list_remote_hosts():
    """分页获取远程主机列表"""
    host = request.args.get('host')
    username = request.args.get('username')
    remark = request.args.get('remark')
    page = _safe_int(request.args.get('page'), default=1)
    per_page = _safe_int(request.args.get('per_page'), default=20, max_val=100)

    hosts, total = RemoteHostService.list_remote_hosts(
        host=host,
        username=username,
        remark=remark,
        page=page,
        per_page=per_page
    )
    return api_response(data={
        "items": [h.model_dump(mode="json") for h in hosts],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page
        }
    })


@bp.route('/remotehosts/<int:host_id>', methods=['GET'])
def get_remote_host(host_id: int):
    """获取单个远程主机信息"""
    host = RemoteHostService.get_remote_host_by_id(host_id)
    return api_response(data=host.model_dump(mode="json"))


@bp.route('/remotehosts', methods=['POST'])
@require_auth
@require_role(['oper','admin'])
def create_remote_host():
    """创建远程主机记录"""
    data = request.get_json()
    if not data:
        raise ValidationError('JSON body required')

    operator_id = getattr(request, 'current_user_id', None)
    # 校验失败由全局 handler 统一渲染，此处无需 try-except
    req = RemoteHostCreateRequest(**data)

    host = RemoteHostService.create_remote_host(operator_id, req)
    return api_response(status=201, data=host.model_dump(mode="json"))
   


@bp.route('/remotehosts/<int:host_id>', methods=['PUT'])
@require_auth
@require_role(['oper','admin'])
def update_remote_host(host_id: int):
    """更新远程主机信息"""
    data = request.get_json()
    if not data:
        raise ValidationError('JSON body required')

    operator_id = getattr(request, 'current_user_id', None)
    # 校验失败由全局 handler 统一渲染，此处无需 try-except
    req = RemoteHostUpdateRequest(**data)

    host = RemoteHostService.update_remote_host(operator_id, host_id, req)
    return api_response(data=host.model_dump(mode="json"))


@bp.route('/remotehosts/<int:host_id>', methods=['DELETE'])
@require_auth
@require_role(['oper','admin'])
def delete_remote_host(host_id: int):
    """删除远程主机记录"""
    operator_id = getattr(request, 'current_user_id', None)
    host = RemoteHostService.delete_remote_host(operator_id, host_id)
    return api_response(data=host.model_dump(mode="json"))


# ==================== /etc/hosts OPERATIONS (via host_id) ====================

@bp.route('/remotehosts/read', methods=['POST'])
@require_auth
@require_role(['oper','admin'])
def read_remote_hosts():
    data = request.get_json()
    if not data or 'host_id' not in data:
        raise ValidationError('host_id is required')

    host_id = data['host_id']
    page = _safe_int(data.get('page'), default=1)
    page_size = _safe_int(data.get('page_size'), default=100, max_val=500)

    operator_id = getattr(request, 'current_user_id', None)

    result = RemoteHostService.read_hosts(
        host_id=host_id,
        page=page,
        page_size=page_size,
        operator_id=operator_id,
    )
    return api_response(data=result)

@bp.route('/remotehosts/bulk-add', methods=['POST'])
@require_auth
@require_role(['oper','admin'])
def bulk_add_remote_hosts():
    data = request.get_json()
    if not data or 'host_id' not in data or 'raw_data' not in data:
        raise ValidationError('host_id and raw_data are required')

    host_id = data['host_id']
    raw_data = data['raw_data']
    base_domain = data.get('base_domain')

    operator_id = getattr(request, 'current_user_id', None)

    results = RemoteHostService.add_hosts(
        host_id=host_id,
        raw_data=raw_data,
        base_domain=base_domain,
        operator_id=operator_id,
    )
    return api_response(
        code='success',
        message='Bulk add completed',
        data={'results': results}
    )

@bp.route('/remotehosts/bulk-delete', methods=['POST'])
@require_auth
@require_role(['oper','admin'])
def bulk_delete_remote_hosts():
    data = request.get_json()
    if not data or 'host_id' not in data or 'raw_data' not in data:
        raise ValidationError('host_id and raw_data are required')

    host_id = data['host_id']
    raw_data = data['raw_data']
    base_domain = data.get('base_domain')

    operator_id = getattr(request, 'current_user_id', None)

    results = RemoteHostService.delete_hosts(
        host_id=host_id,
        raw_data=raw_data,
        base_domain=base_domain,
        operator_id=operator_id,
    )
    return api_response(
        code='success',
        message='Bulk delete completed',
        data={'results': results}
    )


@bp.route('/remotehosts/search', methods=['POST'])
@require_auth
def search_remote_hosts():
    data = request.get_json()
    if not data or 'host_id' not in data:
        raise ValidationError('host_id is required')

    host_id = data['host_id']
    ip = data.get('ip')
    hostname = data.get('hostname')
    if not ip and not hostname:
        raise ValidationError('At least one of ip or hostname is required')

    base_domain = data.get('base_domain')
    fuzzy = bool(data.get('fuzzy', False))
    page = _safe_int(data.get('page'), default=1)
    page_size = _safe_int(data.get('page_size'), default=100, max_val=500)

    operator_id = getattr(request, 'current_user_id', None)

    result = RemoteHostService.search_hosts(
        host_id=host_id,
        ip=ip,
        hostname=hostname,
        base_domain=base_domain,
        fuzzy=fuzzy,
        page=page,
        page_size=page_size,
        operator_id=operator_id,
    )
    return api_response(code='success', data=result)

@bp.route('/remotehosts/batch-search', methods=['POST'])
@require_auth
@require_role(['oper', 'admin'])
def batch_search_remote_hosts():
    """批量搜索远程主机上的 /etc/hosts 条目"""
    data = request.get_json()
    if not data or 'host_id' not in data:
        raise ValidationError('host_id is required')

    host_id = data['host_id']

    # 获取可选参数
    ip_list = data.get('ip_list')
    hostname_list = data.get('hostname_list')
    base_domain = data.get('base_domain')
    fuzzy = bool(data.get('fuzzy', False))
    page = _safe_int(data.get('page'), default=1)
    page_size = _safe_int(data.get('page_size'), default=100, max_val=500)

    # 参数校验：至少提供 ip_list 或 hostname_list
    if not ip_list and not hostname_list:
        raise ValidationError(message="At least one of 'ip_list' or 'hostname_list' must be provided")

    operator_id = getattr(request, 'current_user_id', None)

    result = RemoteHostService.batch_search_hosts(
        host_id=host_id,
        ip_list=ip_list,
        hostname_list=hostname_list,
        base_domain=base_domain,
        fuzzy=fuzzy,
        page=page,
        page_size=page_size,
        operator_id=operator_id,
    )
    return api_response(code='success', data=result)
