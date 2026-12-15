"""告警扫描模块（/api/scans、/api/scan-profiles、/api/alarm-ns-type-map）测试。

扫描是纯库内计算（不触 CID/云 API）：直接向临时 SQLite 播种资产/规则/关联
构造数据，经 API 走真实后台任务线程，断言 L4 判定语义：
INSTANCE 排除（SQL NOT EXISTS）、ALL 覆盖（Namespace↔类型映射 + 地域数组）、
TAG/GROUP 疑似覆盖、白名单通配、profile 过滤（类型/地域/前缀/标签子串/
状态/ID）、require_rule_enabled、scope 三模式、前置校验、统计口径。

create_app 会自动灌入 ns_type_map 种子（含 acs_ecs_dashboard→ACS::ECS::%），
ALL 覆盖用例直接依赖它。假数据一律一眼假占位。
"""
import json
import time

import pytest

from app import db
from app.dao.alarm_rule_dao import AlarmRuleDAO, AlarmRuleResourceDAO
from app.dao.cloud_account_dao import CloudAccountDAO
from app.models.alarm_rule import AlarmRuleSync
from app.models.alarm_scan import Scan
from app.models.cloud_resource import CloudResource, ResourceSync
from app.schemas.alarm_scan_schema import ScanScope
from app.services.alarm_scan_service import _like_pattern_to_fnmatch
from tests.conftest import login

ACCT = 'pytest-aliyun-scan'
ACCT_NOSYNC = 'pytest-aliyun-nosync'
PROVIDER = 'aliyun'
ECS = 'ACS::ECS::Instance'
OSS = 'ACS::OSS::Bucket'
NS_ECS = 'acs_ecs_dashboard'


# ---------------------------------------------------------------------------
# fixtures 与播种工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def accounts(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Scan', en_name=ACCT, ak='fake-ak-not-real',
            sk='fake-sk-not-real', cloud_provider=PROVIDER, allowed_roles=['admin'])
        CloudAccountDAO.create_account(
            cn_name='Pytest Scan NoSync', en_name=ACCT_NOSYNC, ak='fake-ak-not-real',
            sk='fake-sk-not-real', cloud_provider=PROVIDER, allowed_roles=['admin'])
        # ACCT：资产 + 规则同步基线齐备；ACCT_NOSYNC：两者皆无
        db.session.add_all([
            ResourceSync(account_en_name=ACCT, provider=PROVIDER, status='success',
                         expected_total=0, fetched_total=0),
            AlarmRuleSync(account_en_name=ACCT, provider=PROVIDER, status='success'),
        ])
        db.session.commit()
    return ACCT


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper_scan', role='oper')
    return {'Authorization': f'Bearer {login(client, creds["username"], creds["password"])}'}


def seed_resources(app, specs):
    with app.app_context():
        for s in specs:
            db.session.add(CloudResource(
                account_en_name=s.get('account', ACCT), provider=PROVIDER,
                resource_id=s['resource_id'],
                resource_name=s.get('resource_name', f'fake-name-{s["resource_id"]}'),
                resource_type=s.get('resource_type', ECS),
                region=s.get('region', 'cn-hangzhou'),
                status_native=s.get('status_native'),
                tags_json=json.dumps(s.get('tags', []), ensure_ascii=False),
                raw_json='{}',
                status=s.get('status', 'active'),
            ))
        db.session.commit()


def make_rule(alarm_id, *, namespace=NS_ECS, enabled=True):
    return {'alarm_id': alarm_id, 'alarm_name': f'fake-{alarm_id}',
            'namespace': namespace, 'product_category': 'ecs',
            'enabled': enabled, 'rule_type_raw': None, 'regions': [],
            'raw': {'RuleId': alarm_id}}


def make_assoc(alarm_id, resource_id, scope, *, namespace=NS_ECS,
               policy_regions=None, tag_key=None, tag_value=None,
               instance_group_id=None):
    return {'alarm_id': alarm_id, 'resource_id': resource_id, 'scope': scope,
            'namespace': namespace, 'tag_key': tag_key, 'tag_value': tag_value,
            'instance_group_id': instance_group_id, 'object_region': None,
            'policy_regions': policy_regions, 'raw': None}


def seed_rules(app, rules, assocs):
    with app.app_context():
        AlarmRuleDAO.replace_account_rules(ACCT, PROVIDER, 0, rules)
        AlarmRuleResourceDAO.replace_account_associations(ACCT, PROVIDER, 0, assocs)
        db.session.commit()


