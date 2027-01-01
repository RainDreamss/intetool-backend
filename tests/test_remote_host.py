"""remote_host 模块测试：自定义端口、密钥认证、非 root sudo 写。

全部使用隔离 SQLite + 假 SSHClient，不连接真实主机。
假数据一律一眼假占位（192.0.2.x / example.com / pytest-*）。
"""
import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import app.services.remote_host_service as remote_host_service
from app import db
from app.models.remote_hosts import RemoteHost


# ---------------------------------------------------------------------------
# 假 SSHClient
# ---------------------------------------------------------------------------

class _FakeChannel:
    def __init__(self, exit_status):
        self._exit_status = exit_status

    def recv_exit_status(self):
        return self._exit_status


class _FakeStream:
    def __init__(self, data=b'', exit_status=0):
        self._data = data
        self.channel = _FakeChannel(exit_status)

    def read(self, *args, **kwargs):
        return self._data


class _FakeStdin:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


@pytest.fixture()
def fake_ssh(monkeypatch):
    """把 service 里的 paramiko.SSHClient 换成假实现，记录调用与写入。"""
    state = {
        'connect_kwargs': [],
        'commands': [],
        'stdins': [],
        'script': [],          # 按 exec_command 顺序消费；为空时用 default
        'default': {'stdout': b'', 'stderr': b'', 'exit_status': 0},
    }

    class FakeSSHClient:
        def __init__(self):
            pass

        def set_missing_host_key_policy(self, policy):
            pass

        def connect(self, **kwargs):
            state['connect_kwargs'].append(kwargs)

        def exec_command(self, command):
            state['commands'].append(command)
            spec = state['script'].pop(0) if state['script'] else state['default']
            stdin = _FakeStdin()
            state['stdins'].append(stdin)
            stdout = _FakeStream(
                spec.get('stdout', b''), spec.get('exit_status', 0))
            stderr = _FakeStream(spec.get('stderr', b''), 0)
            return stdin, stdout, stderr

        def close(self):
            pass

    monkeypatch.setattr(remote_host_service.paramiko, 'SSHClient', FakeSSHClient)
    return state


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _generate_ed25519_pem():
    key = ed25519.Ed25519PrivateKey.generate()
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()


def create_host(client, headers, **overrides):
    body = {
        'host': '192.0.2.10',
        'username': 'pytest-user',
        'password': 'fake-pass-not-real',
        'remark': 'pytest fake host',
    }
    body.update(overrides)
    resp = client.post('/api/remotehosts', json=body, headers=headers)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()['data']


def bulk_add(client, headers, host_id, raw_data='192.0.2.20 web01.example.com'):
    return client.post(
        '/api/remotehosts/bulk-add',
        json={'host_id': host_id, 'raw_data': raw_data},
        headers=headers,
    )


# ---------------------------------------------------------------------------
# 响应与 CRUD
# ---------------------------------------------------------------------------

def test_create_and_list_exposes_port_auth_type_without_secrets(
        client, admin_headers):
    created = create_host(client, admin_headers, port=2222)
    assert created['port'] == 2222
    assert created['auth_type'] == 'password'
    assert 'password' not in created
    assert 'private_key' not in created

    listing = client.get('/api/remotehosts').get_json()
    item = listing['data']['items'][0]
    assert item['port'] == 2222
    assert item['auth_type'] == 'password'
    assert 'password' not in item
    assert 'private_key' not in item
    assert 'fake-pass-not-real' not in str(listing)


def test_key_host_response_never_echoes_private_key(client, admin_headers):
    pem = _generate_ed25519_pem()
    created = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem)

    assert created['auth_type'] == 'key'
    assert 'private_key' not in created
    assert 'password' not in created
    assert pem not in str(created)

    fetched = client.get(f"/api/remotehosts/{created['id']}").get_json()
    assert fetched['data']['auth_type'] == 'key'
    assert 'private_key' not in fetched['data']
    assert pem not in str(fetched)


# ---------------------------------------------------------------------------
# 建连参数
# ---------------------------------------------------------------------------

