"""云资产清单模块（/api/resources）冒烟测试。

CID 适配层入口被 monkeypatch 为构造数据：全链路走真实后台任务线程 + 临时
SQLite（任务状态机、upsert、gone 软删、一致性校验、取消、去重），**不触
真实云 API**（tests/README.md 红线）。假账号/假资源 ID 一律一眼假占位。
"""
import threading
import time

import pytest

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.services import cid_data_service
from tests.conftest import login

ACCT = 'pytest-aliyun'        # 避开 en_name='main'（create_app 会对其真实调云）
ACCT_UNSUPPORTED = 'pytest-tencent'


# ---------------------------------------------------------------------------
# fixtures 与工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def aliyun_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Aliyun', en_name=ACCT,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='aliyun', allowed_roles=['admin'])
        db.session.commit()
    return ACCT


@pytest.fixture()
def tencent_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Tencent', en_name=ACCT_UNSUPPORTED,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='tencentcloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_UNSUPPORTED


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper_res', role='oper')
    token = login(client, creds['username'], creds['password'])
    return {'Authorization': f'Bearer {token}'}


@pytest.fixture()
def patched_cid(monkeypatch):
    """替换 CID 适配层：资源中心探测放行，明细拉取用测试注入的假结果。

    state['fetch'] 可为 dict（直接返回）或 callable（调用后返回，用于阻塞/慢任务）。
    """
    monkeypatch.setattr(
        cid_data_service, 'aliyun_resource_center_status',
        lambda ak, sk: {'ServiceStatus': 'Enabled', 'InitialStatus': 'Finished'})

    state = {'fetch': None}

    def fake_fetch(provider, ak, sk, **kwargs):
        assert provider == 'aliyun'
        assert state['fetch'] is not None, "test forgot to set state['fetch']"
        result = state['fetch']
        return result() if callable(result) else result

    monkeypatch.setattr(cid_data_service, 'fetch_resource_inventory', fake_fetch)
    return state


def make_inventory(resource_ids, expected_total=None,
                   resource_type='ACS::ECS::Instance', region='cn-hangzhou'):
    rows = [{
        'resource_id': rid,
        'resource_name': f'fake-name-{rid}',
        'resource_type': resource_type,
        'region': region,
        'zone': f'{region}-a',
        'status_native': None,
        'created_at_resource': None,
        'tags': [{'key': 'env', 'value': 'pytest'}],
        'raw': {'ResourceId': rid, 'AccountId': '1234567890fake'},
    } for rid in resource_ids]
    return {
        'by_type': [{'group_name': resource_type, 'count': len(rows)}],
        'by_region': [{'group_name': region, 'count': len(rows)}],
        'expected_total': len(rows) if expected_total is None else expected_total,
        'rows': rows,
    }


def post_sync(client, headers, account, expect=202):
    resp = client.post('/api/resources/sync', json={'account': account}, headers=headers)
    assert resp.status_code == expect, resp.get_json()
    return resp.get_json()


def post_sync_with_retry(client, headers, account, expect=202, timeout=3.0):
    """上一个任务线程可能刚结束、进程内登记尚未释放的窗口期，409 重试。"""
    deadline = time.monotonic() + timeout
    while True:
        resp = client.post('/api/resources/sync', json={'account': account}, headers=headers)
        if resp.status_code != 409 or time.monotonic() > deadline:
            assert resp.status_code == expect, resp.get_json()
            return resp.get_json()
        time.sleep(0.05)


def wait_sync(client, headers, sync_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f'/api/resources/syncs/{sync_id}', headers=headers)
        data = resp.get_json()['data']
        if data['status'] in ('success', 'partial', 'failed'):
            return data
        time.sleep(0.05)
    pytest.fail(f'sync #{sync_id} did not finish within {timeout}s')


# ---------------------------------------------------------------------------
# 同步主链路
# ---------------------------------------------------------------------------

