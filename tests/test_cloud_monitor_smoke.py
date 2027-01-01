"""cloud_monitor 模块接口冒烟：mock cloudinstancehandler 带宽客户端（Aliyun/Huawei/Volc BWP+EIP）
与 get_time_range，覆盖带宽排行/带宽包列表的入口校验与路由→service 响应归一化。"""
from datetime import datetime, timedelta

import pandas as pd
import pytest

from cloudinstancehandler.common.exceptions import (
    CIDBusinessError,
    CIDError,
    CIDNetworkError,
    CIDParameterError,
    CIDPermissionError,
    CIDRateLimitError,
    CIDServerError,
    CIDServiceNotEnabledError,
)

from app import db
from app.dao.cloud_account_dao import CloudAccountDAO
from app.services import cloud_monitor_service


@pytest.fixture()
def seed_account(app):
    def _seed(en_name, provider="aliyun"):
        with app.app_context():
            account = CloudAccountDAO.create_account(
                cn_name=f"测试账号-{en_name}",
                en_name=en_name,
                ak="fake-ak-not-real",
                sk="fake-sk-not-real",
                cloud_provider=provider,
                allowed_roles=["admin"],
            )
            db.session.commit()
            return account.id

    return _seed


@pytest.fixture()
def fake_monitor(monkeypatch):
    state = {
        "calls": [],
        "instances": [],
        "fetch_error": None,
        "bwp_info": pd.DataFrame([{"Bandwidth": 300, "Name": "示例带宽包"}]),
        "eips_df": pd.DataFrame([{"AllocationId": "eip-fake-1"}]),
        "eip_info": pd.DataFrame([{"AllocationId": "eip-fake-1"}]),
        "rank_df": pd.DataFrame([{
            "AllocationId": "eip-fake-1",
            "IpAddress": "203.0.113.5",
            "Name": "示例EIP",
            "InstanceType": "Ecs",
            "query_bandwidth": 60.0,
            "previous_day_bandwidth": 50.0,
            "bandwidth_delta": 10.0,
            "target_instance_id": "i-fake-1",
            "target_instance_name": "示例实例",
        }]),
        "packages": [{
            "Bandwidth": 100,
            "BandwidthPackageId": "cbwp-fake-1",
            "Name": "示例共享带宽包",
            "ISP": "BGP",
            "RegionId": "cn-hangzhou",
        }],
        "huawei_bwp_info": pd.DataFrame([{"size": 200, "name": "华为示例带宽包"}]),
        "huawei_eip_info": pd.DataFrame([{"id": "geip-fake-1"}]),
        "huawei_rank_df": pd.DataFrame([{
            "id": "geip-fake-1",
            "ip_address": "203.0.113.6",
            "name": "华为示例EIP",
            "associate_instance_type": "ECS",
            "query_bandwidth": 40.0,
            "previous_day_bandwidth": 30.0,
            "bandwidth_delta": 10.0,
            "target_instance_id": "i-hw-1",
            "target_instance_name": "华为实例",
        }]),
        "huawei_packages": [{
            "size": 80,
            "id": "gbwp-fake-1",
            "name": "华为全球带宽包",
            "isp": "BGP",
            "access_site": "cn-north-4",
        }],
        "volc_bwp_info": pd.DataFrame([{"bandwidth": 150, "bandwidth_package_name": "火山示例带宽包"}]),
        "volc_rank_df": pd.DataFrame([{
            "allocation_id": "eip-volc-1",
            "eip_address": "203.0.113.7",
            "name": "火山示例EIP",
            "instance_type": "EIP",
            "query_bandwidth": 20.0,
            "previous_day_bandwidth": 15.0,
            "bandwidth_delta": 5.0,
            "target_instance_id": "i-volc-1",
            "target_instance_name": "火山实例",
        }]),
        "volc_packages": [{
            "bandwidth": 60,
            "bandwidth_package_id": "bwp-volc-fake-1",
            "bandwidth_package_name": "火山共享带宽包",
            "isp": "BGP",
            "region_id": "cn-beijing",
        }],
    }

    class FakeAliyunBWP:
        def __init__(self, ak, sk):
            self.strict = False
            state["instances"].append(self)
            state["calls"].append(("AliyunBWP.init", ak, sk))
            self.instance_info = state["bwp_info"]

        async def fetch_instance_info(self, **kwargs):
            state["calls"].append(("AliyunBWP.fetch", kwargs))
            if state["fetch_error"] is not None:
                raise state["fetch_error"]
            return state["packages"]

        def extract_eip_from_ins_info(self):
            return state["eips_df"]

    class FakeAliyunEIP:
        def __init__(self, ak, sk):
            self.strict = False
            state["instances"].append(self)
            state["calls"].append(("AliyunEIP.init", ak, sk))
            self.instance_info = state["eip_info"]

        async def fetch_instance_info(self, **kwargs):
            state["calls"].append(("AliyunEIP.fetch", kwargs))
            return None

        async def get_eip_bandwidth_rank(self, **kwargs):
            state["calls"].append(("AliyunEIP.rank", kwargs))
            return state["rank_df"].copy()

    class FakeHuaweiGBWP:
        def __init__(self, ak, sk):
            self.strict = False
            state["instances"].append(self)
            state["calls"].append(("HuaweiGBWP.init", ak, sk))
            self.instance_info = state["huawei_bwp_info"]

        def fetch_instance_info(self, **kwargs):
            state["calls"].append(("HuaweiGBWP.fetch", kwargs))
            if state["fetch_error"] is not None:
                raise state["fetch_error"]
            return state["huawei_packages"]

    class FakeHuaweiGEIP:
        def __init__(self, ak, sk):
            self.strict = False
            state["instances"].append(self)
            state["calls"].append(("HuaweiGEIP.init", ak, sk))
            self.instance_info = state["huawei_eip_info"]

        def fetch_instance_info(self, **kwargs):
            state["calls"].append(("HuaweiGEIP.fetch", kwargs))
            return None

        def get_eip_bandwidth_rank(self, **kwargs):
            state["calls"].append(("HuaweiGEIP.rank", kwargs))
            return state["huawei_rank_df"].copy()

    class FakeVolcBandwidthPackage:
        def __init__(self, ak, sk):
            self.strict = False
            state["instances"].append(self)
            state["calls"].append(("VolcBWP.init", ak, sk))
            self.instance_info = state["volc_bwp_info"]

        async def fetch_instance_info(self, **kwargs):
            state["calls"].append(("VolcBWP.fetch", kwargs))
            if state["fetch_error"] is not None:
                raise state["fetch_error"]
            return state["volc_packages"]

        async def get_eip_bandwidth_rank(self, **kwargs):
            state["calls"].append(("VolcBWP.rank", kwargs))
            return state["volc_rank_df"].copy()

    def fake_get_time_range(start_offset_minutes=None, end_datetime=None):
        state["time_range_args"] = {
            "start_offset_minutes": start_offset_minutes,
            "end_datetime": end_datetime,
        }
        return ("fake-range-start", "fake-range-end")

    for attr, cls in [
        ("AliyunBWP", FakeAliyunBWP),
        ("AliyunEIP", FakeAliyunEIP),
        ("HuaweiGBWP", FakeHuaweiGBWP),
        ("HuaweiGEIP", FakeHuaweiGEIP),
        ("VolcBandwidthPackage", FakeVolcBandwidthPackage),
    ]:
        monkeypatch.setattr(cloud_monitor_service, attr, cls)
    monkeypatch.setattr(cloud_monitor_service, "get_time_range", fake_get_time_range)
    return state


