"""集成层：真实阿里云账号的告警规则同步全链路冒烟。

运行条件（缺一自动 skip）：环境变量 ALIYUN_ACCESS_KEY / ALIYUN_SECRET_KEY，
子用户建议授权 AliyunCloudMonitorReadOnlyAccess。

红线（tests/README.md）：断言只使用计数与状态，不打印/不落盘任何真实规则
ID、名称、资源 ID。

运行：
    cd intetool-backend
    ALIYUN_ACCESS_KEY=... ALIYUN_SECRET_KEY=... \
        ~/workspace/.venv/bin/python -m pytest tests/integration -m integration
"""
import os
import time

import pytest

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from tests.conftest import login

pytestmark = pytest.mark.integration

_AK = os.environ.get('ALIYUN_ACCESS_KEY')
_SK = os.environ.get('ALIYUN_SECRET_KEY')

requires_aliyun_creds = pytest.mark.skipif(
    not (_AK and _SK), reason='ALIYUN_ACCESS_KEY / ALIYUN_SECRET_KEY not set')

ACCOUNT = 'it-aliyun-alarm-smoke'   # 避开 en_name='main'
_SYNC_TIMEOUT_SECONDS = 600


@requires_aliyun_creds
def test_aliyun_alarm_rule_sync_end_to_end(app, client, make_user):
    creds = make_user('it_alarm_admin', role='admin')
    headers = {'Authorization': f'Bearer {login(client, creds["username"], creds["password"])}'}

    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='IT Aliyun Alarm Smoke', en_name=ACCOUNT,
            ak=_AK, sk=_SK, cloud_provider='aliyun', allowed_roles=['admin'])
        db.session.commit()

    resp = client.post('/api/alarm-rules/sync', json={'account': ACCOUNT}, headers=headers)
    assert resp.status_code == 202, resp.get_json()
    sync_id = resp.get_json()['data']['id']

    deadline = time.monotonic() + _SYNC_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        data = client.get(f'/api/alarm-rules/syncs/{sync_id}',
                          headers=headers).get_json()['data']
        if data['status'] in ('success', 'failed'):
            break
        time.sleep(2)
    else:
        pytest.fail(f'sync #{sync_id} still {data["status"]} after {_SYNC_TIMEOUT_SECONDS}s')

    assert data['status'] == 'success', f"sync failed: {(data.get('error') or '')[:500]}"

    rule_count = data['rule_count'] or 0
    # 0 规则合法（测试账号规则可能已清理），但必须带 warning 提示权限排查
    if rule_count == 0:
        assert data['warning'] and 'permission' in data['warning']

    # 关联行 scope 只允许平台统一枚举；ALL/PARSE_ERROR 行 resource_id 必为空
    assert set((data['scope_counts'] or {}).keys()) <= {
        'INSTANCE', 'ALL', 'TAG', 'GROUP', 'GLOBAL_DIMENSION', 'PARSE_ERROR'}

    listing = client.get(f'/api/alarm-rules?account={ACCOUNT}&per_page=1',
                         headers=headers).get_json()
    assert listing['data']['pagination']['total'] == rule_count
