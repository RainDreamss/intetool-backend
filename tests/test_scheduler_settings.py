"""调度器配置模块（/api/scheduler/settings）接口测试。

全部使用测试隔离 fixture（临时 SQLite + 假用户），不连真实 IMAP / 云 API。
测试数据均为一眼假占位。
"""
import pytest

from app import db
from app.models.scheduler import SchedulerSettings
from tests.conftest import login

SETTINGS_URL = '/api/scheduler/settings'


def test_requires_token(client):
    """未带 token：GET / PUT 均 401。"""
    assert client.get(SETTINGS_URL).status_code == 401
    assert client.put(
        SETTINGS_URL, json={'email_poll_interval_seconds': 30}
    ).status_code == 401


def test_normal_user_forbidden(client, user_headers):
    """普通 user 角色无权访问配置。"""
    resp = client.get(SETTINGS_URL, headers=user_headers)
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 'Insufficient_Permissions'


def test_admin_get_defaults_without_row(client, admin_headers):
    """全新库无配置行：返回出厂默认且不落库。"""
    resp = client.get(SETTINGS_URL, headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['email_poll_interval_seconds'] == 60
    assert data['email_poll_enabled'] is True
    assert data['updated_at'] is None


def test_admin_put_interval_then_get(client, admin_headers):
    """PUT 间隔后 GET 看到新值与仅更新的 updated_at。"""
    resp = client.put(
        SETTINGS_URL,
        json={'email_poll_interval_seconds': 30},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['email_poll_interval_seconds'] == 30
    assert data['email_poll_enabled'] is True
    assert data['updated_at'].endswith('+00:00')

    resp = client.get(SETTINGS_URL, headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['email_poll_interval_seconds'] == 30
    assert data['email_poll_enabled'] is True
    assert data['updated_at'].endswith('+00:00')


def test_admin_put_disable_keeps_interval(client, admin_headers):
    """关闭总开关时未给出的 interval 保持不变。"""
    assert client.put(
        SETTINGS_URL,
        json={'email_poll_interval_seconds': 30},
        headers=admin_headers,
    ).status_code == 200

    resp = client.put(
        SETTINGS_URL,
        json={'email_poll_enabled': False},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['email_poll_enabled'] is False
    assert data['email_poll_interval_seconds'] == 30

    data = client.get(SETTINGS_URL, headers=admin_headers).get_json()['data']
    assert data['email_poll_enabled'] is False
    assert data['email_poll_interval_seconds'] == 30


@pytest.mark.parametrize('payload', [
    {'email_poll_interval_seconds': 4},
    {'email_poll_interval_seconds': 3601},
    {},
    {'email_poll_enabled': None, 'email_poll_interval_seconds': None},
])
def test_invalid_payload_rejected(client, admin_headers, payload):
    """越界 / 空 body / 显式全 null 均走全局 Pydantic 400。"""
    resp = client.put(SETTINGS_URL, json=payload, headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'


def test_oper_role_can_update(client, make_user):
    """oper 角色可以更新配置。"""
    creds = make_user('pytest_oper_sched', role='oper')
    token = login(client, creds['username'], creds['password'])
    headers = {'Authorization': f'Bearer {token}'}

    resp = client.put(
        SETTINGS_URL,
        json={'email_poll_interval_seconds': 30},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.get_json()['data']['email_poll_interval_seconds'] == 30


def test_single_row_invariant(client, admin_headers, app):
    """多次 PUT 后配置表恒为一行 id=1。"""
    for interval in (10, 20, 30):
        assert client.put(
            SETTINGS_URL,
            json={'email_poll_interval_seconds': interval},
            headers=admin_headers,
        ).status_code == 200

    with app.app_context():
        assert db.session.query(SchedulerSettings).count() == 1
        row = db.session.get(SchedulerSettings, 1)
        assert row is not None
        assert row.email_poll_interval_seconds == 30


def test_error_notify_bot_set_validate_and_clear(client, admin_headers, app):
    """error_notify_bot_id：设置 / 不存在拒绝 / 显式 null 清除。"""
    from app.models.email_forwarder import NotificationBot

    with app.app_context():
        bot = NotificationBot(
            name='Pytest Error Bot', bot_type='dingtalk',
            url='https://fake-bot.example.com/webhook?access_token=fake-token',
            max_message_bytes=2500)
        db.session.add(bot)
        db.session.commit()
        bot_id = bot.id

    # 未配置 → null
    data = client.get(SETTINGS_URL, headers=admin_headers).get_json()['data']
    assert data['error_notify_bot_id'] is None

    # 设置存在的机器人
    resp = client.put(SETTINGS_URL, json={'error_notify_bot_id': bot_id},
                      headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['error_notify_bot_id'] == bot_id

    # 不存在的机器人 → 400
    resp = client.put(SETTINGS_URL, json={'error_notify_bot_id': 999999},
                      headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'

    # 显式 null=清除（有效操作，不被「全 null」拦截）
    resp = client.put(SETTINGS_URL, json={'error_notify_bot_id': None},
                      headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['error_notify_bot_id'] is None


def test_scheduler_not_running_in_test_profile(app):
    """测试门禁：test profile 下调度器必须未启动。"""
    from app.utils.scheduler import is_scheduler_running

    assert not is_scheduler_running()