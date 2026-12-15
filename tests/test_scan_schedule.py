"""定时扫描计划（/api/scan-schedules + AlarmScanService.run_due_schedules）测试。

CRUD/权限走真实接口；到期触发用 monkeypatch 替换 AlarmScanService.start_scan，
只记录调用参数，不跑真实扫描管线。假数据一律一眼假的占位。
"""
from datetime import timedelta

import pytest

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.exceptions import ConflictError, ValidationError
from app.models.alarm_scan import ScanSchedule, _utcnow
from app.schemas.alarm_scan_schema import ScanScope
from app.services.alarm_scan_service import AlarmScanService

ACCT = 'pytest-aliyun-schedule'
ACCT2 = 'pytest-aliyun-schedule-2'
PROVIDER = 'aliyun'
UNKNOWN_ACCT = 'pytest-no-such-account'


# ---------------------------------------------------------------------------
# fixtures 与工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def accounts(app):
    with app.app_context():
        for en_name, cn_name in ((ACCT, 'Pytest Schedule'),
                                 (ACCT2, 'Pytest Schedule 2')):
            CloudAccountDAO.create_account(
                cn_name=cn_name, en_name=en_name,
                ak='fake-ak-not-real', sk='fake-sk-not-real',
                cloud_provider=PROVIDER, allowed_roles=['admin'])
        db.session.commit()
    return ACCT


@pytest.fixture()
def oper_headers(client, make_user):
    creds = make_user('pytest_oper_schedule', role='oper')
    from tests.conftest import login
    token = login(client, creds['username'], creds['password'])
    return {'Authorization': f'Bearer {token}'}


