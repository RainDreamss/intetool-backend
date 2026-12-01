# app/routes/op_system.py
from flask import Blueprint, request
from app.utils.api_response import api_response, api_response_pagination
from app.services.auth_service import require_auth, require_role
from app.services.op_system_service import OPSystemService
from app.schemas.op_system_schema import SearchHostsByNamesRequest, SearchHostsByPublicIPsRequest, SearchHostsBySeriesRequest, SearchHostsByIPv6Request, SearchHostsByDescRequest, SearchHostsByNodeRequest, PingHostsRequest, DnsCheckRequest
from app.exceptions import ValidationError

bp = Blueprint('op_system', __name__, url_prefix='/api/op-system')

@bp.route('/hosts/by-names', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])  # 按需添加权限控制
def search_hosts_by_names():
    """
    批量查询主机信息（通过主机名）
    Request JSON: { "hostnames": ["pub5", "tj3"] }
    Response: 返回匹配的主机信息列表（按输入顺序）
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsByNamesRequest(**data)

    # 调用 Service 层方法
    results = OPSystemService.search_hosts_by_names(req)

    # 返回标准化响应
    return api_response(data=[r.model_dump(mode="json") for r in results])

@bp.route('/hosts/by-public-ips', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def search_hosts_by_public_ips():
    """
    批量查询主机信息（通过公网IP）
    Request JSON: { "public_ips": ["1.2.3.4", "5.6.7.8"] }
    Response: 返回匹配的主机信息列表（一个IP可能匹配多台主机）
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsByPublicIPsRequest(**data)

    # 调用 Service 层方法
    results = OPSystemService.search_hosts_by_public_ips(req)

    # 返回标准化响应
    return api_response(data=[r.model_dump(mode="json") for r in results])

