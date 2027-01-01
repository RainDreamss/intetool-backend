"""告警规则模块（/api/alarm-rules）冒烟测试。

CID 适配层入口被 monkeypatch 为构造数据：全链路走真实后台任务线程 + 临时
SQLite（任务状态机、delete-and-replace、scope 计数、warning、取消、去重），
**不触真实云 API**。假规则/资源 ID 一律一眼假占位。
"""
import json
import threading
import time

import pytest

from cloudinstancehandler.common.exceptions import CIDBusinessError

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.models.alarm_rule import AlarmRule, AlarmRuleResource, AlarmRuleSync
from app.models.cloud_resource import CloudResource
from app.services import cid_data_service
from tests.conftest import login

ACCT = 'pytest-aliyun-alarm'   # 避开 en_name='main'（create_app 会对其真实调云）
ACCT_HUAWEI = 'pytest-huawei-alarm'
ACCT_FAKECLOUD = 'pytest-fakecloud-alarm'
ACCT_TENCENT = 'pytest-tencent-alarm'
ACCT_VOLC = 'pytest-volcengine-alarm'


# ---------------------------------------------------------------------------
# fixtures 与工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def aliyun_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Aliyun Alarm', en_name=ACCT,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='aliyun', allowed_roles=['admin'])
        db.session.commit()
    return ACCT


@pytest.fixture()
def huawei_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Huawei Alarm', en_name=ACCT_HUAWEI,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='huaweicloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_HUAWEI


@pytest.fixture()
def fakecloud_account(app):
    """四云齐后 unsupported 分支只能经假 provider 触达（DAO 绕过 schema Literal）。"""
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest FakeCloud Alarm', en_name=ACCT_FAKECLOUD,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='fakecloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_FAKECLOUD


@pytest.fixture()
def tencent_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Tencent Alarm', en_name=ACCT_TENCENT,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='tencentcloud', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_TENCENT


@pytest.fixture()
def volcengine_account(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Volcengine Alarm', en_name=ACCT_VOLC,
            ak='fake-ak-not-real', sk='fake-sk-not-real',
            cloud_provider='volcengine', allowed_roles=['admin'])
        db.session.commit()
    return ACCT_VOLC


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper_alarm', role='oper')
    token = login(client, creds['username'], creds['password'])
    return {'Authorization': f'Bearer {token}'}


@pytest.fixture()
def patched_cid(monkeypatch):
    """替换 CID 适配层入口；state['fetch'] 为 dict 或 callable。"""
    state = {'fetch': None}

    def fake_fetch(provider, ak, sk, **kwargs):
        assert state['fetch'] is not None, "test forgot to set state['fetch']"
        result = state['fetch']
        return result() if callable(result) else result

    monkeypatch.setattr(cid_data_service, 'fetch_alarm_data', fake_fetch)
    return state


def make_rule(alarm_id, *, namespace='acs_ecs_dashboard', product_category='ecs',
              enabled=True, name=None, rule_type_raw=None, regions=None):
    return {
        'alarm_id': alarm_id,
        'alarm_name': name if name is not None else f'fake-rule-{alarm_id}',
        'namespace': namespace,
        'product_category': product_category,
        'enabled': enabled,
        'rule_type_raw': rule_type_raw,
        'regions': regions or [],
        'raw': {'RuleId': alarm_id},
    }


def make_assoc(alarm_id, resource_id, scope, namespace='acs_ecs_dashboard', *,
               tag_key=None, tag_value=None, instance_group_id=None,
               object_region=None, policy_regions=None, raw=None):
    return {
        'alarm_id': alarm_id,
        'resource_id': resource_id,       # ALL/PARSE_ERROR 行为 None
        'scope': scope,
        'namespace': namespace,
        'tag_key': tag_key, 'tag_value': tag_value,
        'instance_group_id': instance_group_id, 'object_region': object_region,
        'policy_regions': policy_regions, 'raw': raw,
    }


def make_alarm_data(rules=None, associations=None):
    return {'rules': rules or [], 'associations': associations or []}


def post_sync(client, headers, account, expect=202):
    resp = client.post('/api/alarm-rules/sync', json={'account': account}, headers=headers)
    assert resp.status_code == expect, resp.get_json()
    return resp.get_json()