def _bandwidth_payload(account, **overrides):
    payload = {
        "account": account,
        "id": "bwp-fake-1",
        "direction": "out",
        "region_id": "cn-hangzhou",
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 带宽排行
# ---------------------------------------------------------------------------

def test_bandwidth_rank_validation(client, user_headers, seed_account, fake_monitor):
    seed_account("pytest-cm-rank-ali", "aliyun")
    account = "pytest-cm-rank-ali"

    missing = client.post("/api/cloud-monitor/bandwidth-rank", headers=user_headers, json={})
    assert missing.status_code == 400
    body = missing.get_json()
    assert body["code"] == "Validation_Error"
    fields = {e["field"] for e in body["data"]["errors"]}
    assert {"account", "id", "direction"} <= fields

    bad_direction = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, direction="both"),
    )
    assert bad_direction.status_code == 400
    assert "direction" in {e["field"] for e in bad_direction.get_json()["data"]["errors"]}

    bad_stats = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, statistics_approach="median"),
    )
    assert bad_stats.status_code == 400
    assert "statistics_approach" in {
        e["field"] for e in bad_stats.get_json()["data"]["errors"]
    }

    # keyword/match_type 已下掉（2027-01-01，过滤由前端本地完成）：
    # 遗留字段按未知字段忽略，不再 400，请求正常走通（mock 客户端）
    legacy = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, match_type="regex", keyword="web"),
    )
    assert legacy.status_code == 200
    assert legacy.get_json()["code"] == "success"

    for display_size in (0, 1001):
        bad_size = client.post(
            "/api/cloud-monitor/bandwidth-rank",
            headers=user_headers,
            json=_bandwidth_payload(account, display_size=display_size),
        )
        assert bad_size.status_code == 400
        assert "display_size" in {e["field"] for e in bad_size.get_json()["data"]["errors"]}

    bad_datetime = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, datetime="2026/01/01 00:00"),
    )
    assert bad_datetime.status_code == 400
    assert "datetime" in {e["field"] for e in bad_datetime.get_json()["data"]["errors"]}

    future = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    bad_future = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, datetime=future),
    )
    assert bad_future.status_code == 400

    old = (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M")
    bad_old = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(account, datetime=old),
    )
    assert bad_old.status_code == 400