def run_scan(client, headers, account=ACCT, profile_id=None, scope=None,
             expect=202, timeout=15.0):
    body = {'account': account}
    if profile_id is not None:
        body['profile_id'] = profile_id
    if scope is not None:
        body['scope'] = scope
    # 上一任务线程"状态已终态但登记未释放"的窗口期会 409，短重试消除闪断
    retry_deadline = time.monotonic() + 3.0
    while True:
        resp = client.post('/api/scans', json=body, headers=headers)
        if resp.status_code == 409 and expect == 202 and time.monotonic() < retry_deadline:
            time.sleep(0.05)
            continue
        break
    assert resp.status_code == expect, resp.get_json()
    if expect != 202:
        return resp.get_json()
    scan_id = resp.get_json()['data']['id']
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f'/api/scans/{scan_id}', headers=headers).get_json()['data']
        if data['status'] in ('success', 'failed'):
            return data
        time.sleep(0.05)
    pytest.fail(f'scan #{scan_id} did not finish within {timeout}s')


def create_profile(client, headers, config, name='p-test', account=ACCT,
                   is_active=True):
    resp = client.post('/api/scan-profiles', json={
        'name': name, 'provider': PROVIDER, 'account_en_name': account,
        'config': config, 'is_active': is_active}, headers=headers)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()['data']['id']


def get_findings(client, headers, scan_id, **params):
    qs = '&'.join(f'{k}={v}' for k, v in params.items())
    url = f'/api/scans/{scan_id}/findings' + (f'?{qs}' if qs else '')
    return client.get(url, headers=headers).get_json()['data']


# ---------------------------------------------------------------------------
# L4 判定语义
# ---------------------------------------------------------------------------

def test_uncovered_and_instance_covered(app, client, admin_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}, {'resource_id': 'i-fake2'},
                         {'resource_id': 'i-fake3'}])
    seed_rules(app, [make_rule('rule-1')],
               [make_assoc('rule-1', 'i-fake1', 'INSTANCE')])

    scan = run_scan(client, admin_headers)
    assert scan['status'] == 'success'
    stats = scan['stats']
    assert stats['total_filtered'] == 3
    assert stats['covered_instance'] == 1
    assert stats['uncovered'] == 2
    assert stats['covered_all'] == 0 and stats['suspected_covered'] == 0
    assert stats['uncovered_by_type'] == {ECS: 2}

    findings = get_findings(client, admin_headers, scan['id'])
    ids = sorted(f['resource_id'] for f in findings['items'])
    assert ids == ['i-fake2', 'i-fake3']
    assert all(f['finding_type'] == 'UNCOVERED' for f in findings['items'])


def test_all_scope_covers_mapped_type_only(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-fake1'}, {'resource_id': 'i-fake2'},
        {'resource_id': 'oss-fake1', 'resource_type': OSS}])
    seed_rules(app, [make_rule('rule-all')],
               [make_assoc('rule-all', None, 'ALL')])   # 种子映射 acs_ecs_dashboard→ACS::ECS::%

    scan = run_scan(client, admin_headers)
    stats = scan['stats']
    assert stats['covered_all'] == 2            # 两台 ECS 被 ALL 覆盖
    assert stats['uncovered'] == 1              # OSS 无对应 namespace 映射
    findings = get_findings(client, admin_headers, scan['id'])
    assert findings['items'][0]['resource_id'] == 'oss-fake1'


def test_all_scope_unknown_namespace_is_conservative(app, client, admin_headers, accounts):
    """映射缺失 → 保守判 UNCOVERED（宁多报不漏报）。"""
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [make_rule('rule-x', namespace='acs_totally_unknown')],
               [make_assoc('rule-x', None, 'ALL', namespace='acs_totally_unknown')])

    scan = run_scan(client, admin_headers)
    assert scan['stats']['uncovered'] == 1
    assert scan['stats']['covered_all'] == 0


def test_all_scope_policy_region_restriction(app, client, admin_headers, accounts):
    """腾讯式 policy_regions：ALL 只覆盖数组内地域（阿里行也可带，语义通用）。"""
    seed_resources(app, [
        {'resource_id': 'i-hz', 'region': 'cn-hangzhou'},
        {'resource_id': 'i-bj', 'region': 'cn-beijing'}])
    seed_rules(app, [make_rule('rule-bj')],
               [make_assoc('rule-bj', None, 'ALL', policy_regions=['cn-beijing'])])

    scan = run_scan(client, admin_headers)
    assert scan['stats']['covered_all'] == 1
    findings = get_findings(client, admin_headers, scan['id'])
    assert findings['items'][0]['resource_id'] == 'i-hz'


