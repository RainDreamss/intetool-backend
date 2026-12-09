"""
pytest 全局配置与公共 fixtures。

隔离策略（重要，详见 tests/README.md）：
    本仓库为生产副本，测试严禁连接生产 MySQL / OP 老库 / 真实云 API。
    配置由 pydantic-settings 统一读取，优先级为 进程 env > .env 文件 > 默认值，
    因此本文件在 create_app 前用 monkeypatch.setenv 注入 env 即可完全隔离：
    临时 SQLite（DATA_DIR 指向 tmp_path）+ 临时目录 + 测试专用密钥，
    本机 .env 的任何取值都不会渗入测试，也不触碰 database/、log/、download/
    等项目真实目录。

    测试用户经 make_user / admin_headers / user_headers fixture 显式创建，
    不依赖 create_app 引导的随机 admin 密码。

运行（使用工作区共享 venv，系统 python3 无依赖）：
    ~/workspace/.venv/bin/python -m pytest
"""
import sys
from pathlib import Path

# 项目未安装为包，把项目根加入 sys.path，使 settings / config / app 可导入
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest
from cryptography.fernet import Fernet

from app import create_app, db


@pytest.fixture()
def app(tmp_path, monkeypatch):
    """独立 Flask 应用实例：env 注入式全隔离，与真实环境（含本机 .env）无关。"""
    monkeypatch.setenv("APP_PROFILE", "test")
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SECRET_KEY", "pytest-only-not-a-real-key")
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "log"))
    monkeypatch.setenv("DOWNLOAD_DIR", str(tmp_path / "download"))
    monkeypatch.setenv("ENABLE_DEBUG_LOG", "false")
    # 无论本机 .env 是否显式开启 SCHEDULER_ENABLED（本地测试机 opt-in 真实轮询用），
    # pytest 一律关闭调度器（红线：测试进程不拉线程连真实 IMAP/云 API）
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    # 双保险：即使 shell 环境残留 MYSQL_*，也不得影响测试（DB_BACKEND 已锁 sqlite）
    monkeypatch.delenv("MYSQL_PASSWORD", raising=False)

    application = create_app()
    application.config.update(TESTING=True)
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def make_user(app):
    """创建用户工厂：遵循 DAO「只 add session 不 commit」约定，在此显式 commit。"""

    def _make(username, password="Pytest#Pass123", role="user", usernick=None, email=None):
        from app.dao.user_dao import UserDAO

        with app.app_context():
            UserDAO.create_user(
                username=username,
                usernick=usernick or username,
                password=password,
                role=role,
                email=email or f"{username}@example.com",
            )
            db.session.commit()
        return {"username": username, "password": password, "role": role}

    return _make


def login(client, username, password):
    """登录并返回 access_token（辅助函数）。"""
    resp = client.post("/api/auth", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["data"]["access_token"]


@pytest.fixture()
def admin_headers(client, make_user):
    """admin 角色请求头（Authorization: Bearer <token>）。"""
    creds = make_user("pytest_admin", role="admin")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def user_headers(client, make_user):
    """普通 user 角色请求头（Authorization: Bearer <token>）。"""
    creds = make_user("pytest_user", role="user")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}
