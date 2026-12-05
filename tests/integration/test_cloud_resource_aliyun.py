"""集成层：真实阿里云账号的资产同步全链路冒烟。

运行条件（缺一自动 skip）：环境变量 ALIYUN_ACCESS_KEY / ALIYUN_SECRET_KEY
（命名与 CloudInstanceHandler tests/conftest.py 的凭证约定一致），且该账号：
- 已开通资源中心 ResourceCenter（一次性免费；未开通时本测试会 failed 并给出引导文案）
- 子用户建议授权：AliyunResourceCenterReadOnlyAccess（要真全量清单还需各产品只读）

红线（tests/README.md）：断言只使用计数与状态，不打印/不落盘任何真实资源
ID、名称、账号 ID；临时 SQLite 随测试销毁。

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

ACCOUNT = 'it-aliyun-smoke'   # 避开 en_name='main'（create_app 启动会对其真实调云）
_SYNC_TIMEOUT_SECONDS = 900    # 万级资源账号全量拉取留足余量


@requires_aliyun_creds
def test_aliyun_resource_sync_end_to_end(app, client, make_user):
    creds = make_user('it_res_admin', role='admin')
    headers = {'Authorization': f'Bearer {login(client, creds["username"], creds["password"])}'}

    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='IT Aliyun Smoke', en_name=ACCOUNT,
            ak=_AK, sk=_SK, cloud_provider='aliyun', allowed_roles=['admin'])
        db.session.commit()

    resp = client.post('/api/resources/sync', json={'account': ACCOUNT}, headers=headers)
    assert resp.status_code == 202, resp.get_json()
    sync_id = resp.get_json()['data']['id']

    deadline = time.monotonic() + _SYNC_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        data = client.get(f'/api/resources/syncs/{sync_id}', headers=headers).get_json()['data']
        if data['status'] in ('success', 'partial', 'failed'):
            break
        time.sleep(2)
    else:
        pytest.fail(f'sync #{sync_id} still {data["status"]} after {_SYNC_TIMEOUT_SECONDS}s')

    assert data['status'] in ('success', 'partial'), \
        f"sync failed: {(data.get('error') or '')[:500]}"

    fetched = data['fetched_total'] or 0
    # 概览与明细一致性（partial 时允许偏差，success 时应基本吻合）
    if data['status'] == 'success' and data['expected_total']:
        assert fetched >= data['expected_total'] * 0.95

    listing = client.get(f'/api/resources?account={ACCOUNT}&per_page=1',
                         headers=headers).get_json()
    assert listing['data']['pagination']['total'] == fetched

    summary = client.get(f'/api/resources/summary?account={ACCOUNT}',
                         headers=headers).get_json()['data']
    assert summary['active_count'] == fetched
    assert summary['latest_sync']['id'] == sync_id
