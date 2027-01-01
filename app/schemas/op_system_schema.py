# app/schemas/op_system_schema.py
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional
import re
import ipaddress

from settings import Settings

_PING_DEFAULT_COUNT = Settings().ping_default_count


def extract_ipv6_addresses(text: Optional[str]) -> List[str]:
    """
    从文本中提取所有 IPv6 地址（包括 link-local、IPv4-mapped 等）
    使用 ipaddress 模块进行验证，确保准确性
    :param text: 要搜索的文本
    :return: IPv6 地址列表
    """
    if not text or not isinstance(text, str):
        return []

    # 先用简单的模式找出所有可能是 IPv6 的候选字符串
    # 匹配包含冒号的字符串（可能带有 % 接口标识符）
    candidates = re.findall(
        r'[0-9a-fA-F:]+(?:%[0-9a-zA-Z]+)?',
        text
    )

    ipv6_addresses = []
    for candidate in candidates:
        # 清理候选字符串
        candidate = candidate.strip()
        if not candidate:
            continue

        # 需要包含至少一个冒号才可能是 IPv6
        if ':' not in candidate:
            continue

        # 使用 ipaddress 模块验证是否为有效 IPv6
        try:
            # 尝试解析为 IPv6 地址
            ipaddress.IPv6Address(candidate)
            ipv6_addresses.append(candidate)
        except (ValueError, ipaddress.AddressValueError):
            # 不是有效的 IPv6 地址，跳过
            continue

    return list(set(ipv6_addresses))  # 去重

# t_device_type.Ftype 资源大类映射（依据线上字典表采样归纳，无独立字典表，如有出入可直接调整）
DEVICE_RESOURCE_TYPE_MAP = {
    0: "网络监控安全设备",
    1: "服务器",
    2: "交换机",
    3: "光模块/板卡",
    4: "配件",
    5: "万兆光模块",
    6: "虚拟机/云产品",
    7: "RAID卡",
}

# t_node_info.Ftype 节点类型映射（来自表注释 + 采样补充）
NODE_TYPE_MAP = {
    0: "其他",
    1: "电信节点",
    2: "网通节点",
    3: "电信网通双路节点",
    4: "移动节点",
    5: "联通节点",
    6: "铁通节点",
    7: "办公室",
    8: "库存",
    9: "业务节点",
    10: "库存节点",
}


class HostInfoResponse(BaseModel):
    id: int
    fhost_name: str = Field(alias="Fhost_name")
    flan_ip: Optional[str] = Field(None, alias="Flan_ip")
    fwide_ip: Optional[str] = Field(None, alias="Fwide_ip")
    fdesc: Optional[str] = Field(None, alias="Fdesc")
    fposition: Optional[str] = Field(None, alias="Fposition")
    ftag: Optional[str] = Field(None, alias="Ftag")
    fhost_alias: Optional[str] = Field(None, alias="Fhost_alias")
    flast_name: Optional[str] = Field(None, alias="Flast_name")
    fos_type: Optional[int] = Field(None, alias="Fos_type")
    fstatus: Optional[int] = Field(None, alias="Fstatus")
    frun_status: Optional[int] = Field(None, alias="Frun_status")
    fgroup_id: Optional[int] = Field(None, alias="Fgroup_id")
    fseries: Optional[str] = Field(None, alias="Fseries")
    f_group_name: Optional[str] = Field(None, description="Group Name from t_group_info")
    model_config = ConfigDict(populate_by_name=True, from_attributes=False)
    f_device_type_name: Optional[str] = Field(None, description="Device Type Name from t_device_type")
    fipv6_address: List[str] = Field(default_factory=list, alias="Fipv6_address", description="Extracted IPv6 addresses from Fwide_ip and Fdesc")
    # ---- 新增：节点 / 操作系统 / 资源类型 / 业务线 ----
    fnote_id: Optional[int] = Field(None, alias="Fnote_id", description="节点ID（t_node_info）")
    f_node_name: Optional[str] = Field(None, description="节点/机房名称 from t_node_info")
    f_node_type: Optional[int] = Field(None, description="节点类型编码 from t_node_info.Ftype")
    f_node_type_name: Optional[str] = Field(None, description="节点类型名称（映射 NODE_TYPE_MAP）")
    f_os_name: Optional[str] = Field(None, description="操作系统名称 from t_os_info")
    f_resource_type: Optional[int] = Field(None, description="资源类型编码 from t_device_type.Ftype")
    f_resource_type_name: Optional[str] = Field(None, description="资源类型名称（映射 DEVICE_RESOURCE_TYPE_MAP）")
    f_workline_name: Optional[str] = Field(None, description="业务线名称 from t_work_line（经由 t_group_info.f_workline_id）")


