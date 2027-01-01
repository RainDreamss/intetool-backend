# app/utils/dns_util.py
"""
DNS 解析拨测工具（纯 Python 实现，基于 dnspython，不封装 dig/nslookup 等 shell 命令）。

约定:
  - 调用方保证域名已在 schema 层通过字符校验
  - 正常"无解析"（NXDOMAIN / 无 A 记录）→ resolved=False, error=None
  - 执行层错误（超时 / 服务器不可达等）→ resolved=False, error=描述
  - 每个查询使用独立的 Resolver 实例（dnspython 的 Resolver 不保证跨线程共享安全）
"""
import ipaddress
from typing import Dict, List, Optional, Tuple

import dns.resolver
import dns.exception

from settings import Settings

_settings = Settings()

# 默认优先使用的公共 DNS；不可用时自动回退系统解析器
DEFAULT_CUSTOM_DNS = _settings.dns_default_server  # 2026-11-18 脱敏：原默认公司内网DNS已移除，改为公共DNS
DEFAULT_TIMEOUT_SEC = _settings.dns_timeout_seconds


def _resolve_via_system(name: str) -> List[str]:
    """用系统解析器把一个主机名解析成 A 记录 IP 列表（失败返回空列表）"""
    try:
        return [
            rr.address for rr in
            dns.resolver.resolve(name, 'A', lifetime=DEFAULT_TIMEOUT_SEC)
        ]
    except (dns.exception.DNSException, OSError):
        return []


def determine_nameservers(dns_server: Optional[str]) -> Tuple[Optional[List[str]], str]:
    """
    确定本次拨测使用的 DNS 服务器。

    :param dns_server:
        None     -> 默认策略: 使用 223.5.5.5（先解析出其IP），不可用则回退系统解析器
        "system" -> 强制使用系统解析器（/etc/resolv.conf）
        其他     -> 指定的服务器（IP 直接用；域名先经系统解析器换成 IP）
    :return: (nameserver_ips 或 None, 人类可读描述)；None 表示走系统解析器
    :raises ValueError: 显式指定的 dns_server 无法解析
    """
    if dns_server is None:
        ips = _resolve_via_system(DEFAULT_CUSTOM_DNS)
        if ips:
            return ips, f"{DEFAULT_CUSTOM_DNS} ({', '.join(ips)})"
        return None, f"system ({DEFAULT_CUSTOM_DNS} 不可用，已回退系统解析器)"

    dns_server = dns_server.strip()
    if dns_server.lower() == "system":
        return None, "system"

    # 显式指定：IP 直接用
    try:
        ipaddress.ip_address(dns_server)
        return [dns_server], dns_server
    except ValueError:
        pass

    # 域名形式：先解析成 IP（DNS 协议要求 nameserver 必须是 IP）
    ips = _resolve_via_system(dns_server)
    if not ips:
        raise ValueError(f"cannot resolve dns_server '{dns_server}'")
    return ips, f"{dns_server} ({', '.join(ips)})"


def _make_resolver(nameserver_ips: Optional[List[str]],
                   timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> dns.resolver.Resolver:
    if nameserver_ips:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = list(nameserver_ips)
    else:
        resolver = dns.resolver.Resolver()  # 读取系统 /etc/resolv.conf
    resolver.lifetime = timeout_sec
    resolver.timeout = timeout_sec
    return resolver


def resolve_a(domain: str, nameserver_ips: Optional[List[str]],
              timeout_sec: int = DEFAULT_TIMEOUT_SEC) -> Dict:
    """
    查询单个域名的 A 记录。

    :param domain: 完整域名（FQDN）
    :param nameserver_ips: 指定 DNS 服务器 IP 列表；None 表示系统解析器
    :return: {"resolved": bool, "addresses": [ip,...], "error": Optional[str]}
    """
    try:
        resolver = _make_resolver(nameserver_ips, timeout_sec)
        answer = resolver.resolve(domain, 'A')
        addresses = sorted({rr.address for rr in answer})
        return {"resolved": bool(addresses), "addresses": addresses, "error": None}
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        # 正常的"无解析"结果，不算错误
        return {"resolved": False, "addresses": [], "error": None}
    except dns.resolver.NoNameservers as e:
        return {"resolved": False, "addresses": [],
                "error": f"no reachable nameserver: {str(e)[:150]}"}
    except dns.exception.Timeout:
        return {"resolved": False, "addresses": [],
                "error": f"DNS query timed out ({timeout_sec}s)"}
    except dns.exception.DNSException as e:
        return {"resolved": False, "addresses": [],
                "error": f"{type(e).__name__}: {str(e)[:150]}"}
    except OSError as e:
        return {"resolved": False, "addresses": [],
                "error": f"network error: {e}"}
