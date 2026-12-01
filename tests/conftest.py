"""
pytest 全局配置与公共 fixtures。

隔离策略（重要，详见 tests/README.md）：
    本仓库为生产副本，测试严禁连接生产 MySQL / OP 老库 / Consul / 真实云 API。
    本文件在 create_app 前用 monkeypatch 替换 config.Config 的数据库与目录常量
    为 pytest 临时路径：每个测试独立 SQLite 临时库，不触碰 database/、log/、
    download/ 等项目真实目录。

    测试用户经 make_user / admin_headers / user_headers fixture 显式创建，
    不依赖 create_app 引导的随机 admin 密码。

运行（使用工作区共享 venv，系统 python3 无依赖）：
    ~/workspace/.venv/bin/python -m pytest
"""
import sys
from pathlib import Path

# 项目未安装为包，把项目根加入 sys.path，使 config / app 可导入
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import config as root_config
from app import create_app, db


@pytest.fixture()
def app(tmp_path, monkeypatch):
    """独立 Flask 应用实例：临时 SQLite + 临时目录，与真实环境完全隔离。"""
    db_uri = f"sqlite:///{tmp_path / 'test_InteTool.db'}"
    monkeypatch.setattr(root_config.Config, "SQLALCHEMY_BINDS", {"InteTool": db_uri})
    monkeypatch.setattr(root_config.Config, "SQLALCHEMY_DATABASE_URI", db_uri)
    monkeypatch.setattr(root_config.Config, "LOG_DIR", str(tmp_path / "log"))
    monkeypatch.setattr(root_config.Config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(root_config.Config, "DOWNLOAD_DIR", str(tmp_path / "download"))
    monkeypatch.setattr(root_config.Config, "ENABLE_DEBUG_LOG", False)

    application = create_app("development")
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
    """普通 user 角色请求头。"""
    creds = make_user("pytest_user", role="user")
    token = login(client, creds["username"], creds["password"])
    return {"Authorization": f"Bearer {token}"}