def test_bandwidth_rank_account_errors(client, user_headers, seed_account, fake_monitor):
    missing_account = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-no-such-account"),
    )
    assert missing_account.status_code == 400
    assert missing_account.get_json()["code"] == "Validation_Error"
    assert "云账号 'pytest-no-such-account' 不存在" in missing_account.get_json()["message"]

    seed_account("pytest-cm-rank-fake", "fakecloud")
    unsupported = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-cm-rank-fake"),
    )
    assert unsupported.status_code == 400
    assert "不支持的云服务商：fakecloud" in unsupported.get_json()["message"]


def test_bandwidth_rank_aliyun_success(client, user_headers, seed_account, fake_monitor):
    seed_account("pytest-cm-rank-ok", "aliyun")
    query_dt = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    resp = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload(
            "pytest-cm-rank-ok",
            datetime=query_dt,
            direction="in",
            statistics_approach="avg",
        ),
    )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "success"
    assert body["message"] == "成功"
    data = body["data"]
    attrs = data["bandwidth_package_attrs"]
    assert attrs["bandwidth_spec"] == 300
    assert attrs["name"] == "示例带宽包"
    assert attrs["id"] == "bwp-fake-1"
    assert attrs["queried_bandwidth_sum"] == pytest.approx(60.0)
    assert attrs["queried_bandwidth_proportion"] == pytest.approx(20.0)
    item = data["items"][0]
    assert item["eip_id"] == "eip-fake-1"
    assert item["eip_address"] == "203.0.113.5"
    assert item["eip_name"] == "示例EIP"
    assert item["instance_type"] == "Ecs"
    assert item["proportion"] == pytest.approx(20.0)

    # 传给底层的参数
    rank_call = [c for c in fake_monitor["calls"] if c[0] == "AliyunEIP.rank"][0][1]
    assert rank_call["time_range"] == ("fake-range-start", "fake-range-end")
    assert rank_call["direction"] == "in"
    assert rank_call["statistics_approach"] == ["avg"]
    assert rank_call["display_size"] == 100
    assert fake_monitor["time_range_args"]["end_datetime"] == datetime.strptime(
        query_dt, "%Y-%m-%dT%H:%M"
    )
    assert fake_monitor["instances"]
    assert all(inst.strict is True for inst in fake_monitor["instances"])


