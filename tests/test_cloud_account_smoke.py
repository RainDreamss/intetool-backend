"""cloud_account 模块接口冒烟：CRUD、AK/SK 不回显与加密落库、en_name 唯一冲突、校验与权限。"""
import pytest

from tests.conftest import login


def _payload(en_name="pytest-aliyun-smoke", **overrides):
    data = {
        "cn_name": "测试阿里云账号",
        "en_name": en_name,
        "ak": "fake-ak-not-real",
        "sk": "fake-sk-not-real",
        "cloud_provider": "aliyun",
        "allowed_roles": ["admin", "oper"],
    }
    data.update(overrides)
    return data


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user("pytest_oper_ca", role="oper")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


def _create_account(client, admin_headers, **overrides):
    return client.post(
        "/api/cloud-accounts", headers=admin_headers, json=_payload(**overrides)
    )


def test_list_accounts_requires_auth(client):
    resp = client.get("/api/cloud-accounts")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Missing_Token"


def test_create_list_get_account_no_secret_echo(client, admin_headers, app):
    created = _create_account(client, admin_headers)
    assert created.status_code == 201, created.get_json()
    body = created.get_json()
    assert body["code"] == "success"
    data = body["data"]
    assert data["en_name"] == "pytest-aliyun-smoke"
    assert data["cn_name"] == "测试阿里云账号"
    assert data["cloud_provider"] == "aliyun"
    assert data["allowed_roles"] == ["admin", "oper"]
    assert "ak" not in data and "sk" not in data
    assert "fake-ak-not-real" not in created.get_data(as_text=True)
    assert "fake-sk-not-real" not in created.get_data(as_text=True)

    # 库内 ak/sk 为密文，模型属性可解出明文
    with app.app_context():
        from app.dao.cloud_account_dao import CloudAccountDAO
        account = CloudAccountDAO.get_by_en_name("pytest-aliyun-smoke")
        assert account is not None
        assert account._ak != "fake-ak-not-real"
        assert account._sk != "fake-sk-not-real"
        assert account.ak == "fake-ak-not-real"
        assert account.sk == "fake-sk-not-real"

    listed = client.get("/api/cloud-accounts", headers=admin_headers)
    assert listed.status_code == 200
    lbody = listed.get_json()
    assert lbody["code"] == "success"
    assert lbody["data"]["pagination"]["total"] == 1
    assert lbody["data"]["items"][0]["en_name"] == "pytest-aliyun-smoke"
    assert "fake-sk-not-real" not in listed.get_data(as_text=True)

    filtered = client.get(
        "/api/cloud-accounts?en_name=yun&cloud_provider=aliyun", headers=admin_headers
    )
    assert filtered.status_code == 200
    assert filtered.get_json()["data"]["pagination"]["total"] == 1

    no_match = client.get(
        "/api/cloud-accounts?cloud_provider=tencentcloud", headers=admin_headers
    )
    assert no_match.status_code == 200
    assert no_match.get_json()["data"]["pagination"]["total"] == 0
    assert no_match.get_json()["data"]["items"] == []

    account_id = data["id"]
    detail = client.get(f"/api/cloud-accounts/{account_id}", headers=admin_headers)
    assert detail.status_code == 200
    ddata = detail.get_json()["data"]
    assert ddata["id"] == account_id
    assert "ak" not in ddata and "sk" not in ddata


def test_create_account_default_allowed_roles_check_and_validation(client, admin_headers):
    # allowed_roles 显式缺省时 schema 默认 ["admin"]
    resp = client.post(
        "/api/cloud-accounts",
        headers=admin_headers,
        json={
            "cn_name": "默认角色账号",
            "en_name": "pytest-default-role",
            "ak": "fake-ak-not-real",
            "sk": "fake-sk-not-real",
            "cloud_provider": "huaweicloud",
        },
    )
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["data"]["allowed_roles"] == ["admin"]

    invalid_cases = [
        ({"en_name": "AB"}, "en_name"),
        ({"en_name": "1badname"}, "en_name"),
        ({"en_name": "bad space"}, "en_name"),
        ({"ak": "short"}, "ak"),
        ({"sk": "short"}, "sk"),
        ({"cn_name": "   "}, "cn_name"),
        ({"cn_name": "x" * 65}, "cn_name"),
        ({"cloud_provider": "unknowncloud"}, "cloud_provider"),
        ({"allowed_roles": ["admin", "root"]}, "allowed_roles"),
    ]
    for overrides, field in invalid_cases:
        bad = _create_account(
            client, admin_headers,
            en_name=overrides.get("en_name", "pytest-invalid-case"),
            **{k: v for k, v in overrides.items() if k != "en_name"},
        )
        assert bad.status_code == 400, (overrides, bad.get_json())
        bbody = bad.get_json()
        assert bbody["code"] == "Validation_Error"
        assert field in {e["field"] for e in bbody["data"]["errors"]}, (overrides, bbody)


