# app/utils/cid_error.py
"""CID 异常跨服务翻译层。

两个 helper：
- format_cid_error：英文结构化紧凑单行，落任务 error 列 / 批处理行级 error
- translate_cid_error：CIDError → 用户可见 CloudUpstreamError（中文前缀 + 括号细节）
"""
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


def format_cid_error(exc: CIDError) -> str:
    """CID 异常 → 英文紧凑单行摘要。

    格式：<异常类名>: cloud=... module=... method=... code=... request_id=... region_id=...: <message>
    上下文字段取自 exc.to_dict()，值为 None 的字段跳过，字段顺序固定。
    """
    info = exc.to_dict()
    parts = [
        f"{key}={info[key]}"
        for key in ("cloud", "module", "method", "code", "request_id", "region_id")
        if info.get(key) is not None
    ]
    if parts:
        return f"{type(exc).__name__}: {' '.join(parts)}: {exc}"
    return f"{type(exc).__name__}: {exc}"


# CID 子类 → 用户可见中文前缀（裸 CIDError / 未识别走默认）
_CID_ERROR_PREFIXES = (
    (CIDPermissionError, "云平台权限不足"),
    (CIDServiceNotEnabledError, "云服务未开通"),
    (CIDRateLimitError, "云平台请求限流"),
    (CIDNetworkError, "云平台网络异常"),
    (CIDServerError, "云平台服务异常"),
    (CIDBusinessError, "云平台业务错误"),
    (CIDParameterError, "云平台参数错误"),
)
_DEFAULT_CID_ERROR_PREFIX = "云平台接口异常"


def translate_cid_error(exc: CIDError) -> CloudUpstreamError:
    """CIDError → CloudUpstreamError（502 / Cloud_Upstream_Error）。

    消息格式：中文前缀（cloud，code），如「云平台权限不足（aliyun，Forbidden.RAM）」；
    cloud/code 缺失时省略对应细节，全部缺失时省略括号。
    """
    prefix = _DEFAULT_CID_ERROR_PREFIX
    for cls, text in _CID_ERROR_PREFIXES:
        if isinstance(exc, cls):
            prefix = text
            break
    detail_parts = [
        str(value)
        for value in (getattr(exc, "cloud", None), getattr(exc, "code", None))
        if value is not None and str(value) != ""
    ]
    detail = f"（{'，'.join(detail_parts)}）" if detail_parts else ""
    return CloudUpstreamError(f"{prefix}{detail}")
