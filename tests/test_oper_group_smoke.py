"""oper_group 模块接口冒烟：公开查询、CRUD、gid/op_group 唯一冲突、校验与权限。"""
import pytest

from tests.conftest import login


def _payload(gid=101, op_group="支付服务", owner="张三", **overrides):
    data = {
        "gid": gid,
        "op_group": op_group,
        "owner": owner,
        "backup_oper": "李四",
        "description": "示例业务组",
    }
    data.update(overrides)
    return data


def _create(client, headers, **overrides):
    return client.post("/api/oper-groups", headers=headers, json=_payload(**overrides))


@pytest.fixture()
def guest_headers(client, make_user):
    creds = make_user("pytest_guest_og", role="guest")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user("pytest_oper_og", role="oper")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


def test_list_oper_groups_public_with_filters(client, admin_headers):
    assert _create(client, admin_headers, gid=201, op_group="支付服务", owner="张三").status_code == 201
    assert _create(
        client, admin_headers, gid=202, op_group="订单服务", owner="李四", backup_oper="王五"
    ).status_code == 201

    resp = client.get("/api/oper-groups?page=1&per_page=10")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["code"] == "success"
    assert body["message"] == "成功"
    assert body["data"]["pagination"] == {
        "page": 1, "per_page": 10, "total": 2, "total_pages": 1,
    }
    assert {g["gid"] for g in body["data"]["items"]} == {201, 202}

    by_name = client.get("/api/oper-groups?op_group=支付")
    assert [g["gid"] for g in by_name.get_json()["data"]["items"]] == [201]

    by_owner = client.get("/api/oper-groups?owner=李四")
    assert [g["gid"] for g in by_owner.get_json()["data"]["items"]] == [202]

    by_backup = client.get("/api/oper-groups?backup_oper=王五")
    assert [g["gid"] for g in by_backup.get_json()["data"]["items"]] == [202]


def test_list_oper_groups_pagination_validation(client):
    resp = client.get("/api/oper-groups?page=0")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "Validation_Error"
    assert "page" in {e["field"] for e in resp.get_json()["data"]["errors"]}

    resp2 = client.get("/api/oper-groups?per_page=101")
    assert resp2.status_code == 400
    assert "per_page" in {e["field"] for e in resp2.get_json()["data"]["errors"]}


def test_create_oper_group_success_and_get(client, admin_headers, user_headers, oper_headers):
    resp = _create(client, user_headers, gid=301, op_group="库存服务", owner="王五")
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()["data"]
    assert data == {
        "gid": 301,
        "op_group": "库存服务",
        "owner": "王五",
        "backup_oper": "李四",
        "description": "示例业务组",
    }

    # oper / admin 也可创建
    assert _create(client, oper_headers, gid=302, op_group="结算服务").status_code == 201
    assert _create(client, admin_headers, gid=303, op_group="风控服务").status_code == 201

    # 详情接口公开
    detail = client.get("/api/oper-groups/301")
    assert detail.status_code == 200
    assert detail.get_json()["data"]["op_group"] == "库存服务"

    missing = client.get("/api/oper-groups/999999")
    assert missing.status_code == 404
    assert missing.get_json()["code"] == "Resource_Not_Found"
    assert "运维组（ID：999999）不存在" in missing.get_json()["message"]


def test_create_oper_group_requires_auth_and_role(client, guest_headers):
    no_auth = _create(client, {}, gid=401)
    assert no_auth.status_code == 401
    assert no_auth.get_json()["code"] == "Missing_Token"

    guest = _create(client, guest_headers, gid=402)
    assert guest.status_code == 403
    assert guest.get_json()["code"] == "Insufficient_Permissions"


