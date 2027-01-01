"""云资产清单模块（/api/resources）冒烟测试。

CID 适配层入口被 monkeypatch 为构造数据：全链路走真实后台任务线程 + 临时
SQLite（任务状态机、upsert、gone 软删、一致性校验、取消、去重），**不触
真实云 API**（tests/README.md 红线）。假账号/假资源 ID 一律一眼假占位。
"""
import threading
import time

import pandas as pd
import pytest

from cloudinstancehandler.common.exceptions import (
    CIDServerError,
    CIDServiceNotEnabledError,
)

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.services import cid_data_service
from tests.conftest import login

ACCT = 'pytest-aliyun'        # 避开 en_name='main'（create_app 会对其真实调云）
ACCT_HUAWEI = 'pytest-huawei'
ACCT_FAKECLOUD = 'pytest-fakecloud'
ACCT_TENCENT = 'pytest-tencent'
ACCT_VOLC = 'pytest-volcengine'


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
def huawei_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Huawei', en_name=ACCT_HUAWEI,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='huaweicloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_HUAWEI


@pytest.fixture()
def fakecloud_account(app):
    """四云齐后 unsupported 分支只能经假 provider 触达。

    直接经 DAO 播种绕过 Pydantic schema 的 provider Literal 校验。
    """
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest FakeCloud', en_name=ACCT_FAKECLOUD,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='fakecloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_FAKECLOUD


@pytest.fixture()
def tencent_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Tencent', en_name=ACCT_TENCENT,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='tencentcloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_TENCENT


@pytest.fixture()
def volcengine_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Volcengine', en_name=ACCT_VOLC,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='volcengine', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_VOLC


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

    body = post_sync_with_retry(client, admin_headers, ACCT)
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
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'partial'
    assert 'tolerance' in sync['error']


