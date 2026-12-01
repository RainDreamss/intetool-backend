"""
鉴权冒烟测试：登录、JWT 校验、角色拦截、敏感字段不回显。

对应文档：docs/auth_api.md、docs/README.md 4.3（认证与角色）。
"""


def test_login_success(client, make_user):
    creds = make_user("login_ok")
    resp = client.post(
        "/api/auth", json={"username": creds["username"], "password": creds["password"]}
    )
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data["access_token"]
    assert data["token_type"] == "Bearer"
    assert data["expires_in"] == 86400
    assert data["user"]["username"] == creds["username"]


def test_login_wrong_password(client, make_user):
    creds = make_user("login_bad")
    resp = client.post(
        "/api/auth", json={"username": creds["username"], "password": "Wrong#Pass123"}
    )
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Login_Failed"


def test_login_unknown_user(client):
    resp = client.post(
        "/api/auth", json={"username": "no_such_user", "password": "Whatever#123"}
    )
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Login_Failed"


def test_login_without_json_content_type(client):
    # 未带 JSON Content-Type：Flask 3 在 request.get_json() 处直接抛 415
    resp = client.post("/api/auth")
    assert resp.status_code == 415
    assert resp.get_json()["code"] == "HTTP_415"


def test_login_empty_json_body(client):
    # JSON null body：走路由层 ValidationError（Request body is required）
    resp = client.post("/api/auth", data="null", content_type="application/json")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "Validation_Error"


def test_me_requires_token(client):
    resp = client.get("/api/me")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Missing_Token"


def test_me_invalid_token(client):
    resp = client.get("/api/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "Invalid_Token"


def test_me_with_token_no_sensitive_fields(client, user_headers):
    resp = client.get("/api/me", headers=user_headers)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["code"] == "success"
    assert body["data"]["username"] == "pytest_user"
    # 敏感字段不回显（docs/README.md 4.5）
    assert "password" not in body["data"]
    assert "password_hash" not in body["data"]


def test_cloud_monitor_requires_token(client):
    # 2026-11-28 起 cloud-monitor 两接口加 @require_auth（原 🔓 公开）
    for url in ("/api/cloud-monitor/bandwidth-rank", "/api/cloud-monitor/packages"):
        resp = client.post(url, json={})
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "Missing_Token"


def test_require_role_blocks_low_role(client, user_headers):
    # POST /api/admin/users 要求 admin/oper（@require_role），普通 user 应被拦截
    resp = client.post("/api/admin/users", headers=user_headers, json={})
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "Insufficient_Permissions"


def test_require_role_allows_admin(client, admin_headers):
    resp = client.post(
        "/api/admin/users",
        headers=admin_headers,
        json={
            "username": "created_by_admin",
            "password": "Created#Pass123",
            "usernick": "管理员创建",
            "email": "created_by_admin@example.com",
            "role": "user",
        },
    )
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    assert body["data"]["username"] == "created_by_admin"