def test_bandwidth_rank_huawei_success(client, user_headers, seed_account, fake_monitor):
    seed_account("pytest-cm-rank-hw", "huaweicloud")
    resp = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-cm-rank-hw", region_id=None),
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    attrs = data["bandwidth_package_attrs"]
    assert attrs["bandwidth_spec"] == 200
    assert attrs["name"] == "华为示例带宽包"
    assert attrs["queried_bandwidth_sum"] == pytest.approx(40.0)
    assert attrs["queried_bandwidth_proportion"] == pytest.approx(20.0)
    item = data["items"][0]
    assert item["eip_id"] == "geip-fake-1"
    assert item["eip_address"] == "203.0.113.6"
    assert item["instance_type"] == "ECS"
    assert item["proportion"] == pytest.approx(20.0)
    assert fake_monitor["instances"]
    assert all(inst.strict is True for inst in fake_monitor["instances"])


def test_bandwidth_rank_volc_success_and_region_required(
    client, user_headers, seed_account, fake_monitor
):
    seed_account("pytest-cm-rank-volc", "volcengine")
    no_region = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-cm-rank-volc", region_id=None),
    )
    assert no_region.status_code == 400
    assert "火山引擎 region_id 必填" in no_region.get_json()["message"]

    resp = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-cm-rank-volc", region_id="cn-beijing"),
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    attrs = data["bandwidth_package_attrs"]
    assert attrs["bandwidth_spec"] == 150
    assert attrs["name"] == "火山示例带宽包"
    assert attrs["queried_bandwidth_sum"] == pytest.approx(20.0)
    assert attrs["queried_bandwidth_proportion"] == pytest.approx(13.33)
    item = data["items"][0]
    assert item["eip_id"] == "eip-volc-1"
    assert item["eip_address"] == "203.0.113.7"
    assert item["proportion"] == pytest.approx(13.33)
    assert fake_monitor["instances"]
    assert all(inst.strict is True for inst in fake_monitor["instances"])


# ---------------------------------------------------------------------------
# 带宽包列表
# ---------------------------------------------------------------------------

def test_packages_validation(client, user_headers, seed_account, fake_monitor):
    empty = client.post("/api/cloud-monitor/packages", headers=user_headers, json={})
    assert empty.status_code == 400
    assert empty.get_json()["code"] == "Validation_Error"
    assert "account" in {e["field"] for e in empty.get_json()["data"]["errors"]}

    missing = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-no-such-account"},
    )
    assert missing.status_code == 400
    assert "云账号 'pytest-no-such-account' 不存在" in missing.get_json()["message"]

    seed_account("pytest-cm-pkg-fake", "fakecloud")
    unsupported = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-fake"},
    )
    assert unsupported.status_code == 400
    assert "不支持的云服务商：fakecloud" in unsupported.get_json()["message"]

    seed_account("pytest-cm-pkg-ali", "aliyun")
    no_region = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-ali"},
    )
    assert no_region.status_code == 400
    assert "阿里云 region_id 必填" in no_region.get_json()["message"]

    seed_account("pytest-cm-pkg-volc", "volcengine")
    no_region_volc = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-volc"},
    )
    assert no_region_volc.status_code == 400
    assert "火山引擎 region_id 必填" in no_region_volc.get_json()["message"]


