"""集成层：真实阿里云账号的扫描全链路冒烟（资产同步 → 规则同步 → 扫描）。

运行条件（缺一自动 skip）：ALIYUN_ACCESS_KEY / ALIYUN_SECRET_KEY 环境变量。
红线（tests/README.md）：断言只使用计数与状态不变量，不打印/不落盘任何真实
资源 ID、规则 ID、名称。

核心断言：扫描统计口径守恒——
total_filtered == covered_instance + covered_all + whitelisted + uncovered + suspected_covered
（distinct 资源计数，修复老脚本"merge 行数当资源数"的口径 bug）。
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

ACCOUNT = 'it-aliyun-scan-smoke'
_TIMEOUT = 900


def _wait_task(client, headers, url, terminal=('success', 'partial', 'failed'),
               timeout=_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(url, headers=headers).get_json()['data']
        if data['status'] in terminal:
            return data
        time.sleep(2)
    pytest.fail(f'task at {url} still {data["status"]} after {timeout}s')


@requires_aliyun_creds
def test_aliyun_scan_end_to_end(app, client, make_user):
    creds = make_user('it_scan_admin', role='admin')
    headers = {'Authorization': f'Bearer {login(client, creds["username"], creds["password"])}'}

    with app.app_context():
        CloudAccountDAO.create_account(
            cn_name='IT Aliyun Scan Smoke', en_name=ACCOUNT,
            ak=_AK, sk=_SK, cloud_provider='aliyun', allowed_roles=['admin'])
        db.session.commit()

    # 1. 资产同步
    resp = client.post('/api/resources/sync', json={'account': ACCOUNT}, headers=headers)
    assert resp.status_code == 202, resp.get_json()
    res_sync = _wait_task(client, headers, f'/api/resources/syncs/{resp.get_json()["data"]["id"]}')
    assert res_sync['status'] in ('success', 'partial'), \
        f"resource sync failed: {(res_sync.get('error') or '')[:500]}"

    # 2. 规则同步
    resp = client.post('/api/alarm-rules/sync', json={'account': ACCOUNT}, headers=headers)
    assert resp.status_code == 202, resp.get_json()
    rule_sync = _wait_task(client, headers,
                           f'/api/alarm-rules/syncs/{resp.get_json()["data"]["id"]}',
                           terminal=('success', 'failed'))
    assert rule_sync['status'] == 'success', \
        f"rule sync failed: {(rule_sync.get('error') or '')[:500]}"

    # 3. 扫描（无 profile → 空配置全量扫描）
    resp = client.post('/api/scans', json={'account': ACCOUNT}, headers=headers)
    assert resp.status_code == 202, resp.get_json()
    scan = _wait_task(client, headers, f'/api/scans/{resp.get_json()["data"]["id"]}',
                      terminal=('success', 'failed'))
    assert scan['status'] == 'success', f"scan failed: {(scan.get('error') or '')[:500]}"

    stats = scan['stats']
    total = stats['total_filtered']
    accounted = (stats['covered_instance'] + stats['covered_all'] +
                 stats['whitelisted'] + stats['uncovered'] + stats['suspected_covered'])
    assert accounted == total, f'stats do not conserve: {stats}'
    assert total == (res_sync['fetched_total'] or 0)   # 无 profile 过滤 → 全量参与

    # 4. findings 行数与统计一致
    uncovered_page = client.get(
        f'/api/scans/{scan["id"]}/findings?finding_type=UNCOVERED&per_page=1',
        headers=headers).get_json()
    assert uncovered_page['data']['pagination']['total'] == stats['uncovered']
    suspected_page = client.get(
        f'/api/scans/{scan["id"]}/findings?finding_type=SUSPECTED_COVERED&per_page=1',
        headers=headers).get_json()
    assert suspected_page['data']['pagination']['total'] == stats['suspected_covered']