@bp.route('/hosts/by-series', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def search_hosts_by_series():
    """
    批量查询主机信息（通过设备序列号/编号）
    Request JSON: { "series_list": ["SN2023001", "SN2023002"] }
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsBySeriesRequest(**data)

    # 调用 Service 层方法
    results = OPSystemService.search_hosts_by_series(req)

    # 返回标准化响应
    return api_response(data=[r.model_dump(mode="json") for r in results])


@bp.route('/hosts/by-ipv6', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def search_hosts_by_ipv6():
    """
    批量查询主机信息（通过 IPv6 地址）
    在 Fwide_ip 和 Fdesc 字段中模糊匹配
    Request JSON: { "ipv6_addresses": ["2001:db8::1", "fe80::1"] }
    Response: 返回匹配的主机信息列表
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsByIPv6Request(**data)

    # 调用 Service 层方法
    results = OPSystemService.search_hosts_by_ipv6(req)

    # 返回标准化响应
    return api_response(data=[r.model_dump(mode="json") for r in results])


@bp.route('/hosts/by-desc', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def search_hosts_by_desc():
    """
    按用途字段（Fdesc）关键词模糊搜索主机（支持分页，**关键词支持中文**）

    Request JSON: {
        "keywords": ["网关", "database"],
        "page": 1,
        "per_page": 20
    }
    Response: 与 /api/mailboxes、/api/admin/users 等列表接口一致的分页结构
    {
        "code": "success",
        "data": {
            "items": [ {...}, ... ],
            "pagination": { "page": 1, "per_page": 20, "total": 150, "total_pages": 8 }
        }
    }
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsByDescRequest(**data)

    # 调用 Service 层方法（返回 {'items','total','page','per_page'}）
    result = OPSystemService.search_hosts_by_desc(req)

    # 统一走 api_response_pagination：items 内的 Pydantic 对象由工具函数自动 model_dump，
    # total_pages 也由它计算。取代原先的 api_response(data=result) —— 那会产生
    # data.data 双层嵌套，且字段名用 page_size，与项目其他分页接口不一致。
    return api_response_pagination(
        items=result['items'],
        total=result['total'],
        page=result['page'],
        per_page=result['per_page']
    )


@bp.route('/nodes', methods=['GET'])
@require_auth
# @require_role(['admin', 'oper'])
def list_nodes():
    """
    查询全部节点（机房）列表，供前端节点选择器使用
    数据源: device.t_node_info（仅99行小字典表，无性能压力）
    Response: [{ "id": 217, "fname": "示例节点B", "ftype": 7, "ftype_name": "办公室", "faddr": "..." }, ...]
    """
    nodes = OPSystemService.list_nodes()
    return api_response(data=[n.model_dump(mode="json") for n in nodes])


@bp.route('/hosts/by-node', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def search_hosts_by_node():
    """
    按节点（机房）分页查询该节点下的所有主机资产
    Request JSON: { "node_id": 217, "page": 1, "per_page": 50 }
    Response: 与 /hosts/by-desc 及其他列表接口一致的分页结构
    {
        "code": "success",
        "data": {
            "items": [ {...}, ... ],
            "pagination": { "page": 1, "per_page": 50, "total": 1234, "total_pages": 25 }
        }
    }
    说明: per_page 上限 50；COUNT + LIMIT 两条 SQL 实测合计约 300ms（t_host_info 8万行/10.8MB）
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发验证逻辑
    req = SearchHostsByNodeRequest(**data)

    # 调用 Service 层方法（返回 {'items','total','page','per_page'}）
    result = OPSystemService.search_hosts_by_node(req)

    return api_response_pagination(
        items=result['items'],
        total=result['total'],
        page=result['page'],
        per_page=result['per_page']
    )


@bp.route('/hosts/ping', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def ping_hosts():
    """
    批量 ping 拨测（仅支持 IPv4，暂不支持 IPv6；单 IP 探测传长度为 1 的列表即可）
    Request JSON: { "ips": ["42.81.38.130", "8.8.8.8"], "count": 3 }
    Response data: 结果数组，与输入 ips 顺序一致（去重后），每项:
        {
            "ip": "42.81.38.130",
            "reachable": true,
            "packets_sent": 3,
            "packets_received": 3,
            "packet_loss": 0.0,
            "rtt_min_ms": 8.1, "rtt_avg_ms": 9.2, "rtt_max_ms": 10.5,
            "error": null
        }
    并发限制: 全服共享 30 个并发拨测额度（按 IP 粒度）；某 IP 等不到额度时
    仅该条结果的 error 带 Too_Many_Ping_Tasks 标记，不影响同批其他 IP
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发 IPv4 格式校验（拒绝 IPv6、最多50个、去重）
    req = PingHostsRequest(**data)

    # 服务端并发拨测（≤30个约 count+2 秒返回；31~50个分两波，最坏约 2×(count+3) 秒）
    results = OPSystemService.ping_hosts(req)
    return api_response(data=[r.model_dump(mode="json") for r in results])


@bp.route('/hosts/dns-check', methods=['POST'])
@require_auth
# @require_role(['admin', 'oper'])
def check_hosts_dns():
    """
    批量检查主机是否有 DNS 解析（A 记录）
    Request JSON: {
        "hosts": ["www", "pub5"],              # 最多100个，自动去重
        "base_domain": ".example.com",           # 可选，默认 .example.com；空串=hosts为完整域名
        "dns_server": null                      # 可选: null=默认(223.5.5.5，不可用回退系统)
                                                #       "system"=系统解析器 / 指定IP或域名
    }
    Response data: {
        "dns_server": "223.5.5.5",   # 实际使用的DNS服务器
        "results": [
            {
                "host": "www",
                "domain": "www.example.com",
                "resolved": true,
                "addresses": ["112.124.227.84"],
                "error": null
            },
            ...
        ]
    }
    说明: 正常无解析(NXDOMAIN)→ resolved=false, error=null；
          执行层错误(超时/服务器不可达)→ error 非空。结果顺序与输入一致
    """
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")

    # 实例化请求模型，自动触发校验（≤100个、字符限制、base_domain/dns_server 格式）
    req = DnsCheckRequest(**data)

    # 并发检查（纯 Python dnspython 实现，无 shell 调用）
    result = OPSystemService.check_hosts_dns(req)
    result['results'] = [r.model_dump(mode="json") for r in result['results']]
    return api_response(data=result)