def test_packages_aliyun_huawei_volc_success(
    client, user_headers, seed_account, fake_monitor
):
    seed_account("pytest-cm-pkg-ali2", "aliyun")
    ali = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-ali2", "region_id": "cn-hangzhou"},
    )
    assert ali.status_code == 200, ali.get_json()
    abody = ali.get_json()
    assert abody["code"] == "success"
    assert abody["message"] == "成功"
    assert abody["data"] == {"items": [{
        "bandwidth_spec": 100,
        "id": "cbwp-fake-1",
        "name": "示例共享带宽包",
        "isp": "BGP",
        "region": "cn-hangzhou",
    }]}

    seed_account("pytest-cm-pkg-hw2", "huaweicloud")
    hw = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-hw2"},
    )
    assert hw.status_code == 200, hw.get_json()
    assert hw.get_json()["data"] == {"items": [{
        "bandwidth_spec": 80,
        "id": "gbwp-fake-1",
        "name": "华为全球带宽包",
        "isp": "BGP",
        "region": "cn-north-4",
    }]}

    seed_account("pytest-cm-pkg-volc2", "volcengine")
    volc = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-volc2", "region_id": "cn-beijing"},
    )
    assert volc.status_code == 200, volc.get_json()
    assert volc.get_json()["data"] == {"items": [{
        "bandwidth_spec": 60,
        "id": "bwp-volc-fake-1",
        "name": "火山共享带宽包",
        "isp": "BGP",
        "region": "cn-beijing",
    }]}
    assert len(fake_monitor["instances"]) == 3
    assert all(inst.strict is True for inst in fake_monitor["instances"])


# ---------------------------------------------------------------------------
# CID v2.4.0 strict：上游 CIDError → 502 Cloud_Upstream_Error（中文消息）
# ---------------------------------------------------------------------------

_CID_TRANSLATION_CASES = [
    (CIDPermissionError, "云平台权限不足"),
    (CIDServiceNotEnabledError, "云服务未开通"),
    (CIDRateLimitError, "云平台请求限流"),
    (CIDNetworkError, "云平台网络异常"),
    (CIDServerError, "云平台服务异常"),
    (CIDBusinessError, "云平台业务错误"),
    (CIDParameterError, "云平台参数错误"),
    (CIDError, "云平台接口异常"),
]


@pytest.mark.parametrize("exc_cls,prefix", _CID_TRANSLATION_CASES)
def test_bandwidth_rank_cid_error_translated_to_502(
    client, user_headers, seed_account, fake_monitor, exc_cls, prefix
):
    seed_account("pytest-cm-rank-cid-err", "aliyun")
    fake_monitor["fetch_error"] = exc_cls(
        "fake upstream failure", cloud="aliyun", module="CBWP",
        method="fetch_instance_info", code="Fake.Code",
        request_id="fake-req-001", region_id="cn-fake-1",
    )
    resp = client.post(
        "/api/cloud-monitor/bandwidth-rank",
        headers=user_headers,
        json=_bandwidth_payload("pytest-cm-rank-cid-err"),
    )
    assert resp.status_code == 502, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Cloud_Upstream_Error"
    assert body["message"] == f"{prefix}（aliyun，Fake.Code）"
    assert body["data"] is None


def test_packages_cid_error_translated_to_502_and_none_code_omitted(
    client, user_headers, seed_account, fake_monitor
):
    seed_account("pytest-cm-pkg-cid-err", "aliyun")
    fake_monitor["fetch_error"] = CIDPermissionError(
        "fake denied", cloud="aliyun", module="CBWP",
        method="fetch_instance_info", code=None,
        request_id="fake-req-002", region_id="cn-fake-1",
    )
    resp = client.post(
        "/api/cloud-monitor/packages",
        headers=user_headers,
        json={"account": "pytest-cm-pkg-cid-err", "region_id": "cn-hangzhou"},
    )
    assert resp.status_code == 502, resp.get_json()
    body = resp.get_json()
    assert body["code"] == "Cloud_Upstream_Error"
    assert body["message"] == "云平台权限不足（aliyun）"
