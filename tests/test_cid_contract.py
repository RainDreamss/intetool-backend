"""CID 接口签名契约哨兵（2026-11-29 CID 破坏性变更后新增）。

背景：CloudInstanceHandler 统一多云接口时无兼容层地改了参数名
（instance_list / instance_id_list → instance_ids；time_dict → time_range；
get_eip_bandwidth_rank 的 statistics_approach str → Optional[List[str]]），
未同步到后端导致带宽/IP 查询链路大面积 TypeError。

本测试不调用真实云 API，仅用 inspect.signature().bind() 静态校验
「后端各调用点的实参形态」能合法绑定当前 CID 签名——CID 再改签名时，
这里先红，而不是等运行期 500。维护约定：service 层改动 CID 调用 kwargs 时同步更新本文件。
"""
import inspect

from cloudinstancehandler.aliyun.AntiDDoS import AntiDDoS as AliyunAntiDDoS
from cloudinstancehandler.aliyun.CMS import CMS as AliyunCMS
from cloudinstancehandler.aliyun.ECS import ECS as AliyunECS
from cloudinstancehandler.aliyun.RAM import RAM as AliyunRAM
from cloudinstancehandler.aliyun.Resource import Resource as AliyunResource
from cloudinstancehandler.aliyun.VPC import CBWP as AliyunCBWP, EIP as AliyunEIP, IPv6 as AliyunIPv6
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
from cloudinstancehandler.hwyun.CES import CES as HuaweiCES
from cloudinstancehandler.hwyun.IAM import IAM as HuaweiIAM
from cloudinstancehandler.hwyun.RMS import RMS as HuaweiRMS
from cloudinstancehandler.hwyun.VPC import GBWP as HuaweiGBWP, GEIP as HuaweiGEIP
from cloudinstancehandler.tencentcloud.CAM import CAM as TencentCAM
from cloudinstancehandler.tencentcloud.Monitor import Monitor as TencentMonitor
from cloudinstancehandler.tencentcloud.Resource import Resource as TencentResource
from cloudinstancehandler.volcengine.ECS import ECS as VolcECS
from cloudinstancehandler.volcengine.IAM import IAM as VolcIAM
from cloudinstancehandler.volcengine.Resource import Resource as VolcResource
from cloudinstancehandler.volcengine.VolcObserve import OBServer as VolcOBServer
from cloudinstancehandler.volcengine.VPC import BandwidthPackage as VolcBWP


def _bind(func, **kwargs):
    # 绑定未实例化的方法：self 用 None 占位；kwargs 非法时抛 TypeError
    inspect.signature(func).bind(None, **kwargs)


def test_aliyun_fetch_instance_info_kwargs():
    # cloud_monitor_service：CBWP 列表（不传 ids）与排行（传 ids）
    _bind(AliyunCBWP.fetch_instance_info, region_id="cn-hangzhou", auto_accumulate=False)
    _bind(AliyunCBWP.fetch_instance_info, region_id="cn-hangzhou", instance_ids=["cbwp-x"], auto_accumulate=True)
    # cloud_monitor_service：BWP 内 EIP 详情
    _bind(AliyunEIP.fetch_instance_info, region_id="cn-hangzhou", instance_ids=["eip-x"], auto_accumulate=True)
    # cloud_tool_service._fetch_ip_info_async：ipv4 / ipv6 两分支
    _bind(AliyunEIP.fetch_instance_info, region_id="cn-hangzhou", instance_ids=None, ip_address_list=["192.0.2.1"], auto_accumulate=True)
    _bind(AliyunIPv6.fetch_instance_info, region_id="cn-hangzhou", instance_ids=None, ipv6_addresses=["2001:db8::1"], auto_accumulate=True)


def test_aliyun_eip_bandwidth_rank_kwargs():
    _bind(AliyunEIP.get_eip_bandwidth_rank, time_range={}, direction="out",
          statistics_approach=["max"], display_size=100)


def test_huawei_kwargs():
    # GBWP：列表（不传 ids）与排行（传 ids）；GEIP 的 bandwidth_id_list 未改名
    _bind(HuaweiGBWP.fetch_instance_info, auto_accumulate=False)
    _bind(HuaweiGBWP.fetch_instance_info, instance_ids=["gbwp-x"])
    _bind(HuaweiGEIP.fetch_instance_info, bandwidth_id_list=["gbwp-x"], auto_accumulate=True)
    _bind(HuaweiGEIP.get_eip_bandwidth_rank, time_range={}, direction="out",
          statistics_approach=["max"], display_size=100)


def test_volcengine_kwargs():
    _bind(VolcBWP.fetch_instance_info, region_id="cn-shanghai", auto_accumulate=False)
    _bind(VolcBWP.fetch_instance_info, region_id="cn-shanghai", instance_ids=["bwp-x"], auto_accumulate=True)
    _bind(VolcBWP.get_eip_bandwidth_rank, time_range={}, direction="out",
          statistics_approach=["max"], display_size=100)


