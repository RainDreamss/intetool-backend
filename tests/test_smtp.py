"""SMTP 发信配置 + 触发式凭据邮件测试。

全部使用隔离 SQLite + 假 SMTP 客户端，不连接真实网络 / SMTP / MySQL。
假数据一律一眼假占位（smtp.example.com / smtp_user@example.com / user@example.com）。
"""
import smtplib

import pytest

from app.dao.smtp_setting_dao import SmtpSettingDAO
from app.utils import smtp_client
from tests.conftest import login


# ---------------------------------------------------------------------------
# 假 SMTP
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_smtp(monkeypatch):
    """把 smtplib.SMTP_SSL / SMTP 换成记录型 fake，记录构造参数与发信内容。"""
    state = {
        'instances': [],
        'messages': [],
        'auth_error': False,
        'recipients_refused': False,
        'starttls_count': 0,
    }

    class FakeBase:
        kind = 'base'

        def __init__(self, host, port, timeout=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.starttls_called = False
            self.login_args = None
            self.messages = []
            self.quit_called = False
            self.closed = False
            state['instances'].append(self)

        def login(self, username, password):
            self.login_args = (username, password)
            if state['auth_error']:
                raise smtplib.SMTPAuthenticationError(
                    535, b'pytest fake auth failure')

        def starttls(self):
            self.starttls_called = True
            state['starttls_count'] += 1

        def send_message(self, msg):
            if state['recipients_refused']:
                raise smtplib.SMTPRecipientsRefused(
                    {'user@example.com': (550, b'pytest fake no such user')})
            self.messages.append(msg)
            state['messages'].append(msg)

        def quit(self):
            self.quit_called = True

        def close(self):
            self.closed = True

    class FakeSMTP_SSL(FakeBase):
        kind = 'ssl'

    class FakeSMTP(FakeBase):
        kind = 'plain'

    monkeypatch.setattr(smtp_client.smtplib, 'SMTP_SSL', FakeSMTP_SSL)
    monkeypatch.setattr(smtp_client.smtplib, 'SMTP', FakeSMTP)
    return state


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper', role='oper')
    token = login(client, creds['username'], creds['password'])
    return {'Authorization': f'Bearer {token}'}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _setting_body(**overrides):
    body = {
        'name': 'pytest smtp',
        'host': 'smtp.example.com',
        'port': 465,
        'security_mode': 'ssl',
        'username': 'smtp_user@example.com',
        'password': 'fake-auth-code',
        'from_name': 'InteTool Alerts',
        'is_active': True,
    }
    body.update(overrides)
    return body


def create_setting(client, headers, **overrides):
    resp = client.post('/api/smtp-settings', json=_setting_body(**overrides),
                       headers=headers)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()['data']


def create_user_payload(**overrides):
    body = {
        'username': 'notify_user',
        'password': 'FakePass123!',
        'usernick': 'Notify User',
        'role': 'user',
        'email': 'user@example.com',
    }
    body.update(overrides)
    return body


def plain_text(msg):
    part = msg.get_body(preferencelist=('plain',))
    # set_content 会为纯文本正文补一个尾部换行
    return part.get_content().rstrip('\n')


# ---------------------------------------------------------------------------
# 1. CRUD 契约
# ---------------------------------------------------------------------------

def test_crud_contract(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers)
    assert 'password' not in created
    assert created['host'] == 'smtp.example.com'
    assert created['security_mode'] == 'ssl'
    assert created['created_at'].endswith('+00:00')

    create_setting(client, admin_headers, name='pytest inactive', is_active=False)

    # 分页 + is_active 过滤
    resp = client.get('/api/smtp-settings?page=1&per_page=1', headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['pagination']['total'] == 2
    assert len(data['items']) == 1
    assert 'password' not in data['items'][0]

    resp = client.get('/api/smtp-settings?is_active=false', headers=admin_headers)
    body = resp.get_json()['data']
    assert body['pagination']['total'] == 1
    assert body['items'][0]['name'] == 'pytest inactive'

    # 部分更新（不带 password）：原密码保留，用 test 端点验证 fake 收到的 login 密码
    resp = client.put(f'/api/smtp-settings/{created["id"]}',
                      json={'name': 'pytest smtp renamed'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    updated = resp.get_json()['data']
    assert updated['name'] == 'pytest smtp renamed'
    assert 'password' not in updated

    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert fake_smtp['instances'][-1].login_args == (
        'smtp_user@example.com', 'fake-auth-code')

    # password 空串 = 未修改
    resp = client.put(f'/api/smtp-settings/{created["id"]}',
                      json={'password': ''}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert fake_smtp['instances'][-1].login_args == (
        'smtp_user@example.com', 'fake-auth-code')

    # 删除
    resp = client.delete(f'/api/smtp-settings/{created["id"]}', headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['message'] == '已删除'

    resp = client.delete(f'/api/smtp-settings/{created["id"]}', headers=admin_headers)
    assert resp.status_code == 404
    assert resp.get_json()['code'] == 'Resource_Not_Found'


def test_update_requires_at_least_one_field(client, admin_headers):
    created = create_setting(client, admin_headers)
    resp = client.put(f'/api/smtp-settings/{created["id"]}', json={},
                      headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['message'] == '至少提供一个要修改的字段'


def test_password_is_encrypted_at_rest(app, client, admin_headers):
    created = create_setting(client, admin_headers)
    with app.app_context():
        setting = SmtpSettingDAO._get_model_by_id(created['id'])
        assert setting._password != 'fake-auth-code'
        assert setting.password == 'fake-auth-code'


# ---------------------------------------------------------------------------
# 2. 权限
# ---------------------------------------------------------------------------

_ENDPOINTS = [
    ('GET', '/api/smtp-settings', None),
    ('POST', '/api/smtp-settings', {}),
    ('PUT', '/api/smtp-settings/1', {}),
    ('DELETE', '/api/smtp-settings/1', None),
    ('POST', '/api/smtp-settings/1/test', {'to': 'user@example.com'}),
]


@pytest.mark.parametrize('method,url,payload', _ENDPOINTS)
def test_non_admin_roles_forbidden(client, oper_headers, user_headers,
                                   method, url, payload):
    for headers in (oper_headers, user_headers):
        resp = client.open(url, method=method, json=payload, headers=headers)
        assert resp.status_code == 403, resp.get_json()
        assert resp.get_json()['code'] == 'Insufficient_Permissions'


@pytest.mark.parametrize('method,url,payload', _ENDPOINTS)
def test_unauthenticated_401(client, method, url, payload):
    resp = client.open(url, method=method, json=payload)
    assert resp.status_code == 401, resp.get_json()
    assert resp.get_json()['code'] == 'Missing_Token'


# ---------------------------------------------------------------------------
# 3. test 端点
# ---------------------------------------------------------------------------

def test_test_endpoint_sends_expected_message(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers)
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com',
                             'subject': 'pytest subject',
                             'content': 'pytest plain content'},
                       headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data'] == {
        'status': 'sent', 'to': 'user@example.com'}

    msg = fake_smtp['messages'][-1]
    assert msg['To'] == 'user@example.com'
    assert msg['Subject'] == 'pytest subject'
    assert msg['From'] == 'InteTool Alerts <smtp_user@example.com>'
    assert plain_text(msg) == 'pytest plain content'

    instance = fake_smtp['instances'][-1]
    assert instance.host == 'smtp.example.com'
    assert instance.port == 465
    assert instance.timeout == smtp_client.DEFAULT_SMTP_TIMEOUT
    assert instance.quit_called is True


def test_test_endpoint_default_subject_and_content(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers)
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    msg = fake_smtp['messages'][-1]
    assert msg['Subject'] == '[InteTool] SMTP 测试邮件'
    assert 'SMTP 测试邮件' in plain_text(msg)


def test_test_endpoint_auth_failure(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers)
    fake_smtp['auth_error'] = True
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert 'SMTP 认证失败' in body['message']


def test_test_endpoint_not_found(client, admin_headers, fake_smtp):
    resp = client.post('/api/smtp-settings/9999/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 404
    assert resp.get_json()['code'] == 'Resource_Not_Found'


def test_test_endpoint_recipients_refused(client, admin_headers, fake_smtp):
    """收件人被拒不得误报成「无法连接 SMTP 服务器」。"""
    created = create_setting(client, admin_headers)
    fake_smtp['recipients_refused'] = True
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert '收件人' in body['message']
    assert '无法连接' not in body['message']


def test_from_name_can_be_cleared(client, admin_headers, fake_smtp):
    """更新时显式 null / 空串 = 清空发件显示名；清空后 From 退回纯用户名。"""
    created = create_setting(client, admin_headers)
    assert created['from_name'] == 'InteTool Alerts'

    resp = client.put(f'/api/smtp-settings/{created["id"]}',
                      json={'from_name': None}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['from_name'] is None

    # 再设回来，用空串清空（schema 归一为 None）
    resp = client.put(f'/api/smtp-settings/{created["id"]}',
                      json={'from_name': 'InteTool Alerts'}, headers=admin_headers)
    assert resp.get_json()['data']['from_name'] == 'InteTool Alerts'
    resp = client.put(f'/api/smtp-settings/{created["id"]}',
                      json={'from_name': '  '}, headers=admin_headers)
    assert resp.get_json()['data']['from_name'] is None

    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert fake_smtp['messages'][-1]['From'] == 'smtp_user@example.com'


# ---------------------------------------------------------------------------
# 4. 创建用户联动
# ---------------------------------------------------------------------------

def test_create_user_without_notify_does_not_send(client, admin_headers, fake_smtp):
    resp = client.post('/api/admin/users', json=create_user_payload(),
                       headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    assert 'email_notification' not in resp.get_json()['data']
    assert fake_smtp['instances'] == []


def test_create_user_notify_sends_credentials(client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    payload = create_user_payload(notify_email=True)
    resp = client.post('/api/admin/users', json=payload, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    notification = resp.get_json()['data']['email_notification']
    assert notification == {'status': 'sent'}

    msg = fake_smtp['messages'][-1]
    assert msg['To'] == 'user@example.com'
    assert msg['Subject'] == '【InteTool】账号开通通知'
    assert msg['From'] == 'InteTool Alerts <smtp_user@example.com>'
    text = plain_text(msg)
    assert payload['username'] in text
    assert payload['password'] in text


def test_create_user_notify_without_email_skipped(client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    payload = create_user_payload(notify_email=True, email=None)
    resp = client.post('/api/admin/users', json=payload, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    notification = resp.get_json()['data']['email_notification']
    assert notification == {'status': 'skipped', 'reason': '用户未配置邮箱'}
    assert fake_smtp['instances'] == []


def test_create_user_notify_without_active_setting_skipped(
        client, admin_headers, fake_smtp):
    create_setting(client, admin_headers, is_active=False)
    payload = create_user_payload(notify_email=True)
    resp = client.post('/api/admin/users', json=payload, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    notification = resp.get_json()['data']['email_notification']
    assert notification == {
        'status': 'skipped', 'reason': '未配置启用的 SMTP 发信账号'}
    assert fake_smtp['instances'] == []


def test_create_user_email_failure_keeps_user(client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    fake_smtp['auth_error'] = True
    payload = create_user_payload(notify_email=True)
    resp = client.post('/api/admin/users', json=payload, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()['data']
    assert body['email_notification']['status'] == 'failed'
    assert 'SMTP 认证失败' in body['email_notification']['reason']

    # commit-then-send：邮件失败后用户行仍在
    resp = client.get(f'/api/users/{body["id"]}', headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['username'] == payload['username']


def test_create_user_uses_first_active_setting(client, admin_headers, fake_smtp):
    first = create_setting(client, admin_headers, name='pytest first')
    create_setting(client, admin_headers, name='pytest second',
                   username='smtp_second@example.com',
                   host='smtp2.example.com')
    payload = create_user_payload(notify_email=True)
    resp = client.post('/api/admin/users', json=payload, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    instance = fake_smtp['instances'][-1]
    assert instance.host == first['host']
    assert instance.login_args == ('smtp_user@example.com', 'fake-auth-code')


# ---------------------------------------------------------------------------
# 5. 重置密码联动
# ---------------------------------------------------------------------------

def test_reset_password_notify_sends_new_password(client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    resp = client.post('/api/admin/users', json=create_user_payload(),
                       headers=admin_headers)
    user_id = resp.get_json()['data']['id']

    resp = client.put(f'/api/admin/users/{user_id}/password',
                      json={'new_password': 'ResetPass789!',
                            'notify_email': True},
                      headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['email_notification'] == {'status': 'sent'}

    msg = fake_smtp['messages'][-1]
    assert msg['Subject'] == '【InteTool】密码重置通知'
    text = plain_text(msg)
    assert 'notify_user' in text
    assert 'ResetPass789!' in text

    # 新密码确实已提交
    login_resp = client.post('/api/auth', json={
        'username': 'notify_user', 'password': 'ResetPass789!'})
    assert login_resp.status_code == 200


def test_reset_password_default_does_not_send(client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    resp = client.post('/api/admin/users', json=create_user_payload(),
                       headers=admin_headers)
    user_id = resp.get_json()['data']['id']

    resp = client.put(f'/api/admin/users/{user_id}/password',
                      json={'new_password': 'ResetPass789!'},
                      headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert 'email_notification' not in resp.get_json()['data']
    assert fake_smtp['instances'] == []


def test_reset_password_email_failure_still_commits(
        client, admin_headers, fake_smtp):
    create_setting(client, admin_headers)
    resp = client.post('/api/admin/users', json=create_user_payload(),
                       headers=admin_headers)
    user_id = resp.get_json()['data']['id']

    fake_smtp['auth_error'] = True
    resp = client.put(f'/api/admin/users/{user_id}/password',
                      json={'new_password': 'ResetPass789!',
                            'notify_email': True},
                      headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['email_notification']['status'] == 'failed'

    login_resp = client.post('/api/auth', json={
        'username': 'notify_user', 'password': 'ResetPass789!'})
    assert login_resp.status_code == 200


# ---------------------------------------------------------------------------
# 6. security_mode
# ---------------------------------------------------------------------------

def test_security_mode_ssl_uses_smtp_ssl(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers, security_mode='ssl')
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    instance = fake_smtp['instances'][-1]
    assert instance.kind == 'ssl'
    assert instance.starttls_called is False


def test_security_mode_starttls_calls_starttls(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers, security_mode='starttls',
                             port=587)
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    instance = fake_smtp['instances'][-1]
    assert instance.kind == 'plain'
    assert instance.starttls_called is True


def test_security_mode_none_skips_starttls(client, admin_headers, fake_smtp):
    created = create_setting(client, admin_headers, security_mode='none',
                             port=25)
    resp = client.post(f'/api/smtp-settings/{created["id"]}/test',
                       json={'to': 'user@example.com'}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    instance = fake_smtp['instances'][-1]
    assert instance.kind == 'plain'
    assert instance.starttls_called is False