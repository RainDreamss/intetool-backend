"""hosts_parser 纯逻辑单测：IPv4 校验、/etc/hosts 内容解析、前端输入解析（含 base_domain 拼接）。"""
import pytest

from app.utils.hosts_parser import is_valid_ipv4, parse_hosts_content, parse_hosts_input


@pytest.mark.parametrize("ip", ["0.0.0.0", "10.0.0.1", "192.168.1.10", "255.255.255.255"])
def test_is_valid_ipv4_accepts_valid(ip):
    assert is_valid_ipv4(ip) is True


@pytest.mark.parametrize(
    "ip",
    [
        "",
        None,
        123,
        "1.2.3",
        "1.2.3.4.5",
        "256.0.0.1",
        "1.2.3.256",
        "-1.0.0.0",
        "1.2.3.a",
        "abc",
        "::1",
        # 宽松 int() 曾放行、严格 IPv4 必须拒绝的非规范形式
        " 1.2.3.4",
        "+1.2.3.4",
        "01.02.03.04",
        "1_0.2.3.4",
        "１.2.3.4",
    ],
)
def test_is_valid_ipv4_rejects_invalid(ip):
    assert is_valid_ipv4(ip) is False


def test_parse_hosts_content_basic_and_comments():
    content = """
    # full line comment
    127.0.0.1 localhost localhost.localdomain

    192.168.1.10   web01   api01
    \t10.0.0.5\tdb01
    only-one-token
    """
    assert parse_hosts_content(content) == [
        {"ip": "127.0.0.1", "hostname": "localhost"},
        {"ip": "192.168.1.10", "hostname": "web01"},
        {"ip": "10.0.0.5", "hostname": "db01"},
    ]


def test_parse_hosts_content_empty_and_whitespace():
    assert parse_hosts_content("") == []
    assert parse_hosts_content("   \n\t\n") == []
    assert parse_hosts_content("# only comment") == []


def test_parse_hosts_input_expands_all_hostnames_and_base_domain():
    raw = "192.168.1.10 web01 api01\n10.0.0.5 db\n# skip\n\nbadline"
    assert parse_hosts_input(raw) == [
        {"ip": "192.168.1.10", "hostname": "web01"},
        {"ip": "192.168.1.10", "hostname": "api01"},
        {"ip": "10.0.0.5", "hostname": "db"},
    ]
    assert parse_hosts_input(raw, base_domain="example.com") == [
        {"ip": "192.168.1.10", "hostname": "web01.example.com"},
        {"ip": "192.168.1.10", "hostname": "api01.example.com"},
        {"ip": "10.0.0.5", "hostname": "db.example.com"},
    ]


def test_parse_hosts_input_multiple_spaces_and_tabs():
    raw = "  10.1.1.1\t\tweb01   api01  \n"
    assert parse_hosts_input(raw) == [
        {"ip": "10.1.1.1", "hostname": "web01"},
        {"ip": "10.1.1.1", "hostname": "api01"},
    ]


def test_parse_hosts_input_empty():
    assert parse_hosts_input("") == []
    assert parse_hosts_input("  \n# comment\n") == []


def test_parse_hosts_content_roundtrip_from_input():
    # parse_hosts_input 产出的每条记录按 "ip hostname" 写回 hosts 文件后，
    # parse_hosts_content 应解析出同一组记录
    records = parse_hosts_input("10.0.0.1 a b\n10.0.0.2 c", base_domain="example.com")
    content = "\n".join(f"{r['ip']}\t{r['hostname']}" for r in records)
    assert parse_hosts_content(content) == records
