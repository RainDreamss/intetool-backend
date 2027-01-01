"""CID 错误翻译层单测（app/utils/cid_error.py）：format_cid_error 与 translate_cid_error。"""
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

from app.exceptions import CloudUpstreamError
from app.utils.cid_error import format_cid_error, translate_cid_error


def _exc(cls, **kwargs):
    defaults = dict(
        cloud="aliyun", module="Resource", method="fetch_instance_info",
        code="Fake.Code", request_id="fake-req-001", region_id="cn-fake-1")
    defaults.update(kwargs)
    return cls("fake upstream failure", **defaults)


class TestFormatCidError:
    def test_all_fields_fixed_order(self):
        exc = _exc(CIDServerError)
        assert format_cid_error(exc) == (
            "CIDServerError: cloud=aliyun module=Resource "
            "method=fetch_instance_info code=Fake.Code request_id=fake-req-001 "
            "region_id=cn-fake-1: fake upstream failure"
        )

    def test_none_fields_skipped(self):
        exc = CIDBusinessError(
            "fake business failure", cloud="volcengine", module="CMS",
            method="fetch_alarm_rules", code="Fake.Code",
            request_id=None, region_id=None)
        assert format_cid_error(exc) == (
            "CIDBusinessError: cloud=volcengine module=CMS "
            "method=fetch_alarm_rules code=Fake.Code: fake business failure"
        )

    def test_all_context_none(self):
        exc = CIDError("fake bare failure")
        assert format_cid_error(exc) == "CIDError: fake bare failure"

    def test_uses_to_dict(self):
        class ToDictOverride(CIDError):
            def to_dict(self):
                return {"cloud": "aliyun", "module": "M", "method": "m",
                        "code": "Fake.Code", "request_id": None,
                        "region_id": "cn-fake-1", "error_type": "unknown",
                        "message": "fake"}

        assert format_cid_error(ToDictOverride("fake")) == (
            "ToDictOverride: cloud=aliyun module=M method=m code=Fake.Code "
            "region_id=cn-fake-1: fake"
        )


class TestTranslateCidError:
    @pytest.mark.parametrize("exc_cls,prefix", [
        (CIDPermissionError, "云平台权限不足"),
        (CIDServiceNotEnabledError, "云服务未开通"),
        (CIDRateLimitError, "云平台请求限流"),
        (CIDNetworkError, "云平台网络异常"),
        (CIDServerError, "云平台服务异常"),
        (CIDBusinessError, "云平台业务错误"),
        (CIDParameterError, "云平台参数错误"),
        (CIDError, "云平台接口异常"),
    ])
    def test_subclass_prefix_and_detail(self, exc_cls, prefix):
        exc = _exc(exc_cls, cloud="aliyun", code="Forbidden.RAM")
        result = translate_cid_error(exc)
        assert isinstance(result, CloudUpstreamError)
        assert result.status_code == 502
        assert result.error_code == "Cloud_Upstream_Error"
        assert result.message == f"{prefix}（aliyun，Forbidden.RAM）"
        assert str(result) == result.message

    def test_unrecognized_cid_subclass_falls_back_to_generic_prefix(self):
        class WeirdCidError(CIDError):
            error_type = "unknown"

        result = translate_cid_error(WeirdCidError("fake", cloud="aliyun", code="Fake.Code"))
        assert result.message == "云平台接口异常（aliyun，Fake.Code）"

    def test_none_cloud_and_code_omit_parentheses(self):
        result = translate_cid_error(CIDServerError("fake", cloud=None, code=None))
        assert result.message == "云平台服务异常"

    def test_only_cloud_present(self):
        result = translate_cid_error(CIDPermissionError("fake", cloud="aliyun", code=None))
        assert result.message == "云平台权限不足（aliyun）"

    def test_only_code_present(self):
        result = translate_cid_error(CIDPermissionError("fake", cloud=None, code="Fake.Code"))
        assert result.message == "云平台权限不足（Fake.Code）"

    def test_default_cloud_upstream_error(self):
        exc = CloudUpstreamError()
        assert exc.status_code == 502
        assert exc.error_code == "Cloud_Upstream_Error"
        assert exc.message == "云平台接口异常"
