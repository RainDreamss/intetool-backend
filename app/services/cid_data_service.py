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
RESOURCE_SYNC_SUPPORTED_PROVIDERS = ("aliyun", "volcengine")

# 告警规则同步已支持的 provider（随 Phase 5 逐云扩展）
ALARM_SYNC_SUPPORTED_PROVIDERS = ("aliyun", "volcengine")

# 平台统一 scope 枚举（backup/plan/alarm_scan_implementation.md 1.6 节）：
# INSTANCE=显式绑定资源 / ALL=对全部同类资源生效 / TAG=标签绑定（疑似覆盖）/
# GROUP=实例分组或资源组绑定（疑似覆盖）/ GLOBAL_DIMENSION=火山全局规则展开的
# NaN 行（判定时忽略）/ PARSE_ERROR=CID 解析失败（不参与覆盖判定，人工核查）
SCOPE_INSTANCE = "INSTANCE"
SCOPE_ALL = "ALL"
SCOPE_TAG = "TAG"
SCOPE_GROUP = "GROUP"
SCOPE_GLOBAL_DIMENSION = "GLOBAL_DIMENSION"
SCOPE_PARSE_ERROR = "PARSE_ERROR"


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


def _to_bool(v: Any) -> Optional[bool]:
    """规则启停状态跨云归一：华为/阿里 bool、腾讯 int 0/1（可能 float64 退化）、
    火山 enable_state 字符串。无法识别 → None（判定时按"未知"处理）。"""
    if _is_null(v):
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ('true', '1', 'enabled', 'enable', 'on', 'yes'):
            return True
        if s in ('false', '0', 'disabled', 'disable', 'off', 'no'):
            return False
    return None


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


