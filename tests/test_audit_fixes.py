"""文档审计批裁决修复的回归测试（2027-01-01）。

覆盖四项：
- 登录成功更新 last_login_at（auth_api.md 契约，此前从未实现）
- 云账号 created_at 补列（此前 schema 有字段但模型缺列，恒 null）
- 阿里云带宽排行缺 region_id → 400（此前校验被注释掉，与列表接口不一致）
- oper_group PUT 两种 400 的区分（无 body/空对象 vs 非空但无可更新字段）
"""
import pytest

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO


def test_login_updates_last_login_at(client, make_user, admin_headers):
    creds = make_user("pytest-login-ts")

    def _fetch():
        resp = client.get("/api/admin/users?username=pytest-login-ts",
                          headers=admin_headers)
        assert resp.status_code == 200
        items = resp.get_json()["data"]["items"]
        assert len(items) == 1
        return items[0]

    assert _fetch()["last_login_at"] is None

    resp = client.post("/api/auth", json={
        "username": creds["username"], "password": creds["password"]})
    assert resp.status_code == 200

    last_login = _fetch()["last_login_at"]
    assert last_login is not None
    assert last_login.endswith("+00:00")


def test_cloud_account_created_at_populated(client, admin_headers):
    resp = client.post("/api/cloud-accounts", json={
        "cn_name": "测试账号",
        "en_name": "pytest-acct-ts",
        "ak": "FAKEAK123456",
        "sk": "FAKESK123456",
        "cloud_provider": "aliyun",
        "allowed_roles": ["admin"],
    }, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    created_at = resp.get_json()["data"]["created_at"]
    assert created_at is not None
    assert created_at.endswith("+00:00")


def test_aliyun_rank_requires_region_id(client, admin_headers, app):
    # 经 DAO 播种（避开 en_name='main'：create_app 会对其真实调云）
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name="测试账号", en_name="pytest-rank-aliyun",
            ak="FAKEAK123456", sk="FAKESK123456",
            cloud_provider="aliyun", allowed_roles=["admin"])
        db.session.commit()

    # 缺 region_id：校验在任何云调用之前触发，无需 mock
    resp = client.post("/api/cloud-monitor/bandwidth-rank", json={
        "account": "pytest-rank-aliyun",
        "id": "bwp-fake001",
        "direction": "in",
    }, headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "region_id 必填" in body["message"]


def test_parse_hosts_input_no_double_base_domain():
    """已含 base_domain 的 FQDN 不重复拼接（修复前 web.example.com 会被拼成
    web.example.com.example.com，违背 remote_host_api.md 契约）。"""
    from app.utils.hosts_parser import parse_hosts_input

    raw = "10.0.0.1 web.example.com api\n10.0.0.2 example.com"
    assert parse_hosts_input(raw, base_domain="example.com") == [
        {"ip": "10.0.0.1", "hostname": "web.example.com"},
        {"ip": "10.0.0.1", "hostname": "api.example.com"},
        {"ip": "10.0.0.2", "hostname": "example.com"},
    ]


def test_oper_group_put_two_400_cases(client, admin_headers):
    resp = client.post("/api/oper-groups", json={
        "gid": 9901, "op_group": "pytest-group-ts", "owner": "tester",
    }, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()

    # 空对象 → 请求体必须为 JSON
    resp = client.put("/api/oper-groups/9901", json={}, headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()["message"] == "请求体必须为 JSON"

    # body 非空但无可更新字段（gid 不可改）→ 至少提供一个可更新字段
    resp = client.put("/api/oper-groups/9901", json={"gid": 9901},
                      headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()["message"] == "至少提供一个可更新字段"
