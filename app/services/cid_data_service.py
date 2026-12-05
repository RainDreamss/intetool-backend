# app/services/cid_data_service.py
"""CID（CloudInstanceHandler）四云适配层：平台业务代码调用 CID 的唯一收口。

职责：
- 按 provider 构造 CID 客户端（**每次新建、用完即弃**——CID 的 DataFrame 是
  进程内可变状态，非线程安全）
- 执行 sync/async 调用（async 云在本层用 asyncio.run 包裹）
- 把各云原生记录**归一化为平台行结构**（列映射 / str cast / NaN→None /
  tags 键名统一 / 时间尽力解析），多云字段差异不出本层（编码红线）

三条铁律（CID v2.1.0 契约调研结论，违反会产生静默脏数据）：
1. 校验与落库一律用方法**返回值**，不读客户端属性——阿里/火山/腾讯明细为
   「覆盖语义」且失败时保留旧快照，属性里可能是上一轮数据。
2. ID 类字段一律 str cast 并归一 NaN/None（CID 零 astype；腾讯 int 列与 null
   共存会退化为 float64，直接 str() 会得到 "123.0"）。
3. 累积语义的方法（华为 RMS/CES、阿里 CMS、腾讯 Monitor、火山 OBServer）对
   同一客户端对象重复调用会产生重复行——每个任务新建客户端、只调一次。

交付节奏（backup/plan/alarm_scan_implementation.md）：本期实现阿里资源清单，
火山/华为/腾讯按 Phase 5 逐云补齐；未实现的 provider 抛 ValidationError。
"""
import asyncio
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from app.exceptions import ValidationError

# 资源清单已支持的 provider（随 Phase 5 逐云扩展）
RESOURCE_SYNC_SUPPORTED_PROVIDERS = ("aliyun",)


# ---------------------------------------------------------------------------
# 归一化基础工具
# ---------------------------------------------------------------------------

def _is_null(v: Any) -> bool:
    """None / NaN / NaT / pd.NA 统一判空。

    两个陷阱：
    - 不用 `v != v` 技巧：pd.NA != pd.NA 返回 pd.NA，bool() 会抛 TypeError；
    - 容器（dict/list 等，如 tags/raw 字段）必须先短路：pd.isna(dict) 返回
      逐元素 dict（非空即真值，不抛错），会把"内含 NaN 的 dict"误判为空。
    """
    if v is None or v is pd.NA:
        return True
    if isinstance(v, float):
        return math.isnan(v)
    if isinstance(v, (dict, list, tuple, set, frozenset)):
        return False
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _id_str(v: Any) -> Optional[str]:
    """ID 类字段归一：NaN/None→NULL；float 整值→去 .0（腾讯 float64 坑）；其余 str+strip。"""
    if _is_null(v):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


def _clean(v: Any) -> Any:
    """标量字段判空归一：NaN→None，其余原样（长度截断由列定义兜底）。"""
    return None if _is_null(v) else v