def _unsupported(kind: str, provider: str,
                 supported: tuple = RESOURCE_SYNC_SUPPORTED_PROVIDERS) -> ValidationError:
    return ValidationError(
        f"{kind} is not yet available for provider '{provider}' "
        f"(supported: {', '.join(supported)})"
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
# 火山引擎（Resource 全 async；OBServer 规则清单 async + 关联展开 sync）
# ---------------------------------------------------------------------------
# Resource（SDK snake_case 13 列恒在）：resource_id/resource_name 直取；
#   resource_type = f"{service}.{resource_type}"；region 直取；清单无 zone 字段。
#   明细为覆盖语义且失败保留旧快照——只用返回值；平台调用不传 max_pages（拉全量）。
# OBServer 吞一切异常（含 400）打印后 break，0 规则由 service 层 warning 兜底；
#   展开表无 alarm_id 规范列（规则 ID 在原生 id 列），本层负责映射。

def volcengine_resource_center_status(ak: str, sk: str) -> Dict[str, Any]:
    """探测火山引擎资源中心开通状态。返回 {'service_status': 'Enabled'|'Disabled',
    'init_status': 'Pending'|...}；调用失败为 {}（CID 容错语义）。

    ⚠️ 与阿里不同：init_status='Pending' 期间清单查询已可用，不阻塞同步。
    """
    from cloudinstancehandler.volcengine.Resource import Resource as VolcResource

    client = VolcResource(ak, sk)
    return asyncio.run(client.fetch_service_status()) or {}


def _volcengine_normalize_resource(r: Dict[str, Any]) -> Dict[str, Any]:
    service = _clean(r.get("service"))
    raw_type = _clean(r.get("resource_type"))
    if service is not None:
        resource_type = f"{service}.{raw_type}" if raw_type is not None else service
    else:
        resource_type = raw_type          # service 缺失 → 退回裸 resource_type
    return {
        "resource_id": _id_str(r.get("resource_id")),
        "resource_name": _clean(r.get("resource_name")),
        "resource_type": resource_type,   # 如 vke.Cluster / ecs.Instance
        "region": _clean(r.get("region")),
        "zone": None,                     # 火山清单无 zone 字段
        "status_native": None,            # 清单无状态字段
        "created_at_resource": _parse_cloud_datetime(r.get("create_time")),
        "tags": _normalize_tags(r.get("tags")),   # 原生已是小写 key/value
        "raw": r,                         # account_id/project_name/公私网 IP 等只进 raw
    }


def fetch_volcengine_resource_inventory(
    ak: str,
    sk: str,
    *,
    page_size: int = 100,
    sleep_time: float = 2,
) -> Dict[str, Any]:
    """拉取火山引擎资产概览计数 + 全量明细（一次 event loop、一个客户端对象）。

    counts 的 group_name 是云侧原生类型值，与归一化 resource_type（service.type
    拼接）可能存在格式差异，仅作概览展示与总数校验，不参与逐类型对账。

    Returns:
        {'by_type': [...], 'by_region': [...], 'expected_total': int|None,
         'rows': [归一化资源行]}
        rows 用的是 fetch_instance_info 返回值（铁律 1）；resource_id 为空的
        脏行已剔除。平台不传 max_pages，CID 默认拉全量。
    """
    from cloudinstancehandler.volcengine.Resource import Resource as VolcResource

    async def _fetch_all():
        client = VolcResource(ak, sk)
        by_type = await client.fetch_resource_counts(group_by_key="ResourceType")
        by_region = await client.fetch_resource_counts(group_by_key="Region")
        records = await client.fetch_instance_info(page_size=page_size, sleep_time=sleep_time)
        return by_type, by_region, records

    df_type, df_region, records = asyncio.run(_fetch_all())
    rows = [
        norm for norm in (_volcengine_normalize_resource(r) for r in (records or []))
        if norm["resource_id"]
    ]
    by_type = _counts_df_to_rows(df_type)
    return {
        "by_type": by_type,
        "by_region": _counts_df_to_rows(df_region),
        "expected_total": sum(item["count"] for item in by_type) if by_type else None,
        "rows": rows,
    }


def _volcengine_normalize_rule(r: Dict[str, Any]) -> Dict[str, Any]:
    regions_raw = r.get("regions")
    regions = []
    if isinstance(regions_raw, (list, tuple)):
        regions = [rid for rid in (_id_str(x) for x in regions_raw) if rid]
    return {
        "alarm_id": _id_str(r.get("id")),             # 规则 ID 在原生 id 列
        "alarm_name": _clean(r.get("rule_name")),
        "namespace": _clean(r.get("namespace")),
        "product_category": None,                     # 火山无产品类目字段
        "enabled": _to_bool(r.get("enable_state")),
        "rule_type_raw": _clean(r.get("rule_type")),
        "regions": regions,
        "raw": r,
    }


def _volcengine_normalize_associations(df) -> List[Dict[str, Any]]:
    """火山 OBServer 展开表 → 平台关联行。

    ⚠️ CID 展开表暂无 alarm_id 规范列（规则 ID 在原生 id 列），alarm_id 优先
    取规范列、缺失时回退 id 列（前向兼容 CID 未来补列）。resource_id 非空 →
    INSTANCE；NaN → GLOBAL_DIMENSION（无绑定资源的规则展开行 = 火山全局规则，
    不是 ALL，扫描判定忽略）。展开行是规则字段副本，规则表已存 raw_json，
    关联行不存 raw（同阿里先例）。按 (alarm_id, resource_id, scope) 去重。
    """
    if df is None or df.empty:
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in df.to_dict("records"):
        alarm_id = _id_str(row.get("alarm_id")) or _id_str(row.get("id"))
        if alarm_id is None:
            continue
        resource_id = _id_str(row.get("resource_id"))
        scope = SCOPE_INSTANCE if resource_id else SCOPE_GLOBAL_DIMENSION
        key = (alarm_id, resource_id, scope)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "alarm_id": alarm_id,
            "resource_id": resource_id,       # GLOBAL_DIMENSION 行为 None
            "scope": scope,
            "namespace": _clean(row.get("namespace")),
            "tag_key": None, "tag_value": None,
            "instance_group_id": None, "object_region": None,
            "policy_regions": None,
            "raw": None,
        })
    return out


def fetch_volcengine_alarm_data(ak: str, sk: str, *, page_size: int = 100,
                                sleep_time: float = 0,
                                region_id: str = "cn-beijing") -> Dict[str, Any]:
    """拉取火山引擎 OBServer 告警规则清单 + 关联展开（账号级一次拉全）。

    OBServer.fetch_alarm_rules 吞一切异常（含 400）打印后 break，0 规则无法
    区分"真无规则"与"权限/参数失败"——由 service 层 0 规则 warning 兜底。
    展开基于同一客户端对象的规则清单（新建客户端 + 单次调用，铁律 3），结果
    取返回值（铁律 1）。sleep_time 保留在统一入口签名中；火山分页节奏由 CID
    内部控制（page_number 递增，无休眠参数）。
    """
    from cloudinstancehandler.volcengine.VolcObserve import OBServer as VolcOBServer

    client = VolcOBServer(ak, sk)
    records = asyncio.run(client.fetch_alarm_rules(
        page_size=page_size, region_id=region_id))
    assoc_df = client.fetch_alarms_associated_resources()  # sync 纯本地

    rules = [
        norm for norm in (_volcengine_normalize_rule(r) for r in (records or []))
        if norm["alarm_id"]
    ]
    return {"rules": rules, "associations": _volcengine_normalize_associations(assoc_df)}