def test_sync_failed_on_suspicious_empty(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory([], expected_total=7)
    body = post_sync_with_retry(client, admin_headers, ACCT)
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
    body = post_sync_with_retry(client, admin_headers, ACCT)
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
        body = post_sync_with_retry(client, admin_headers, ACCT)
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
    sync_id = None
    try:
        body = post_sync_with_retry(client, admin_headers, ACCT)
        sync_id = body['data']['id']
        post_sync(client, admin_headers, ACCT, expect=409)   # DB 层或进程层去重（此调用就是要 409，勿加重试）
    finally:
        gate.set()
        # 等后台任务到终态再离场：否则遗留 running 行会让后续测试撞 409 窗口
        # （全量负载下线程收尾可能超过重试期限，抖动根源）
        if sync_id is not None:
            wait_sync(client, admin_headers, sync_id)


# ---------------------------------------------------------------------------
# 火山引擎（资源中心前置探测 + 同步链路）
# ---------------------------------------------------------------------------

def _patch_volc_status(monkeypatch, status):
    monkeypatch.setattr(cid_data_service, 'volcengine_resource_center_status',
                        lambda ak, sk: status)


def test_volcengine_sync_success(client, admin_headers, volcengine_account,
                                 patched_cid, monkeypatch):
    _patch_volc_status(monkeypatch, {'service_status': 'Enabled', 'init_status': None})
    patched_cid['fetch'] = make_inventory(['v-fake0001', 'v-fake0002'],
                                          resource_type='ecs.Instance',
                                          region='cn-beijing')

    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['fetched_total'] == 2
    assert sync['expected_total'] == 2


def test_volcengine_duplicate_ids_all_persisted(client, admin_headers, volcengine_account,
                                                monkeypatch):
    # 真实适配层消歧 + 真实落库链路：假 CID 客户端返回 7 行重复 "default" 明细，
    # 断言全部落库不按 (account, resource_id) 合并（缺陷实测 19→13 的回归）。
    # 火山包 __init__ 以同名类覆盖了 Resource 属性，点号 import as 会拿到类，
    # 必须走 importlib 取真正的子模块。
    import importlib
    resource_mod = importlib.import_module(
        'cloudinstancehandler.volcengine.Resource')

    allowlist_regions = [
        'ap-southeast-1', 'ap-southeast-3', 'cn-beijing',
        'cn-guangzhou', 'cn-hongkong', 'cn-shanghai',
    ]
    records = [
        {'resource_id': 'default', 'resource_name': f'kafka-allowlist-{region}',
         'service': 'Kafka', 'resource_type': 'allowlist', 'region': region}
        for region in allowlist_regions
    ] + [
        {'resource_id': 'default', 'resource_name': 'default-project',
         'service': 'iam', 'resource_type': 'project', 'region': 'global'},
        {'resource_id': 'v-fake0001', 'resource_name': 'fake-web-01',
         'service': 'ecs', 'resource_type': 'Instance', 'region': 'cn-beijing'},
        {'resource_id': 'v-fake0002', 'resource_name': 'fake-web-02',
         'service': 'ecs', 'resource_type': 'Instance', 'region': 'cn-shanghai'},
        {'resource_id': 'v-fake0003', 'resource_name': 'fake-web-03',
         'service': 'ecs', 'resource_type': 'Instance', 'region': 'cn-guangzhou'},
    ]
    total = len(records)

    class FakeResource:
        def __init__(self, ak, sk):
            pass

        async def fetch_resource_counts(self, group_by_key=None):
            return pd.DataFrame([{'group_name': 'fake-group', 'count': total}])

        async def fetch_instance_info(self, page_size=100, sleep_time=2):
            return records

    monkeypatch.setattr(resource_mod, 'Resource', FakeResource)
    _patch_volc_status(monkeypatch, {'service_status': 'Enabled', 'init_status': None})

    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['fetched_total'] == total
    assert sync['expected_total'] == total
    assert sync['upserted_count'] == total

    listing = client.get(f'/api/resources?account={ACCT_VOLC}',
                         headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == total
    ids = {item['resource_id'] for item in listing['data']['items']}
    assert 'default@Kafka.allowlist@cn-beijing' in ids
    assert 'default@iam.project@global' in ids


def test_volcengine_service_not_enabled_fails(client, admin_headers, volcengine_account,
                                              monkeypatch):
    _patch_volc_status(monkeypatch, {'service_status': 'Disabled', 'init_status': None})
    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    assert '资源中心未开通' in sync['error']


def test_volcengine_pending_init_does_not_block(client, admin_headers, volcengine_account,
                                                patched_cid, monkeypatch):
    # 火山 Pending 期间清单查询已可用（与阿里语义不同），不得拦截
    _patch_volc_status(monkeypatch, {'service_status': 'Enabled', 'init_status': 'Pending'})
    patched_cid['fetch'] = make_inventory(['v-fake0001'], resource_type='ecs.Instance',
                                          region='cn-beijing')

    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['fetched_total'] == 1


def test_volcengine_probe_failure_not_blocking(client, admin_headers, volcengine_account,
                                               patched_cid, monkeypatch):
    # 探测返回 {}（网络/权限失败）不拦截，交一致性校验兜底
    _patch_volc_status(monkeypatch, {})
    patched_cid['fetch'] = make_inventory(['v-fake0001'], resource_type='ecs.Instance',
                                          region='cn-beijing')

    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'


# ---------------------------------------------------------------------------
# 腾讯云（无前置探测；expected_total 恒 None，概数为本地聚合）
# ---------------------------------------------------------------------------

def make_tencent_inventory(resource_ids, resource_type='qcs::cvm::instance',
                           region='ap-guangzhou'):
    rows = [{
        'resource_id': rid,
        'resource_name': f'fake-name-{rid}',
        'resource_type': resource_type,
        'region': region,
        'zone': f'{region}-3',
        'status_native': None,
        'created_at_resource': None,
        'tags': [{'key': 'env', 'value': 'pytest'}],
        'raw': {'ResourceId': rid, 'Uin': '1000000000fake'},
    } for rid in resource_ids]
    return {
        'by_type': [{'group_name': resource_type, 'count': len(rows)}],
        'by_region': [{'group_name': region, 'count': len(rows)}],
        'expected_total': None,        # cloudrc 无服务端计数
        'rows': rows,
    }


def test_tencentcloud_sync_success_without_overview(client, admin_headers,
                                                    tencent_account, patched_cid):
    patched_cid['fetch'] = make_tencent_inventory(['ins-fake0001', 'ins-fake0002'])

    body = post_sync_with_retry(client, admin_headers, ACCT_TENCENT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'       # expected=None 且 fetched>0 → success
    assert sync['expected_total'] is None
    assert sync['fetched_total'] == 2
    assert sync['upserted_count'] == 2
    assert sync['summary_by_type'] == [{'group_name': 'qcs::cvm::instance', 'count': 2}]
    assert sync['summary_by_region'] == [{'group_name': 'ap-guangzhou', 'count': 2}]

    listing = client.get(f'/api/resources?account={ACCT_TENCENT}',
                         headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 2


# ---------------------------------------------------------------------------
# 华为云（RMS 全局服务，无前置探测；summary 为服务端概览）
# ---------------------------------------------------------------------------

def make_huawei_inventory():
    rows = [
        {'resource_id': 'fake-instance-0001', 'resource_name': 'hw-web-01',
         'resource_type': 'ecs.cloudservers', 'region': 'cn-north-4',
         'zone': None, 'status_native': 'Running', 'created_at_resource': None,
         'tags': [{'key': 'env', 'value': 'pytest'}],
         'raw': {'id': 'fake-instance-0001'}},
        {'resource_id': 'fake-iam-user-01', 'resource_name': 'hw-user-01',
         'resource_type': 'iam.users', 'region': 'global',
         'zone': None, 'status_native': None, 'created_at_resource': None,
         'tags': [], 'raw': {'id': 'fake-iam-user-01'}},
    ]
    return {
        'by_type': [{'group_name': 'ecs.cloudservers', 'count': 1},
                    {'group_name': 'iam.users', 'count': 1}],
        'by_region': [{'group_name': 'cn-north-4', 'count': 1},
                      {'group_name': 'global', 'count': 1}],
        'expected_total': 2,
        'rows': rows,
    }


def test_huaweicloud_sync_success(client, admin_headers, huawei_account, patched_cid):
    patched_cid['fetch'] = make_huawei_inventory()

    body = post_sync_with_retry(client, admin_headers, ACCT_HUAWEI)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['expected_total'] == 2
    assert sync['fetched_total'] == 2
    assert sync['upserted_count'] == 2
    assert sync['summary_by_type'] == [
        {'group_name': 'ecs.cloudservers', 'count': 1},
        {'group_name': 'iam.users', 'count': 1},
    ]

    listing = client.get(f'/api/resources?account={ACCT_HUAWEI}',
                         headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 2
    regions = {item['region'] for item in listing['data']['items']}
    assert regions == {'cn-north-4', 'global'}


# ---------------------------------------------------------------------------
# 入参与权限
# ---------------------------------------------------------------------------

def test_sync_unsupported_provider_rejected(client, admin_headers, fakecloud_account):
    body = post_sync(client, admin_headers, ACCT_FAKECLOUD, expect=400)
    assert body['code'] == 'Validation_Error'
    assert '暂不支持资产清单同步' in body['message']


def test_sync_unknown_account_404(client, admin_headers):
    body = post_sync(client, admin_headers, 'no-such-account', expect=404)
    assert body['code'] == 'Resource_Not_Found'


def test_sync_requires_oper_role(client, user_headers, aliyun_account):
    resp = client.post('/api/resources/sync', json={'account': ACCT}, headers=user_headers)
    assert resp.status_code == 403


def test_sync_allows_oper_role(client, oper_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_inventory(['i-fake0001'])
    body = post_sync_with_retry(client, oper_headers, ACCT)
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


# ---------------------------------------------------------------------------
# 多值筛选与概览联动（前端多选筛选器的增量契约）
# ---------------------------------------------------------------------------

_MIXED_SPECS = [
    ('i-fake0001', 'ACS::ECS::Instance', 'cn-hangzhou'),
    ('i-fake0002', 'ACS::ECS::Instance', 'cn-hangzhou'),
    ('oss-fakebucket01', 'ACS::OSS::Bucket', 'cn-hangzhou'),
    ('d-fake0001', 'ACS::ECS::Disk', 'cn-beijing'),
]


def make_mixed_inventory(keep=None):
    """类型/地域混合的假清单；keep 为 resource_id 集合（None=全量 4 条）。"""
    specs = _MIXED_SPECS if keep is None else [s for s in _MIXED_SPECS if s[0] in keep]
    rows = [{
        'resource_id': rid, 'resource_name': f'fake-name-{rid}',
        'resource_type': rtype, 'region': region, 'zone': f'{region}-a',
        'status_native': None, 'created_at_resource': None,
        'tags': [], 'raw': {'ResourceId': rid},
    } for rid, rtype, region in specs]
    return {'by_type': [], 'by_region': [], 'expected_total': len(rows), 'rows': rows}


@pytest.fixture()
def mixed_resources(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_mixed_inventory()
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    return sync


def get_ids(client, headers, params):
    resp = client.get(f'/api/resources?account={ACCT}&{params}', headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return sorted(i['resource_id'] for i in resp.get_json()['data']['items'])


def get_summary(client, headers, params=''):
    url = f'/api/resources/summary?account={ACCT}' + (f'&{params}' if params else '')
    resp = client.get(url, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()['data']


def groups(items):
    return {i['group_name']: i['count'] for i in items}


def test_list_multi_value_filters(client, admin_headers, mixed_resources):
    all_ids = ['d-fake0001', 'i-fake0001', 'i-fake0002', 'oss-fakebucket01']
    ecs_and_disk = ['d-fake0001', 'i-fake0001', 'i-fake0002']
    # 重复同名参数（IN 语义）
    assert get_ids(client, admin_headers,
                   'resource_type=ACS::ECS::Instance&resource_type=ACS::ECS::Disk') == ecs_and_disk
    # 逗号分隔等价
    assert get_ids(client, admin_headers,
                   'resource_type=ACS::ECS::Instance,ACS::ECS::Disk') == ecs_and_disk
    # 两种写法混用 + region 多值组合（条件间取交集）
    assert get_ids(client, admin_headers,
                   'resource_type=ACS::ECS::Instance,ACS::OSS::Bucket'
                   '&region=cn-hangzhou&region=cn-beijing') == \
        ['i-fake0001', 'i-fake0002', 'oss-fakebucket01']
    # 多值交集为空
    assert get_ids(client, admin_headers,
                   'resource_type=ACS::ECS::Instance&region=cn-beijing') == []
    # 单值保持兼容（原精确匹配行为）
    assert get_ids(client, admin_headers, 'region=cn-beijing') == ['d-fake0001']
    # 空串 / 纯逗号视为未筛选
    assert get_ids(client, admin_headers, 'resource_type=&region=,,') == all_ids
    # keyword 与多值叠加
    assert get_ids(client, admin_headers,
                   'resource_type=ACS::ECS::Instance,ACS::ECS::Disk&keyword=fake0001') == \
        ['d-fake0001', 'i-fake0001']


def test_list_multi_value_over_limit_400(client, admin_headers, mixed_resources):
    many = ','.join(f'ACS::FAKE::Type{i}' for i in range(101))
    resp = client.get(f'/api/resources?account={ACCT}&resource_type={many}',
                      headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'


def test_summary_filtered_aggregation(client, admin_headers, mixed_resources):
    # 无筛选：与旧版行为一致
    base = get_summary(client, admin_headers)
    assert (base['active_count'], base['gone_count']) == (4, 0)
    assert groups(base['by_type']) == {'ACS::ECS::Instance': 2, 'ACS::OSS::Bucket': 1,
                                       'ACS::ECS::Disk': 1}
    assert groups(base['by_region']) == {'cn-hangzhou': 3, 'cn-beijing': 1}
    assert base['latest_sync']['id'] == mixed_resources['id']

    # 类型多值筛选：计数与分布联动
    s = get_summary(client, admin_headers, 'resource_type=ACS::ECS::Instance,ACS::ECS::Disk')
    assert s['active_count'] == 3
    assert groups(s['by_type']) == {'ACS::ECS::Instance': 2, 'ACS::ECS::Disk': 1}
    assert groups(s['by_region']) == {'cn-hangzhou': 2, 'cn-beijing': 1}

    # keyword 筛选；latest_sync 不受任何筛选影响
    s = get_summary(client, admin_headers, 'keyword=oss')
    assert s['active_count'] == 1
    assert s['by_type'] == [{'group_name': 'ACS::OSS::Bucket', 'count': 1}]
    assert s['latest_sync']['id'] == mixed_resources['id']


def test_summary_status_semantics(client, admin_headers, mixed_resources, patched_cid):
    """status 只作用于 by_type/by_region；active/gone_count 恒为筛选内状态拆分。"""
    # 重新同步：d-fake0001 云上消失 → gone
    patched_cid['fetch'] = make_mixed_inventory(
        keep={'i-fake0001', 'i-fake0002', 'oss-fakebucket01'})
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync2 = wait_sync(client, admin_headers, body['data']['id'])
    assert sync2['gone_count'] == 1

    default = get_summary(client, admin_headers)
    assert (default['active_count'], default['gone_count']) == (3, 1)
    assert groups(default['by_type']) == {'ACS::ECS::Instance': 2, 'ACS::OSS::Bucket': 1}

    gone = get_summary(client, admin_headers, 'status=gone')
    assert (gone['active_count'], gone['gone_count']) == (3, 1)   # 不随 status 归零
    assert gone['by_type'] == [{'group_name': 'ACS::ECS::Disk', 'count': 1}]

    everything = get_summary(client, admin_headers, 'status=all')
    assert groups(everything['by_type']) == {'ACS::ECS::Instance': 2, 'ACS::OSS::Bucket': 1,
                                             'ACS::ECS::Disk': 1}

    # 类型筛选 × 默认 status=active：Disk 仅剩 gone 行 → active_count=0、分布为空
    disk = get_summary(client, admin_headers, 'resource_type=ACS::ECS::Disk')
    assert (disk['active_count'], disk['gone_count']) == (0, 1)
    assert disk['by_type'] == []


# ---------------------------------------------------------------------------
# 任务状态机 CIDError 结构化落库（CID v2.4.0 strict）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('exc_cls', [CIDServerError, CIDServiceNotEnabledError])
def test_sync_cid_error_fails_with_structured_error(
        client, admin_headers, aliyun_account, patched_cid, exc_cls):
    def boom():
        raise exc_cls(
            'fake upstream failure', cloud='aliyun', module='Resource',
            method='fetch_instance_info', code='Fake.Code',
            request_id='fake-req-001', region_id='cn-fake-1')

    patched_cid['fetch'] = boom
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    assert sync['error'] == (
        f'{exc_cls.__name__}: cloud=aliyun module=Resource '
        f'method=fetch_instance_info code=Fake.Code request_id=fake-req-001 '
        f'region_id=cn-fake-1: fake upstream failure'
    )
    # failed 不产生可用资产基线
    summary = client.get(f'/api/resources/summary?account={ACCT}',
                         headers=admin_headers).get_json()['data']
    assert summary['active_count'] == 0
    assert summary['latest_sync'] is None


def test_aliyun_service_not_enabled_hint(client, admin_headers, aliyun_account,
                                         patched_cid, monkeypatch):
    # 未开通是正常 dict 返回 ServiceStatus=Disabled（T2 核实语义），dict 判断不动
    monkeypatch.setattr(
        cid_data_service, 'aliyun_resource_center_status',
        lambda ak, sk: {'ServiceStatus': 'Disabled', 'InitialStatus': None})
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    assert '未开通阿里云资源中心' in sync['error']


def test_aliyun_probe_failure_not_blocking(client, admin_headers, aliyun_account,
                                           patched_cid, monkeypatch):
    # 探测失败返回 {}（宽容探测）不拦截同步，交一致性校验兜底
    monkeypatch.setattr(cid_data_service, 'aliyun_resource_center_status',
                        lambda ak, sk: {})
    patched_cid['fetch'] = make_inventory(['i-fake0001'])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['fetched_total'] == 1