@pytest.fixture()
def start_scan_calls(monkeypatch):
    """替换 start_scan：记录调用参数，不触发真实扫描。"""
    calls = []

    def _fake(**kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(AlarmScanService, 'start_scan', staticmethod(_fake))
    return calls


def seed_schedule(app, *, account=ACCT, interval=60, enabled=True,
                  profile_id=None, scope=None, last_run_at=None,
                  created_by=42):
    with app.app_context():
        schedule = ScanSchedule(
            account_en_name=account, interval_minutes=interval,
            enabled=enabled, profile_id=profile_id, scope=scope,
            last_run_at=last_run_at, created_by=created_by)
        db.session.add(schedule)
        db.session.commit()
        return schedule.id


def run_tick(app):
    with app.app_context():
        AlarmScanService.run_due_schedules()


def get_schedule(app, schedule_id):
    with app.app_context():
        return db.session.get(ScanSchedule, schedule_id)


# ---------------------------------------------------------------------------
# 权限
# ---------------------------------------------------------------------------

def test_endpoints_require_auth(client):
    assert client.get('/api/scan-schedules').status_code == 401
    assert client.get('/api/scan-schedules/1').status_code == 401
    assert client.post('/api/scan-schedules', json={}).status_code == 401
    assert client.put('/api/scan-schedules/1', json={}).status_code == 401
    assert client.delete('/api/scan-schedules/1').status_code == 401


def test_write_requires_oper_role(client, user_headers, accounts):
    body = {'account': ACCT, 'interval_minutes': 60}
    for method, url, kwargs in (
            ('post', '/api/scan-schedules', {'json': body}),
            ('put', '/api/scan-schedules/1', {'json': {'enabled': False}}),
            ('delete', '/api/scan-schedules/1', {})):
        resp = getattr(client, method)(url, headers=user_headers, **kwargs)
        assert resp.status_code == 403, resp.get_json()
        assert resp.get_json()['code'] == 'Insufficient_Permissions'


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def test_create_schedule_success_and_validation(client, admin_headers, accounts):
    resp = client.post('/api/scan-schedules', json={
        'account': ACCT, 'interval_minutes': 30,
        'scope': {'mode': 'filtered', 'regions': ['cn-hangzhou']},
        'enabled': True}, headers=admin_headers)
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()['data']
    assert data['id']
    assert data['account_en_name'] == ACCT
    assert data['enabled'] is True
    assert data['interval_minutes'] == 30
    assert data['profile_id'] is None
    assert data['scope']['mode'] == 'filtered'
    assert data['scope']['regions'] == ['cn-hangzhou']
    assert data['last_run_at'] is None
    assert data['last_status'] is None
    assert data['last_error'] is None
    assert data['created_at'] and data['updated_at']

    # 同账号重复创建 → 409
    dup = client.post('/api/scan-schedules', json={
        'account': ACCT, 'interval_minutes': 60}, headers=admin_headers)
    assert dup.status_code == 409

    # 未知账号 → 404
    unknown = client.post('/api/scan-schedules', json={
        'account': UNKNOWN_ACCT, 'interval_minutes': 60}, headers=admin_headers)
    assert unknown.status_code == 404

    # interval_minutes 越界 → 400 Validation_Error
    low = client.post('/api/scan-schedules', json={
        'account': ACCT2, 'interval_minutes': 4}, headers=admin_headers)
    assert low.status_code == 400
    assert low.get_json()['code'] == 'Validation_Error'

    high = client.post('/api/scan-schedules', json={
        'account': ACCT2, 'interval_minutes': 10081}, headers=admin_headers)
    assert high.status_code == 400
    assert high.get_json()['code'] == 'Validation_Error'

    # profile_id 不存在 → 400
    bad_profile = client.post('/api/scan-schedules', json={
        'account': ACCT2, 'interval_minutes': 60,
        'profile_id': 999999}, headers=admin_headers)
    assert bad_profile.status_code == 400
    assert bad_profile.get_json()['code'] == 'Validation_Error'


def test_create_schedule_rejects_invalid_scope_combination(client, admin_headers, accounts):
    """scope 复用同一 ScanScope 校验：非法模式×字段组合同样 400。"""
    resp = client.post('/api/scan-schedules', json={
        'account': ACCT, 'interval_minutes': 60,
        'scope': {'mode': 'all', 'keyword': 'web'}}, headers=admin_headers)
    assert resp.status_code == 400, resp.get_json()
    body = resp.get_json()
    assert body['code'] == 'Validation_Error'
    assert any('scope' in err['message'] for err in body['data']['errors'])


def test_list_filter_update_delete(client, admin_headers, oper_headers, accounts):
    first = client.post('/api/scan-schedules', json={
        'account': ACCT, 'interval_minutes': 30}, headers=admin_headers)
    assert first.status_code == 201, first.get_json()
    first_id = first.get_json()['data']['id']

    second = client.post('/api/scan-schedules', json={
        'account': ACCT2, 'interval_minutes': 90}, headers=oper_headers)
    assert second.status_code == 201, second.get_json()

    listing = client.get('/api/scan-schedules', headers=admin_headers).get_json()
    assert len(listing['data']['items']) == 2
    assert listing['data']['pagination']['total'] == 2   # 统一分页外壳

    filtered = client.get(
        f'/api/scan-schedules?account={ACCT}', headers=admin_headers).get_json()
    assert [s['account_en_name'] for s in filtered['data']['items']] == [ACCT]

    upd = client.put(f'/api/scan-schedules/{first_id}', json={
        'interval_minutes': 120, 'enabled': False}, headers=admin_headers)
    assert upd.status_code == 200, upd.get_json()
    assert upd.get_json()['data']['interval_minutes'] == 120
    assert upd.get_json()['data']['enabled'] is False

    detail = client.get(f'/api/scan-schedules/{first_id}', headers=admin_headers)
    assert detail.status_code == 200
    assert detail.get_json()['data']['id'] == first_id

    assert client.delete(f'/api/scan-schedules/{first_id}',
                         headers=admin_headers).status_code == 200
    assert client.get(f'/api/scan-schedules/{first_id}',
                      headers=admin_headers).status_code == 404
    remaining = client.get('/api/scan-schedules', headers=admin_headers).get_json()
    assert [s['account_en_name'] for s in remaining['data']['items']] == [ACCT2]


def test_put_null_semantics(client, admin_headers, accounts):
    """NOT NULL 列显式 null=未提供；profile_id/scope 显式 null=清除（可单独提交）。"""
    created = client.post('/api/scan-schedules', json={
        'account': ACCT, 'interval_minutes': 30,
        'scope': {'mode': 'filtered', 'regions': ['cn-hangzhou']},
    }, headers=admin_headers)
    assert created.status_code == 201, created.get_json()
    sid = created.get_json()['data']['id']

    # enabled 显式 null + 合法 interval：null 视为未提供，enabled 保持原值
    resp = client.put(f'/api/scan-schedules/{sid}',
                      json={'enabled': None, 'interval_minutes': 45},
                      headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['data']['enabled'] is True
    assert resp.get_json()['data']['interval_minutes'] == 45

    # scope / profile_id 单独显式 null = 清除
    resp = client.put(f'/api/scan-schedules/{sid}', json={'scope': None},
                      headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['scope'] is None

    resp = client.put(f'/api/scan-schedules/{sid}', json={'profile_id': None},
                      headers=admin_headers)
    assert resp.status_code == 200
    assert resp.get_json()['data']['profile_id'] is None

    # enabled 单独显式 null → 400（不可清除字段，无有效更新）
    resp = client.put(f'/api/scan-schedules/{sid}', json={'enabled': None},
                      headers=admin_headers)
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'Validation_Error'


# ---------------------------------------------------------------------------
# run_due_schedules：到期判定与结果状态
# ---------------------------------------------------------------------------

def test_due_schedule_triggers_scan(app, start_scan_calls):
    schedule_id = seed_schedule(
        app, interval=60, profile_id=7,
        scope={'mode': 'filtered', 'regions': ['cn-hangzhou']},
        created_by=42)

    run_tick(app)

    assert len(start_scan_calls) == 1
    kwargs = start_scan_calls[0]
    assert kwargs['account_en_name'] == ACCT
    assert kwargs['operator_id'] == 42
    assert kwargs['profile_id'] == 7
    assert isinstance(kwargs['scope'], ScanScope)
    assert kwargs['scope'].mode == 'filtered'
    assert kwargs['scope'].regions == ['cn-hangzhou']

    schedule = get_schedule(app, schedule_id)
    assert schedule.last_run_at is not None
    assert schedule.last_status == 'triggered'
    assert schedule.last_error is None


def test_not_due_schedule_does_not_trigger(app, start_scan_calls):
    with app.app_context():
        now = _utcnow()
    seed_schedule(app, interval=60, last_run_at=now)

    run_tick(app)

    assert start_scan_calls == []


def test_disabled_schedule_does_not_trigger(app, start_scan_calls):
    seed_schedule(app, interval=60, enabled=False)

    run_tick(app)

    assert start_scan_calls == []


def test_conflict_marks_skipped_in_flight(app, monkeypatch):
    def _conflict(**kwargs):
        raise ConflictError('a scan task is already running for this account')

    monkeypatch.setattr(AlarmScanService, 'start_scan',
                        staticmethod(_conflict))
    schedule_id = seed_schedule(app)

    run_tick(app)     # 不外抛

    schedule = get_schedule(app, schedule_id)
    assert schedule.last_status == 'skipped_in_flight'
    assert schedule.last_error is None
    assert schedule.last_run_at is not None


def test_validation_error_marks_error(app, monkeypatch):
    def _invalid(**kwargs):
        raise ValidationError('fake no usable resource snapshot')

    monkeypatch.setattr(AlarmScanService, 'start_scan',
                        staticmethod(_invalid))
    schedule_id = seed_schedule(app)

    run_tick(app)     # 不外抛

    schedule = get_schedule(app, schedule_id)
    assert schedule.last_status == 'error'
    assert 'fake no usable resource snapshot' in schedule.last_error
    assert schedule.last_run_at is not None


def test_one_failure_does_not_block_other_schedules(app, monkeypatch):
    def _isolated(**kwargs):
        if kwargs['account_en_name'] == ACCT:
            raise ValidationError('fake first schedule boom')
        return None

    monkeypatch.setattr(AlarmScanService, 'start_scan',
                        staticmethod(_isolated))
    first_id = seed_schedule(app, account=ACCT)
    second_id = seed_schedule(app, account=ACCT2)

    run_tick(app)

    first = get_schedule(app, first_id)
    second = get_schedule(app, second_id)
    assert first.last_status == 'error'
    assert 'fake first schedule boom' in first.last_error
    assert second.last_status == 'triggered'
    assert second.last_error is None
    assert first.last_run_at is not None and second.last_run_at is not None


def test_interval_boundary_not_due(app, start_scan_calls):
    with app.app_context():
        now = _utcnow()
    # 距下个到期点还差 30 秒 → 本轮不触发
    seed_schedule(app, interval=60,
                  last_run_at=now - timedelta(seconds=60 * 60 - 30))

    run_tick(app)

    assert start_scan_calls == []