# ---------------------------------------------------------------------------
# 华为 / 腾讯（Phase 5 后续批次交付；归一化映射要点已注记）
# ---------------------------------------------------------------------------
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
    if provider == "volcengine":
        return fetch_volcengine_resource_inventory(ak, sk, **kwargs)
    raise _unsupported("resource inventory sync", provider)


# ---------------------------------------------------------------------------
# 告警规则 + 规则×资源关联展开（平台统一行结构，scope 归一见模块头枚举）
# ---------------------------------------------------------------------------
# 统一行契约（各云适配函数必须产出这些键）：
#   规则行: alarm_id / alarm_name / namespace / product_category / enabled /
#           rule_type_raw / regions(list) / raw(dict)
#   关联行: alarm_id / resource_id(可空) / scope / namespace / tag_key /
#           tag_value / instance_group_id / object_region /
#           policy_regions(list|None) / raw(dict|None)

def _aliyun_normalize_rule(r: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "alarm_id": _id_str(r.get("RuleId")),
        "alarm_name": _clean(r.get("RuleName")),
        "namespace": _clean(r.get("Namespace")),            # 如 acs_ecs_dashboard
        "product_category": _clean(r.get("ProductCategory")),  # 如 ecs（ALL 覆盖判定用）
        "enabled": _to_bool(r.get("EnableState")),
        "rule_type_raw": _clean(r.get("SourceType")),
        "regions": [],        # 阿里规则无地域字段（账号级；地域由 resource_id join 资产反推）
        "raw": r,             # 含 SendOK（注意键名大小写）/Escalations/Resources JSON 串等
    }


def _aliyun_normalize_associations(df) -> List[Dict[str, Any]]:
    """阿里 CMS 展开表（CID 本地解析产物）→ 平台关联行。

    CID 已给出规范列 alarm_id/resource_id/scope（INSTANCE/ALL/PARSE_ERROR），
    直通即可；按 (alarm_id, resource_id, scope) 去重（规则 Resources 列表
    可能含重复 ID）；scope 缺失/NaN 归为 PARSE_ERROR（不参与覆盖判定，安全侧）。
    关联行不存 raw（阿里展开行 = 规则字段副本，规则表已存 raw_json，省体量）。
    """
    if df is None or df.empty:
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in df.to_dict("records"):
        alarm_id = _id_str(row.get("alarm_id"))
        if alarm_id is None:
            continue
        resource_id = _id_str(row.get("resource_id"))
        scope = _clean(row.get("scope"))
        scope = str(scope).upper() if scope is not None else SCOPE_PARSE_ERROR
        key = (alarm_id, resource_id, scope)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "alarm_id": alarm_id,
            "resource_id": resource_id,       # ALL/PARSE_ERROR 行为 None
            "scope": scope,
            "namespace": _clean(row.get("Namespace")),
            "tag_key": None, "tag_value": None,
            "instance_group_id": None, "object_region": None,
            "policy_regions": None,
            "raw": None,
        })
    return out


def fetch_aliyun_alarm_data(ak: str, sk: str, *, page_size: int = 100,
                            sleep_time: float = 0,
                            region_id: str = "cn-hangzhou") -> Dict[str, Any]:
    """拉取阿里云 CMS 告警规则清单 + 关联展开（账号级一次拉全）。

    region_id 仅决定 CMS endpoint（规则记录无地域字段）。展开为 CID 纯本地
    解析（无 N+1），基于同一客户端对象的规则清单——新建客户端 + 单次调用
    （铁律 3），展开结果取返回值（铁律 1）。

    ⚠️ CID 对 CMS 业务码非 200（常见于权限不足）静默 break 返回空/部分，
    本函数无法区分"真 0 规则"与"权限失败"——由 service 层落 warning 提示。
    """
    from cloudinstancehandler.aliyun.CMS import CMS as AliyunCMS

    client = AliyunCMS(ak, sk)
    records = asyncio.run(client.fetch_alarm_rules(
        page_size=page_size, region_id=region_id, sleep_time=sleep_time))
    assoc_df = client.fetch_alarms_associated_resources()  # sync 纯本地

    rules = [
        norm for norm in (_aliyun_normalize_rule(r) for r in (records or []))
        if norm["alarm_id"]
    ]
    return {"rules": rules, "associations": _aliyun_normalize_associations(assoc_df)}


def fetch_alarm_data(provider: str, ak: str, sk: str, **kwargs) -> Dict[str, Any]:
    """告警规则同步统一入口（provider 分发）。"""
    if provider == "aliyun":
        return fetch_aliyun_alarm_data(ak, sk, **kwargs)
    if provider == "volcengine":
        return fetch_volcengine_alarm_data(ak, sk, **kwargs)
    raise _unsupported("alarm rule sync", provider, ALARM_SYNC_SUPPORTED_PROVIDERS)