def test_connect_uses_custom_port_and_password(
        fake_ssh, client, admin_headers):
    host = create_host(client, admin_headers, port=2222)

    resp = client.post('/api/remotehosts/read',
                       json={'host_id': host['id']}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()

    kwargs = fake_ssh['connect_kwargs'][0]
    assert kwargs['port'] == 2222
    assert kwargs['password'] == 'fake-pass-not-real'
    assert 'pkey' not in kwargs


def test_connect_uses_pkey_for_key_auth(fake_ssh, client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem, port=2200)

    resp = client.post('/api/remotehosts/read',
                       json={'host_id': host['id']}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()

    kwargs = fake_ssh['connect_kwargs'][0]
    assert kwargs['port'] == 2200
    assert isinstance(kwargs['pkey'], paramiko.Ed25519Key)
    assert 'password' not in kwargs


def test_unrecognized_private_key_returns_400_chinese(
        fake_ssh, client, admin_headers):
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key',
        private_key='pytest-fake-not-a-private-key')

    resp = client.post('/api/remotehosts/read',
                       json={'host_id': host['id']}, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 'Validation_Error'
    assert '私钥格式无法识别' in resp.get_json()['message']
    assert fake_ssh['connect_kwargs'] == []


# ---------------------------------------------------------------------------
# 写命令 sudo 语义
# ---------------------------------------------------------------------------

def test_non_root_password_write_wrapped_in_sudo_and_password_on_stdin(
        fake_ssh, client, admin_headers):
    host = create_host(client, admin_headers)
    fake_ssh['script'] = [
        {'exit_status': 1},              # _record_exists: 不存在
        {'exit_status': 0},              # echo >> /etc/hosts 成功
    ]

    resp = bulk_add(client, admin_headers, host['id'])
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['results'][0]['status'] == 'success'

    grep_cmd, write_cmd = fake_ssh['commands']
    assert 'grep' in grep_cmd
    assert 'sudo' not in grep_cmd
    assert write_cmd.startswith("sudo -S -p '' sh -c ")
    assert 'echo' in write_cmd

    # 密码经 stdin 喂给 sudo -S，不出现在命令里
    assert fake_ssh['stdins'][1].writes == ['fake-pass-not-real\n']
    assert 'fake-pass-not-real' not in write_cmd


def test_root_write_has_no_sudo(fake_ssh, client, admin_headers):
    host = create_host(client, admin_headers, username='root')
    fake_ssh['script'] = [
        {'exit_status': 1},
        {'exit_status': 0},
    ]

    resp = bulk_add(client, admin_headers, host['id'])
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['results'][0]['status'] == 'success'

    write_cmd = fake_ssh['commands'][1]
    assert 'sudo' not in write_cmd
    assert write_cmd.startswith('echo ')
    assert fake_ssh['stdins'][1].writes == []


def test_key_auth_non_root_write_uses_sudo_n(fake_ssh, client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem)
    fake_ssh['script'] = [
        {'exit_status': 1},
        {'exit_status': 0},
    ]

    resp = bulk_add(client, admin_headers, host['id'])
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['results'][0]['status'] == 'success'

    write_cmd = fake_ssh['commands'][1]
    assert write_cmd.startswith("sudo -n -p '' sh -c ")
    assert fake_ssh['stdins'][1].writes == []


def test_read_commands_never_use_sudo(fake_ssh, client, admin_headers):
    host = create_host(client, admin_headers)
    fake_ssh['default'] = {'stdout': b'', 'stderr': b'', 'exit_status': 0}

    resp = client.post('/api/remotehosts/read',
                       json={'host_id': host['id']}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()

    assert fake_ssh['commands']
    assert all('sudo' not in cmd for cmd in fake_ssh['commands'])


def test_sudo_failure_reason_is_chinese(fake_ssh, client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem)
    fake_ssh['script'] = [
        {'exit_status': 1},
        {'exit_status': 1, 'stderr': b'sudo: a password is required'},
    ]

    resp = bulk_add(client, admin_headers, host['id'])
    assert resp.status_code == 200, resp.get_json()
    result = resp.get_json()['data']['results'][0]
    assert result['status'] == 'failed'
    assert 'sudo 执行失败' in result['reason']


# ---------------------------------------------------------------------------
# Schema 校验
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('port', [0, 65536])
def test_create_port_out_of_range_rejected(client, admin_headers, port):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'password': 'fake-pass-not-real', 'port': port,
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    data = resp.get_json()
    assert data['code'] == 'Validation_Error'
    assert any(e['field'] == 'port' for e in data['data']['errors'])


def test_create_invalid_auth_type_rejected(client, admin_headers):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'password': 'fake-pass-not-real', 'auth_type': 'kerberos',
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 'Validation_Error'


def test_create_key_without_private_key_rejected(client, admin_headers):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'auth_type': 'key',
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert 'Private key is required' in body['message']


def test_key_auth_tolerates_empty_password_field(client, admin_headers):
    pem = _generate_ed25519_pem()
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-key-user',
        'auth_type': 'key', 'password': '', 'private_key': pem,
    }, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()['data']['auth_type'] == 'key'


def test_create_password_without_password_rejected(client, admin_headers):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'auth_type': 'password',
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert 'Password is required' in body['message']


# ---------------------------------------------------------------------------
# 分页参数校验（越界/非法 → 400，不再静默截断/回退默认）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('query', [
    'per_page=101',
    'per_page=abc',
    'page=0',
])
def test_list_remote_hosts_invalid_pagination_rejected(client, query):
    resp = client.get(f'/api/remotehosts?{query}')
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert body['data']['errors']