def test_tag_group_scope_suspected(app, client, admin_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [make_rule('rule-tag')],
               [make_assoc('rule-tag', None, 'TAG', tag_key='env', tag_value='prod')])

    scan = run_scan(client, admin_headers)
    assert scan['stats']['suspected_covered'] == 1
    assert scan['stats']['uncovered'] == 0
    findings = get_findings(client, admin_headers, scan['id'],
                            finding_type='SUSPECTED_COVERED')
    f = findings['items'][0]
    assert f['suspect_reason'] == [{'alarm_id': 'rule-tag', 'scope': 'TAG',
                                    'tag_key': 'env', 'tag_value': 'prod',
                                    'instance_group_id': None}]


def test_parse_error_rows_do_not_cover_and_warn(app, client, admin_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [make_rule('rule-bad')],
               [make_assoc('rule-bad', None, 'PARSE_ERROR')])

    scan = run_scan(client, admin_headers)
    assert scan['stats']['uncovered'] == 1
    assert scan['stats']['parse_error_rows'] == 1
    assert 'PARSE_ERROR' in scan['warning']


def test_whitelist_exact_and_wildcard(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-exact'},
        {'resource_id': 'ark-auto-fake-001'},
        {'resource_id': 'ark-auto-fake-002'},
        {'resource_id': 'i-other'}])
    seed_rules(app, [], [])
    pid = create_profile(client, admin_headers,
                         {'resource_ids_treated_as_monitored': ['i-exact', 'ark-auto-*']},
                         name='p-whitelist')

    scan = run_scan(client, admin_headers, profile_id=pid)
    assert scan['profile_id'] == pid
    assert scan['stats']['whitelisted'] == 3
    assert scan['stats']['uncovered'] == 1
    findings = get_findings(client, admin_headers, scan['id'])
    assert findings['items'][0]['resource_id'] == 'i-other'


def test_profile_filters_combined(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-keep'},                                        # 唯一应留下的
        {'resource_id': 'oss-1', 'resource_type': OSS},                   # 类型黑名单
        {'resource_id': 'i-bj', 'region': 'cn-beijing'},                  # 地域排除
        {'resource_id': 'i-tmp', 'resource_name': 'tmp-worker-01'},       # 名称前缀
        {'resource_id': 'i-proc', 'status_native': 'Processing'},         # 状态排除
        {'resource_id': 'i-vke', 'tags': [{'key': 'volc:vke:cluster-id',
                                           'value': 'c-fake'}]},          # 标签子串
        {'resource_id': 'i-blocked'},                                     # ID 排除
        {'resource_id': 'i-gone', 'status': 'gone'},                      # gone 不扫
    ])
    seed_rules(app, [], [])
    pid = create_profile(client, admin_headers, {
        'resource_type_mode': 'exclude',
        'resource_types': [OSS],
        'regions_excluded': ['cn-beijing'],
        'name_prefixes_excluded': ['tmp-'],
        'status_excluded': ['Processing'],
        'tag_substrings_excluded': ['vke:cluster-id'],
        'resource_ids_excluded': ['i-blocked'],
    }, name='p-filters')

    scan = run_scan(client, admin_headers, profile_id=pid)
    assert scan['stats']['total_filtered'] == 1
    assert scan['stats']['uncovered'] == 1
    findings = get_findings(client, admin_headers, scan['id'])
    assert findings['items'][0]['resource_id'] == 'i-keep'


def test_global_rule_types_always_excluded(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'rds-1', 'resource_type': 'ACS::RDS::DBInstance'},
        {'resource_id': 'i-1'}])
    seed_rules(app, [], [])
    pid = create_profile(client, admin_headers,
                         {'types_covered_by_global_rules': ['ACS::RDS::DBInstance']},
                         name='p-global')

    scan = run_scan(client, admin_headers, profile_id=pid)
    assert scan['stats']['total_filtered'] == 1
    assert scan['stats']['uncovered'] == 1


def test_require_rule_enabled_toggle(app, client, admin_headers, accounts):
    """老脚本默认：禁用规则关联也算已配置；开关打开后只认启用规则。"""
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [make_rule('rule-off', enabled=False)],
               [make_assoc('rule-off', 'i-fake1', 'INSTANCE')])

    scan_default = run_scan(client, admin_headers)
    assert scan_default['stats']['covered_instance'] == 1
    assert scan_default['stats']['uncovered'] == 0

    pid = create_profile(client, admin_headers, {'require_rule_enabled': True},
                         name='p-strict')
    scan_strict = run_scan(client, admin_headers, profile_id=pid)
    assert scan_strict['stats']['covered_instance'] == 0
    assert scan_strict['stats']['uncovered'] == 1