def _normalize_tags(raw: Any) -> List[Dict[str, str]]:
    """各云 tags 归一为 [{"key": ..., "value": ...}]。

    华为/火山原生 [{key,value}]；阿里/腾讯原生 [{Key,Value}]；NaN/None→[]。
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = item.get("key", item.get("Key"))
        value = item.get("value", item.get("Value"))
        if key is None:
            continue
        out.append({"key": str(key), "value": "" if _is_null(value) else str(value)})
    return out


def _parse_cloud_datetime(v: Any) -> Optional[datetime]:
    """资源创建时间尽力解析为 naive UTC；失败返回 None（原文保留在 raw_json）。

    覆盖形态：ISO 8601（含 Z / 偏移）、'YYYY-MM-DD HH:MM:SS'、epoch 秒/毫秒。
    """
    if _is_null(v):
        return None
    if isinstance(v, datetime):
        dt = v
    elif isinstance(v, (int, float)):
        # >1e12 视为毫秒（阿里 CMS GmtCreate 等同款约定；资源创建时间一般秒级）
        ts = v / 1000.0 if v > 1e12 else float(v)
        try:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
    else:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _counts_df_to_rows(df) -> List[Dict[str, Any]]:
    """fetch_resource_counts 输出（count/group_name 统一列）→ 平台 JSON 行。"""
    if df is None or df.empty:
        return []
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "group_name": None if _is_null(r.get("group_name")) else str(r.get("group_name")),
            "count": int(r.get("count") or 0),
        })
    return rows


def _unsupported(kind: str, provider: str) -> ValidationError:
    return ValidationError(
        f"{kind} is not yet available for provider '{provider}' "
        f"(supported: {', '.join(RESOURCE_SYNC_SUPPORTED_PROVIDERS)})"
    )


# ---------------------------------------------------------------------------
# 阿里云（ResourceCenter 2022-12-01，全 async；Tea to_map 省略 None 键 → 列随
# 账号数据漂移，归一化按缺键→None 处理）
# ---------------------------------------------------------------------------

def _aliyun_normalize_resource(r: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "resource_id": _id_str(r.get("ResourceId")),
        "resource_name": _clean(r.get("ResourceName")),
        "resource_type": _clean(r.get("ResourceType")),      # ACS::ECS::Instance 原样
        "region": _clean(r.get("RegionId")),
        "zone": _clean(r.get("ZoneId")),
        "status_native": None,                                # SearchResources 无状态字段
        "created_at_resource": _parse_cloud_datetime(r.get("CreateTime")),
        "tags": _normalize_tags(r.get("Tags")),               # [{Key,Value}]
        "raw": r,                                             # 含 AccountId/IpAddresses 等，不外显
    }


def aliyun_resource_center_status(ak: str, sk: str) -> Dict[str, Any]:
    """探测资源中心开通状态。返回 {'ServiceStatus': 'Enabled'|'Disabled',
    'InitialStatus': 'Pending'|'Finished'}；调用失败为 {}（CID 容错语义）。"""
    from cloudinstancehandler.aliyun.Resource import Resource as AliyunResource

    client = AliyunResource(ak, sk)
    return asyncio.run(client.fetch_service_status()) or {}


def fetch_aliyun_resource_inventory(
    ak: str,
    sk: str,
    *,
    page_size: int = 100,
    sleep_time: float = 2,
) -> Dict[str, Any]:
    """拉取阿里云资产概览计数 + 全量明细（一次 event loop、一个客户端对象）。

    Returns:
        {'by_type': [...], 'by_region': [...], 'expected_total': int|None,
         'rows': [归一化资源行]}
        rows 用的是 fetch_instance_info 返回值（铁律 1）；resource_id 为空的
        脏行已剔除。
    """
    from cloudinstancehandler.aliyun.Resource import Resource as AliyunResource

    async def _fetch_all():
        client = AliyunResource(ak, sk)
        by_type = await client.fetch_resource_counts(group_by_key="ResourceType")
        by_region = await client.fetch_resource_counts(group_by_key="Region")
        records = await client.fetch_instance_info(page_size=page_size, sleep_time=sleep_time)
        return by_type, by_region, records

    df_type, df_region, records = asyncio.run(_fetch_all())
    rows = [
        norm for norm in (_aliyun_normalize_resource(r) for r in (records or []))
        if norm["resource_id"]
    ]
    by_type = _counts_df_to_rows(df_type)
    return {
        "by_type": by_type,
        "by_region": _counts_df_to_rows(df_region),
        "expected_total": sum(item["count"] for item in by_type) if by_type else None,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# 火山 / 华为 / 腾讯（Phase 5 逐云交付；归一化映射要点已注记，实现时对照
# CID v2.1.0 契约调研报告补全）
# ---------------------------------------------------------------------------
# 火山 Resource（async，SDK snake_case 13 列恒在）：resource_id/resource_name 直取；
#   resource_type = f"{service}.{resource_type}"；region 直取；create_time 解析。
#   明细为覆盖语义且失败保留旧快照——只用返回值；OBServer 吞一切异常，
#   规则同步必须行数校验兜底。
# 华为 RMS（sync，累积语义）：先 fetch_resources_summary（含 region_id='global'
#   条目），再逐 provider_type 调 fetch_resources_by_type 以获得按类型进度与
#   协作式取消；resource_type = f"{provider}.{type}"；provisioning_state →
#   status_native；cdn.domains 行做 id/name 对调适配（老脚本语义，真实数据验证
#   方向）；5xx/网络异常会直接 raise，任务层兜底。
# 腾讯 Resource（async，PascalCase 12 列恒在）：resource_name 取 ResourceAlias
#   （无 ResourceName）；region 取 RegionCode、zone 取 ZoneCode；Uin 只进 raw。
#   fetch_resource_counts 是客户端聚合（明细为空会自动先拉全量）——同步顺序为
#   先明细后本地聚合，避免重复拉取。

def fetch_resource_inventory(provider: str, ak: str, sk: str, **kwargs) -> Dict[str, Any]:
    """资源清单统一入口（provider 分发）。"""
    if provider == "aliyun":
        return fetch_aliyun_resource_inventory(ak, sk, **kwargs)
    raise _unsupported("resource inventory sync", provider)