def test_search_hosts_per_page_over_500_rejected(client, admin_headers):
    resp = client.post('/api/remotehosts/search', json={
        'host_id': 1, 'hostname': 'web01', 'per_page': 501,
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert any(e['field'] == 'per_page' for e in body['data']['errors'])


# ---------------------------------------------------------------------------
# update 合并态校验
# ---------------------------------------------------------------------------

def test_update_switch_to_key_without_private_key_400_chinese(
        client, admin_headers):
    host = create_host(client, admin_headers)

    resp = client.put(f"/api/remotehosts/{host['id']}",
                      json={'auth_type': 'key'}, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 'Validation_Error'
    assert resp.get_json()['message'] == '切换到密钥认证需要提供私钥'


def test_update_switch_to_password_without_password_400_chinese(
        client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem)

    resp = client.put(f"/api/remotehosts/{host['id']}",
                      json={'auth_type': 'password'}, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 'Validation_Error'
    assert resp.get_json()['message'] == '切换到密码认证需要提供密码'


def test_update_switch_to_key_with_private_key_succeeds(client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(client, admin_headers)

    resp = client.put(
        f"/api/remotehosts/{host['id']}",
        json={'auth_type': 'key', 'private_key': pem, 'port': 2201},
        headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()['data']
    assert data['auth_type'] == 'key'
    assert data['port'] == 2201
    assert 'private_key' not in data
    assert pem not in str(data)


def test_update_keeps_old_private_key_when_switching_back(
        app, client, admin_headers):
    pem = _generate_ed25519_pem()
    host = create_host(
        client, admin_headers, username='pytest-key-user',
        password=None, auth_type='key', private_key=pem)

    resp = client.put(
        f"/api/remotehosts/{host['id']}",
        json={'auth_type': 'password', 'password': 'new-fake-pass'},
        headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['auth_type'] == 'password'

    with app.app_context():
        row = db.session.get(RemoteHost, host['id'])
        assert row.private_key == pem.strip()   # 旧私钥保留，未被清除
        assert row.password == 'new-fake-pass'


# ---------------------------------------------------------------------------
# 权限
# ---------------------------------------------------------------------------

def test_create_requires_auth(client):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'password': 'fake-pass-not-real',
    })
    assert resp.status_code == 401


def test_create_requires_oper_role(client, user_headers):
    resp = client.post('/api/remotehosts', json={
        'host': '192.0.2.10', 'username': 'pytest-user',
        'password': 'fake-pass-not-real',
    }, headers=user_headers)
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 'Insufficient_Permissions'