def test_scope_selected_and_filtered(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-a'}, {'resource_id': 'i-b'},
        {'resource_id': 'oss-c', 'resource_type': OSS}])
    seed_rules(app, [], [])

    scan = run_scan(client, admin_headers, scope={
        'mode': 'selected', 'resource_ids': ['i-a', 'i-b'],
        'excluded_resource_ids': ['i-b']})
    assert scan['stats']['total_filtered'] == 1
    findings = get_findings(client, admin_headers, scan['id'])
    assert findings['items'][0]['resource_id'] == 'i-a'

    scan2 = run_scan(client, admin_headers, scope={
        'mode': 'filtered', 'resource_types': [OSS]})
    assert scan2['stats']['total_filtered'] == 1
    findings2 = get_findings(client, admin_headers, scan2['id'])
    assert findings2['items'][0]['resource_id'] == 'oss-c'


def test_scope_selected_requires_ids(client, admin_headers, accounts):
    body = run_scan(client, admin_headers, scope={'mode': 'selected'}, expect=400)
    assert body['code'] in ('Validation_Error',)


def test_scope_filtered_applies_excluded_resource_ids(app, client, admin_headers, accounts):
    """filtered 是「跨页全选」载体，例外项必须从其筛出集合中扣减。"""
    seed_resources(app, [
        {'resource_id': 'i-a'}, {'resource_id': 'i-b'}, {'resource_id': 'i-c'},
        {'resource_id': 'oss-d', 'resource_type': OSS}])
    seed_rules(app, [], [])

    scan = run_scan(client, admin_headers, scope={
        'mode': 'filtered', 'resource_types': [ECS],
        'excluded_resource_ids': ['i-b']})
    assert scan['stats']['total_filtered'] == 2
    findings = get_findings(client, admin_headers, scan['id'])
    assert {f['resource_id'] for f in findings['items']} == {'i-a', 'i-c'}

    # 例外 id 不在 filtered 集合内：候选数不变
    scan2 = run_scan(client, admin_headers, scope={
        'mode': 'filtered', 'resource_types': [ECS],
        'excluded_resource_ids': ['oss-d']})
    assert scan2['stats']['total_filtered'] == 3


def test_scope_mode_field_combination_rejected(client, admin_headers, accounts):
    """模式×字段组合非法 → 400，错误信息指明 scope 字段。"""
    cases = [
        {'mode': 'all', 'excluded_resource_ids': ['i-a']},
        {'mode': 'all', 'keyword': 'web'},
        {'mode': 'filtered', 'resource_types': [ECS], 'resource_ids': ['i-a']},
        {'mode': 'selected', 'resource_ids': ['i-a'], 'keyword': 'web'},
    ]
    for scope in cases:
        body = run_scan(client, admin_headers, scope=scope, expect=400)
        assert body['code'] == 'Validation_Error', scope
        assert any('scope' in err['message'] for err in body['data']['errors']), scope


def test_scope_empty_values_are_not_provided(app, client, admin_headers, accounts):
    """空值不算携带：all 带空例外列表、filtered 带空条件都仍合法。"""
    seed_resources(app, [{'resource_id': 'i-a'}, {'resource_id': 'i-b'}])
    seed_rules(app, [], [])

    scan = run_scan(client, admin_headers, scope={
        'mode': 'all', 'excluded_resource_ids': []})
    assert scan['stats']['total_filtered'] == 2
    scan2 = run_scan(client, admin_headers, scope={
        'mode': 'filtered', 'resource_types': [], 'keyword': None})
    assert scan2['stats']['total_filtered'] == 2


def test_scan_scope_legacy_shapes_deserialize():
    """库内既有 scope_json 反序列化回归：裸形态与空值形态不得报错。"""
    assert ScanScope(**{'mode': 'all'}).mode == 'all'
    filtered = ScanScope(**{'mode': 'filtered', 'resource_types': ['x'],
                            'regions': [], 'keyword': None})
    assert filtered.resource_types == ['x']
    assert filtered.regions == []
    selected = ScanScope(**{'mode': 'selected', 'resource_ids': ['i-a'],
                            'excluded_resource_ids': []})
    assert selected.resource_ids == ['i-a']


