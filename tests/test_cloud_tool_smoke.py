"""cloud_tool 模块接口冒烟：mock cloudinstancehandler 客户端（RAM/IAM/CAM/VolcIAM/AntiDDoS/VolcECS），
覆盖批量查云用户、火山地域、IP 实例/定位入口校验与路由→service 链路。"""
import pytest

from cloudinstancehandler.common.exceptions import CIDPermissionError, CIDServerError

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.services import cloud_tool_service
from tests.conftest import login


@pytest.fixture()
def seed_account(app):
    def _seed(en_name, provider="aliyun", cn_name=None):
        with app.app_context():
            account = CloudAccountDAO.create_account(
                cn_name=cn_name or f"测试账号-{en_name}",
                en_name=en_name,
                ak="fake-ak-not-real",
                sk="fake-sk-not-real",
                cloud_provider=provider,
                allowed_roles=["admin"],
            )
            db.session.commit()
            return account.id

    return _seed


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user("pytest_oper_ct", role="oper")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


def _make_user_client(namespace, result=None, error=None):
    class _Fake:
        instances = []
        calls = []
        _result = result if result is not None else []
        _error = error

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.strict = False
            type(self).instances.append(self)

        async def fetch_users_batch_async(self, user_names, **kwargs):
            self.calls.append((list(user_names), kwargs))
            if type(self)._error is not None:
                raise type(self)._error
            return list(type(self)._result)

    _Fake.__name__ = namespace
    return _Fake


@pytest.fixture()
def fake_clients(monkeypatch):
    ram = _make_user_client("RAM")
    iam = _make_user_client("HwyunIAM")
    cam = _make_user_client("CAM")
    volc_iam = _make_user_client("VolcIAM")
    for attr, cls in [
        ("RAM", ram), ("HwyunIAM", iam), ("CAM", cam), ("VolcIAM", volc_iam),
    ]:
        monkeypatch.setattr(cloud_tool_service, attr, cls)
    return {"RAM": ram, "HwyunIAM": iam, "CAM": cam, "VolcIAM": volc_iam}


# ---------------------------------------------------------------------------
# 批量查询云用户
# ---------------------------------------------------------------------------

def test_batch_ram_users_requires_auth_and_role(client, user_headers, oper_headers):
    no_auth = client.post(
        "/api/cloud-tools/ram/users/batch",
        json={"account_ids": [1], "user_names": ["u1"]},
    )
    assert no_auth.status_code == 401

    forbidden = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=user_headers,
        json={"account_ids": [1], "user_names": ["u1"]},
    )
    assert forbidden.status_code == 403
    assert forbidden.get_json()["code"] == "Insufficient_Permissions"


@pytest.mark.parametrize(
    "payload,field",
    [
        ({"account_ids": [], "user_names": ["u1"]}, "account_ids"),
        ({"account_ids": [1, 1], "user_names": ["u1"]}, "account_ids"),
        ({"account_ids": list(range(1, 12)), "user_names": ["u1"]}, "account_ids"),
        ({"account_ids": [1], "user_names": []}, "user_names"),
        ({"account_ids": [1], "user_names": ["u1", "u1"]}, "user_names"),
        ({"account_ids": [1], "user_names": ["u1", "   "]}, "user_names"),
        ({"account_ids": [1], "user_names": [f"u{i}" for i in range(31)]}, "user_names"),
    ],
)
def test_batch_ram_users_validation(client, admin_headers, payload, field):
    resp = client.post(
        "/api/cloud-tools/ram/users/batch", headers=admin_headers, json=payload
    )
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert field in {e["field"] for e in body["data"]["errors"]}


def test_batch_ram_users_null_body(client, admin_headers):
    resp = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=admin_headers,
        data="null",
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert "请求体必须为 JSON" in resp.get_json()["message"]


