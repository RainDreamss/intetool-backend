# app/services/op_system_service.py
import threading
from typing import List,Dict
from concurrent.futures import ThreadPoolExecutor
from app.dao.op_system_dao import OPSystemDAO
from app.schemas.op_system_schema import (
    HostInfoResponse, NodeInfoResponse,
    SearchHostsByNamesRequest, SearchHostsByPublicIPsRequest,
    SearchHostsBySeriesRequest, SearchHostsByIPv6Request,
    SearchHostsByDescRequest, SearchHostsByNodeRequest,
    PingHostsRequest, PingResultItem,
    DnsCheckRequest, DnsCheckResultItem,
    DEVICE_RESOURCE_TYPE_MAP, NODE_TYPE_MAP,
)
from app.utils.ping_util import ping_ip
from app.utils import dns_util
from sqlalchemy.exc import SQLAlchemyError
from app.exceptions import ResourceNotFoundError, ValidationError, DatabaseError
from settings import Settings

_settings = Settings()

# 全服共享的 ping 并发额度：默认最多 30 个并发拨测任务（settings.ping_max_concurrency）
# 超限立即返回 429（非阻塞），由前端决定重试节奏，避免请求在服务端排队堆积
_PING_SEMAPHORE = threading.BoundedSemaphore(_settings.ping_max_concurrency)