def test_findings_filters(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-hz', 'region': 'cn-hangzhou'},
        {'resource_id': 'oss-bj', 'resource_type': OSS, 'region': 'cn-beijing'}])
    seed_rules(app, [], [])
    scan = run_scan(client, admin_headers)

    by_type = get_findings(client, admin_headers, scan['id'], resource_type=OSS)
    assert by_type['pagination']['total'] == 1
    by_region = get_findings(client, admin_headers, scan['id'], region='cn-hangzhou')
    assert by_region['pagination']['total'] == 1
    by_keyword = get_findings(client, admin_headers, scan['id'], keyword='oss-')
    assert by_keyword['pagination']['total'] == 1


# ---------------------------------------------------------------------------
# 前置校验 / 权限 / 去重
# ---------------------------------------------------------------------------

def test_scan_preflight_requires_syncs(app, client, admin_headers, accounts):
    body = run_scan(client, admin_headers, account=ACCT_NOSYNC, expect=400)
    assert body['code'] == 'Validation_Error'
    assert 'resources/sync' in body['message']


def test_scan_unknown_account_404(client, admin_headers, accounts):
    run_scan(client, admin_headers, account='no-such-account', expect=404)


def test_scan_requires_oper_role(client, user_headers, accounts):
    resp = client.post('/api/scans', json={'account': ACCT}, headers=user_headers)
    assert resp.status_code == 403


def test_scan_allows_oper_role(app, client, oper_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [], [])
    scan = run_scan(client, oper_headers)
    assert scan['status'] == 'success'


def test_profile_id_of_other_account_rejected(app, client, admin_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}])
    seed_rules(app, [], [])
    pid = create_profile(client, admin_headers, {}, name='p-other', account=ACCT_NOSYNC)
    body = run_scan(client, admin_headers, profile_id=pid, expect=400)
    assert body['code'] == 'Validation_Error'


def test_endpoints_require_auth(client):
    assert client.post('/api/scans', json={'account': 'x'}).status_code == 401
    assert client.get('/api/scans').status_code == 401
    assert client.get('/api/scan-profiles').status_code == 401
    assert client.get('/api/alarm-ns-type-map').status_code == 401


# ---------------------------------------------------------------------------
# profile / ns_type_map 管理接口
# ---------------------------------------------------------------------------