def test_aliyun_resource_center_kwargs():
    # cid_data_service：资产同步前置探测 + 概览计数 + 全量明细（v2.1.0 新增模块）
    _bind(AliyunResource.fetch_service_status)
    _bind(AliyunResource.fetch_resource_counts, group_by_key="ResourceType")
    _bind(AliyunResource.fetch_resource_counts, group_by_key="Region")
    _bind(AliyunResource.fetch_instance_info, page_size=100, sleep_time=2)


def test_aliyun_cms_kwargs():
    # cid_data_service.fetch_aliyun_alarm_data：规则清单（账号级一次拉全，
    # region_id 仅决定 endpoint）+ 关联展开（sync 纯本地，无参数）
    _bind(AliyunCMS.fetch_alarm_rules, page_size=100, region_id="cn-hangzhou", sleep_time=0)
    _bind(AliyunCMS.fetch_alarms_associated_resources)


def test_volcengine_resource_center_kwargs():
    # cid_data_service：火山资源中心前置探测 + 概览计数 + 全量明细（不传 max_pages）
    _bind(VolcResource.fetch_service_status)
    _bind(VolcResource.fetch_resource_counts, group_by_key="ResourceType")
    _bind(VolcResource.fetch_resource_counts, group_by_key="Region")
    _bind(VolcResource.fetch_instance_info, page_size=100, sleep_time=2)


def test_volcengine_observe_kwargs():
    # cid_data_service.fetch_volcengine_alarm_data：规则清单 + 关联展开（sync 纯本地）
    _bind(VolcOBServer.fetch_alarm_rules, page_size=100, region_id="cn-beijing")
    _bind(VolcOBServer.fetch_alarms_associated_resources)


def test_tencentcloud_kwargs():
    # cid_data_service：腾讯资源清单（不调 fetch_resource_counts，本地聚合）+
    # Monitor 规则清单与同步 N+1 展开（展开 sleep 下限 0.2）
    _bind(TencentResource.fetch_instance_info, page_size=100, sleep_time=2)
    _bind(TencentMonitor.fetch_alarm_rules, page_size=100)
    _bind(TencentMonitor.fetch_alarms_associated_resources, limit=100, sleep_time=0.2)


def test_huaweicloud_kwargs():
    # cid_data_service：RMS 概览（全局服务，接入地域默认 cn-north-4）+ 明细
    # （不传 region_id，走默认）+ CES 规则清单与同步 N+1 展开
    _bind(HuaweiRMS.fetch_resources_summary, region_id="cn-north-4")
    _bind(HuaweiRMS.fetch_instance_info, limit=200, sleep_time=0)
    _bind(HuaweiCES.fetch_alarm_rules, region_id="cn-north-4", limit=100)
    _bind(HuaweiCES.fetch_alarms_associated_resources, limit=100, sleep_time=0.2)


# ---------------------------------------------------------------------------
# CID v2.4.0 错误框架契约
# ---------------------------------------------------------------------------

def test_cid_error_family_importable_and_to_dict_keys():
    expected_keys = {
        "error_type", "message", "cloud", "module", "method",
        "code", "request_id", "region_id",
    }
    families = [
        (CIDError, "unknown"),
        (CIDParameterError, "parameter"),
        (CIDServiceNotEnabledError, "service_not_enabled"),
        (CIDPermissionError, "permission"),
        (CIDRateLimitError, "rate_limit"),
        (CIDNetworkError, "network"),
        (CIDServerError, "server"),
        (CIDBusinessError, "business"),
    ]
    assert issubclass(CIDParameterError, CIDError)
    assert issubclass(CIDServiceNotEnabledError, CIDError)
    assert issubclass(CIDPermissionError, CIDError)
    assert issubclass(CIDRateLimitError, CIDError)
    assert issubclass(CIDNetworkError, CIDError)
    assert issubclass(CIDServerError, CIDError)
    assert issubclass(CIDBusinessError, CIDError)
    for cls, error_type in families:
        exc = cls(
            "fake upstream failure", cloud="aliyun", module="Resource",
            method="fetch_instance_info", code="Fake.Code",
            request_id="fake-req-001", region_id="cn-fake-1")
        info = exc.to_dict()
        assert set(info) == expected_keys
        assert info["error_type"] == error_type
        assert info["message"] == "fake upstream failure"
        assert info["cloud"] == "aliyun"
        assert info["module"] == "Resource"
        assert info["method"] == "fetch_instance_info"
        assert info["code"] == "Fake.Code"
        assert info["request_id"] == "fake-req-001"
        assert info["region_id"] == "cn-fake-1"


def test_backend_client_classes_construct_offline_and_accept_strict():
    """后端用到的各云客户端均可离线构造，且支持 .strict 属性赋值（默认 False）。"""
    client_classes = [
        AliyunAntiDDoS, AliyunCMS, AliyunECS, AliyunRAM, AliyunResource,
        AliyunCBWP, AliyunEIP, AliyunIPv6,
        HuaweiCES, HuaweiIAM, HuaweiRMS, HuaweiGBWP, HuaweiGEIP,
        TencentCAM, TencentMonitor, TencentResource,
        VolcECS, VolcIAM, VolcResource, VolcOBServer, VolcBWP,
    ]
    for cls in client_classes:
        client = cls("fake-ak", "fake-sk")
        assert client.strict is False, cls.__name__
        client.strict = True
        assert client.strict is True, cls.__name__
