"""
应用工厂冒烟测试：create_app 启动流程、蓝图自动注册、admin 引导、/health。

对应文档：docs/architecture.md 第二节（应用启动流程）。
"""

# 每个已启用蓝图至少抽一条代表性路由（蓝图自动注册机制的回归哨兵）
EXPECTED_RULES = [
    "/api/auth",                        # auth
    "/health",                          # health（system）
    "/api/me",                          # user
    "/api/cloud-accounts",              # cloud_account
    "/api/cloud-tools/aliyun/regions",  # cloud_tool
    "/api/cloud-monitor/bandwidth-rank",  # cloud_monitor（带宽排行）
    "/api/cloud-monitor/packages",      # cloud_monitor（带宽包列表）
    "/api/oper-groups",                 # oper_group
    "/api/remotehosts",                 # remote_host
    "/api/forward-rules",               # email_forwarder（url_prefix=/api）
    "/api/op-system/nodes",             # op_system
]

EXPECTED_BLUEPRINTS = {
    "auth", "user", "cloud_account", "cloud_tool", "cloud_monitor",
    "oper_group", "remote_host", "email_forwarder", "op_system", "health",
}


def test_expected_rules_registered(app):
    rules = {r.rule for r in app.url_map.iter_rules()}
    missing = [u for u in EXPECTED_RULES if u not in rules]
    assert not missing, f"以下路由未注册（蓝图缺失或加载失败）: {missing}"


def test_expected_blueprints_registered(app):
    assert EXPECTED_BLUEPRINTS <= set(app.blueprints.keys())


def test_disabled_modules_not_registered(app):
    # main.py（2026-11-18）与 log_viewer.py（2026-11-21）均已删除，断言保留作回归哨兵
    assert "main" not in app.blueprints
    assert "log_viewer" not in app.blueprints


def test_consul_routes_removed(app):
    # Consul 已全量下线（配置统一走 .env），/health 保留于 health.py；断言作回归哨兵
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert "/consul/reloadconf" not in rules


def test_admin_user_bootstrapped(app):
    # create_app 应自动初始化 admin 用户（首次启动引导）
    from app.dao.user_dao import UserDAO

    with app.app_context():
        admin = UserDAO.get_user_by_username("admin")
    assert admin, "create_app 未引导 admin 用户"


def test_health_endpoint(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["code"] == "success"


def test_aliyun_regions_fallback_without_account(client):
    # 新库无任何云账号时，地域接口返回内置静态兜底数据（非空），
    # 不再依赖特定账号名或启动期实时拉取（2026-11-25 修复的回归哨兵）
    resp = client.get("/api/cloud-tools/aliyun/regions")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["code"] == "success"
    assert isinstance(body["data"], list) and len(body["data"]) > 0
    assert all("RegionId" in r for r in body["data"])