def test_create_oper_group_unique_conflicts(client, admin_headers):
    assert _create(client, admin_headers, gid=501, op_group="唯一组A").status_code == 201

    dup_gid = _create(client, admin_headers, gid=501, op_group="唯一组B")
    assert dup_gid.status_code == 409
    assert dup_gid.get_json()["code"] == "Conflict"
    assert "GID 501 已存在" in dup_gid.get_json()["message"]

    dup_name = _create(client, admin_headers, gid=502, op_group="唯一组A")
    assert dup_name.status_code == 409
    assert dup_name.get_json()["code"] == "Conflict"
    assert "OP Group '唯一组A' 已存在" in dup_name.get_json()["message"]

    # 冲突未写入新记录
    listed = client.get("/api/oper-groups")
    assert listed.get_json()["data"]["pagination"]["total"] == 1


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"gid": 0}, "gid"),
        ({"gid": -3}, "gid"),
        ({"op_group": "   "}, "op_group"),
        ({"op_group": "名" * 101}, "op_group"),
        ({"owner": "   "}, "owner"),
        ({"backup_oper": ""}, "backup_oper"),
        ({"description": "x" * 1001}, "description"),
    ],
)
def test_create_oper_group_validation_errors(client, admin_headers, overrides, field):
    payload = _payload(gid=601)
    payload.update(overrides)
    resp = client.post("/api/oper-groups", headers=admin_headers, json=payload)
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert field in {e["field"] for e in body["data"]["errors"]}


def test_create_oper_group_null_body(client, admin_headers):
    resp = client.post(
        "/api/oper-groups",
        headers=admin_headers,
        data="null",
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert "请求体必须为 JSON" in resp.get_json()["message"]


def test_update_oper_group_success_and_conflict(client, admin_headers):
    assert _create(client, admin_headers, gid=701, op_group="组七一", owner="张三").status_code == 201
    assert _create(client, admin_headers, gid=702, op_group="组七二", owner="李四").status_code == 201

    resp = client.put(
        "/api/oper-groups/701",
        headers=admin_headers,
        json={"op_group": "组七一改", "owner": "王五", "backup_oper": "赵六", "description": "新描述"},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["op_group"] == "组七一改"
    assert data["owner"] == "王五"
    assert data["backup_oper"] == "赵六"
    assert data["description"] == "新描述"

    # 改成与另一组同名 → 409
    conflict = client.put(
        "/api/oper-groups/701", headers=admin_headers, json={"op_group": "组七二"}
    )
    assert conflict.status_code == 409
    assert conflict.get_json()["code"] == "Conflict"
    assert "已被其他运维组使用" in conflict.get_json()["message"]

    # 保持自身同名不算冲突
    same = client.put(
        "/api/oper-groups/701", headers=admin_headers, json={"op_group": "组七一改"}
    )
    assert same.status_code == 200
    assert same.get_json()["data"]["op_group"] == "组七一改"


def test_update_oper_group_errors_and_permissions(client, admin_headers, guest_headers):
    assert _create(client, admin_headers, gid=801, op_group="组八一").status_code == 201

    empty_obj = client.put("/api/oper-groups/801", headers=admin_headers, json={})
    assert empty_obj.status_code == 400
    assert "请求体必须为 JSON" in empty_obj.get_json()["message"]

    unknown_only = client.put(
        "/api/oper-groups/801", headers=admin_headers, json={"unknown_field": "x"}
    )
    assert unknown_only.status_code == 400
    assert "至少提供一个可更新字段" in unknown_only.get_json()["message"]

    bad = client.put(
        "/api/oper-groups/801", headers=admin_headers, json={"op_group": "   "}
    )
    assert bad.status_code == 400

    missing = client.put(
        "/api/oper-groups/999999", headers=admin_headers, json={"owner": "无人"}
    )
    assert missing.status_code == 404
    assert "运维组（ID：999999）不存在" in missing.get_json()["message"]

    guest = client.put(
        "/api/oper-groups/801", headers=guest_headers, json={"owner": "越权"}
    )
    assert guest.status_code == 403
    assert guest.get_json()["code"] == "Insufficient_Permissions"

    no_auth = client.put("/api/oper-groups/801", json={"owner": "未登录"})
    assert no_auth.status_code == 401


def test_delete_oper_group_and_permissions(client, admin_headers, guest_headers, user_headers):
    assert _create(client, admin_headers, gid=901, op_group="组九一").status_code == 201

    forbidden = client.delete("/api/oper-groups/901", headers=guest_headers)
    assert forbidden.status_code == 403

    no_auth = client.delete("/api/oper-groups/901")
    assert no_auth.status_code == 401

    resp = client.delete("/api/oper-groups/901", headers=user_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["data"]["gid"] == 901
    assert resp.get_json()["data"]["op_group"] == "组九一"

    assert client.get("/api/oper-groups/901").status_code == 404
    again = client.delete("/api/oper-groups/901", headers=admin_headers)
    assert again.status_code == 404
    assert "运维组（ID：901）不存在" in again.get_json()["message"]
