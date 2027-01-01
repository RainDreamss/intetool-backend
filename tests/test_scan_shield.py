"""扫描屏蔽（/api/scan-shields + findings disposition）测试。

覆盖处置闭环：创建校验/UPSERT 复活、更新（显式 null 转永久）、软删幂等、
到期派生、资源释放自动失效、findings 三态派生与默认隐藏、扫描详情三桶计数、
权限与审计。假数据一律一眼假占位。
"""
from datetime import timedelta

import pytest

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.models.alarm_scan import (Scan, ScanFinding, ScanShield,
                                   _utcnow)
from app.models.cloud_resource import CloudResource
from app.services.alarm_scan_service import ScanShieldService
from tests.conftest import login

ACCT = 'pytest-aliyun-shield'
PROVIDER = 'aliyun'
ECS = 'ACS::ECS::Instance'
RID = 'i-pytestfake0001'
UNKNOWN_ACCT = 'pytest-no-such-account'

FUTURE = '2099-01-01T00:00:00+00:00'
PAST = '2000-01-01T00:00:00+00:00'


# ---------------------------------------------------------------------------
# fixtures 与播种工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def accounts(app):
    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='Pytest Shield', en_name=ACCT, ak='fake-ak-not-real',
            sk='fake-sk-not-real', cloud_provider=PROVIDER,
            allowed_roles=['admin'])
        db.session.add(CloudResource(
            account_en_name=ACCT, provider=PROVIDER, resource_id=RID,
            resource_name='pytest-fake-resource-0001', resource_type=ECS,
            region='cn-hangzhou', raw_json='{}', status='active'))
        db.session.commit()
    return ACCT


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper_shield', role='oper')
    return {'Authorization': f'Bearer {login(client, creds["username"], creds["password"])}'}


def seed_resource(app, resource_id, *, status='active', account=ACCT):
    with app.app_context():
        db.session.add(CloudResource(
            account_en_name=account, provider=PROVIDER,
            resource_id=resource_id,
            resource_name=f'pytest-fake-{resource_id}',
            resource_type=ECS, region='cn-hangzhou',
            raw_json='{}', status=status))
        db.session.commit()


def seed_shield(app, resource_id, *, account=ACCT, status='active',
                expires_at=None, reason='pytest fake reason',
                resource_name=None, created_by=42):
    with app.app_context():
        shield = ScanShield(
            account_en_name=account, resource_id=resource_id,
            resource_name=resource_name or f'pytest-fake-{resource_id}',
            reason=reason, expires_at=expires_at, status=status,
            created_by=created_by)
        db.session.add(shield)
        db.session.commit()
        return shield.id


def seed_scan_with_findings(app, resource_ids, *, account=ACCT):
    """直接播种扫描行 + finding 行（不跑后台管线，只测读取侧派生态）。"""
    with app.app_context():
        scan = Scan(
            account_en_name=account, provider=PROVIDER,
            resource_sync_id=1, alarm_sync_id=1,
            scope_json='{"mode": "all"}', status='success')
        db.session.add(scan)
        db.session.flush()
        for rid in resource_ids:
            db.session.add(ScanFinding(
                scan_id=scan.id, resource_id=rid,
                resource_name=f'pytest-fake-{rid}',
                resource_type=ECS, region='cn-hangzhou',
                finding_type='UNCOVERED'))
        db.session.commit()
        return scan.id


def get_shield(app, shield_id):
    with app.app_context():
        return db.session.get(ScanShield, shield_id)


def create_shield(client, headers, **overrides):
    body = {
        'account_en_name': ACCT,
        'resource_id': RID,
        'reason': 'pytest fake exemption',
        'expires_at': FUTURE,
    }
    body.update(overrides)
    return client.post('/api/scan-shields', json=body, headers=headers)


# ---------------------------------------------------------------------------
# 创建校验
# ---------------------------------------------------------------------------

def test_create_success(client, admin_headers, accounts):
    resp = create_shield(client, admin_headers)
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()['data']
    assert data['id']
    assert data['account_en_name'] == ACCT
    assert data['resource_id'] == RID
    assert data['reason'] == 'pytest fake exemption'
    assert data['status'] == 'active'
    assert data['effective_status'] == 'active'
    assert data['expires_at'].endswith('+00:00')
    assert data['created_at'].endswith('+00:00')

    # 未显式提供名称 → 取当前资产名称快照
    assert data['resource_name'] == 'pytest-fake-resource-0001'


def test_create_past_expiry_rejected(client, admin_headers, accounts):
    resp = create_shield(client, admin_headers, expires_at=PAST)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'
    assert 'expires_at' in resp.get_json()['message']