def post_sync_with_retry(client, headers, account, expect=202, timeout=3.0):
    deadline = time.monotonic() + timeout
    while True:
        resp = client.post('/api/alarm-rules/sync', json={'account': account}, headers=headers)
        if resp.status_code != 409 or time.monotonic() > deadline:
            assert resp.status_code == expect, resp.get_json()
            return resp.get_json()
        time.sleep(0.05)


def wait_sync(client, headers, sync_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f'/api/alarm-rules/syncs/{sync_id}',
                          headers=headers).get_json()['data']
        if data['status'] in ('success', 'failed'):
            return data
        time.sleep(0.05)
    pytest.fail(f'sync #{sync_id} did not finish within {timeout}s')


# ---------------------------------------------------------------------------
# 同步主链路
# ---------------------------------------------------------------------------

def test_sync_success_rules_and_scopes(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('rule-fake001'),
               make_rule('rule-fake002', namespace='acs_rds_dashboard',
                         product_category='rds', enabled=False)],
        associations=[
            make_assoc('rule-fake001', 'i-fake0001', 'INSTANCE'),
            make_assoc('rule-fake001', 'i-fake0002', 'INSTANCE'),
            make_assoc('rule-fake002', None, 'ALL', namespace='acs_rds_dashboard'),
        ])

    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['rule_count'] == 2
    assert sync['assoc_count'] == 3
    assert sync['scope_counts'] == {'INSTANCE': 2, 'ALL': 1}
    assert sync['warning'] is None
    assert sync['finished_at'].endswith('+00:00')

    listing = client.get(f'/api/alarm-rules?account={ACCT}',
                         headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 2
    by_id = {r['alarm_id']: r for r in listing['data']['items']}
    assert by_id['rule-fake002']['enabled'] is False
    assert by_id['rule-fake002']['namespace'] == 'acs_rds_dashboard'
    assert 'raw_json' not in by_id['rule-fake001']      # raw 不回显

    # namespace / enabled / keyword 过滤
    filtered = client.get(f'/api/alarm-rules?account={ACCT}&namespace=acs_rds_dashboard',
                          headers=admin_headers).get_json()
    assert filtered['data']['pagination']['total'] == 1
    only_enabled = client.get(f'/api/alarm-rules?account={ACCT}&enabled=true',
                              headers=admin_headers).get_json()
    assert only_enabled['data']['pagination']['total'] == 1
    by_keyword = client.get(f'/api/alarm-rules?account={ACCT}&keyword=fake002',
                            headers=admin_headers).get_json()
    assert by_keyword['data']['pagination']['total'] == 1


def test_replace_semantics_on_resync(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('rule-a'), make_rule('rule-b')],
        associations=[make_assoc('rule-a', 'i-fake1', 'INSTANCE')])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    wait_sync(client, admin_headers, body['data']['id'])

    # 第二次同步只剩 1 条规则 → 旧规则与旧关联整替消失
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('rule-b')],
        associations=[make_assoc('rule-b', 'i-fake2', 'INSTANCE')])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync2 = wait_sync(client, admin_headers, body['data']['id'])
    assert sync2['status'] == 'success'
    assert sync2['rule_count'] == 1
    assert sync2['scope_counts'] == {'INSTANCE': 1}

    listing = client.get(f'/api/alarm-rules?account={ACCT}',
                         headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 1
    assert listing['data']['items'][0]['alarm_id'] == 'rule-b'


def test_zero_rules_success_with_warning(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_alarm_data(rules=[], associations=[])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['rule_count'] == 0
    assert '权限不足' in sync['warning']


def test_parse_error_rows_produce_warning(client, admin_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('rule-fake001')],
        associations=[make_assoc('rule-fake001', 'i-fake1', 'INSTANCE'),
                      make_assoc('rule-fake001', None, 'PARSE_ERROR')])
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['scope_counts'] == {'INSTANCE': 1, 'PARSE_ERROR': 1}
    assert 'PARSE_ERROR' in sync['warning']


def test_volcengine_sync_scopes_and_global_warning(client, admin_headers,
                                                   volcengine_account, patched_cid):
    # 火山：规则 ID 用 int；无绑定资源的规则展开行 → GLOBAL_DIMENSION（非 ALL）
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('1001', namespace='VCM_ECS'),
               make_rule('1002', namespace='VCM_ECS', enabled=False)],
        associations=[
            make_assoc('1001', 'i-fakevolc1', 'INSTANCE', namespace='VCM_ECS'),
            make_assoc('1002', None, 'GLOBAL_DIMENSION', namespace='VCM_ECS'),
        ])

    body = post_sync_with_retry(client, admin_headers, ACCT_VOLC)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['rule_count'] == 2
    assert sync['assoc_count'] == 2
    assert sync['scope_counts'] == {'INSTANCE': 1, 'GLOBAL_DIMENSION': 1}
    assert 'GLOBAL_DIMENSION' in sync['warning']
    assert 'types_covered_by_global_rules' in sync['warning']

    listing = client.get(f'/api/alarm-rules?account={ACCT_VOLC}',
                         headers=admin_headers).get_json()
    ids = [r['alarm_id'] for r in listing['data']['items']]
    assert sorted(ids) == ['1001', '1002']
    assert all(isinstance(i, str) for i in ids)