class OPSystemService:
    _dao = OPSystemDAO()

    # 临时方法，未审核
    # @classmethod
    # def _enrich_with_group_name(cls, raw_results: List[Dict]) -> List[Dict]:
    #     """
    #     辅助方法：批量获取组名并注入到结果集中
    #     """
    #     if not raw_results:
    #         return []

    #     # 1. 收集所有唯一的 group_id
    #     group_ids = list(set(item.get("Fgroup_id") for item in raw_results if item.get("Fgroup_id")))
        
    #     # 2. 批量查询组名映射 {id: name}
    #     group_map = cls._dao.query_group_names_by_ids(group_ids)
        
    #     # 3. 注入组名
    #     enriched_results = []
    #     for item in raw_results:
    #         gid = item.get("Fgroup_id")
    #         # 如果找到了名字就用名字，否则保持 None (或者可以用 f"Group-{gid}" 作为 fallback)
    #         item["f_group_name"] = group_map.get(gid) if gid else None
    #         enriched_results.append(item)
            
    #     return enriched_results

    @classmethod
    def _enrich_host_data(cls, raw_results: List[Dict]) -> List[Dict]:
        """
        统一辅助方法：批量查询小字典表（均为百行级、主键 IN 查询，无线上性能压力），
        注入以下字段：
          - f_group_name        组名 (ccuser.t_group_info)
          - f_workline_name     业务线名 (ccuser.t_work_line, 经由 group.f_workline_id)
          - f_device_type_name  设备型号名 (device.t_device_type.Fname)
          - f_resource_type / f_resource_type_name  资源大类 (t_device_type.Ftype + 映射)
          - f_os_name           操作系统名 (device.t_os_info)
          - f_node_name / f_node_type / f_node_type_name  节点信息 (device.t_node_info)
        """
        if not raw_results:
            return []

        # 1. 收集所有需要翻译的外键 ID
        group_ids = set()
        device_type_ids = set()
        os_ids = set()
        node_ids = set()

        for item in raw_results:
            gid = item.get("Fgroup_id")
            if gid:
                group_ids.add(gid)
            # 注意字段名：根据 DAO 返回的键名，这里是 Fdevicd_type
            dtype = item.get("Fdevicd_type")
            if dtype:
                device_type_ids.add(dtype)
            os_type = item.get("Fos_type")
            if os_type:
                os_ids.add(os_type)
            node_id = item.get("Fnote_id")
            if node_id:
                node_ids.add(node_id)

        # 2. 批量查询各字典表映射
        group_map = cls._dao.query_group_names_by_ids(list(group_ids))
        device_type_map = cls._dao.query_device_type_names_by_ids(list(device_type_ids))
        os_map = cls._dao.query_os_names_by_ids(list(os_ids))
        node_map = cls._dao.query_node_info_by_ids(list(node_ids))

        # 业务线需要两跳: group -> workline_id -> workline_name
        workline_ids = set()
        for ginfo in group_map.values():
            wid = ginfo.get("workline_id")
            if wid:
                workline_ids.add(wid)
        workline_map = cls._dao.query_workline_names_by_ids(list(workline_ids))

        # 3. 注入数据
        enriched_results = []
        for item in raw_results:
            # 组名 + 业务线名
            gid = item.get("Fgroup_id")
            ginfo = group_map.get(gid) if gid else None
            item["f_group_name"] = ginfo["name"] if ginfo else None
            wid = ginfo.get("workline_id") if ginfo else None
            item["f_workline_name"] = workline_map.get(wid) if wid else None

            # 设备型号名 + 资源大类
            dtype = item.get("Fdevicd_type")
            dtinfo = device_type_map.get(dtype) if dtype else None
            item["f_device_type_name"] = dtinfo["name"] if dtinfo else None
            ftype = dtinfo["ftype"] if dtinfo else None
            item["f_resource_type"] = ftype
            item["f_resource_type_name"] = DEVICE_RESOURCE_TYPE_MAP.get(ftype) if ftype is not None else None

            # 操作系统名
            os_type = item.get("Fos_type")
            item["f_os_name"] = os_map.get(os_type) if os_type else None

            # 节点名 + 节点类型
            node_id = item.get("Fnote_id")
            ninfo = node_map.get(node_id) if node_id else None
            item["f_node_name"] = ninfo["name"] if ninfo else None
            node_type = ninfo["ftype"] if ninfo else None
            item["f_node_type"] = node_type
            item["f_node_type_name"] = NODE_TYPE_MAP.get(node_type) if node_type is not None else None

            enriched_results.append(item)

        return enriched_results

    @classmethod
    def search_hosts_by_names(cls, request: SearchHostsByNamesRequest) -> List[HostInfoResponse]:
        """
        批量查询主机信息

        入参已由 schema 层校验完毕，本方法不再做输入校验。
        空结果视为合法（返回 []），不抛 ResourceNotFoundError。
        :raises DatabaseError: 数据库查询失败 -> 503，原始错误只进服务端日志
        """
        hostnames = request.hostnames
        try:
            raw_results = cls._dao.query_host_info_by_hostnames(hostnames)
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        if not raw_results:
            # 可选：是否视为错误？当前按 email_forwarder 风格，空列表是合法结果
            return []
        
        enriched_results = cls._enrich_host_data(raw_results)
        result_map = {item["Fhost_name"]: item for item in enriched_results}
        
        # 2. 按输入顺序重组列表
        ordered_results = [
            result_map[name] 
            for name in hostnames 
            if name in result_map
        ]
        return [HostInfoResponse(**item) for item in ordered_results]

        # 转换为 Pydantic 模型
        # return [HostInfoResponse(**item) for item in raw_results]
    
    @classmethod
    def search_hosts_by_public_ips(cls, request: SearchHostsByPublicIPsRequest) -> List[HostInfoResponse]:
        public_ips = request.public_ips
        try:
            raw_results = cls._dao.query_host_info_by_public_ips(public_ips)
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        # DAO 已在数据库侧完成匹配，只返回命中行（不再全表拉取，也无 _ip_set 临时字段）
        enriched_results = cls._enrich_host_data(raw_results)
        return [HostInfoResponse(**item) for item in enriched_results]
        
    
    @classmethod
    def search_hosts_by_series(cls, request: SearchHostsBySeriesRequest) -> List[HostInfoResponse]:
        series_list = request.series_list
        try:
            raw_results = cls._dao.query_host_info_by_series(series_list)
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        if not raw_results:
            return []

        enriched_results = cls._enrich_host_data(raw_results)
        result_map = {item["Fseries"]: item for item in enriched_results}

        # 2. 按输入顺序重组列表
        ordered_results = [
            result_map[series]
            for series in series_list
            if series in result_map
        ]
        return [HostInfoResponse(**item) for item in ordered_results]
        # return [HostInfoResponse(**item) for item in raw_results]

    @classmethod
    def search_hosts_by_ipv6(cls, request: SearchHostsByIPv6Request) -> List[HostInfoResponse]:
        """
        根据 IPv6 地址搜索主机（在 Fwide_ip 和 Fdesc 字段中模糊匹配）
        :param request: IPv6 地址列表
        :return: 匹配的主机信息列表
        """
        ipv6_addresses = request.ipv6_addresses
        try:
            raw_results = cls._dao.query_host_info_by_ipv6_addresses(ipv6_addresses)
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        if not raw_results:
            return []

        enriched_results = cls._enrich_host_data(raw_results)
        # 由于是模糊匹配，可能有重复，按主机名去重
        unique_hosts = {}
        for item in enriched_results:
            # 使用主机名作为唯一键，如果主机名相同则保留第一个
            hostname = item.get("Fhost_name")
            if hostname and hostname not in unique_hosts:
                unique_hosts[hostname] = item

        return [HostInfoResponse(**item) for item in unique_hosts.values()]

    @classmethod
    def search_hosts_by_desc(cls, request: SearchHostsByDescRequest) -> dict:
        """
        根据用途字段（Fdesc）关键词模糊搜索主机（支持分页）

        关键词支持中文：DAO 的 _encode_for_db 会做 GBK->latin1 的写方向转换，
        否则 charset=latin1 的连接在传中文参数时会抛 UnicodeEncodeError
        （'charmap' codec can't encode characters ...）。

        :param request: 模糊搜索关键词列表和分页参数
        :return: {'items': List[HostInfoResponse], 'total': int, 'page': int, 'per_page': int}
                 由 router 交给 api_response_pagination 渲染成
                 data.items + data.pagination{page, per_page, total, total_pages}，
                 与 /api/mailboxes、/api/admin/users 等接口结构一致。
                 这里**不算** total_pages —— 工具函数会算，避免两处实现漂移。
        """
        keywords = request.keywords
        page = request.page
        per_page = request.per_page

        try:
            # DAO 返回包含分页信息的字典
            raw_result = cls._dao.query_host_info_by_desc_keywords(keywords, page, per_page)
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        raw_results = raw_result.get('results', [])
        if not raw_results:
            return {'items': [], 'total': 0, 'page': page, 'per_page': per_page}

        enriched_results = cls._enrich_host_data(raw_results)
        return {
            'items': [HostInfoResponse(**item) for item in enriched_results],
            'total': raw_result['total'],
            'page': raw_result['page'],
            'per_page': raw_result['per_page'],
        }

    @classmethod
    def search_hosts_by_node(cls, request: SearchHostsByNodeRequest) -> dict:
        """
        按节点（机房）ID 分页查询该节点下的所有主机资产
        :param request: node_id + 分页参数
        :return: {'items': List[HostInfoResponse], 'total', 'page', 'per_page'}
                 结构约定同 search_hosts_by_desc。
        """
        try:
            raw_result = cls._dao.query_host_info_by_node_id(
                request.node_id, request.page, request.per_page
            )
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        raw_results = raw_result.get('results', [])
        if not raw_results:
            return {
                'items': [],
                'total': raw_result.get('total', 0),
                'page': request.page,
                'per_page': request.per_page,
            }

        enriched_results = cls._enrich_host_data(raw_results)
        return {
            'items': [HostInfoResponse(**item) for item in enriched_results],
            'total': raw_result['total'],
            'page': raw_result['page'],
            'per_page': raw_result['per_page'],
        }

    @classmethod
    def list_nodes(cls) -> List[NodeInfoResponse]:
        """
        查询全部节点（机房）列表，供前端节点选择器使用。
        t_node_info 仅 99 行小字典表，一次读取无性能压力。
        """
        try:
            raw_nodes = cls._dao.query_all_nodes()
        except SQLAlchemyError as e:
            raise DatabaseError("Database query failed", cause=e) from e

        nodes = []
        for n in raw_nodes:
            node = NodeInfoResponse(**n)
            node.ftype_name = NODE_TYPE_MAP.get(n.get("Ftype"))
            nodes.append(node)
        return nodes

    # 批量拨测中，单个 IP 等待全局并发额度的最长时间（秒）。
    # 等不到则该 IP 返回受限错误条目，不拖垮整批请求
    _PING_SLOT_WAIT_SEC = _settings.ping_slot_wait_seconds

    # 单批线程池上限，与全局并发额度（默认 30）对齐：
    # 批量 ≤30 个 IP 时一波并发完成；31~50 个时超出部分在池内排队，
    # 前一波释放额度后自动补位（分批执行），避免自己挤爆信号量导致
    # 大量 Too_Many_Ping_Tasks。跨请求争抢仍由信号量 + 等待超时兜底
    _PING_MAX_WORKERS = _settings.ping_max_workers

    @classmethod
    def ping_hosts(cls, request: PingHostsRequest) -> List[PingResultItem]:
        """
        对一批 IPv4 地址（≤50）并发执行 ping 拨测，结果按输入顺序返回。

        并发模型:
          - 整个批量只占用 1 个 HTTP worker（内部线程池并发，上限 30）
          - ≤30 个 IP: 一波并发，约 count+2 秒内返回
          - 31~50 个 IP: 分两波，最坏约 2×(count+3) 秒内返回
          - 每个 IP 独立占用一个全局额度（_PING_SEMAPHORE，全服共享 30），
            最多等待 _PING_SLOT_WAIT_SEC 秒；等不到时仅该 IP 的结果带
            Too_Many_Ping_Tasks 错误标记，其余 IP 正常拨测（部分成功模型）
        """
        def _probe_one(ip: str) -> PingResultItem:
            acquired = _PING_SEMAPHORE.acquire(timeout=cls._PING_SLOT_WAIT_SEC)
            if not acquired:
                return PingResultItem(
                    ip=ip,
                    reachable=False,
                    error="Too_Many_Ping_Tasks: server ping concurrency limit (30) reached, retry later"
                )
            try:
                return PingResultItem(**ping_ip(ip, count=request.count))
            except Exception as e:
                # 防御性兜底：任何未预期异常都转为该 IP 的错误条目，不影响同批其他 IP
                return PingResultItem(ip=ip, reachable=False, error=f"unexpected error: {e}")
            finally:
                _PING_SEMAPHORE.release()

        # 线程池大小 = min(本批 IP 数, 全局并发额度)；schema 已限制 ≤50
        with ThreadPoolExecutor(max_workers=min(len(request.ips), cls._PING_MAX_WORKERS)) as pool:
            # pool.map 保证结果顺序与输入一致
            return list(pool.map(_probe_one, request.ips))

    # DNS 检查的线程池上限：DNS 查询是轻量 UDP 请求（无子进程），
    # 20 并发下 100 个主机最坏情况（全部超时2s）约 10 秒内返回
    _DNS_MAX_WORKERS = _settings.dns_max_workers

    @classmethod
    def check_hosts_dns(cls, request: DnsCheckRequest) -> dict:
        """
        批量检查主机是否有 DNS 解析（A 记录）。

        流程:
          1. 每次请求确定一次 DNS 服务器（223.5.5.5 / system / 指定值）
          2. hosts + base_domain 拼接 FQDN（已以 base_domain 结尾的不重复拼接）
          3. 线程池并发查询（≤20 worker），结果按输入顺序返回
        :return: {'dns_server': 实际使用的服务器描述, 'results': List[DnsCheckResultItem]}
        """
        # 1. 确定 DNS 服务器（每请求一次；显式指定但无法解析 → 400）
        try:
            ns_ips, ns_desc = dns_util.determine_nameservers(request.dns_server)
        except ValueError as e:
            raise ValidationError(str(e))

        # 2. 拼接完整域名
        base = request.base_domain.lower()
        tasks = []
        for host in request.hosts:
            if not base or host.endswith(base):
                domain = host
            else:
                domain = f"{host}{base}"
            tasks.append((host, domain))

        # 3. 并发查询（resolve_a 内部对每个查询使用独立 Resolver，线程安全）
        def _check_one(item) -> DnsCheckResultItem:
            host, domain = item
            try:
                r = dns_util.resolve_a(domain, ns_ips)
            except Exception as e:
                # 防御性兜底：单个域名的未预期异常不影响整批
                r = {"resolved": False, "addresses": [],
                     "error": f"unexpected error: {type(e).__name__}: {e}"}
            return DnsCheckResultItem(host=host, domain=domain, **r)

        with ThreadPoolExecutor(max_workers=min(len(tasks), cls._DNS_MAX_WORKERS)) as pool:
            results = list(pool.map(_check_one, tasks))

        return {"dns_server": ns_desc, "results": results}