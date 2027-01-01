"""user 模块接口冒烟：列表/详情/创建/更新/停用/改密/删除/权限与校验（登录链路见 test_auth）。"""
import pytest

from tests.conftest import login


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user("pytest_oper_user", role="oper")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


def _create_user(client, headers, username, **overrides):
    payload = {
        "username": username,
        "password": "Created#Pass123",
        "usernick": "创建用户",
        "email": f"{username}@example.com",
        "role": "user",
    }
    payload.update(overrides)
    return client.post("/api/admin/users", headers=headers, json=payload)


# ---------------------------------------------------------------------------
# 列表 / 查询
# ---------------------------------------------------------------------------

def test_list_users_requires_auth(client):
    resp = client.get("/api/admin/users")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Missing_Token"


def test_list_users_pagination_and_filters(client, admin_headers, make_user):
    make_user("filter_alice", role="user")
    make_user("filter_bob", role="oper")

    resp = client.get(
        "/api/admin/users?username=filter_&role=user&is_active=true&page=1&per_page=10",
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    assert body["message"] == "成功"
    assert body["data"]["pagination"] == {
        "page": 1, "per_page": 10, "total": 1, "total_pages": 1,
    }
    items = body["data"]["items"]
    assert [u["username"] for u in items] == ["filter_alice"]
    assert items[0]["created_at"].endswith("+00:00")
    assert "password" not in items[0] and "password_hash" not in items[0]


def test_list_users_invalid_is_active(client, admin_headers):
    resp = client.get("/api/admin/users?is_active=maybe", headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "is_active" in body["message"]


def test_list_users_invalid_pagination_returns_structured_errors(client, admin_headers):
    resp = client.get("/api/admin/users?page=0&per_page=101", headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    fields = {e["field"] for e in body["data"]["errors"]}
    assert {"page", "per_page"} <= fields


def test_list_users_permission_guest_denied(client, make_user):
    creds = make_user("pytest_guest_list", role="guest")
    token = login(client, creds["username"], creds["password"])
    headers = {"Authorization": f"Bearer {token}"}
    resp = client.get("/api/admin/users", headers=headers)
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "Insufficient_Permission"


def test_list_users_permission_user_allowed(client, user_headers):
    resp = client.get("/api/admin/users", headers=user_headers)
    assert resp.status_code == 200


def test_get_user_by_id_and_not_found(client, admin_headers, make_user):
    target = make_user("get_me_target", usernick="目标用户")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("get_me_target")["id"]

    resp = client.get(f"/api/users/{user_id}", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data["username"] == "get_me_target"
    assert data["usernick"] == "目标用户"
    assert "password_hash" not in data

    missing = client.get("/api/users/999999", headers=admin_headers)
    assert missing.status_code == 404
    assert missing.get_json()["code"] == "Resource_Not_Found"
    assert "用户（ID：999999）不存在" in missing.get_json()["message"]


# ---------------------------------------------------------------------------
# 创建
# ---------------------------------------------------------------------------

def test_admin_create_user_success(client, admin_headers):
    resp = _create_user(client, admin_headers, "smoke_created")
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    data = body["data"]
    assert data["username"] == "smoke_created"
    assert data["role"] == "user"
    assert data["is_active"] is True
    assert data["created_at"].endswith("+00:00")
    assert "password" not in data and "password_hash" not in data

    # 新用户可直接登录
    token = login(client, "smoke_created", "Created#Pass123")
    assert token


def test_oper_can_create_user(client, oper_headers):
    resp = _create_user(client, oper_headers, "oper_created")
    assert resp.status_code == 201, resp.get_json()


def test_normal_user_cannot_create_user(client, user_headers):
    resp = _create_user(client, user_headers, "forbidden_created")
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "Insufficient_Permissions"


def test_admin_create_user_duplicate_username_conflict(client, admin_headers, make_user):
    make_user("dup_smoke_user")
    resp = _create_user(client, admin_headers, "dup_smoke_user")
    assert resp.status_code == 409
    body = resp.get_json()
    assert body["code"] == "Conflict"
    assert body["message"] == "用户名或邮箱已存在"


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"username": "1bad"}, "username"),
        ({"password": "short"}, "password"),
        ({"password": "alllowercase"}, "password"),
        ({"role": "root"}, "role"),
        ({"email": "not-an-email"}, "email"),
        ({"usernick": "   "}, "usernick"),
    ],
)
def test_admin_create_user_validation_errors(client, admin_headers, overrides, field):
    payload = {
        "username": "valid_name_for_err",
        "password": "Created#Pass123",
        "usernick": "创建用户",
        "email": "valid_name_for_err@example.com",
        "role": "user",
    }
    payload.update(overrides)
    resp = client.post("/api/admin/users", headers=admin_headers, json=payload)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert field in {e["field"] for e in body["data"]["errors"]}