def test_batch_ram_users_all_providers_normalized(
    client, admin_headers, seed_account, fake_clients, app
):
    aliyun_id = seed_account("pytest-ct-aliyun", "aliyun")
    huawei_id = seed_account("pytest-ct-huawei", "huaweicloud")
    tencent_id = seed_account("pytest-ct-tencent", "tencentcloud")
    volc_id = seed_account("pytest-ct-volc", "volcengine")

    fake_clients["RAM"]._result = [{
        "UserName": "ali-user", "UserId": "uid-1", "Comments": "备注",
        "DisplayName": "显示名", "MobilePhone": "13800000000",
        "Email": "ali@example.com", "LastLoginDate": "2026-01-01",
    }]
    fake_clients["HwyunIAM"]._result = [{
        "name": "hw-user", "id": "uid-2", "description": "华为备注",
    }]
    fake_clients["CAM"]._result = [{
        "Name": "tc-user", "Uin": 123456, "Remark": "腾讯备注",
        "PhoneNum": "13900000000", "Email": "tc@example.com",
        "RecentlyLoginTime": "2026-01-02",
    }]
    fake_clients["VolcIAM"]._result = [{
        "user_name": "volc-user", "id": 654321, "description": "火山备注",
        "display_name": "火山显示", "mobile_phone": "13700000000",
        "email": "volc@example.com", "update_date": "2026-01-03",
    }]

    resp = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=admin_headers,
        json={
            "account_ids": [aliyun_id, huawei_id, tencent_id, volc_id],
            "user_names": ["ali-user", "hw-user"],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    results = body["data"]
    assert [r["account_id"] for r in results] == [aliyun_id, huawei_id, tencent_id, volc_id]
    assert [r["cloud_provider"] for r in results] == [
        "aliyun", "huaweicloud", "tencentcloud", "volcengine",
    ]
    assert all(r["error"] is None for r in results)

    ali_user = results[0]["users"][0]
    assert ali_user == {
        "user_name": "ali-user",
        "user_id": "uid-1",
        "description": "备注",
        "display_name": "显示名",
        "phone_number": "13800000000",
        "email": "ali@example.com",
        "last_login_date": "2026-01-01",
    }
    assert results[1]["users"][0]["user_name"] == "hw-user"
    tc_user = results[2]["users"][0]
    assert tc_user["user_id"] == "123456"
    assert tc_user["last_login_date"] == "2026-01-02"
    volc_user = results[3]["users"][0]
    assert volc_user["user_id"] == "654321"
    assert volc_user["last_login_date"] == "2026-01-03"

    # 凭证经解密传入客户端；各厂商调用参数符合约定
    assert fake_clients["RAM"].instances[0].kwargs == {
        "access_key": "fake-ak-not-real", "secret_key": "fake-sk-not-real",
    }
    assert fake_clients["VolcIAM"].instances[0].kwargs == {
        "access_key": "fake-ak-not-real",
        "secret_key": "fake-sk-not-real",
        "region_id": "cn-beijing",
    }
    assert fake_clients["CAM"].calls[0][0] == ["ali-user", "hw-user"]
    assert fake_clients["CAM"].calls[0][1]["limit"] == app.config["CLOUD_TOOL_QUERY_LIMIT"]
    assert fake_clients["VolcIAM"].calls[0][1]["max_concurrency"] == app.config[
        "CLOUD_TOOL_MAX_CONCURRENCY"
    ]
    # CID v2.4.0：四类客户端构造后均置 strict=True
    for cls in fake_clients.values():
        assert cls.instances
        assert all(inst.strict is True for inst in cls.instances)


def test_batch_ram_users_partial_failure_and_invalid_accounts(
    client, admin_headers, seed_account, fake_clients
):
    aliyun_id = seed_account("pytest-ct-part-ali", "aliyun")
    huawei_id = seed_account("pytest-ct-part-hw", "huaweicloud")
    fakecloud_id = seed_account("pytest-ct-fakecloud", "fakecloud")

    fake_clients["RAM"]._error = RuntimeError("ram boom")
    fake_clients["HwyunIAM"]._result = [{"name": "hw-ok", "id": "uid-ok"}]

    resp = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=admin_headers,
        json={
            "account_ids": [aliyun_id, huawei_id, fakecloud_id, 999999],
            "user_names": ["u1"],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    results = resp.get_json()["data"]
    by_id = {r["account_id"]: r for r in results}
    assert by_id[aliyun_id]["error"] == "ram boom"
    assert by_id[aliyun_id]["users"] == []
    assert by_id[huawei_id]["error"] is None
    assert by_id[huawei_id]["users"][0]["user_name"] == "hw-ok"
    assert "not found or unsupported cloud provider" in by_id[fakecloud_id]["error"]
    assert "not found or unsupported cloud provider" in by_id[999999]["error"]
    assert by_id[999999]["users"] == []


def test_batch_ram_users_only_invalid_accounts(client, admin_headers, seed_account):
    fakecloud_id = seed_account("pytest-ct-only-fake", "fakecloud")
    resp = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=admin_headers,
        json={"account_ids": [fakecloud_id], "user_names": ["u1"]},
    )
    assert resp.status_code == 200
    results = resp.get_json()["data"]
    assert len(results) == 1
    assert results[0]["account_id"] == fakecloud_id
    assert results[0]["users"] == []
    assert "not found or unsupported cloud provider" in results[0]["error"]


# ---------------------------------------------------------------------------
# 火山云地域
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_volc_ecs(monkeypatch):
    state = {"instances": [], "result": [], "error": None}

    class FakeVolcECS:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.strict = False
            state["instances"].append(self)

        async def fetch_regions(self, raw_data=False):
            state["calls_raw_data"] = raw_data
            if state["error"] is not None:
                raise state["error"]
            return list(state["result"])

    monkeypatch.setattr(cloud_tool_service, "VolcECS", FakeVolcECS)
    return state


def test_volcengine_regions_requires_auth(client):
    resp = client.get("/api/cloud-tools/volcengine/regions")
    assert resp.status_code == 401


def test_volcengine_regions_sorted_and_account_selection(
    client, admin_headers, seed_account, fake_volc_ecs
):
    seed_account("pytest-ct-volc-region", "volcengine")
    fake_volc_ecs["result"] = [
        {"region_id": "cn-shanghai"}, {"region_id": "cn-beijing"},
    ]

    resp = client.get("/api/cloud-tools/volcengine/regions", headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["data"] == [
        {"region_id": "cn-beijing"}, {"region_id": "cn-shanghai"},
    ]
    assert fake_volc_ecs["instances"][0].kwargs == {
        "access_key": "fake-ak-not-real", "secret_key": "fake-sk-not-real",
    }
    assert fake_volc_ecs["calls_raw_data"] is True
    assert fake_volc_ecs["instances"][0].strict is True

    by_account = client.get(
        "/api/cloud-tools/volcengine/regions?account=pytest-ct-volc-region",
        headers=admin_headers,
    )
    assert by_account.status_code == 200

    missing = client.get(
        "/api/cloud-tools/volcengine/regions?account=pytest-no-such-account",
        headers=admin_headers,
    )
    assert missing.status_code == 400
    assert missing.get_json()["code"] == "Validation_Error"
    assert "云账号 'pytest-no-such-account' 不存在" in missing.get_json()["message"]


def test_volcengine_regions_non_volc_account_and_no_account(
    client, admin_headers, seed_account, fake_volc_ecs
):
    aliyun_id = seed_account("pytest-ct-volc-wrongprovider", "aliyun")
    assert aliyun_id
    wrong = client.get(
        "/api/cloud-tools/volcengine/regions?account=pytest-ct-volc-wrongprovider",
        headers=admin_headers,
    )
    assert wrong.status_code == 400
    assert "不是火山引擎账号" in wrong.get_json()["message"]

    # 无任何火山账号 → 404（全新测试库仅有该 aliyun 账号）
    none = client.get("/api/cloud-tools/volcengine/regions", headers=admin_headers)
    assert none.status_code == 404
    assert none.get_json()["code"] == "Resource_Not_Found"
    assert "火山引擎账号不存在" in none.get_json()["message"]


# ---------------------------------------------------------------------------
# IP 实例详情
# ---------------------------------------------------------------------------

def test_query_ip_instances_entry_validation(client, user_headers, seed_account):
    no_auth = client.post("/api/cloud-tools/ip/instances", json={})
    assert no_auth.status_code == 401

    null_body = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400

    base = {
        "account_id": 1,
        "ip_version": "ipv4",
        "region_id": "cn-hangzhou",
    }
    # 两个过滤条件均缺省 → 模型级校验失败
    neither = client.post("/api/cloud-tools/ip/instances", headers=user_headers, json=base)
    assert neither.status_code == 400
    assert neither.get_json()["code"] == "Validation_Error"
    assert any(e["field"] is None for e in neither.get_json()["data"]["errors"])

    bad_version = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={**base, "ip_version": "ipv5", "instance_ids": ["eip-1"]},
    )
    assert bad_version.status_code == 400
    assert "ip_version" in {e["field"] for e in bad_version.get_json()["data"]["errors"]}

    empty_list = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={**base, "instance_ids": [], "ip_addresses": []},
    )
    assert empty_list.status_code == 400

    too_many = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={**base, "instance_ids": [f"eip-{i}" for i in range(101)]},
    )
    assert too_many.status_code == 400

    missing_account = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={**base, "account_id": 999999, "instance_ids": ["eip-1"]},
    )
    assert missing_account.status_code == 404
    assert "云账号（ID：999999）不存在" in missing_account.get_json()["message"]

    huawei_id = seed_account("pytest-ct-ip-hw", "huaweicloud")
    not_aliyun = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={**base, "account_id": huawei_id, "instance_ids": ["eip-1"]},
    )
    assert not_aliyun.status_code == 400
    assert "仅支持阿里云账号" in not_aliyun.get_json()["message"]