def test_tencentcloud_sync_scopes_and_columns(app, client, admin_headers,
                                              tencent_account, patched_cid):
    # 腾讯：INSTANCE + ALL（带策略地域数组）+ TAG 两标签 + GROUP 落库列各就各位
    patched_cid['fetch'] = make_alarm_data(
        rules=[make_rule('1001', namespace='QCE.CVM', product_category=None)],
        associations=[
            make_assoc('1001', 'ins-fake1', 'INSTANCE', namespace='QCE.CVM',
                       object_region='ap-guangzhou',
                       policy_regions=['ap-guangzhou', 'ap-shanghai']),
            make_assoc('1001', None, 'ALL', namespace='QCE.CVM',
                       policy_regions=['ap-guangzhou', 'ap-shanghai'],
                       raw={'IsDefault': 1}),
            make_assoc('1001', None, 'TAG', namespace='QCE.CVM',
                       tag_key='env', tag_value='prod'),
            make_assoc('1001', None, 'TAG', namespace='QCE.CVM',
                       tag_key='team', tag_value='ops'),
            make_assoc('1001', None, 'GROUP', namespace='QCE.CVM',
                       instance_group_id='group-fake01'),
        ])

    body = post_sync_with_retry(client, admin_headers, ACCT_TENCENT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['rule_count'] == 1
    assert sync['assoc_count'] == 5
    assert sync['scope_counts'] == {'INSTANCE': 1, 'ALL': 1, 'TAG': 2, 'GROUP': 1}
    assert sync['warning'] is None

    with app.app_context():
        rows = AlarmRuleResource.query.filter_by(account_en_name=ACCT_TENCENT).all()
        by_scope = {r.scope: r for r in rows if r.scope != 'TAG'}
        tags = sorted((r.tag_key, r.tag_value) for r in rows if r.scope == 'TAG')
        assert by_scope['ALL'].resource_id is None
        assert by_scope['ALL'].object_region is None
        assert json.loads(by_scope['ALL'].policy_regions_json) == \
            ['ap-guangzhou', 'ap-shanghai']
        assert 'IsDefault' in by_scope['ALL'].raw_json
        assert by_scope['INSTANCE'].object_region == 'ap-guangzhou'
        assert json.loads(by_scope['INSTANCE'].policy_regions_json) == \
            ['ap-guangzhou', 'ap-shanghai']
        assert by_scope['GROUP'].instance_group_id == 'group-fake01'
        assert tags == [('env', 'prod'), ('team', 'ops')]


# ---------------------------------------------------------------------------
# 华为云（规则按地域管理；地域清单来自 active 资产）
# ---------------------------------------------------------------------------

def seed_huawei_regions(app, regions, account=ACCT_HUAWEI):
    with app.app_context():
        for index, region in enumerate(regions):
            db.session.add(CloudResource(
                account_en_name=account, provider='huaweicloud',
                resource_id=f'fake-hw-{index:04d}',
                resource_name=f'fake-name-{index:04d}',
                resource_type='ecs.cloudservers', region=region,
                tags_json='[]', raw_json='{}', status='active'))
        db.session.commit()


def test_huaweicloud_sync_regions_and_scopes(app, client, admin_headers,
                                             huawei_account, monkeypatch):
    seed_huawei_regions(app, ['cn-north-4', 'cn-south-1', 'global'])
    captured = {}

    def fake_fetch(provider, ak, sk, **kwargs):
        captured['provider'] = provider
        captured.update(kwargs)
        return make_alarm_data(
            rules=[
                make_rule('hw-inst', namespace='SYS.ECS', product_category=None,
                          rule_type_raw='STATIC', regions=['cn-north-4']),
                make_rule('hw-all', namespace='SYS.ECS', product_category=None,
                          rule_type_raw='ALL_INSTANCE', regions=['cn-north-4']),
                make_rule('hw-group', namespace='SYS.ECS', product_category=None,
                          rule_type_raw='RESOURCE_GROUP', regions=['cn-north-4']),
            ],
            associations=[
                make_assoc('hw-inst', 'fake-instance-1', 'INSTANCE',
                           namespace='SYS.ECS'),
                make_assoc('hw-all', None, 'ALL', namespace='SYS.ECS'),
                make_assoc('hw-group', None, 'GROUP', namespace='SYS.ECS',
                           instance_group_id='group-fake01'),
            ])

    monkeypatch.setattr(cid_data_service, 'fetch_alarm_data', fake_fetch)

    body = post_sync_with_retry(client, admin_headers, ACCT_HUAWEI)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'success'
    assert sync['rule_count'] == 3
    assert sync['assoc_count'] == 3
    assert sync['scope_counts'] == {'INSTANCE': 1, 'ALL': 1, 'GROUP': 1}

    # ① 传给适配层的地域清单：剔除 global，且非空
    assert captured['provider'] == 'huaweicloud'
    assert set(captured['regions']) == {'cn-north-4', 'cn-south-1'}
    assert 'global' not in captured['regions']

    # ③ 落库 scope/regions_json/alarm_id 正确
    with app.app_context():
        rules = AlarmRule.query.filter_by(account_en_name=ACCT_HUAWEI).all()
        assert sorted(r.alarm_id for r in rules) == ['hw-all', 'hw-group', 'hw-inst']
        assert all(json.loads(r.regions_json) == ['cn-north-4'] for r in rules)
        rows = AlarmRuleResource.query.filter_by(account_en_name=ACCT_HUAWEI).all()
        by_scope = {r.scope: r for r in rows}
        assert by_scope['INSTANCE'].resource_id == 'fake-instance-1'
        assert by_scope['ALL'].resource_id is None
        assert by_scope['ALL'].namespace == 'SYS.ECS'
        assert by_scope['GROUP'].resource_id is None
        assert by_scope['GROUP'].instance_group_id == 'group-fake01'


def test_huaweicloud_sync_requires_synced_assets(app, client, admin_headers,
                                                 huawei_account):
    # ② 无资产账号：start_sync 直接 400（中文业务提示，不创建任务行）
    body = post_sync(client, admin_headers, ACCT_HUAWEI, expect=400)
    assert body['code'] == 'Validation_Error'
    assert '请先完成资产同步' in body['message']
    with app.app_context():
        assert AlarmRuleSync.query.filter_by(account_en_name=ACCT_HUAWEI).count() == 0


def test_sync_failed_on_adapter_error(client, admin_headers, aliyun_account, patched_cid):
    def boom():
        raise RuntimeError('cid said no')

    patched_cid['fetch'] = boom
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    assert 'cid said no' in sync['error']


def test_cancel_marks_failed(client, admin_headers, aliyun_account, patched_cid):
    gate = threading.Event()

    def slow_fetch():
        gate.wait(timeout=10)
        return make_alarm_data(rules=[make_rule('rule-late')])

    patched_cid['fetch'] = slow_fetch
    try:
        body = post_sync_with_retry(client, admin_headers, ACCT)
        sync_id = body['data']['id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            data = client.get(f'/api/alarm-rules/syncs/{sync_id}',
                              headers=admin_headers).get_json()['data']
            if data['status'] == 'running':
                break
            time.sleep(0.05)
        else:
            pytest.fail('sync never entered running')

        resp = client.post(f'/api/alarm-rules/syncs/{sync_id}/cancel', headers=admin_headers)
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
        return make_alarm_data()

    patched_cid['fetch'] = slow_fetch
    sync_id = None
    try:
        body = post_sync_with_retry(client, admin_headers, ACCT)
        sync_id = body['data']['id']
        post_sync(client, admin_headers, ACCT, expect=409)
    finally:
        gate.set()
        # 等后台任务到终态再离场：否则遗留 running 行会让后续测试撞 409 窗口
        # （全量负载下线程收尾可能超过重试期限，抖动根源）
        if sync_id is not None:
            wait_sync(client, admin_headers, sync_id)


# ---------------------------------------------------------------------------
# 入参与权限
# ---------------------------------------------------------------------------

def test_sync_unsupported_provider_rejected(client, admin_headers, fakecloud_account):
    body = post_sync(client, admin_headers, ACCT_FAKECLOUD, expect=400)
    assert body['code'] == 'Validation_Error'
    assert '暂不支持告警规则同步' in body['message']


def test_sync_unknown_account_404(client, admin_headers):
    body = post_sync(client, admin_headers, 'no-such-account', expect=404)
    assert body['code'] == 'Resource_Not_Found'


def test_sync_requires_oper_role(client, user_headers, aliyun_account):
    resp = client.post('/api/alarm-rules/sync', json={'account': ACCT}, headers=user_headers)
    assert resp.status_code == 403


def test_sync_allows_oper_role(client, oper_headers, aliyun_account, patched_cid):
    patched_cid['fetch'] = make_alarm_data(rules=[make_rule('rule-fake001')])
    body = post_sync_with_retry(client, oper_headers, ACCT)
    sync = wait_sync(client, oper_headers, body['data']['id'])
    assert sync['status'] == 'success'


def test_list_rules_unknown_account_404(client, admin_headers):
    resp = client.get('/api/alarm-rules?account=no-such-account', headers=admin_headers)
    assert resp.status_code == 404


def test_endpoints_require_auth(client):
    assert client.post('/api/alarm-rules/sync', json={'account': 'x'}).status_code == 401
    assert client.get('/api/alarm-rules/syncs').status_code == 401
    assert client.get('/api/alarm-rules?account=x').status_code == 401


# ---------------------------------------------------------------------------
# 同步历史 status 过滤
# ---------------------------------------------------------------------------

def seed_syncs(app, specs):
    """直接播种不同 status 的同步行（不必真跑同步任务）。"""
    with app.app_context():
        for account, status in specs:
            db.session.add(AlarmRuleSync(account_en_name=account,
                                         provider='aliyun', status=status))
        db.session.commit()


def test_list_syncs_status_filter(app, client, admin_headers, aliyun_account):
    other = 'pytest-other-alarm-sync'
    seed_syncs(app, [(ACCT, 'success'), (ACCT, 'failed'),
                     (ACCT, 'pending'), (other, 'success')])

    url = '/api/alarm-rules/syncs'
    # 不传 status：纯增量，行为与现状一致
    all_rows = client.get(f'{url}?account={ACCT}',
                          headers=admin_headers).get_json()['data']
    assert all_rows['pagination']['total'] == 3

    # 空串等价于不传（不过滤）
    empty = client.get(f'{url}?account={ACCT}&status=',
                       headers=admin_headers).get_json()['data']
    assert empty['pagination']['total'] == 3

    # 单值过滤：只返回 success 行
    success = client.get(f'{url}?status=success',
                         headers=admin_headers).get_json()['data']
    assert success['pagination']['total'] == 2
    assert {row['status'] for row in success['items']} == {'success'}

    # 与 account 组合为 AND 交集
    combined = client.get(f'{url}?account={ACCT}&status=failed',
                          headers=admin_headers).get_json()['data']
    assert combined['pagination']['total'] == 1
    assert combined['items'][0]['account_en_name'] == ACCT
    assert combined['items'][0]['status'] == 'failed'

    # 非法非空值 → Pydantic 400 Validation_Error（英文 data.errors）
    bad = client.get(f'{url}?status=bogus', headers=admin_headers)
    assert bad.status_code == 400
    assert bad.get_json()['code'] == 'Validation_Error'
    assert bad.get_json()['data']['errors'][0]['field'] == 'status'


def test_sync_cid_error_fails_with_structured_error(
        app, client, admin_headers, aliyun_account, patched_cid):
    def boom():
        raise CIDBusinessError(
            'fake business failure', cloud='aliyun', module='CMS',
            method='fetch_alarm_rules', code='Fake.Code',
            request_id='fake-req-001', region_id=None)

    patched_cid['fetch'] = boom
    body = post_sync_with_retry(client, admin_headers, ACCT)
    sync = wait_sync(client, admin_headers, body['data']['id'])
    assert sync['status'] == 'failed'
    # region_id=None 字段跳过，其余字段顺序固定
    assert sync['error'] == (
        'CIDBusinessError: cloud=aliyun module=CMS method=fetch_alarm_rules '
        'code=Fake.Code request_id=fake-req-001: fake business failure'
    )
    with app.app_context():
        assert AlarmRule.query.filter_by(account_en_name=ACCT).count() == 0
