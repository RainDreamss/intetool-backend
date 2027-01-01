# app/utils/hosts_parser.py
import ipaddress
import re
from typing import List, Dict, Optional

def is_valid_ipv4(ip: str) -> bool:
    """校验 IPv4 地址格式（严格点分十进制）。

    使用 ipaddress.IPv4Address 而非 split+int：拒绝前导零（如 010.1.1.1，
    glibc inet_aton 会按八进制解析导致指向错误地址）、正负号、空白、
    下划线、全角数字等 int() 宽松接受的非规范形式。
    """
    if not ip or not isinstance(ip, str):
        return False
    try:
        ipaddress.IPv4Address(ip)
        return True
    except ValueError:
        return False


def parse_hosts_content(content: str) -> List[Dict[str, str]]:
    """
    解析远程主机 /etc/hosts 文件内容为记录列表。
    每行格式: IP 主机名 [别名...]
    只取第一个主机名。
    """
    records = []
    for line in content.strip().splitlines():
        stripped = line.strip()
        # 跳过空行和注释
        if not stripped or stripped.startswith('#'):
            continue
        # 分割：第一个空白符前是 IP，之后是主机名（取第一个）
        parts = re.split(r'\s+', stripped, maxsplit=1)
        if len(parts) < 2:
            continue
        ip = parts[0].strip()
        hostnames = parts[1].strip()
        if not ip or not hostnames:
            continue
        # 取第一个主机名（忽略别名）
        hostname = hostnames.split()[0]
        records.append({"ip": ip, "hostname": hostname})
    return records


def parse_hosts_input(raw_data: str, base_domain: Optional[str] = None) -> List[Dict[str, str]]:
    """
    解析前端传入的 hosts 文本（类似文件内容）。
    支持 base_domain 自动拼接到每一个主机名上（若未包含该域名）。
    
    输入示例:
        "192.168.1.10 web01 api\n10.0.0.5 db"
    若 base_domain="example.com"，则解析为:
        [
            {"ip": "192.168.1.10", "hostname": "web01.example.com"},
            {"ip": "192.168.1.10", "hostname": "api.example.com"},
            {"ip": "10.0.0.5", "hostname": "db.example.com"}
        ]
    """
    records = []
    for line in raw_data.strip().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        
        # 按空白分割，至少要有 IP + 一个主机名
        parts = re.split(r'\s+', stripped, maxsplit=1)
        if len(parts) < 2:
            continue

        ip = parts[0].strip()
        hostnames_str = parts[1].strip()

        if not ip or not hostnames_str:
            continue

        # 拆分所有主机名（可能有多个别名）
        hostname_list = hostnames_str.split()

        for hostname in hostname_list:
            hostname = hostname.strip()
            if not hostname:
                continue

            # 如果提供了 base_domain，且 hostname 尚未以该域名结尾，则拼接
            # （已含域名的 FQDN 不重复拼接，与 remote_host_api.md 契约一致）
            if base_domain and hostname != base_domain and not hostname.endswith(f".{base_domain}"):
                hostname = f"{hostname}.{base_domain}"

            records.append({"ip": ip, "hostname": hostname})
    
    return records