def test_create_empty_reason_rejected(client, admin_headers, accounts):
    resp = create_shield(client, admin_headers, reason='')
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'


def test_create_unknown_resource_rejected(client, admin_headers, accounts):
    resp = create_shield(client, admin_headers, resource_id='i-not-exist-0001')
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'
    assert '资源不存在或已释放' in resp.get_json()['message']


def test_create_unknown_account_rejected(client, admin_headers, accounts):
    resp = create_shield(client, admin_headers, account_en_name=UNKNOWN_ACCT)
    assert resp.status_code == 404
    assert resp.get_json()['code'] == 'Resource_Not_Found'


# ---------------------------------------------------------------------------
# UPSERT 复活
# ---------------------------------------------------------------------------

def test_post_upsert_revives_revoked_row(client, admin_headers, accounts):
    created = create_shield(client, admin_headers)
    assert created.status_code == 201, created.get_json()
    shield_id = created.get_json()['data']['id']

    assert client.delete(f'/api/scan-shields/{shield_id}',
                         headers=admin_headers).status_code == 200
    revoked = get_shield(client.application, shield_id)
    assert revoked.status == 'revoked'

    revived = create_shield(
        client, admin_headers, reason='pytest fake revived',
        expires_at=None, resource_name='pytest-fake-override')
    assert revived.status_code == 201, revived.get_json()
    data = revived.get_json()['data']
    assert data['id'] == shield_id                  # 命中唯一键 → 复用行
    assert data['status'] == 'active'
    assert data['effective_status'] == 'active'
    assert data['expires_at'] is None               # 覆盖为永久
    assert data['reason'] == 'pytest fake revived'
    assert data['resource_name'] == 'pytest-fake-override'


# ---------------------------------------------------------------------------
# 更新语义
# ---------------------------------------------------------------------------