def test_admin_create_user_non_json_or_null_body(client, admin_headers):
    resp = client.post(
        "/api/admin/users",
        headers=admin_headers,
        data="null",
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "Validation_Error"
    assert "请求体必须为 JSON" in resp.get_json()["message"]


# ---------------------------------------------------------------------------
# 更新 / 停用
# ---------------------------------------------------------------------------

def test_admin_update_user_profile_and_disable(client, admin_headers, make_user):
    make_user("update_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("update_target")["id"]

    resp = client.put(
        f"/api/admin/users/{user_id}",
        headers=admin_headers,
        json={
            "usernick": "改名后",
            "role": "guest",
            "email": "update_target2@example.com",
            "descript": "更新说明",
            "is_active": False,
        },
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["usernick"] == "改名后"
    assert data["role"] == "guest"
    assert data["email"] == "update_target2@example.com"
    assert data["descript"] == "更新说明"
    assert data["is_active"] is False

    # 停用后登录被拒（统一文案）
    login_resp = client.post(
        "/api/auth", json={"username": "update_target", "password": "Pytest#Pass123"}
    )
    assert login_resp.status_code == 401
    assert login_resp.get_json()["message"] == "账号或密码错误"

    # 管理员可重新启用
    enable = client.put(
        f"/api/admin/users/{user_id}", headers=admin_headers, json={"is_active": True}
    )
    assert enable.status_code == 200
    assert enable.get_json()["data"]["is_active"] is True


def test_admin_update_user_not_found(client, admin_headers):
    resp = client.put(
        "/api/admin/users/999999", headers=admin_headers, json={"usernick": "无此人"}
    )
    assert resp.status_code == 404
    assert "用户（ID：999999）不存在" in resp.get_json()["message"]


def test_admin_update_user_validation_and_permissions(
    client, admin_headers, oper_headers, make_user
):
    make_user("update_perm_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("update_perm_target")["id"]

    bad = client.put(
        f"/api/admin/users/{user_id}", headers=admin_headers, json={"role": "root"}
    )
    assert bad.status_code == 400
    assert "role" in {e["field"] for e in bad.get_json()["data"]["errors"]}

    # 该接口仅 admin 可调（oper 被 @require_role(['admin']) 拦截）
    forbidden = client.put(
        f"/api/admin/users/{user_id}", headers=oper_headers, json={"usernick": "越权"}
    )
    assert forbidden.status_code == 403
    assert forbidden.get_json()["code"] == "Insufficient_Permissions"


# ---------------------------------------------------------------------------
# 管理员重置密码
# ---------------------------------------------------------------------------

def test_admin_reset_password_flow(client, admin_headers, make_user):
    make_user("reset_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("reset_target")["id"]

    resp = client.put(
        f"/api/admin/users/{user_id}/password",
        headers=admin_headers,
        json={"new_password": "Reset#Pass456"},
    )
    assert resp.status_code == 200, resp.get_json()
    assert "password" not in resp.get_json()["data"]

    old_login = client.post(
        "/api/auth", json={"username": "reset_target", "password": "Pytest#Pass123"}
    )
    assert old_login.status_code == 401
    assert login(client, "reset_target", "Reset#Pass456")


def test_admin_reset_password_explicit_null_and_invalid(client, admin_headers, make_user):
    make_user("reset_invalid_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("reset_invalid_target")["id"]

    null_resp = client.put(
        f"/api/admin/users/{user_id}/password",
        headers=admin_headers,
        json={"new_password": None},
    )
    assert null_resp.status_code == 400
    assert null_resp.get_json()["code"] == "Validation_Error"

    weak = client.put(
        f"/api/admin/users/{user_id}/password",
        headers=admin_headers,
        json={"new_password": "weak"},
    )
    assert weak.status_code == 400

    missing = client.put(
        "/api/admin/users/999999/password",
        headers=admin_headers,
        json={"new_password": "Reset#Pass456"},
    )
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------

def test_admin_delete_user(client, admin_headers, make_user):
    make_user("delete_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("delete_target")["id"]

    resp = client.delete(f"/api/admin/users/{user_id}", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()["message"] == "用户已永久删除"

    assert client.get(f"/api/users/{user_id}", headers=admin_headers).status_code == 404
    failed_login = client.post(
        "/api/auth", json={"username": "delete_target", "password": "Pytest#Pass123"}
    )
    assert failed_login.status_code == 401

    again = client.delete(f"/api/admin/users/{user_id}", headers=admin_headers)
    assert again.status_code == 404


def test_delete_user_permissions(client, user_headers, admin_headers, make_user):
    make_user("delete_perm_target")
    with client.application.app_context():
        from app.dao.user_dao import UserDAO
        user_id = UserDAO.get_user_by_username("delete_perm_target")["id"]

    forbidden = client.delete(f"/api/admin/users/{user_id}", headers=user_headers)
    assert forbidden.status_code == 403
    assert forbidden.get_json()["code"] == "Insufficient_Permissions"


# ---------------------------------------------------------------------------
# 本人资料 / 改密
# ---------------------------------------------------------------------------

def test_update_own_profile(client, user_headers):
    resp = client.put(
        "/api/me",
        headers=user_headers,
        json={"usernick": "新昵称", "descript": "个人说明", "email": "me_new@example.com"},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["usernick"] == "新昵称"
    assert data["descript"] == "个人说明"
    assert data["email"] == "me_new@example.com"
    assert data["username"] == "pytest_user"

    me = client.get("/api/me", headers=user_headers).get_json()["data"]
    assert me["usernick"] == "新昵称"


def test_update_own_profile_validation(client, user_headers):
    null_resp = client.put(
        "/api/me", headers=user_headers, data="null", content_type="application/json"
    )
    assert null_resp.status_code == 400
    assert "请求体必须为 JSON" in null_resp.get_json()["message"]

    bad = client.put("/api/me", headers=user_headers, json={"usernick": "   "})
    assert bad.status_code == 400
    assert "usernick" in {e["field"] for e in bad.get_json()["data"]["errors"]}


def test_change_own_password_flow(client, make_user):
    creds = make_user("change_pwd_user")
    token = login(client, creds["username"], creds["password"])
    headers = {"Authorization": f"Bearer {token}"}

    wrong_old = client.put(
        "/api/me/password",
        headers=headers,
        json={"old_password": "Wrong#Pass123", "new_password": "Changed#Pass456"},
    )
    assert wrong_old.status_code == 409
    assert wrong_old.get_json()["message"] == "原密码错误"

    ok = client.put(
        "/api/me/password",
        headers=headers,
        json={"old_password": creds["password"], "new_password": "Changed#Pass456"},
    )
    assert ok.status_code == 200, ok.get_json()

    old_login = client.post(
        "/api/auth", json={"username": creds["username"], "password": creds["password"]}
    )
    assert old_login.status_code == 401
    assert login(client, creds["username"], "Changed#Pass456")


def test_change_own_password_validation(client, user_headers):
    weak = client.put(
        "/api/me/password",
        headers=user_headers,
        json={"old_password": "Pytest#Pass123", "new_password": "short"},
    )
    assert weak.status_code == 400
    assert "new_password" in {e["field"] for e in weak.get_json()["data"]["errors"]}

    null_body = client.put(
        "/api/me/password", headers=user_headers, data="null", content_type="application/json"
    )
    assert null_body.status_code == 400
    assert "请求体必须为 JSON" in null_body.get_json()["message"]