def test_create_account_duplicate_en_name_conflict(client, admin_headers):
    first = _create_account(client, admin_headers, en_name="pytest-dup-account")
    assert first.status_code == 201

    dup = _create_account(client, admin_headers, en_name="pytest-dup-account")
    assert dup.status_code == 409
    body = dup.get_json()
    assert body["code"] == "Conflict"
    assert body["message"] == "该英文名称的云账号已存在"

    # 冲突回滚后原账号仍可查
    listed = client.get(
        "/api/cloud-accounts?en_name=pytest-dup-account", headers=admin_headers
    )
    assert listed.get_json()["data"]["pagination"]["total"] == 1


def test_create_account_permissions_and_body(client, user_headers, oper_headers, admin_headers):
    forbidden = _create_account(client, user_headers, en_name="pytest-forbidden-ca")
    assert forbidden.status_code == 403
    assert forbidden.get_json()["code"] == "Insufficient_Permissions"

    oper_forbidden = _create_account(client, oper_headers, en_name="pytest-oper-ca")
    assert oper_forbidden.status_code == 403

    null_body = client.post(
        "/api/cloud-accounts",
        headers=admin_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400
    assert "请求体必须为 JSON" in null_body.get_json()["message"]


def test_get_account_permissions_and_not_found(client, admin_headers, oper_headers, user_headers):
    created = _create_account(client, admin_headers, en_name="pytest-get-perm")
    account_id = created.get_json()["data"]["id"]

    assert client.get(
        f"/api/cloud-accounts/{account_id}", headers=oper_headers
    ).status_code == 200

    denied = client.get(f"/api/cloud-accounts/{account_id}", headers=user_headers)
    assert denied.status_code == 403
    assert denied.get_json()["code"] == "Insufficient_Permissions"

    missing = client.get("/api/cloud-accounts/999999", headers=admin_headers)
    assert missing.status_code == 404
    assert "云账号（ID：999999）不存在" in missing.get_json()["message"]


def test_update_account_fields_and_secret_rotation(client, admin_headers, app):
    created = _create_account(client, admin_headers, en_name="pytest-update-ca")
    account_id = created.get_json()["data"]["id"]

    resp = client.put(
        f"/api/cloud-accounts/{account_id}",
        headers=admin_headers,
        json={
            "cn_name": "更新后的账号",
            "ak": "rotated-ak-not-real",
            "sk": "rotated-sk-not-real",
            "cloud_provider": "tencentcloud",
            "allowed_roles": ["oper"],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["cn_name"] == "更新后的账号"
    assert data["cloud_provider"] == "tencentcloud"
    assert data["allowed_roles"] == ["oper"]
    assert "ak" not in data and "sk" not in data
    assert "rotated-sk-not-real" not in resp.get_data(as_text=True)

    with app.app_context():
        from app.dao.cloud_account_dao import CloudAccountDAO
        account = CloudAccountDAO.get_by_id(account_id)
        assert account.ak == "rotated-ak-not-real"
        assert account.sk == "rotated-sk-not-real"

    # 仅更新 cn_name，其他字段保持不变
    partial = client.put(
        f"/api/cloud-accounts/{account_id}",
        headers=admin_headers,
        json={"cn_name": "仅改名"},
    )
    assert partial.status_code == 200
    pdata = partial.get_json()["data"]
    assert pdata["cn_name"] == "仅改名"
    assert pdata["cloud_provider"] == "tencentcloud"
    assert pdata["allowed_roles"] == ["oper"]


def test_update_account_invalid_and_not_found(client, admin_headers, user_headers):
    created = _create_account(client, admin_headers, en_name="pytest-update-err")
    account_id = created.get_json()["data"]["id"]

    bad = client.put(
        f"/api/cloud-accounts/{account_id}",
        headers=admin_headers,
        json={"ak": "short"},
    )
    assert bad.status_code == 400
    assert bad.get_json()["code"] == "Validation_Error"

    forbidden = client.put(
        f"/api/cloud-accounts/{account_id}",
        headers=user_headers,
        json={"cn_name": "越权"},
    )
    assert forbidden.status_code == 403

    missing = client.put(
        "/api/cloud-accounts/999999",
        headers=admin_headers,
        json={"cn_name": "不存在"},
    )
    assert missing.status_code == 404
    assert "云账号（ID：999999）不存在" in missing.get_json()["message"]

    null_body = client.put(
        f"/api/cloud-accounts/{account_id}",
        headers=admin_headers,
        data="null",
        content_type="application/json",
    )
    assert null_body.status_code == 400
    assert "请求体必须为 JSON" in null_body.get_json()["message"]


def test_delete_account_and_permissions(client, admin_headers, user_headers):
    created = _create_account(client, admin_headers, en_name="pytest-delete-ca")
    account_id = created.get_json()["data"]["id"]

    forbidden = client.delete(
        f"/api/cloud-accounts/{account_id}", headers=user_headers
    )
    assert forbidden.status_code == 403

    resp = client.delete(f"/api/cloud-accounts/{account_id}", headers=admin_headers)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["message"] == "云账号已删除"

    assert client.get(
        f"/api/cloud-accounts/{account_id}", headers=admin_headers
    ).status_code == 404
    again = client.delete(f"/api/cloud-accounts/{account_id}", headers=admin_headers)
    assert again.status_code == 404
    assert "云账号（ID：{0}）不存在".format(account_id) in again.get_json()["message"]