class NodeInfoResponse(BaseModel):
    """节点（机房）信息，用于前端节点选择器"""
    id: int = Field(alias="Id")
    fname: Optional[str] = Field(None, alias="Fname", description="节点名称")
    ftype: Optional[int] = Field(None, alias="Ftype", description="节点类型编码")
    ftype_name: Optional[str] = Field(None, description="节点类型名称")
    faddr: Optional[str] = Field(None, alias="Faddr", description="节点详细地址")

    model_config = ConfigDict(populate_by_name=True)


class SearchHostsByNodeRequest(BaseModel):
    """按节点（机房）ID 分页查询主机资产"""
    node_id: int = Field(..., ge=0, description="节点ID（t_host_info.Fnote_id）")
    page: int = Field(default=1, ge=1, description="页码，从1开始")
    per_page: int = Field(default=20, ge=1, le=100, description="每页数量，最大100")

class SearchHostsByNamesRequest(BaseModel):
    hostnames: List[str]

    @field_validator('hostnames', mode='before')
    def validate_hostnames(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("hostnames cannot be empty")

        seen = set()
        cleaned = []
        for name in v:
            stripped_name = name.strip()
            if not stripped_name:
                continue

            # 拦截中文：只允许 ASCII 字符（英文、数字、下划线、点、连字符）
            if not re.match(r'^[a-zA-Z0-9._\-]+$', stripped_name):
                raise ValueError(f"hostname '{stripped_name}' contains invalid characters. Only ASCII letters, digits, underscores, dots and hyphens are allowed.")

            if stripped_name not in seen:
                seen.add(stripped_name)
                cleaned.append(stripped_name)

        if not cleaned:
            raise ValueError("hostnames contain only empty strings")
        if len(cleaned) > 100:
            raise ValueError("Too many hostnames (max 100)")
        return cleaned

class SearchHostsByPublicIPsRequest(BaseModel):
    public_ips: List[str]

    @field_validator('public_ips', mode='before')
    def validate_public_ips(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("public_ips cannot be empty")

        seen = set()
        cleaned = []
        for ip in v:
            stripped_ip = ip.strip()
            if not stripped_ip:
                continue

            if stripped_ip not in seen:
                seen.add(stripped_ip)
                cleaned.append(stripped_ip)

        if not cleaned:
            raise ValueError("public_ips contain only empty strings")
        if len(cleaned) > 100:
            raise ValueError("Too many IPs (max 100)")
        return cleaned


class SearchHostsBySeriesRequest(BaseModel):
    series_list: List[str]

    @field_validator('series_list', mode='before')
    def validate_series_list(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("series_list cannot be empty")

        seen = set()
        cleaned = []
        for item in v:
            stripped_item = item.strip()
            if not stripped_item:
                continue

            # 序列号也限制为 ASCII（根据业务需求可调整）
            if not re.match(r'^[a-zA-Z0-9._\-]+$', stripped_item):
                raise ValueError(f"series '{stripped_item}' contains invalid characters. Only ASCII letters, digits, underscores, dots and hyphens are allowed.")

            if stripped_item not in seen:
                seen.add(stripped_item)
                cleaned.append(stripped_item)

        if not cleaned:
            raise ValueError("series_list contain only empty strings")
        if len(cleaned) > 100:
            raise ValueError("Too many series (max 100)")
        return cleaned


class SearchHostsByIPv6Request(BaseModel):
    """IPv6 地址搜索请求"""
    ipv6_addresses: List[str]

    @field_validator('ipv6_addresses', mode='before')
    def validate_ipv6_addresses(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("ipv6_addresses cannot be empty")

        seen = set()
        cleaned = []
        for addr in v:
            stripped_addr = addr.strip().lower()
            if not stripped_addr:
                continue

            # 简单验证是否包含冒号（IPv6 基本特征）
            if ':' not in stripped_addr:
                raise ValueError(f"'{stripped_addr}' does not appear to be a valid IPv6 address (missing colon)")

            if stripped_addr not in seen:
                seen.add(stripped_addr)
                cleaned.append(stripped_addr)

        if not cleaned:
            raise ValueError("ipv6_addresses contain only empty strings")
        if len(cleaned) > 100:
            raise ValueError("Too many IPv6 addresses (max 100)")
        return cleaned


class PingHostsRequest(BaseModel):
    """
    批量 ping 拨测请求（仅支持 IPv4，服务端暂无 v6 出口）。
    一次最多 50 个 IP，服务端并发执行，结果按输入顺序返回。
    全局共享并发额度 30（按 IP 粒度占用），超出部分在线程池内排队分批执行；
    某个 IP 等待额度超时时，仅该条结果带 error 标记（Too_Many_Ping_Tasks），
    不影响同批其他 IP。
    """
    ips: List[str]
    count: int = Field(default=_PING_DEFAULT_COUNT, ge=1, le=5, description="每个IP发送的探测包数量")

    @field_validator('ips', mode='before')
    def validate_ips(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("ips cannot be empty")

        seen = set()
        cleaned = []
        for ip in v:
            if not isinstance(ip, str):
                raise ValueError(f"ip {ip!r} must be a string")

            stripped_ip = ip.strip()
            if not stripped_ip:
                continue

            # 明确拒绝 IPv6（服务端暂无 v6 网络）
            if ':' in stripped_ip:
                raise ValueError(
                    f"'{stripped_ip}' looks like an IPv6 address, which is not supported yet (IPv4 only)"
                )

            # 严格 IPv4 格式校验
            try:
                ipaddress.IPv4Address(stripped_ip)
            except (ValueError, ipaddress.AddressValueError):
                raise ValueError(f"'{stripped_ip}' is not a valid IPv4 address")

            if stripped_ip not in seen:
                seen.add(stripped_ip)
                cleaned.append(stripped_ip)

        if not cleaned:
            raise ValueError("ips contain only empty strings")
        if len(cleaned) > 50:
            raise ValueError("Too many IPs (max 50 per ping request)")
        return cleaned


class PingResultItem(BaseModel):
    """单个 IP 的 ping 拨测结果"""
    ip: str
    reachable: bool = Field(description="是否可达（至少收到一个回包）")
    packets_sent: int = Field(default=0, description="发送探测包数")
    packets_received: int = Field(default=0, description="收到回包数")
    packet_loss: Optional[float] = Field(None, description="丢包率（百分比，如 33.3）")
    rtt_min_ms: Optional[float] = Field(None, description="RTT 最小值 (ms)")
    rtt_avg_ms: Optional[float] = Field(None, description="RTT 平均值 (ms)")
    rtt_max_ms: Optional[float] = Field(None, description="RTT 最大值 (ms)")
    error: Optional[str] = Field(None, description="执行错误信息（正常拨测为 null）")


class DnsCheckRequest(BaseModel):
    """
    主机 DNS 解析检查请求。
    hosts 与 base_domain 拼接为完整域名后批量查询 A 记录；
    纯 Python（dnspython）实现，支持指定 DNS 服务器。
    """
    hosts: List[str] = Field(description="主机前缀列表，最多100个（自动去重、去空白）")
    base_domain: str = Field(
        default=".example.com", max_length=100,
        description="基础域名，默认 .example.com；传空串则 hosts 视为完整域名"
    )
    dns_server: Optional[str] = Field(
        default=None, max_length=255,
        description="DNS服务器：None=默认(223.5.5.5，不可用时自动回退系统解析器)；"
                    "'system'=强制系统解析器；或指定 IP / 域名"
    )

    @field_validator('hosts', mode='before')
    def validate_hosts(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("hosts cannot be empty")

        seen = set()
        cleaned = []
        for host in v:
            if not isinstance(host, str):
                raise ValueError(f"host {host!r} must be a string")
            stripped = host.strip().lower()
            if not stripped:
                continue

            # 主机前缀/域名：仅允许 ASCII 字母、数字、点、连字符、下划线
            if not re.match(r'^[a-zA-Z0-9._\-]+$', stripped):
                raise ValueError(
                    f"host '{stripped}' contains invalid characters. "
                    "Only ASCII letters, digits, underscores, dots and hyphens are allowed."
                )
            # 禁止以点开头/结尾（防止拼出畸形域名）
            if stripped.startswith('.') or stripped.endswith('.'):
                raise ValueError(f"host '{stripped}' must not start or end with a dot")

            if stripped not in seen:
                seen.add(stripped)
                cleaned.append(stripped)

        if not cleaned:
            raise ValueError("hosts contain only empty strings")
        if len(cleaned) > 100:
            raise ValueError("Too many hosts (max 100 per DNS check request)")
        return cleaned

    @field_validator('base_domain', mode='before')
    def validate_base_domain(cls, v: str) -> str:
        if v is None:
            return ".example.com"
        if not isinstance(v, str):
            raise ValueError("base_domain must be a string")

        v = v.strip().lower()
        if not v:
            return ""  # 空串 = hosts 已是完整域名

        # 自动补前导点
        if not v.startswith('.'):
            v = '.' + v

        if not re.match(r'^\.[a-zA-Z0-9]([a-zA-Z0-9.\-]*[a-zA-Z0-9])?$', v):
            raise ValueError(f"base_domain '{v}' is not a valid domain suffix")
        if len(v) > 100:
            raise ValueError("base_domain too long (max 100 characters)")
        return v

    @field_validator('dns_server')
    def validate_dns_server(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if v.lower() == 'system':
            return 'system'
        # IP 或域名形式的宽松字符校验（严格校验在 util 层做）
        if not re.match(r'^[a-zA-Z0-9.\-:]+$', v):
            raise ValueError(f"dns_server '{v}' contains invalid characters")
        return v


class DnsCheckResultItem(BaseModel):
    """单个主机的 DNS 解析检查结果"""
    host: str = Field(description="输入的主机前缀")
    domain: str = Field(description="实际查询的完整域名")
    resolved: bool = Field(description="是否有解析（存在 A 记录）")
    addresses: List[str] = Field(default_factory=list, description="解析到的 A 记录 IP 列表")
    error: Optional[str] = Field(
        None,
        description="执行层错误（超时/DNS服务器不可达等）；正常无解析(NXDOMAIN)为 null"
    )


class SearchHostsByDescRequest(BaseModel):
    """按用途字段（fdesc）模糊搜索请求"""
    keywords: List[str]
    page: int = Field(default=1, ge=1, description="页码，从1开始")
    per_page: int = Field(default=20, ge=1, le=100, description="每页数量，最大100")

    @field_validator('keywords', mode='before')
    def validate_keywords(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("keywords cannot be empty")

        seen = set()
        cleaned = []
        for keyword in v:
            stripped_keyword = keyword.strip()
            if not stripped_keyword:
                continue

            # 限制关键词长度（防止过长的模糊查询）
            if len(stripped_keyword) < 2:
                raise ValueError(f"Keyword '{stripped_keyword}' is too short (min 2 characters)")

            if stripped_keyword not in seen:
                seen.add(stripped_keyword)
                cleaned.append(stripped_keyword)

        if not cleaned:
            raise ValueError("keywords contain only empty strings")
        if len(cleaned) > 50:  # 用途搜索关键词数量限制更严格
            raise ValueError("Too many keywords (max 50)")
        return cleaned