def test_put_explicit_null_makes_permanent(client, admin_headers, accounts):
    shield_id = create_shield(client, admin_headers).get_json()['data']['id']
    resp = client.put(f'/api/scan-shields/{shield_id}',
                      json={'expires_at': None}, headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['expires_at'] is None
    assert resp.get_json()['data']['effective_status'] == 'active'

    # 部分更新：只改 reason，其余保持
    resp = client.put(f'/api/scan-shields/{shield_id}',
                      json={'reason': 'pytest fake updated'},
                      headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['reason'] == 'pytest fake updated'
    assert resp.get_json()['data']['expires_at'] is None


def test_put_empty_payload_rejected(client, admin_headers, accounts):
    shield_id = create_shield(client, admin_headers).get_json()['data']['id']
    resp = client.put(f'/api/scan-shields/{shield_id}',
                      json={'unknown_field': 'ignored'}, headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'
    assert '至少提供一个要修改的字段' in resp.get_json()['message']


def test_put_revoked_row_rejected(client, admin_headers, accounts):
    shield_id = create_shield(client, admin_headers).get_json()['data']['id']
    assert client.delete(f'/api/scan-shields/{shield_id}',
                         headers=admin_headers).status_code == 200
    resp = client.put(f'/api/scan-shields/{shield_id}',
                      json={'reason': 'pytest fake nope'}, headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'
    assert '重新创建屏蔽' in resp.get_json()['message']


def test_put_unknown_shield_404(client, admin_headers, accounts):
    resp = client.put('/api/scan-shields/999999',
                      json={'reason': 'pytest fake nope'}, headers=admin_headers)
    assert resp.status_code == 404
    assert resp.get_json()['code'] == 'Resource_Not_Found'


# ---------------------------------------------------------------------------
# 软删
# ---------------------------------------------------------------------------

def test_delete_soft_revokes_and_is_idempotent(client, admin_headers, accounts):
    shield_id = create_shield(client, admin_headers).get_json()['data']['id']
    assert client.delete(f'/api/scan-shields/{shield_id}',
                         headers=admin_headers).status_code == 200

    row = get_shield(client.application, shield_id)
    assert row is not None                          # 行保留（软删）
    assert row.status == 'revoked'

    listed = client.get('/api/scan-shields?status=revoked',
                        headers=admin_headers).get_json()
    assert listed['data']['pagination']['total'] == 1
    assert listed['data']['items'][0]['effective_status'] == 'revoked'

    # 第二次 DELETE 幂等成功
    assert client.delete(f'/api/scan-shields/{shield_id}',
                         headers=admin_headers).status_code == 200


def test_delete_unknown_shield_404(client, admin_headers, accounts):
    assert client.delete('/api/scan-shields/999999',
                         headers=admin_headers).status_code == 404


# ---------------------------------------------------------------------------
# 到期派生
# ---------------------------------------------------------------------------

def test_expired_is_derived_not_persisted(app, client, admin_headers, accounts):
    shield_id = seed_shield(app, 'i-expired-fake-0001',
                            expires_at=_utcnow() - timedelta(hours=1))

    listing = client.get('/api/scan-shields', headers=admin_headers).get_json()
    item = listing['data']['items'][0]
    assert item['id'] == shield_id
    assert item['status'] == 'active'                # 库内仍是 active
    assert item['effective_status'] == 'expired'     # 派生态

    expired = client.get('/api/scan-shields?status=expired',
                         headers=admin_headers).get_json()
    assert [s['id'] for s in expired['data']['items']] == [shield_id]

    active = client.get('/api/scan-shields?status=active',
                        headers=admin_headers).get_json()
    assert active['data']['pagination']['total'] == 0

    # 续期后重新变为 shielded（active）
    resp = client.put(f'/api/scan-shields/{shield_id}',
                      json={'expires_at': FUTURE}, headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['effective_status'] == 'active'


# ---------------------------------------------------------------------------
# 资源释放自动失效
# ---------------------------------------------------------------------------

def test_release_orphan_shields(app, accounts):
    seed_resource(app, 'i-orphan-a')
    seed_resource(app, 'i-orphan-b')
    seed_shield(app, 'i-orphan-a')
    seed_shield(app, 'i-orphan-b')
    seed_shield(app, 'i-never-seen')                 # 从未在资产清单出现

    # 模拟资产释放：软删为 gone（仍在表内，但不再是当前 active 资产）
    with app.app_context():
        row = CloudResource.query.filter_by(
            account_en_name=ACCT, resource_id='i-orphan-b').first()
        row.status = 'gone'
        db.session.commit()

    with app.app_context():
        released = ScanShieldService.release_orphan_shields(ACCT)
        db.session.commit()

    assert released == 2
    with app.app_context():
        statuses = {s.resource_id: s.status
                    for s in ScanShield.query.filter_by(
                        account_en_name=ACCT).all()}
    assert statuses['i-orphan-a'] == 'active'        # 在库资源不动
    assert statuses['i-orphan-b'] == 'released'      # gone → 自动失效
    assert statuses['i-never-seen'] == 'released'


# ---------------------------------------------------------------------------
# findings disposition 与扫描详情三桶
# ---------------------------------------------------------------------------

@pytest.fixture()
def disposition_fixture(app, accounts):
    """5 条 finding：new / shielded / expired / released / revoked。"""
    rids = ['i-disp-new', 'i-disp-shielded', 'i-disp-expired',
            'i-disp-released', 'i-disp-revoked']
    scan_id = seed_scan_with_findings(app, rids)
    now = _utcnow()
    seed_shield(app, 'i-disp-shielded', expires_at=now + timedelta(days=7))
    seed_shield(app, 'i-disp-expired', expires_at=now - timedelta(days=1))
    seed_shield(app, 'i-disp-released', status='released')
    seed_shield(app, 'i-disp-revoked', status='revoked')
    return scan_id


def _finding_ids(client, headers, scan_id, qs=''):
    resp = client.get(f'/api/scans/{scan_id}/findings{qs}', headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()['data']


def test_findings_default_hides_shielded(client, admin_headers, disposition_fixture):
    data = _finding_ids(client, admin_headers, disposition_fixture)
    by_id = {f['resource_id']: f['disposition'] for f in data['items']}
    # 默认 new,expired：只隐藏 shielded；released/revoked 归回 new
    assert set(by_id) == {'i-disp-new', 'i-disp-expired',
                         'i-disp-released', 'i-disp-revoked'}
    assert by_id['i-disp-new'] == 'new'
    assert by_id['i-disp-expired'] == 'expired'      # 到期重新浮出
    assert by_id['i-disp-released'] == 'new'
    assert by_id['i-disp-revoked'] == 'new'
    assert data['pagination']['total'] == 4


def test_findings_explicit_disposition_filters(client, admin_headers,
                                                disposition_fixture):
    shielded = _finding_ids(client, admin_headers, disposition_fixture,
                            '?disposition=shielded')
    assert [f['resource_id'] for f in shielded['items']] == ['i-disp-shielded']

    new = _finding_ids(client, admin_headers, disposition_fixture,
                       '?disposition=new')
    assert {f['resource_id'] for f in new['items']} == {
        'i-disp-new', 'i-disp-released', 'i-disp-revoked'}
    assert all(f['disposition'] == 'new' for f in new['items'])

    everything = _finding_ids(client, admin_headers, disposition_fixture,
                              '?disposition=new,shielded,expired')
    assert everything['pagination']['total'] == 5


def test_scan_detail_disposition_summary(client, admin_headers,
                                         disposition_fixture):
    resp = client.get(f'/api/scans/{disposition_fixture}', headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()['data']
    assert data['disposition_summary'] == {
        'new': 3, 'shielded': 1, 'expired': 1}
    # additive：既有 stats 字段仍在（播种行为 None）
    assert 'stats' in data


# ---------------------------------------------------------------------------
# 权限
# ---------------------------------------------------------------------------

def test_endpoints_require_auth(client):
    assert client.get('/api/scan-shields').status_code == 401
    assert client.post('/api/scan-shields', json={}).status_code == 401
    assert client.put('/api/scan-shields/1', json={}).status_code == 401
    assert client.delete('/api/scan-shields/1').status_code == 401


def test_read_allowed_for_user_role(client, user_headers):
    assert client.get('/api/scan-shields', headers=user_headers).status_code == 200


def test_write_requires_oper_role(client, user_headers, accounts):
    body = {'account_en_name': ACCT, 'resource_id': RID,
            'reason': 'pytest fake'}
    for method, url, kwargs in (
            ('post', '/api/scan-shields', {'json': body}),
            ('put', '/api/scan-shields/1', {'json': {'reason': 'x'}}),
            ('delete', '/api/scan-shields/1', {})):
        resp = getattr(client, method)(url, headers=user_headers, **kwargs)
        assert resp.status_code == 403, resp.get_json()
        assert resp.get_json()['code'] == 'Insufficient_Permissions'


def test_oper_can_write(client, oper_headers, accounts):
    resp = create_shield(client, oper_headers)
    assert resp.status_code == 201, resp.get_json()


# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------

def test_audit_log_user_action_called(monkeypatch, client, admin_headers,
                                      accounts):
    import app.services.alarm_scan_service as scan_service

    calls = []
    monkeypatch.setattr(scan_service, 'log_user_action',
                        lambda **kwargs: calls.append(kwargs))

    created = create_shield(client, admin_headers)
    shield_id = created.get_json()['data']['id']
    client.put(f'/api/scan-shields/{shield_id}',
               json={'reason': 'pytest fake audit update'},
               headers=admin_headers)
    client.delete(f'/api/scan-shields/{shield_id}', headers=admin_headers)

    actions = [c['action'] for c in calls]
    assert actions == ['scan_shield_create', 'scan_shield_update',
                       'scan_shield_revoke']
    create_call = calls[0]
    assert create_call['target_type'] == 'scan_shield'
    assert create_call['details']['account_en_name'] == ACCT
    assert create_call['details']['resource_id'] == RID
    assert create_call['details']['expires_at'].endswith('+00:00')

def test_list_shields_resource_id_exact_filter(client, admin_headers, accounts, app):
    """resource_id 精确过滤：按键定位单行（前端行内续期/解除不再拉页扫描）。"""
    seed_shield(app, RID)
    seed_shield(app, 'i-pytestfake0002')
    seed_shield(app, 'i-pytestfake0003', status='revoked')
    seed_shield(app, 'i-pytestfake0004',
                expires_at=_utcnow() - timedelta(days=1))

    resp = client.get(
        f'/api/scan-shields?account_en_name={ACCT}&status=all&resource_id={RID}',
        headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()['data']
    assert data['pagination']['total'] == 1
    assert data['items'][0]['resource_id'] == RID

    # 到期派生行（库内 active）也能按键定位——行内续期的主场景
    resp = client.get(
        f'/api/scan-shields?account_en_name={ACCT}&status=all'
        '&resource_id=i-pytestfake0004', headers=admin_headers)
    data = resp.get_json()['data']
    assert data['pagination']['total'] == 1
    assert data['items'][0]['effective_status'] == 'expired'

    # 与 status 过滤叠加：revoked 行在 active 视图下查不到
    resp = client.get(
        f'/api/scan-shields?account_en_name={ACCT}&status=active'
        '&resource_id=i-pytestfake0003', headers=admin_headers)
    assert resp.get_json()['data']['pagination']['total'] == 0

    # 不存在的 resource_id → 空列表（200），不是 404
    resp = client.get(
        f'/api/scan-shields?account_en_name={ACCT}&resource_id=i-no-such',
        headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['pagination']['total'] == 0