def test_sync_success_listing_and_summary(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory(['i-fake0001', 'i-fake0002'])

    body = post_sync(client, admin_headers, ACCT)
    assert body['data']['status'] in ('pending', 'running')
    assert body['data']['account_en_name'] == ACCT

    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['fetched_total'] == 2
    assert sync['expected_total'] == 2
    assert sync['upserted_count'] == 2
    assert sync['gone_count'] == 0
    assert sync['finished_at'].endswith('+00:00')      # 时间契约
    assert sync['summary_by_type'][0]['count'] == 2

    listing = client.get(f'/api/resources?account={ACCT}', headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 2
    item = listing['data']['items'][0]
    assert item['resource_id'].startswith('i-fake')
    assert item['tags'] == [{'key': 'env', 'value': 'pytest'}]
    assert 'raw_json' not in item and 'raw' not in item   # raw 不回显

    summary = client.get(f'/api/resources/summary?account={ACCT}',
                         headers=admin_headers).get_json()['data']
    assert summary['active_count'] == 2
    assert summary['gone_count'] == 0
    assert summary['latest_sync']['id'] == sync['id']
    assert summary['by_region'] == [{'group_name': 'cn-hangzhou', 'count': 2}]


def test_sync_partial_when_fetched_below_expected(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory(['i-fake0001'], expected_total=100)
    body = post_sync(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'partial'
    assert 'tolerance' in sync['error']


def test_sync_failed_on_suspicious_empty(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory([], expected_total=7)
    body = post_sync(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    assert 'permissions' in sync['error']
    # 不得留下"0 个资源"的假成功概览
    summary = client.get(f'/api/resources/summary?account={ACCT}',
                         headers=admin_headers).get_json()['data']
    assert summary['active_count'] == 0
    assert summary['latest_sync'] is None    # failed 不作为可用基线


def test_gone_marking_on_resync(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory(['i-fakeA', 'i-fakeB'])
    body = post_sync(client, admin_headers, ACCT)
    wait_sync(client, admin_headers, body['data']['id'])

    patched_cid['fetch'] = make_inventory(['i-fakeA'])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync2 = wait_sync(client, admin_headers, body['data']['id'])
    assert sync2['status'] == 'success'
    assert sync2['gone_count'] == 1
    assert sync2['upserted_count'] == 1

    active = client.get(f'/api/resources?account={ACCT}', headers=admin_headers).get_json()
    assert active['data']['pagination']['total'] == 1
    gone = client.get(f'/api/resources?account={ACCT}&status=gone',
                      headers=admin_headers).get_json()
    assert gone['data']['pagination']['total'] == 1
    assert gone['data']['items'][0]['resource_id'] == 'i-fakeB'
    everything = client.get(f'/api/resources?account={ACCT}&status=all',
                            headers=admin_headers).get_json()
    assert everything['data']['pagination']['total'] == 2


def test_cancel_marks_failed(client, admin_headers, aliyun_account, patched_cid):
    gate = threading.Event()

    def slow_fetch():
        gate.wait(timeout=10)
        return make_inventory(['i-fake0001'])

    patched_cid['fetch'] = slow_fetch
    try:
        body = post_sync(client, admin_headers, ACCT)
        sync_id = body['data']['id']
        # 等任务进入 running（拉取中被 gate 阻塞）
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            data = client.get(f'/api/resources/syncs/{sync_id}',
                              headers=admin_headers).get_json()['data']
            if data['status'] == 'running':
                break
            time.sleep(0.05)
        else:
            pytest.fail('sync never entered running')

        resp = client.post(f'/api/resources/syncs/{sync_id}/cancel', headers=admin_headers)
        assert resp.status_code == 200
        assert resp.get_json()['data']['cancel_requested'] is True

        gate.set()
        sync = wait_sync(client, admin_headers, sync_id)
        assert sync['status'] == 'failed'
        assert sync['error'] == 'cancelled by user'
    finally:
        gate.set()


def test_duplicate_submission_conflict(client, admin_headers, aliyun_account, patched_cid):
    gate = threading.Event()

    def slow_fetch():
        gate.wait(timeout=10)
        return make_inventory(['i-fake0001'])

    patched_cid['fetch'] = slow_fetch
    try:
        post_sync(client, admin_headers, ACCT)
        post_sync(client, admin_headers, ACCT, expect=409)   # DB 层或进程层去重
    finally:
        gate.set()


# ---------------------------------------------------------------------------
# 入参与权限
# ---------------------------------------------------------------------------

def test_sync_unsupported_provider_rejected(client, admin_headers, tencent_account):
    body = post_sync(client, admin_headers, ACCT_UNSUPPORTED, expect=400)
    assert body['code'] == 'Validation_Error'
    assert 'not yet available' in body['message']


def test_sync_unknown_account_404(client, admin_headers):
    body = post_sync(client, admin_headers, 'no-such-account', expect=404)
    assert body['code'] == 'Resource_Not_Found'


def test_sync_requires_oper_role(client, user_headers, aliyun_account):
    resp = client.post('/api/resources/sync', json={'account': ACCT}, headers=user_headers)
    assert resp.status_code == 403


def test_sync_allows_oper_role(client, oper_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory(['i-fake0001'])
    body = post_sync(client, oper_headers, ACCT)
    sync = wait_sync(client, oper_headers, body['data']['id'])
    assert sync['status'] == 'success'


def test_endpoints_require_auth(client):
    assert client.get('/api/resources?account=x').status_code == 401
    assert client.get('/api/resources/summary?account=x').status_code == 401
    assert client.get('/api/resources/syncs').status_code == 401
    assert client.post('/api/resources/sync', json={'account': 'x'}).status_code == 401


def test_summary_unknown_account_404(client, admin_headers):
    resp = client.get('/api/resources/summary?account=no-such-account', headers=admin_headers)
    assert resp.status_code == 404
