"""@with_transaction 提交/回滚语义单测：使用隔离测试 app + SQLite，不触碰真实数据库。"""
import pytest

from app.dao.user_dao import UserDAO
from app.utils.transaction import with_transaction


def _create_user_via_dao(username):
    return UserDAO.create_user(
        username=username,
        usernick=username,
        password="Pytest#Pass123",
        role="user",
        email=f"{username}@example.com",
    )


def test_with_transaction_commits_on_success(app):
    @with_transaction
    def action():
        _create_user_via_dao("tx_commit_user")
        return "done"

    with app.app_context():
        assert action() == "done"

    with app.app_context():
        assert UserDAO.get_user_by_username("tx_commit_user") is not None


def test_with_transaction_rolls_back_on_exception(app):
    @with_transaction
    def action():
        _create_user_via_dao("tx_rollback_user")
        raise RuntimeError("simulated failure")

    with app.app_context():
        with pytest.raises(RuntimeError, match="simulated failure"):
            action()

    with app.app_context():
        assert UserDAO.get_user_by_username("tx_rollback_user") is None


def test_with_transaction_preserves_metadata(app):
    @with_transaction
    def named_action(x):
        return x * 2

    assert named_action.__name__ == "named_action"
    with app.app_context():
        assert named_action(21) == 42


def test_with_transaction_commit_failure_rolls_back(app):
    # 两条相同 username：flush 时触发唯一约束 IntegrityError，装饰器回滚并原样抛出
    from app import db

    with app.app_context():
        _create_user_via_dao("tx_dup_user")
        db.session.commit()
        assert UserDAO.get_user_by_username("tx_dup_user") is not None

    @with_transaction
    def action():
        _create_user_via_dao("tx_dup_user")

    with app.app_context():
        with pytest.raises(Exception):
            action()

    with app.app_context():
        assert UserDAO.get_user_by_username("tx_dup_user") is not None