def test_query_ip_instances_success_with_mocked_internal(
    client, user_headers, seed_account, monkeypatch
):
    aliyun_id = seed_account("pytest-ct-ip-ok", "aliyun")
    captured = {}

    def fake_internal(account, ip_version, region_id, instance_ids=None, ip_addresses=None):
        captured.update({
            "account_id": account.id,
            "ip_version": ip_version,
            "region_id": region_id,
            "instance_ids": instance_ids,
            "ip_addresses": ip_addresses,
        })
        return [{"eip_id": "fake-eip-1", "eip_address": "203.0.113.5"}]

    monkeypatch.setattr(cloud_tool_service, "_query_ip_instance_info_internal", fake_internal)
    resp = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={
            "account_id": aliyun_id,
            "ip_version": "ipv4",
            "region_id": "cn-hangzhou",
            "instance_ids": ["fake-eip-1"],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data == {"total": 1, "items": [{"eip_id": "fake-eip-1", "eip_address": "203.0.113.5"}]}
    assert captured == {
        "account_id": aliyun_id,
        "ip_version": "ipv4",
        "region_id": "cn-hangzhou",
        "instance_ids": ["fake-eip-1"],
        "ip_addresses": None,
    }


# ---------------------------------------------------------------------------
# IP 地理位置定位
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_antiddos(monkeypatch):
    state = {"instances": [], "calls": [], "result": [], "error": None}

    class FakeAntiDDoS:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.strict = False
            state["instances"].append(self)

        async def fetch_eip_location_batch_async(self, **kwargs):
            state["calls"].append(kwargs)
            if state["error"] is not None:
                raise state["error"]
            return list(state["result"])

    monkeypatch.setattr(cloud_tool_service, "AntiDDoS", FakeAntiDDoS)
    return state


@pytest.mark.parametrize(
    "payload",
    [
        {"account_ids": [], "ip_addresses": ["203.0.113.1"]},
        {"account_ids": [1, 1], "ip_addresses": ["203.0.113.1"]},
        {"account_ids": list(range(1, 22)), "ip_addresses": ["203.0.113.1"]},
        {"account_ids": [1], "ip_addresses": []},
        {"account_ids": [1], "ip_addresses": ["203.0.113.1", "203.0.113.1"]},
        {"account_ids": [1], "ip_addresses": [f"203.0.113.{i}" for i in range(1, 12)]},
    ],
)
def test_ip_location_entry_validation(client, user_headers, payload):
    for url in (
        "/api/cloud-tools/ip/location/batch",
        "/api/cloud-tools/ip/location/batch-with-details",
    ):
        resp = client.post(url, headers=user_headers, json=payload)
        assert resp.status_code == 400, (url, payload, resp.get_json())
        assert resp.get_json()["code"] == "Validation_Error"


def test_ip_location_batch_success_and_invalid_accounts(
    client, user_headers, seed_account, fake_antiddos
):
    aliyun_id = seed_account("pytest-ct-loc-ali", "aliyun")
    huawei_id = seed_account("pytest-ct-loc-hw", "huaweicloud")
    fake_antiddos["result"] = [{
        "InstanceId": "i-fake-1", "InstanceType": "eip",
        "InternetIp": "203.0.113.5", "Region": "cn-hangzhou",
    }]

    resp = client.post(
        "/api/cloud-tools/ip/location/batch",
        headers=user_headers,
        json={
            "account_ids": [aliyun_id, huawei_id, 999999],
            "ip_addresses": ["203.0.113.5"],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    results = {r["account_id"]: r for r in resp.get_json()["data"]}
    assert results[aliyun_id]["error"] is None
    assert results[aliyun_id]["items"] == [{
        "InstanceId": "i-fake-1", "InstanceType": "eip",
        "InternetIp": "203.0.113.5", "Region": "cn-hangzhou",
    }]
    assert "not found or not aliyun" in results[huawei_id]["error"]
    assert results[huawei_id]["items"] == []
    assert "not found or not aliyun" in results[999999]["error"]

    assert fake_antiddos["instances"][0].kwargs == {
        "access_key": "fake-ak-not-real", "secret_key": "fake-sk-not-real",
    }
    assert fake_antiddos["instances"][0].strict is True
    assert fake_antiddos["calls"][0] == {
        "ip_addresses": ["203.0.113.5"],
        "region_id": "cn-hangzhou",
        "auto_accumulate": False,
    }


def test_ip_location_batch_client_exception(client, user_headers, seed_account, fake_antiddos):
    aliyun_id = seed_account("pytest-ct-loc-err", "aliyun")
    fake_antiddos["error"] = RuntimeError("antiddos boom")
    resp = client.post(
        "/api/cloud-tools/ip/location/batch",
        headers=user_headers,
        json={"account_ids": [aliyun_id], "ip_addresses": ["203.0.113.5"]},
    )
    assert resp.status_code == 200
    result = resp.get_json()["data"][0]
    assert result["error"] == "antiddos boom"
    assert result["items"] == []


def test_ip_location_with_details_fallback_mapping(
    client, user_headers, seed_account, fake_antiddos, monkeypatch
):
    aliyun_id = seed_account("pytest-ct-loc-detail", "aliyun")
    fake_antiddos["result"] = [{
        "InstanceId": "i-fake-1", "InstanceType": "eip", "InstanceName": "实例名",
        "InternetIp": "203.0.113.5", "Region": "cn-hangzhou",
    }]
    # 详情查不到时用定位条目兜底映射（ECS 直挂公网 IP 场景）
    monkeypatch.setattr(
        cloud_tool_service,
        "_query_ip_instance_info_internal",
        lambda **kwargs: [],
    )

    resp = client.post(
        "/api/cloud-tools/ip/location/batch-with-details",
        headers=user_headers,
        json={"account_ids": [aliyun_id], "ip_addresses": ["203.0.113.5"]},
    )
    assert resp.status_code == 200, resp.get_json()
    result = resp.get_json()["data"][0]
    assert result["account_id"] == aliyun_id
    assert result["error"] is None
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["eip_id"] is None
    assert item["eip_address"] == "203.0.113.5"
    assert item["target_instance_id"] == "i-fake-1"
    assert item["target_instance_name"] == "实例名"
    assert item["instance_type"] == "eip"
    assert item["region_id"] == "cn-hangzhou"


# ---------------------------------------------------------------------------
# CID v2.4.0 strict：按账号容错保留，CIDError 行级 error 用结构化英文摘要
# ---------------------------------------------------------------------------

def test_batch_ram_users_cid_error_row_structured(
    client, admin_headers, seed_account, fake_clients
):
    aliyun_id = seed_account("pytest-ct-cid-row", "aliyun")
    fake_clients["RAM"]._error = CIDServerError(
        "fake upstream failure", cloud="aliyun", module="RAM",
        method="fetch_users_batch_async", code="Fake.Code",
        request_id="fake-req-001", region_id=None,
    )
    resp = client.post(
        "/api/cloud-tools/ram/users/batch",
        headers=admin_headers,
        json={"account_ids": [aliyun_id], "user_names": ["u1"]},
    )
    # 批次仍 200，单账号失败在行内 error 标出
    assert resp.status_code == 200, resp.get_json()
    row = resp.get_json()["data"][0]
    assert row["users"] == []
    assert row["error"] == (
        "CIDServerError: cloud=aliyun module=RAM method=fetch_users_batch_async "
        "code=Fake.Code request_id=fake-req-001: fake upstream failure"
    )
    assert fake_clients["RAM"].instances[0].strict is True


def test_ip_location_batch_cid_error_row_structured(
    client, user_headers, seed_account, fake_antiddos
):
    aliyun_id = seed_account("pytest-ct-loc-cid-row", "aliyun")
    fake_antiddos["error"] = CIDPermissionError(
        "fake permission denied", cloud="aliyun", module="AntiDDoS",
        method="fetch_eip_location_batch_async", code="Fake.Code",
        request_id="fake-req-002", region_id=None,
    )
    resp = client.post(
        "/api/cloud-tools/ip/location/batch",
        headers=user_headers,
        json={"account_ids": [aliyun_id], "ip_addresses": ["203.0.113.5"]},
    )
    assert resp.status_code == 200, resp.get_json()
    row = resp.get_json()["data"][0]
    assert row["items"] == []
    assert row["error"].startswith("CIDPermissionError: ")
    assert "cloud=aliyun" in row["error"]
    assert "code=Fake.Code" in row["error"]
    assert "fake permission denied" in row["error"]


def test_ip_location_with_details_cid_error_row_structured(
    client, user_headers, seed_account, fake_antiddos, monkeypatch
):
    aliyun_id = seed_account("pytest-ct-detail-cid-row", "aliyun")
    fake_antiddos["result"] = [{
        "InstanceId": "i-fake-1", "InstanceType": "eip",
        "InternetIp": "203.0.113.5", "Region": "cn-hangzhou",
    }]

    def boom(**kwargs):
        raise CIDServerError(
            "fake detail failure", cloud="aliyun", module="EIP",
            method="fetch_instance_info", code="Fake.Detail",
            request_id="fake-req-003", region_id="cn-hangzhou",
        )

    monkeypatch.setattr(cloud_tool_service, "_query_ip_instance_info_internal", boom)
    resp = client.post(
        "/api/cloud-tools/ip/location/batch-with-details",
        headers=user_headers,
        json={"account_ids": [aliyun_id], "ip_addresses": ["203.0.113.5"]},
    )
    assert resp.status_code == 200, resp.get_json()
    row = resp.get_json()["data"][0]
    assert row["error"].startswith(
        "Query details for region cn-hangzhou failed: CIDServerError: ")
    assert "code=Fake.Detail" in row["error"]
    assert "request_id=fake-req-003" in row["error"]


def test_query_ip_internal_aliyun_client_strict(monkeypatch):
    from types import SimpleNamespace

    created = []

    class FakeEIP:
        def __init__(self, ak, sk):
            self.ak = ak
            self.sk = sk
            self.strict = False
            created.append(self)

        async def fetch_instance_info(self, **kwargs):
            return []

    monkeypatch.setattr(cloud_tool_service, "AliyunEIP", FakeEIP)
    account = SimpleNamespace(ak="fake-ak-not-real", sk="fake-sk-not-real",
                              cloud_provider="aliyun")
    items = cloud_tool_service._query_ip_instance_info_internal(
        account=account, ip_version="ipv4", region_id="cn-hangzhou",
        instance_ids=["eip-fake-1"],
    )
    assert items == []
    assert len(created) == 1 and created[0].strict is True


def test_volcengine_regions_cid_error_translated_to_502(
    client, admin_headers, seed_account, fake_volc_ecs
):
    seed_account("pytest-ct-volc-region-cid", "volcengine")
    fake_volc_ecs["error"] = CIDPermissionError(
        "fake permission denied", cloud="volcengine", module="ECS",
        method="fetch_regions", code="Fake.Code",
        request_id="fake-req-004", region_id=None,
    )
    resp = client.get("/api/cloud-tools/volcengine/regions", headers=admin_headers)
    assert resp.status_code == 502, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Cloud_Upstream_Error"
    assert body["message"] == "云平台权限不足（volcengine，Fake.Code）"
    assert fake_volc_ecs["instances"][0].strict is True


def test_query_ip_instances_cid_error_translated_to_502(
    client, user_headers, seed_account, monkeypatch
):
    aliyun_id = seed_account("pytest-ct-ip-cid", "aliyun")

    def boom(**kwargs):
        raise CIDServerError(
            "fake upstream failure", cloud="aliyun", module="EIP",
            method="fetch_instance_info", code="Fake.Code",
            request_id="fake-req-005", region_id="cn-hangzhou",
        )

    monkeypatch.setattr(cloud_tool_service, "_query_ip_instance_info_internal", boom)
    resp = client.post(
        "/api/cloud-tools/ip/instances",
        headers=user_headers,
        json={
            "account_id": aliyun_id,
            "ip_version": "ipv4",
            "region_id": "cn-hangzhou",
            "instance_ids": ["fake-eip-1"],
        },
    )
    assert resp.status_code == 502, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Cloud_Upstream_Error"
    assert body["message"] == "云平台服务异常（aliyun，Fake.Code）"