def test_profile_crud(app, client, admin_headers, user_headers, accounts):
    # create
    resp = client.post('/api/scan-profiles', json={
        'name': 'p-crud', 'provider': PROVIDER, 'account_en_name': ACCT,
        'config': {'regions_excluded': ['cn-beijing']}}, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    pid = resp.get_json()['data']['id']
    assert resp.get_json()['data']['config']['regions_excluded'] == ['cn-beijing']
    # 默认值补齐
    assert resp.get_json()['data']['config']['resource_type_mode'] == 'exclude'

    # duplicate name + scope → 409
    dup = client.post('/api/scan-profiles', json={
        'name': 'p-crud', 'provider': PROVIDER, 'account_en_name': ACCT},
        headers=admin_headers)
    assert dup.status_code == 409

    # provider 与账号实际不符 → 400
    mismatch = client.post('/api/scan-profiles', json={
        'name': 'p-bad', 'provider': 'huaweicloud', 'account_en_name': ACCT},
        headers=admin_headers)
    assert mismatch.status_code == 400

    # list
    listing = client.get(f'/api/scan-profiles?account={ACCT}', headers=admin_headers).get_json()
    assert listing['data']['pagination']['total'] == 1

    # update
    upd = client.put(f'/api/scan-profiles/{pid}', json={
        'config': {'require_rule_enabled': True}, 'is_active': False},
        headers=admin_headers)
    assert upd.status_code == 200
    assert upd.get_json()['data']['config']['require_rule_enabled'] is True
    assert upd.get_json()['data']['is_active'] is False

    # 非 admin 不可写
    assert client.post('/api/scan-profiles', json={
        'name': 'p-x', 'provider': PROVIDER}, headers=user_headers).status_code == 403

    # delete
    assert client.delete(f'/api/scan-profiles/{pid}',
                         headers=admin_headers).status_code == 200
    assert client.delete(f'/api/scan-profiles/{pid}',
                         headers=admin_headers).status_code == 404


def test_profile_auto_resolution_order(app, client, admin_headers, accounts):
    """未显式传 profile_id：账号级 active 优先于云级默认。"""
    seed_resources(app, [{'resource_id': 'i-bj', 'region': 'cn-beijing'}])
    seed_rules(app, [], [])
    create_profile(client, admin_headers, {'regions_excluded': ['cn-beijing']},
                   name='cloud-default', account=None)
    # account=None 时 provider 校验跳过账号匹配 —— 云级默认
    pid_account = create_profile(client, admin_headers, {}, name='account-level')

    scan = run_scan(client, admin_headers)
    assert scan['profile_id'] == pid_account      # 账号级胜出（空配置，不过滤）
    assert scan['stats']['total_filtered'] == 1


# ---------------------------------------------------------------------------
# profile 生效解析端点（GET /api/scan-profiles/resolve）
# ---------------------------------------------------------------------------

def get_resolved(client, headers, account=ACCT):
    url = '/api/scan-profiles/resolve'
    if account is not None:
        url += f'?account={account}'
    return client.get(url, headers=headers)


def test_resolve_profile_provider_default(client, admin_headers, accounts):
    """只有云级默认 active：source=provider_default，resolved 无归属账号。"""
    pid = create_profile(client, admin_headers, {'regions_excluded': ['cn-beijing']},
                         name='cloud-default', account=None)
    data = get_resolved(client, admin_headers).get_json()['data']
    assert data['account_en_name'] == ACCT
    assert data['provider'] == PROVIDER
    assert data['source'] == 'provider_default'
    assert data['resolved']['id'] == pid
    assert data['resolved']['account_en_name'] is None


def test_resolve_profile_account_wins_over_default(client, admin_headers, accounts):
    """账号级 active + 云级默认并存：账号级优先。"""
    create_profile(client, admin_headers, {}, name='cloud-default', account=None)
    pid_account = create_profile(client, admin_headers, {}, name='account-level')
    data = get_resolved(client, admin_headers).get_json()['data']
    assert data['source'] == 'account'
    assert data['resolved']['id'] == pid_account
    assert data['resolved']['account_en_name'] == ACCT


def test_resolve_profile_skips_inactive_account_level(client, admin_headers, accounts):
    """账号级存在但 is_active=false：回落到云级默认。"""
    create_profile(client, admin_headers, {}, name='account-off', is_active=False)
    pid_default = create_profile(client, admin_headers, {}, name='cloud-default',
                                 account=None)
    data = get_resolved(client, admin_headers).get_json()['data']
    assert data['source'] == 'provider_default'
    assert data['resolved']['id'] == pid_default


def test_resolve_profile_empty(client, admin_headers, accounts):
    """两层都无配置：resolved=null，source=none。"""
    data = get_resolved(client, admin_headers).get_json()['data']
    assert data['resolved'] is None
    assert data['source'] == 'none'


def test_resolve_profile_unknown_account_404(client, admin_headers, accounts):
    resp = get_resolved(client, admin_headers, account='pytest-no-such-account')
    assert resp.status_code == 404
    assert resp.get_json()['code'] == 'Resource_Not_Found'


def test_resolve_profile_requires_account_param(client, admin_headers, accounts):
    assert get_resolved(client, admin_headers, account=None).status_code == 400
    assert client.get('/api/scan-profiles/resolve?account=',
                      headers=admin_headers).status_code == 400


def test_resolve_profile_picks_earliest_account_level(client, admin_headers, accounts):
    """多个账号级 active：按 id 取最早（对齐 ScanProfileDAO.resolve）。"""
    pid_earliest = create_profile(client, admin_headers, {}, name='account-first')
    create_profile(client, admin_headers, {}, name='account-second')
    data = get_resolved(client, admin_headers).get_json()['data']
    assert data['source'] == 'account'
    assert data['resolved']['id'] == pid_earliest


def test_resolve_profile_auth_and_role(client, admin_headers, user_headers, accounts):
    """无 token 401；普通 user 只读 200。"""
    assert client.get('/api/scan-profiles/resolve?account=' + ACCT).status_code == 401
    assert get_resolved(client, user_headers).status_code == 200


def test_ns_type_map_seed_and_crud(client, admin_headers, user_headers, accounts):
    listing = client.get('/api/alarm-ns-type-map?provider=aliyun',
                         headers=admin_headers).get_json()
    namespaces = {m['namespace'] for m in listing['data']['items']}
    assert 'acs_ecs_dashboard' in namespaces       # 启动种子已灌入

    resp = client.post('/api/alarm-ns-type-map', json={
        'provider': PROVIDER, 'namespace': 'acs_fake_service',
        'resource_type_pattern': 'ACS::Fake::%', 'note': 'pytest'},
        headers=admin_headers)
    assert resp.status_code == 201
    mid = resp.get_json()['data']['id']

    dup = client.post('/api/alarm-ns-type-map', json={
        'provider': PROVIDER, 'namespace': 'acs_fake_service',
        'resource_type_pattern': 'ACS::Fake::%'}, headers=admin_headers)
    assert dup.status_code == 409

    upd = client.put(f'/api/alarm-ns-type-map/{mid}',
                     json={'resource_type_pattern': 'ACS::Fake::Instance'},
                     headers=admin_headers)
    assert upd.status_code == 200
    assert upd.get_json()['data']['resource_type_pattern'] == 'ACS::Fake::Instance'

    assert client.post('/api/alarm-ns-type-map', json={
        'provider': PROVIDER, 'namespace': 'x',
        'resource_type_pattern': 'y'}, headers=user_headers).status_code == 403

    assert client.delete(f'/api/alarm-ns-type-map/{mid}',
                         headers=admin_headers).status_code == 200


def test_seed_idempotent_no_overwrite(app, client, admin_headers, accounts):
    """重复灌种不重复插入、不覆盖用户改动（seed_missing 幂等语义）。"""
    from app.services.alarm_scan_service import AlarmScanService
    before = client.get('/api/alarm-ns-type-map', headers=admin_headers).get_json()
    n_before = len(before['data']['items'])
    with app.app_context():
        added = AlarmScanService.seed_ns_type_map(app)
    assert added == 0
    after = client.get('/api/alarm-ns-type-map', headers=admin_headers).get_json()
    assert len(after['data']['items']) == n_before


# ---------------------------------------------------------------------------
# Excel 导出
# ---------------------------------------------------------------------------

def _load_export(resp):
    from io import BytesIO
    from openpyxl import load_workbook
    return load_workbook(BytesIO(resp.data))


def test_export_excel_full(app, client, admin_headers, accounts):
    seed_resources(app, [
        {'resource_id': 'i-fake1'},
        {'resource_id': 'oss-1', 'resource_type': OSS}])
    seed_rules(app, [make_rule('rule-tag')],
               [make_assoc('rule-tag', None, 'TAG', tag_key='env', tag_value='prod')])
    scan = run_scan(client, admin_headers)

    resp = client.get(f'/api/scans/{scan["id"]}/export', headers=admin_headers)
    assert resp.status_code == 200
    assert 'spreadsheetml' in resp.content_type
    assert 'attachment' in resp.headers['Content-Disposition']
    assert 'xlsx' in resp.headers['Content-Disposition']

    wb = _load_export(resp)
    assert wb.sheetnames == ['未配告警资源', '扫描统计']
    rows = list(wb['未配告警资源'].iter_rows(values_only=True))
    assert rows[0] == ('判定', '资源ID', '资源名称', '资源类型', '地域', '疑似覆盖原因')
    data = {r[1]: r for r in rows[1:]}
    assert set(data) == {'i-fake1', 'oss-1'}
    # TAG 命中 ECS（种子映射）→ 疑似已覆盖；OSS 无映射 → 未配置
    assert data['i-fake1'][0] == '疑似已覆盖(TAG/GROUP)'
    assert 'TAG:rule-tag' in data['i-fake1'][5]
    assert 'tag env=prod' in data['i-fake1'][5]
    assert data['oss-1'][0] == '未配置告警规则'
    assert not data['oss-1'][5]      # openpyxl 把空串单元格读回为 None

    stats_rows = dict((r[0], r[1]) for r in wb['扫描统计'].iter_rows(values_only=True))
    assert stats_rows['total_filtered'] == 2
    assert stats_rows['uncovered'] == 1
    assert stats_rows['suspected_covered'] == 1
    assert stats_rows['scan_id'] == scan['id']


def test_export_with_finding_type_filter(app, client, admin_headers, accounts):
    seed_resources(app, [{'resource_id': 'i-fake1'}, {'resource_id': 'i-fake2'}])
    seed_rules(app, [make_rule('rule-1')],
               [make_assoc('rule-1', 'i-fake1', 'INSTANCE')])
    scan = run_scan(client, admin_headers)

    resp = client.get(f'/api/scans/{scan["id"]}/export?finding_type=UNCOVERED',
                      headers=admin_headers)
    rows = list(_load_export(resp)['未配告警资源'].iter_rows(values_only=True))
    assert [r[1] for r in rows[1:]] == ['i-fake2']

    bad = client.get(f'/api/scans/{scan["id"]}/export?finding_type=BOGUS',
                     headers=admin_headers)
    assert bad.status_code == 400


def test_export_unfinished_scan_conflict(app, client, admin_headers, accounts):
    from app.dao.alarm_scan_dao import ScanDAO
    with app.app_context():
        scan = ScanDAO.create(ACCT, PROVIDER, resource_sync_id=1, alarm_sync_id=1,
                              profile_id=None, scope={'mode': 'all'}, created_by=None)
        scan.status = 'running'
        db.session.commit()
        scan_id = scan.id
    resp = client.get(f'/api/scans/{scan_id}/export', headers=admin_headers)
    assert resp.status_code == 409


def test_export_unknown_scan_404(client, admin_headers, accounts):
    assert client.get('/api/scans/999999/export', headers=admin_headers).status_code == 404


def test_export_requires_auth(client, accounts):
    assert client.get('/api/scans/1/export').status_code == 401


# ---------------------------------------------------------------------------
# 扫描历史 status 过滤
# ---------------------------------------------------------------------------

def seed_scans(app, specs):
    """直接播种不同 status 的扫描任务行（不必真跑扫描）。"""
    with app.app_context():
        for account, status in specs:
            db.session.add(Scan(account_en_name=account, provider=PROVIDER,
                                resource_sync_id=1, alarm_sync_id=1,
                                scope_json='{"mode": "all"}', status=status))
        db.session.commit()


def test_list_scans_status_filter(app, client, admin_headers, accounts):
    other = 'pytest-other-scan-history'
    seed_scans(app, [(ACCT, 'success'), (ACCT, 'failed'),
                     (ACCT, 'running'), (other, 'success')])

    url = '/api/scans'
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


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------

def test_like_pattern_to_fnmatch():
    assert _like_pattern_to_fnmatch('ACS::ECS::%') == 'ACS::ECS::*'
    assert _like_pattern_to_fnmatch('ecs.cloud_') == 'ecs.cloud?'
    assert _like_pattern_to_fnmatch('qcs::cvm::instance') == 'qcs::cvm::instance'


def test_evaluate_ignores_global_dimension_rows():
    """GLOBAL_DIMENSION（火山全局规则）行即使带 namespace 也不参与覆盖判定。"""
    from app.services.alarm_scan_service import AlarmScanService
    candidates = [
        {'resource_id': 'i-g1', 'resource_name': None, 'resource_type': ECS,
         'region': 'cn-beijing'},
        {'resource_id': 'i-g2', 'resource_name': None, 'resource_type': ECS,
         'region': 'cn-beijing'},
    ]
    global_row = {'alarm_id': 'a-global', 'scope': 'GLOBAL_DIMENSION',
                  'namespace': NS_ECS, 'policy_regions': None,
                  'tag_key': None, 'tag_value': None, 'instance_group_id': None}
    ns_map = [(NS_ECS, 'ACS::ECS::%')]

    out = AlarmScanService._evaluate_candidates(candidates, [global_row], ns_map, {})
    assert out['covered_all'] == 0
    assert out['suspected'] == []
    assert sorted(f['resource_id'] for f in out['uncovered']) == ['i-g1', 'i-g2']

    # 混入 TAG 行时仍按 TAG 判疑似覆盖，GLOBAL_DIMENSION 不吞掉/误判
    tag_row = {'alarm_id': 'a-tag', 'scope': 'TAG', 'namespace': NS_ECS,
               'policy_regions': None, 'tag_key': 'env', 'tag_value': 'prod',
               'instance_group_id': None}
    out2 = AlarmScanService._evaluate_candidates(
        candidates, [global_row, tag_row], ns_map, {})
    assert out2['covered_all'] == 0
    assert out2['uncovered'] == []
    assert len(out2['suspected']) == 2


def test_evaluate_whitelist_precedes_all_coverage():
    """判定顺序：白名单 → ALL → TAG/GROUP → UNCOVERED（白名单优先，统计确定）。"""
    from app.services.alarm_scan_service import AlarmScanService
    candidates = [
        {'resource_id': 'i-w', 'resource_name': None, 'resource_type': ECS,
         'region': 'cn-hangzhou'},
        {'resource_id': 'i-n', 'resource_name': None, 'resource_type': ECS,
         'region': 'cn-hangzhou'},
    ]
    rules = [{'alarm_id': 'a1', 'scope': 'ALL', 'namespace': NS_ECS,
              'policy_regions': None, 'tag_key': None, 'tag_value': None,
              'instance_group_id': None}]
    ns_map = [(NS_ECS, 'ACS::ECS::%')]
    out = AlarmScanService._evaluate_candidates(
        candidates, rules, ns_map,
        {'resource_ids_treated_as_monitored': ['i-w']})
    assert out['whitelisted'] == 1
    assert out['covered_all'] == 1
    assert out['uncovered'] == []
