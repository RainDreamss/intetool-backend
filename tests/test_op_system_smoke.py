"""op_system 模块接口冒烟：mock OPSystemDAO / ping_ip / dns_util，覆盖主机查询、节点、批量 ping、DNS 检查的路由→service 链路。

OP_SYSTEM_DB_* 未注入时模块不可用属预期；本文件全部经内存假 DAO 与底层 mock，绝不连接真实老库/网络。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.services import op_system_service
from app.services.op_system_service import OPSystemService


class FakeOPSystemDAO:
    """内存假 DAO：方法返回值/异常可按用例覆盖，不触碰任何数据库引擎。"""

    def __init__(self):
        self.hostnames_result = []
        self.public_ips_result = []
        self.series_result = []
        self.ipv6_result = []
        self.desc_result = {"results": [], "total": 0, "page": 1, "per_page": 20}
        self.nodes_result = []
        self.node_result = {"results": [], "total": 0, "page": 1, "per_page": 20}
        self.group_map = {}
        self.workline_map = {}
        self.device_type_map = {}
        self.os_map = {}
        self.node_map = {}
        self.raise_error = None
        self.calls = []

    def _check_error(self):
        if self.raise_error is not None:
            raise self.raise_error

    def query_host_info_by_hostnames(self, hostnames):
        self.calls.append(("hostnames", list(hostnames)))
        self._check_error()
        return list(self.hostnames_result)

    def query_host_info_by_public_ips(self, public_ips):
        self.calls.append(("public_ips", list(public_ips)))
        self._check_error()
        return list(self.public_ips_result)

    def query_host_info_by_series(self, series_list):
        self.calls.append(("series", list(series_list)))
        self._check_error()
        return list(self.series_result)

    def query_host_info_by_ipv6_addresses(self, ipv6_addresses):
        self.calls.append(("ipv6", list(ipv6_addresses)))
        self._check_error()
        return list(self.ipv6_result)

    def query_host_info_by_desc_keywords(self, keywords, page=1, per_page=20):
        self.calls.append(("desc", list(keywords), page, per_page))
        self._check_error()
        return dict(self.desc_result)

    def query_all_nodes(self):
        self.calls.append(("nodes",))
        self._check_error()
        return list(self.nodes_result)

    def query_host_info_by_node_id(self, node_id, page=1, per_page=20):
        self.calls.append(("node", node_id, page, per_page))
        self._check_error()
        return dict(self.node_result)

    def query_group_names_by_ids(self, group_ids):
        return dict(self.group_map)

    def query_workline_names_by_ids(self, workline_ids):
        return dict(self.workline_map)

    def query_device_type_names_by_ids(self, type_ids):
        return dict(self.device_type_map)

    def query_os_names_by_ids(self, os_ids):
        return dict(self.os_map)

    def query_node_info_by_ids(self, node_ids):
        return dict(self.node_map)


@pytest.fixture()
def fake_dao(monkeypatch):
    dao = FakeOPSystemDAO()
    monkeypatch.setattr(OPSystemService, "_dao", dao)
    return dao


def host_row(hostname="web01", **overrides):
    row = {
        "id": 1,
        "Fhost_name": hostname,
        "Flan_ip": "10.0.0.1",
        "Fwide_ip": "203.0.113.10",
        "Fdesc": "网关",
        "Fposition": "机房A",
        "Ftag": "tag1",
        "Fhost_alias": "alias1",
        "Flast_name": "last1",
        "Fos_type": 1,
        "Fstatus": 1,
        "Frun_status": 1,
        "Fgroup_id": 1,
        "Fseries": "SN0001",
        "Fdevicd_type": 1,
        "Fnote_id": 1,
        "Fipv6_address": [],
    }
    row.update(overrides)
    return row


def test_requires_auth(client, fake_dao):
    for method, url in [
        ("post", "/api/op-system/hosts/by-names"),
        ("post", "/api/op-system/hosts/ping"),
        ("post", "/api/op-system/hosts/dns-check"),
        ("get", "/api/op-system/nodes"),
    ]:
        resp = getattr(client, method)(url, json={})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "Missing_Token"


# ---------------------------------------------------------------------------
# 主机查询
# ---------------------------------------------------------------------------

def test_search_hosts_by_names_order_dedupe_and_enrich(client, user_headers, fake_dao):
    fake_dao.hostnames_result = [
        host_row("web01", Fseries="SN1"),
        host_row("web02", id=2, Fhost_name="web02", Fseries="SN2"),
    ]
    fake_dao.group_map = {1: {"name": "核心组", "workline_id": 10}}
    fake_dao.workline_map = {10: "支付业务线"}
    fake_dao.device_type_map = {1: {"name": "机型X", "ftype": 1}}
    fake_dao.os_map = {1: "Linux"}
    fake_dao.node_map = {1: {"name": "示例节点A", "ftype": 7}}

    resp = client.post(
        "/api/op-system/hosts/by-names",
        headers=user_headers,
        json={"hostnames": [" web02 ", "web01", "web02"]},
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    assert [h["fhost_name"] for h in body["data"]] == ["web02", "web01"]

    enriched = body["data"][1]
    assert enriched["f_group_name"] == "核心组"
    assert enriched["f_workline_name"] == "支付业务线"
    assert enriched["f_device_type_name"] == "机型X"
    assert enriched["f_resource_type"] == 1
    assert enriched["f_resource_type_name"] == "服务器"
    assert enriched["f_os_name"] == "Linux"
    assert enriched["f_node_name"] == "示例节点A"
    assert enriched["f_node_type"] == 7
    assert enriched["f_node_type_name"] == "办公室"

    assert ("hostnames", ["web02", "web01"]) in fake_dao.calls


def test_search_hosts_by_names_empty_and_validation(client, user_headers, fake_dao):
    empty = client.post(
        "/api/op-system/hosts/by-names", headers=user_headers, json={"hostnames": ["x"]}
    )
    assert empty.status_code == 200
    assert empty.get_json()["data"] == []

    null_body = client.post(
        "/api/op-system/hosts/by-names",
        headers=user_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400
    assert "请求体必须为 JSON" in null_body.get_json()["message"]

    for bad_payload in [
        {"hostnames": []},
        {"hostnames": ["   "]},
        {"hostnames": ["中文主机"]},
        {"hostnames": [f"h{i}" for i in range(101)]},
    ]:
        resp = client.post(
            "/api/op-system/hosts/by-names", headers=user_headers, json=bad_payload
        )
        assert resp.status_code == 400, bad_payload
        assert resp.get_json()["code"] == "Validation_Error"


def test_search_hosts_by_public_ips(client, user_headers, fake_dao):
    fake_dao.public_ips_result = [host_row("web01"), host_row("web02", id=2, Fhost_name="web02")]
    resp = client.post(
        "/api/op-system/hosts/by-public-ips",
        headers=user_headers,
        json={"public_ips": ["203.0.113.10", "203.0.113.10", " 203.0.113.20 "]},
    )
    assert resp.status_code == 200
    assert [h["fhost_name"] for h in resp.get_json()["data"]] == ["web01", "web02"]
    assert ("public_ips", ["203.0.113.10", "203.0.113.20"]) in fake_dao.calls

    bad = client.post(
        "/api/op-system/hosts/by-public-ips", headers=user_headers, json={"public_ips": []}
    )
    assert bad.status_code == 400


def test_search_hosts_by_series_order(client, user_headers, fake_dao):
    fake_dao.series_result = [
        host_row("web01", Fseries="SN1"),
        host_row("web02", id=2, Fhost_name="web02", Fseries="SN2"),
    ]
    resp = client.post(
        "/api/op-system/hosts/by-series",
        headers=user_headers,
        json={"series_list": ["SN2", "SN1"]},
    )
    assert resp.status_code == 200
    assert [h["fhost_name"] for h in resp.get_json()["data"]] == ["web02", "web01"]

    bad = client.post(
        "/api/op-system/hosts/by-series",
        headers=user_headers,
        json={"series_list": ["序列号"]},
    )
    assert bad.status_code == 400


def test_search_hosts_by_ipv6_dedup(client, user_headers, fake_dao):
    fake_dao.ipv6_result = [
        host_row("web01", Fwide_ip="2001:db8::1"),
        host_row("web01", id=1, Fwide_ip="2001:db8::1"),
        host_row("web02", id=2, Fhost_name="web02", Fwide_ip="2001:db8::2"),
    ]
    resp = client.post(
        "/api/op-system/hosts/by-ipv6",
        headers=user_headers,
        json={"ipv6_addresses": [" 2001:DB8::1 ", "2001:db8::1"]},
    )
    assert resp.status_code == 200
    assert [h["fhost_name"] for h in resp.get_json()["data"]] == ["web01", "web02"]
    assert ("ipv6", ["2001:db8::1"]) in fake_dao.calls

    bad = client.post(
        "/api/op-system/hosts/by-ipv6",
        headers=user_headers,
        json={"ipv6_addresses": ["192.0.2.1"]},
    )
    assert bad.status_code == 400


def test_search_hosts_by_desc_pagination(client, user_headers, fake_dao):
    fake_dao.desc_result = {
        "results": [host_row("web01")], "total": 1, "page": 2, "per_page": 1,
    }
    resp = client.post(
        "/api/op-system/hosts/by-desc",
        headers=user_headers,
        json={"keywords": ["网关", "网关"], "page": 2, "per_page": 1},
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["data"]["pagination"] == {
        "page": 2, "per_page": 1, "total": 1, "total_pages": 1,
    }
    assert [h["fhost_name"] for h in body["data"]["items"]] == ["web01"]
    assert ("desc", ["网关"], 2, 1) in fake_dao.calls

    fake_dao.desc_result = {"results": [], "total": 0, "page": 1, "per_page": 20}
    empty = client.post(
        "/api/op-system/hosts/by-desc",
        headers=user_headers,
        json={"keywords": ["无结果"]},
    )
    assert empty.status_code == 200
    assert empty.get_json()["data"]["items"] == []
    assert empty.get_json()["data"]["pagination"]["total"] == 0

    for bad_payload in [
        {"keywords": []},
        {"keywords": ["a"]},
        {"keywords": ["网关"], "page": 0},
        {"keywords": ["网关"], "per_page": 101},
    ]:
        bad = client.post(
            "/api/op-system/hosts/by-desc", headers=user_headers, json=bad_payload
        )
        assert bad.status_code == 400, bad_payload


def test_list_nodes_and_ftype_mapping(client, user_headers, fake_dao):
    fake_dao.nodes_result = [
        {"Id": 217, "Fname": "示例节点B", "Ftype": 7, "Faddr": "示例地址"},
        {"Id": 218, "Fname": "示例节点C", "Ftype": 99, "Faddr": None},
    ]
    resp = client.get("/api/op-system/nodes", headers=user_headers)
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data[0] == {
        "id": 217, "fname": "示例节点B", "ftype": 7, "ftype_name": "办公室", "faddr": "示例地址",
    }
    assert data[1]["ftype_name"] is None


def test_search_hosts_by_node_pagination(client, user_headers, fake_dao):
    fake_dao.node_result = {
        "results": [host_row("web01")], "total": 101, "page": 2, "per_page": 100,
    }
    resp = client.post(
        "/api/op-system/hosts/by-node",
        headers=user_headers,
        json={"node_id": 217, "page": 2, "per_page": 100},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["data"]["pagination"] == {
        "page": 2, "per_page": 100, "total": 101, "total_pages": 2,
    }
    assert ("node", 217, 2, 100) in fake_dao.calls

    # 空结果也保留 total（DAO 返回 total 计数）
    fake_dao.node_result = {"results": [], "total": 0, "page": 1, "per_page": 20}
    empty = client.post(
        "/api/op-system/hosts/by-node", headers=user_headers, json={"node_id": 217}
    )
    assert empty.status_code == 200
    assert empty.get_json()["data"]["items"] == []
    assert empty.get_json()["data"]["pagination"]["total"] == 0

    for bad_payload in [
        {"node_id": -1},
        {"node_id": 217, "per_page": 101},
        {"node_id": 217, "page": 0},
        {},
    ]:
        bad = client.post(
            "/api/op-system/hosts/by-node", headers=user_headers, json=bad_payload
        )
        assert bad.status_code == 400, bad_payload


def test_dao_sqlalchemy_error_maps_to_503(client, user_headers, fake_dao):
    fake_dao.raise_error = SQLAlchemyError("db down")
    resp = client.post(
        "/api/op-system/hosts/by-names",
        headers=user_headers,
        json={"hostnames": ["web01"]},
    )
    assert resp.status_code == 503
    body = resp.get_json()
    assert body["code"] == "Service_Unavailable"
    assert body["message"] == "数据库服务暂时不可用，请稍后重试"
    assert "db down" not in resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 批量 ping（ping_ip 底层 mock）
# ---------------------------------------------------------------------------

def _fake_ping_result(ip, count=3, **overrides):
    data = {
        "ip": ip,
        "reachable": True,
        "packets_sent": count,
        "packets_received": count,
        "packet_loss": 0.0,
        "rtt_min_ms": 1.0,
        "rtt_avg_ms": 2.0,
        "rtt_max_ms": 3.0,
        "error": None,
    }
    data.update(overrides)
    return data


def test_ping_hosts_success_order_dedupe(client, user_headers, monkeypatch):
    calls = []

    def fake_ping_ip(ip, count=3, wait_sec=None):
        calls.append((ip, count))
        if ip == "203.0.113.2":
            return _fake_ping_result(ip, count=count, reachable=False,
                                     packets_received=0, packet_loss=100.0,
                                     rtt_min_ms=None, rtt_avg_ms=None, rtt_max_ms=None)
        return _fake_ping_result(ip, count=count)

    monkeypatch.setattr(op_system_service, "ping_ip", fake_ping_ip)
    resp = client.post(
        "/api/op-system/hosts/ping",
        headers=user_headers,
        json={"ips": ["203.0.113.1", "203.0.113.2", "203.0.113.1"], "count": 2},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert [item["ip"] for item in data] == ["203.0.113.1", "203.0.113.2"]
    assert data[0]["reachable"] is True
    assert data[0]["packets_sent"] == 2
    assert data[1]["reachable"] is False
    assert data[1]["packet_loss"] == 100.0
    assert sorted(calls) == [("203.0.113.1", 2), ("203.0.113.2", 2)]


def test_ping_hosts_exception_becomes_item_error(client, user_headers, monkeypatch):
    def fake_ping_ip(ip, count=3, wait_sec=None):
        if ip == "203.0.113.2":
            raise RuntimeError("unexpected boom")
        return _fake_ping_result(ip, count=count)

    monkeypatch.setattr(op_system_service, "ping_ip", fake_ping_ip)
    resp = client.post(
        "/api/op-system/hosts/ping",
        headers=user_headers,
        json={"ips": ["203.0.113.1", "203.0.113.2"]},
    )
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data[0]["reachable"] is True
    assert data[1]["reachable"] is False
    assert data[1]["error"] == "unexpected error: unexpected boom"


def test_ping_hosts_validation(client, user_headers):
    for bad_payload in [
        {"ips": []},
        {"ips": ["not-an-ip"]},
        {"ips": ["::1"]},
        {"ips": ["203.0.113.1"], "count": 0},
        {"ips": ["203.0.113.1"], "count": 6},
        {"ips": [f"203.0.113.{i}" for i in range(1, 52)]},
    ]:
        resp = client.post(
            "/api/op-system/hosts/ping", headers=user_headers, json=bad_payload
        )
        assert resp.status_code == 400, bad_payload
        assert resp.get_json()["code"] == "Validation_Error"

    null_body = client.post(
        "/api/op-system/hosts/ping",
        headers=user_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400


# ---------------------------------------------------------------------------
# DNS 检查（determine_nameservers / resolve_a 底层 mock）
# ---------------------------------------------------------------------------

def test_dns_check_success_domains_and_order(client, user_headers, monkeypatch):
    captured = {}

    def fake_determine(dns_server):
        captured["dns_server_arg"] = dns_server
        return ["203.0.113.53"], "203.0.113.53"

    def fake_resolve_a(domain, nameserver_ips, timeout_sec=None):
        captured.setdefault("queries", []).append((domain, nameserver_ips))
        if domain == "www.example.com":
            return {"resolved": True, "addresses": ["203.0.113.24"], "error": None}
        return {"resolved": False, "addresses": [], "error": None}

    monkeypatch.setattr(op_system_service.dns_util, "determine_nameservers", fake_determine)
    monkeypatch.setattr(op_system_service.dns_util, "resolve_a", fake_resolve_a)

    resp = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        json={"hosts": ["www", "pub5", "WWW"]},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["dns_server"] == "203.0.113.53"
    assert [r["host"] for r in data["results"]] == ["www", "pub5"]
    assert [r["domain"] for r in data["results"]] == [
        "www.example.com", "pub5.example.com",
    ]
    assert data["results"][0] == {
        "host": "www",
        "domain": "www.example.com",
        "resolved": True,
        "addresses": ["203.0.113.24"],
        "error": None,
    }
    assert data["results"][1]["resolved"] is False
    assert data["results"][1]["error"] is None
    assert captured["dns_server_arg"] is None
    assert sorted(captured["queries"]) == [
        ("pub5.example.com", ["203.0.113.53"]),
        ("www.example.com", ["203.0.113.53"]),
    ]


def test_dns_check_empty_base_domain_and_avoid_double_suffix(client, user_headers, monkeypatch):
    monkeypatch.setattr(
        op_system_service.dns_util,
        "determine_nameservers",
        lambda dns_server: (None, "system"),
    )
    captured_domains = []

    def fake_resolve_a(domain, nameserver_ips, timeout_sec=None):
        captured_domains.append(domain)
        return {"resolved": False, "addresses": [], "error": None}

    monkeypatch.setattr(op_system_service.dns_util, "resolve_a", fake_resolve_a)

    full = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        json={"hosts": ["full.example.com"], "base_domain": "", "dns_server": "system"},
    )
    assert full.status_code == 200
    assert full.get_json()["data"]["dns_server"] == "system"
    assert full.get_json()["data"]["results"][0]["domain"] == "full.example.com"

    suffix = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        json={"hosts": ["a.example.com"], "base_domain": "example.com"},
    )
    assert suffix.status_code == 200
    assert suffix.get_json()["data"]["results"][0]["domain"] == "a.example.com"
    assert captured_domains == ["full.example.com", "a.example.com"]


def test_dns_check_unexpected_resolve_error_isolated(client, user_headers, monkeypatch):
    monkeypatch.setattr(
        op_system_service.dns_util,
        "determine_nameservers",
        lambda dns_server: (None, "system"),
    )

    def fake_resolve_a(domain, nameserver_ips, timeout_sec=None):
        if domain.startswith("bad."):
            raise RuntimeError("boom")
        return {"resolved": True, "addresses": ["203.0.113.1"], "error": None}

    monkeypatch.setattr(op_system_service.dns_util, "resolve_a", fake_resolve_a)
    resp = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        json={"hosts": ["bad", "good"]},
    )
    assert resp.status_code == 200
    results = resp.get_json()["data"]["results"]
    assert results[0]["resolved"] is False
    assert results[0]["error"].startswith("unexpected error: RuntimeError: boom")
    assert results[1]["resolved"] is True


def test_dns_check_nameserver_validation_error(client, user_headers, monkeypatch):
    def fake_determine(dns_server):
        raise ValueError("无法解析 DNS 服务器 'dns.invalid.example'")

    monkeypatch.setattr(op_system_service.dns_util, "determine_nameservers", fake_determine)
    resp = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        json={"hosts": ["www"], "dns_server": "dns.invalid.example"},
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "无法解析 DNS 服务器" in body["message"]


def test_dns_check_schema_validation(client, user_headers):
    for bad_payload in [
        {"hosts": []},
        {"hosts": ["www"], "base_domain": "bad domain"},
        {"hosts": [".www"]},
        {"hosts": ["www."]},
        {"hosts": ["中文"]},
        {"hosts": ["www"], "dns_server": "bad server!"},
        {"hosts": [f"h{i}" for i in range(101)]},
    ]:
        resp = client.post(
            "/api/op-system/hosts/dns-check", headers=user_headers, json=bad_payload
        )
        assert resp.status_code == 400, bad_payload
        assert resp.get_json()["code"] == "Validation_Error"

    null_body = client.post(
        "/api/op-system/hosts/dns-check",
        headers=user_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400
