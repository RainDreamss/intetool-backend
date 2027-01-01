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

交付节奏（backup/plan/alarm_scan_implementation.md）：阿里/火山/腾讯/华为已交付
（Phase 5 四云齐）；未知 provider 仍抛 ValidationError。

错误策略（CID v2.4.0）：本层构造的每个客户端立即置 strict = True——参数级/服务未开通
恒上抛，其余错误也显式上抛 CID*（不再容错返回部分结果），由任务状态机捕获并结构化
落库（error 列经 format_cid_error）；资源中心状态探测是唯一例外（探测失败吞为 {}，
不拦截同步，交一致性校验兜底）。
"""
import asyncio
import logging
import math
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from cloudinstancehandler.common.exceptions import CIDError

from app.exceptions import ValidationError
from app.utils.cid_error import format_cid_error

logger = logging.getLogger("app.cid_data_service")

# 资源清单已支持的 provider（Phase 5 四云齐；新增顺序沿用既有习惯追加）
RESOURCE_SYNC_SUPPORTED_PROVIDERS = ("aliyun", "volcengine", "tencentcloud", "huaweicloud")

# 告警规则同步已支持的 provider（Phase 5 四云齐）
ALARM_SYNC_SUPPORTED_PROVIDERS = ("aliyun", "volcengine", "tencentcloud", "huaweicloud")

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
    'InitialStatus': 'Pending'|'Finished'}。

    未开通时 API 正常返回 ServiceStatus='Disabled'（dict 判断不变）。客户端
    strict=True，探测调用抛 CIDError（参数级/服务未开通/权限/网络/服务端等）
    时记 WARNING 并返回 {}——探测失败不拦截同步，交给一致性校验兜底。
    """
    from cloudinstancehandler.aliyun.Resource import Resource as AliyunResource

    client = AliyunResource(ak, sk)
    client.strict = True
    try:
        return asyncio.run(client.fetch_service_status()) or {}
    except CIDError as exc:
        logger.warning("aliyun resource center status probe failed: %s",
                       format_cid_error(exc), extra={"cid_context": exc.to_dict()})
        return {}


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
        client.strict = True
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
# OBServer 客户端 strict=True：异常（含原吞掉的参数级/权限等）上抛 CIDError；
#   展开表无 alarm_id 规范列（规则 ID 在原生 id 列），本层负责映射。

def volcengine_resource_center_status(ak: str, sk: str) -> Dict[str, Any]:
    """探测火山引擎资源中心开通状态。返回 {'service_status': 'Enabled'|'Disabled',
    'init_status': 'Pending'|...}。

    未开通时 API 正常返回 service_status='Disabled'（dict 判断不变）。客户端
    strict=True，探测调用抛 CIDError（参数级/服务未开通/权限/网络/服务端等）
    时记 WARNING 并返回 {}——探测失败不拦截同步，交给一致性校验兜底。

    ⚠️ 与阿里不同：init_status='Pending' 期间清单查询已可用，不阻塞同步。
    """
    from cloudinstancehandler.volcengine.Resource import Resource as VolcResource

    client = VolcResource(ak, sk)
    client.strict = True
    try:
        return asyncio.run(client.fetch_service_status()) or {}
    except CIDError as exc:
        logger.warning("volcengine resource center status probe failed: %s",
                       format_cid_error(exc), extra={"cid_context": exc.to_dict()})
        return {}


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

    resource_id 消歧：火山资源中心存在 id 非全局唯一的附属对象，平台唯一键是
    (account_en_name, resource_id)，不消歧会被 upsert 静默合并丢行。因此对同批
    出现 ≥2 次的 resource_id 改写为 f"{原生id}@{resource_type}@{region}"（缺失段
    用空串占位），出现 1 次的保持原生值。若合成后仍出现完全相同的 id（同 id 同
    类型同地域的真重复行，理论不该出现），保留第一条、丢弃后续。原生 id 仍保留
    在行的 raw 字段中，可在 raw_json 查到。

    自愈：修复上线后首次同步，库内旧的合并行（resource_id="default"）不再匹配
    任何新行，由既有 mark_gone 软删为 gone，全部明细以新 id 插入，无需人工清理。

    Returns:
        {'by_type': [...], 'by_region': [...], 'expected_total': int|None,
         'rows': [归一化资源行]}
        rows 用的是 fetch_instance_info 返回值（铁律 1）；resource_id 为空的
        脏行已剔除。平台不传 max_pages，CID 默认拉全量。
    """
    from cloudinstancehandler.volcengine.Resource import Resource as VolcResource

    async def _fetch_all():
        client = VolcResource(ak, sk)
        client.strict = True
        by_type = await client.fetch_resource_counts(group_by_key="ResourceType")
        by_region = await client.fetch_resource_counts(group_by_key="Region")
        records = await client.fetch_instance_info(page_size=page_size, sleep_time=sleep_time)
        return by_type, by_region, records

    df_type, df_region, records = asyncio.run(_fetch_all())
    rows = [
        norm for norm in (_volcengine_normalize_resource(r) for r in (records or []))
        if norm["resource_id"]
    ]

    # 背景（2026-12-16 真实账号实测）：火山存在 id 非全局唯一的附属对象——
    # Kafka.allowlist 每个地域一份、resource_id 均为 "default"（6 个地域 6 行），
    # iam.project 默认项目的 id 也是 "default"。平台资产唯一键是
    # (account_en_name, resource_id)，不消歧时 upsert 会把 7 行合并成 1 行（19 行
    # 明细落库只剩 13 行），资产丢失且存活行内容随写入顺序漂移。这里只改出现
    # ≥2 次的 id，拼接顺序固定保证同批内确定性；唯一 id 保持原生不动——真实实例
    # 的 id 全局唯一，且扫描覆盖判定靠原生 id join 规则展开行，绝不能改。附属
    # 对象不会出现在告警规则绑定里，合成 id 不影响覆盖判定。
    id_counts = Counter(row["resource_id"] for row in rows)
    disambiguated = []
    seen_ids = set()
    for row in rows:
        rid = row["resource_id"]
        if id_counts[rid] > 1:
            rid = f"{rid}@{row['resource_type'] or ''}@{row['region'] or ''}"
            row["resource_id"] = rid
        # 合成后仍完全相同 = 同 id 同类型同地域的真重复行（理论不该出现）：
        # 保留第一条、丢弃后续（docstring 已注明）。
        if rid in seen_ids:
            continue
        seen_ids.add(rid)
        disambiguated.append(row)
    rows = disambiguated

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

    客户端 strict=True：OBServer 异常（含参数级/权限/服务端等）显式上抛
    CIDError，由任务状态机 failed 落库；0 规则（云侧成功返回空）仍由 service
    层 warning 提示。
    展开基于同一客户端对象的规则清单（新建客户端 + 单次调用，铁律 3），结果
    取返回值（铁律 1）。sleep_time 保留在统一入口签名中；火山分页节奏由 CID
    内部控制（page_number 递增，无休眠参数）。
    """
    from cloudinstancehandler.volcengine.VolcObserve import OBServer as VolcOBServer

    client = VolcOBServer(ak, sk)
    client.strict = True
    records = asyncio.run(client.fetch_alarm_rules(
        page_size=page_size, region_id=region_id))
    assoc_df = client.fetch_alarms_associated_resources()  # sync 纯本地

    rules = [
        norm for norm in (_volcengine_normalize_rule(r) for r in (records or []))
        if norm["alarm_id"]
    ]
    return {"rules": rules, "associations": _volcengine_normalize_associations(assoc_df)}


# ---------------------------------------------------------------------------
# 腾讯云（Resource 全 async；Monitor 规则清单 async + 关联展开 sync N+1）
# ---------------------------------------------------------------------------
# Resource（cloudrc，PascalCase）：resource_name 取 ResourceAlias（无 ResourceName）；
#   region 取 RegionCode、zone 取 ZoneCode；resource_type 形如 qcs::cvm::instance
#   原样存；Uin 只进 raw。明细为覆盖语义——只用返回值（strict 下失败显式上抛）。
#   fetch_resource_counts 是客户端聚合（明细为空时自动先拉全量）——平台不调用，
#   同步顺序为先拉明细、后在适配层本地聚合，避免明细双拉。
# Monitor（账号级一次拉全）：策略记录的 Region 字段是**策略覆盖地域数组**；
#   fetch_alarms_associated_resources 为逐策略同步 N+1 展开。展开表同表存在
#   大写 Region（策略数组）与小写 region（绑定对象地域）两列——MySQL 列名大小写
#   不敏感，本层落库前分别映射到 policy_regions / object_region。
#   IsBindAll 或 IsDefault 为真 → scope='ALL'（CID v2.1.1 已修复默认策略展开）。

def _tencentcloud_normalize_resource(r: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "resource_id": _id_str(r.get("ResourceId")),
        "resource_name": _clean(r.get("ResourceAlias")),   # 腾讯无 ResourceName
        "resource_type": _clean(r.get("ResourceType")),    # qcs::cvm::instance 原样
        "region": _clean(r.get("RegionCode")),
        "zone": _clean(r.get("ZoneCode")),
        "status_native": None,                              # 清单无状态字段
        "created_at_resource": _parse_cloud_datetime(r.get("CreateTime")),
        "tags": _normalize_tags(r.get("Tags")),             # [{Key,Value}]
        "raw": r,                                           # Uin/IP 等只进 raw
    }


def _tencentcloud_local_counts(rows: List[Dict[str, Any]],
                               key: str) -> List[Dict[str, Any]]:
    """从归一化资源行本地聚合计数（cloudrc 无服务端计数 API）。

    key 取 'resource_type' 或 'region'。group_name 为 None 的行直接跳过：
    None 分组无法用于展示/校验，且落进 JSON 概览没有意义（与阿里/火山
    服务端计数可能出现的 null 组不同，这里是我们自己的聚合口径）。
    按 count 降序；同 count 时按 group_name 升序，保证输出确定。
    """
    counter = Counter(row.get(key) for row in rows if row.get(key) is not None)
    return [
        {"group_name": str(name), "count": count}
        for name, count in sorted(counter.items(),
                                  key=lambda kv: (-kv[1], str(kv[0])))
    ]


def fetch_tencentcloud_resource_inventory(
    ak: str,
    sk: str,
    *,
    page_size: int = 100,
    sleep_time: float = 2,
) -> Dict[str, Any]:
    """拉取腾讯云资源清单 + 本地聚合概览（一次 event loop、一个客户端对象）。

    ⚠️ cloudrc 无服务端计数 API，CID 的 fetch_resource_counts 是客户端聚合
    （instance_info 为空时会自动先拉全量明细）——平台不调用它，否则明细双拉。
    因此 expected_total 恒为 None：概数与 rows 同源，没有独立计数可比，
    一致性校验退化为「fetched=0 即视为可疑 failed」（cloud_resource_service
    的 _consistency_verdict expected=None 分支）。未开通 cloudrc 时拉取报错
    在 strict 下显式上抛 CIDError（任务 failed）；若云侧返回成功空结果则由
    该分支兜底。

    Returns:
        {'by_type': [...], 'by_region': [...], 'expected_total': None,
         'rows': [归一化资源行]}
        by_type/by_region 为本地聚合（count 降序）；rows 用的是
        fetch_instance_info 返回值（铁律 1），resource_id 为空的脏行已剔除。
        平台不传 max_pages，CID 默认拉全量。
    """
    from cloudinstancehandler.tencentcloud.Resource import Resource as TencentResource

    async def _fetch_all():
        client = TencentResource(ak, sk)
        client.strict = True
        return await client.fetch_instance_info(
            page_size=page_size, sleep_time=sleep_time)

    records = asyncio.run(_fetch_all())
    rows = [
        norm for norm in (_tencentcloud_normalize_resource(r) for r in (records or []))
        if norm["resource_id"]
    ]
    return {
        "by_type": _tencentcloud_local_counts(rows, "resource_type"),
        "by_region": _tencentcloud_local_counts(rows, "region"),
        "expected_total": None,
        "rows": rows,
    }


def _tencentcloud_normalize_rule(r: Dict[str, Any]) -> Dict[str, Any]:
    regions_raw = r.get("Region")       # 策略覆盖地域数组（缺失/NaN → []）
    regions = []
    if isinstance(regions_raw, (list, tuple)):
        regions = [rid for rid in (_id_str(x) for x in regions_raw) if rid]
    return {
        "alarm_id": _id_str(r.get("PolicyId")),      # int 或 float64 均归一去 .0
        "alarm_name": _clean(r.get("PolicyName")),
        "namespace": _clean(r.get("Namespace")),     # 如 QCE.CVM
        "product_category": None,                    # 腾讯无产品类目字段
        "enabled": _to_bool(r.get("Enable")),        # 数值 0/1（可能 float64）
        "rule_type_raw": _clean(r.get("MonitorType")),
        "regions": regions,
        "raw": r,
    }


# 关联行 raw 白名单：展开表是策略字段副本，按规则表 raw_json 已存全量原则，
# 这里只保留有排查价值且可 JSON 序列化的标量；NaN 经 _clean 后为 None 被剔除。
_TENCENT_ASSOC_RAW_KEYS = (
    "IsBindAll", "IsDefault", "UseSum", "InstanceGroupName",
    "UpdateTime", "MonitorType", "PolicyName", "Enable",
)


def _tencentcloud_normalize_associations(df) -> List[Dict[str, Any]]:
    """腾讯 Monitor 展开表 → 平台关联行。

    同表双列坑（模型 docstring 坑 3）：大写 Region 是策略覆盖地域数组 →
    policy_regions；小写 region 是绑定对象地域 → object_region。两列在 pandas
    中可共存，但 MySQL 列名大小写不敏感，本层必须分别改名落库。

    scope 直通（CID v2.1.1：INSTANCE/ALL/TAG/GROUP/PARSE_ERROR，IsBindAll 或
    IsDefault 均展开为 ALL），scope 缺失归 PARSE_ERROR（同阿里先例）。
    去重键不能用阿里三元组：TAG 策略多标签会展开多行 (alarm_id, None, 'TAG')，
    必须带上 tag_key/tag_value/instance_group_id/object_region 才能区分。
    raw 仅收白名单键中经 _clean 后非空者的值（全空 → None），防 NaN 序列化
    出非法 JSON / 体量膨胀。
    """
    if df is None or df.empty:
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in df.to_dict("records"):
        alarm_id = _id_str(row.get("alarm_id"))     # CID 已给规范列
        if alarm_id is None:
            continue
        resource_id = _id_str(row.get("resource_id"))
        scope = _clean(row.get("scope"))
        scope = str(scope).upper() if scope is not None else SCOPE_PARSE_ERROR
        tag_key = _clean(row.get("tag_key"))
        tag_value = _clean(row.get("tag_value"))
        instance_group_id = _id_str(row.get("instance_group_id"))
        object_region = _clean(row.get("region"))   # 小写列 = 绑定对象地域

        policy_regions_raw = row.get("Region")      # 大写列 = 策略地域数组
        policy_regions = None
        if isinstance(policy_regions_raw, (list, tuple)):
            policy_regions = [
                rid for rid in (_id_str(x) for x in policy_regions_raw) if rid]

        raw = {}
        for k in _TENCENT_ASSOC_RAW_KEYS:
            v = _clean(row.get(k))
            if v is not None:
                raw[k] = v

        key = (alarm_id, resource_id, scope, tag_key, tag_value,
               instance_group_id, object_region)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "alarm_id": alarm_id,
            "resource_id": resource_id,
            "scope": scope,
            "namespace": _clean(row.get("Namespace")),
            "tag_key": tag_key,
            "tag_value": tag_value,
            "instance_group_id": instance_group_id,
            "object_region": object_region,
            "policy_regions": policy_regions,
            "raw": raw or None,
        })
    return out


def fetch_tencentcloud_alarm_data(ak: str, sk: str, *, page_size: int = 100,
                                  sleep_time: float = 0) -> Dict[str, Any]:
    """拉取腾讯云 Monitor 告警策略清单 + 关联展开（账号级一次拉全）。

    规则清单 async；关联展开为**同步 N+1**（逐策略调
    DescribeBindingPolicyObjectList，策略数 × 对象分页）。service 层默认
    sleep_seconds=0，这里把展开间隔抬到 ≥0.2 秒防 N+1 限流（启动文建议），
    显式传更大值则尊重之。基于同一客户端对象的规则清单（新建客户端 + 单次
    调用，铁律 3），结果取返回值（铁律 1）。客户端 strict=True：CIDError
    （含参数级/权限/服务端等）显式上抛，由任务状态机 failed 落库；0 规则
    （云侧成功返回空）由 service 层 warning 提示。
    """
    from cloudinstancehandler.tencentcloud.Monitor import Monitor as TencentMonitor

    client = TencentMonitor(ak, sk)
    client.strict = True
    records = asyncio.run(client.fetch_alarm_rules(page_size=page_size))
    assoc_df = client.fetch_alarms_associated_resources(
        limit=page_size, sleep_time=max(sleep_time, 0.2))

    rules = [
        norm for norm in (_tencentcloud_normalize_rule(r) for r in (records or []))
        if norm["alarm_id"]
    ]
    return {"rules": rules, "associations": _tencentcloud_normalize_associations(assoc_df)}


# ---------------------------------------------------------------------------
# 华为云（RMS 资源清单全 sync；CES 规则清单 sync + 关联展开 sync N+1）
# ---------------------------------------------------------------------------
# RMS（全局服务，GlobalCredentials，接入地域默认 cn-north-4）：
#   fetch_resources_summary 为服务端独立概览（provider→types→regions 三层嵌套
#   展开为平表，每行含 region_id/count 与 provider/type/provider_type），是
#   校验 expected_total 的有效数据源；fetch_instance_info 以 summary 为清单逐
#   类型拉明细。客户端 strict=True：summary/明细失败显式上抛 CIDError，任务
#   层一致性校验作为双保险兜底。region_id='global' 的全局资源原样保留。
#   cdn.domains 的 id/name 返回不统一，沿老脚本语义对调（真实数据待复核）。
# CES（逐地域 BasicCredentials）：规则按地域管理，fetch_alarm_rules 返回值
#   不含 alarm_region_id（该列只在 CID 内部累积时附加），本层逐地域调用时自行
#   记住并注入 region。关联展开是逐规则 N+1；展开表无关联资源的规则整行消失，
#   且华为无 scope 列——ALL_INSTANCE / RESOURCE_GROUP 规则必须由本层回读规则
#   清单合成 scope 行，否则海量误报。

def _huaweicloud_normalize_resource(r: Dict[str, Any]) -> Dict[str, Any]:
    provider = _clean(r.get("provider"))
    raw_type = _clean(r.get("type"))
    if provider is not None:
        resource_type = f"{provider}.{raw_type}" if raw_type is not None else provider
    else:
        resource_type = raw_type          # provider 缺失 → 退回裸 type

    resource_id = _id_str(r.get("id"))
    resource_name = _clean(r.get("name"))
    if provider == "cdn" and raw_type == "domains":
        # CDN 坑（沿老脚本语义）：cdn.domains 的 id/name 返回不统一，对调后
        # resource_id 取 name 字段、resource_name 取 id 字段。当前无真实华为
        # 账号，真实数据首次冒烟必须复核对调方向。
        resource_id = _id_str(r.get("name"))
        resource_name = _clean(r.get("id"))

    return {
        "resource_id": resource_id,
        "resource_name": resource_name,
        "resource_type": resource_type,   # 如 ecs.cloudservers
        "region": _clean(r.get("region_id")),   # 'global'（IAM 等）原样保留
        "zone": None,                     # 华为清单无 zone 字段
        "status_native": _clean(r.get("provisioning_state")),
        "created_at_resource": _parse_cloud_datetime(r.get("created")),
        "tags": _normalize_tags(r.get("tags")),   # 原生已是小写 key/value
        "raw": r,                         # state/project_id/ep_id 等只进 raw
    }


def _huaweicloud_summary_counts(summary, key: str) -> List[Dict[str, Any]]:
    """从 RMS summary 平表聚合计数（数据源是服务端概览，非明细）。

    key 取 'provider_type' 或 'region_id'；同一 key 的多行 count 相加。
    group_name 为空的组跳过（无法用于展示/校验）；按 count 降序、同 count
    按 group_name 升序，保证输出确定（同腾讯本地聚合风格）。
    """
    if summary is None or summary.empty:
        return []
    counter: Counter = Counter()
    for row in summary.to_dict("records"):
        name = _id_str(row.get(key))
        if name is None:
            continue
        count = row.get("count")
        counter[name] += 0 if _is_null(count) else int(count)
    return [
        {"group_name": name, "count": count}
        for name, count in sorted(counter.items(),
                                  key=lambda kv: (-kv[1], kv[0]))
    ]


def fetch_huaweicloud_resource_inventory(
    ak: str,
    sk: str,
    *,
    page_size: int = 200,
    sleep_time: float = 0,
) -> Dict[str, Any]:
    """拉取华为云 RMS 资源概览 + 全量明细（全 sync、一个客户端对象）。

    summary 是服务端独立概览（CollectAllResourcesSummary），与明细是两次
    独立请求，因此 expected_total 校验有效（不同于腾讯的本地聚合概览）。
    客户端 strict=True：RMS 调用失败显式上抛 CIDError（任务 failed）；一致性
    校验作为双保险兜底云侧成功返回空/偏少：概览有数而明细为 0 → failed，
    明显偏少 → partial。

    Returns:
        {'by_type': [...], 'by_region': [...], 'expected_total': int|None,
         'rows': [归一化资源行]}
        by_type/by_region 由 summary 平表聚合（count 降序）；expected_total
        为 summary 计数总和（summary 为空 → None）；rows 用的是
        fetch_instance_info 返回值（铁律 1），resource_id 为空的脏行已剔除。
    """
    from cloudinstancehandler.hwyun.RMS import RMS as HuaweiRMS

    client = HuaweiRMS(ak, sk)
    client.strict = True
    summary = client.fetch_resources_summary(region_id="cn-north-4")
    # summary 已缓存在客户端对象上，fetch_instance_info 不会重复拉概览
    records = client.fetch_instance_info(limit=page_size, sleep_time=sleep_time)

    rows = [
        norm for norm in (_huaweicloud_normalize_resource(r) for r in (records or []))
        if norm["resource_id"]
    ]
    by_type = _huaweicloud_summary_counts(summary, "provider_type")
    expected_total = (
        sum(item["count"] for item in by_type) if by_type else None)
    return {
        "by_type": by_type,
        "by_region": _huaweicloud_summary_counts(summary, "region_id"),
        "expected_total": expected_total,
        "rows": rows,
    }


def fetch_resource_inventory(provider: str, ak: str, sk: str, **kwargs) -> Dict[str, Any]:
    """资源清单统一入口（provider 分发）。"""
    if provider == "aliyun":
        return fetch_aliyun_resource_inventory(ak, sk, **kwargs)
    if provider == "volcengine":
        return fetch_volcengine_resource_inventory(ak, sk, **kwargs)
    if provider == "tencentcloud":
        return fetch_tencentcloud_resource_inventory(ak, sk, **kwargs)
    if provider == "huaweicloud":
        return fetch_huaweicloud_resource_inventory(ak, sk, **kwargs)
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

    客户端 strict=True：CMS 业务码非 200 封装的 CIDBusinessError 与 SDK 异常
    均显式上抛 CIDError，由任务状态机 failed 落库；0 规则（云侧成功返回空）
    由 service 层落 warning 提示。
    """
    from cloudinstancehandler.aliyun.CMS import CMS as AliyunCMS

    client = AliyunCMS(ak, sk)
    client.strict = True
    records = asyncio.run(client.fetch_alarm_rules(
        page_size=page_size, region_id=region_id, sleep_time=sleep_time))
    assoc_df = client.fetch_alarms_associated_resources()  # sync 纯本地

    rules = [
        norm for norm in (_aliyun_normalize_rule(r) for r in (records or []))
        if norm["alarm_id"]
    ]
    return {"rules": rules, "associations": _aliyun_normalize_associations(assoc_df)}


def _huaweicloud_normalize_rule(r: Dict[str, Any], region_id: str) -> Dict[str, Any]:
    return {
        "alarm_id": _id_str(r.get("alarm_id")),
        "alarm_name": _clean(r.get("name")),
        "namespace": _clean(r.get("namespace")),     # 如 SYS.ECS
        "product_category": None,                    # 华为无产品类目字段
        "enabled": _to_bool(r.get("enabled")),
        "rule_type_raw": _clean(r.get("type")),      # ALL_INSTANCE / RESOURCE_GROUP 等
        "regions": [region_id],                      # 逐地域调用时注入来源地域
        "raw": r,
    }


def _huaweicloud_normalize_associations(df) -> List[Dict[str, Any]]:
    """华为 CES 规则×资源合并表 → 平台关联行（全部补 INSTANCE）。

    CID 合并表左表是资源侧，只保留有绑定资源的规则；本层对每行补
    scope=INSTANCE。merged 行带规则侧 namespace 列，直取。resource_id 为空
    的展开行（理论不该有：left join 后 value 缺失）跳过。华为展开行是规则
    字段副本，规则表已存 raw_json，关联行不存 raw（同阿里先例）。去重键
    (alarm_id, resource_id)——华为无 TAG/GROUP 展开列。
    """
    if df is None or df.empty:
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in df.to_dict("records"):
        alarm_id = _id_str(row.get("alarm_id"))
        resource_id = _id_str(row.get("resource_id"))
        if alarm_id is None or resource_id is None:
            continue
        key = (alarm_id, resource_id)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "alarm_id": alarm_id,
            "resource_id": resource_id,
            "scope": SCOPE_INSTANCE,
            "namespace": _clean(row.get("namespace")),
            "tag_key": None, "tag_value": None,
            "instance_group_id": None, "object_region": None,
            "policy_regions": None,
            "raw": None,
        })
    return out


def _huaweicloud_synthesize_scope_rows(
        rules: List[Dict[str, Any]],
        associations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """回读规则清单合成 ALL/GROUP scope 行，防海量误报。

    CID 展开表无关联资源的规则整行消失，而华为规则 type 枚举中
    ALL_INSTANCE（对该类型全部实例生效）与 RESOURCE_GROUP（资源组绑定）
    往往没有展开行：若不合成，ALL_INSTANCE 覆盖的全部资源会被扫描误判为
    UNCOVERED。规则：
    - rule_type_raw == 'ALL_INSTANCE' → 合成一行 scope=ALL（namespace 供
      类型映射判定）；
    - rule_type_raw == 'RESOURCE_GROUP' 且该 alarm_id 在展开行中没有任何行
      → 合成一行 scope=GROUP。GROUP 判定只依赖 namespace 类型映射，
      instance_group_id 仅展示用，华为规则记录无资源组 id 字段时置 None。
    合成行与展开行合并返回；普通 type 不合成。
    """
    assoc_alarm_ids = {
        row.get("alarm_id") for row in associations if row.get("alarm_id")}
    synthesized: List[Dict[str, Any]] = []
    seen = set()
    for rule in rules:
        alarm_id = rule.get("alarm_id")
        if alarm_id is None:
            continue
        rule_type = rule.get("rule_type_raw")
        rule_type = str(rule_type).strip().upper() if rule_type is not None else None
        if rule_type == "ALL_INSTANCE":
            scope = SCOPE_ALL
        elif rule_type == "RESOURCE_GROUP" and alarm_id not in assoc_alarm_ids:
            scope = SCOPE_GROUP
        else:
            continue
        key = (alarm_id, scope)
        if key in seen:
            continue
        seen.add(key)
        synthesized.append({
            "alarm_id": alarm_id,
            "resource_id": None,
            "scope": scope,
            "namespace": rule.get("namespace"),
            "tag_key": None, "tag_value": None,
            "instance_group_id": None, "object_region": None,
            "policy_regions": None,
            "raw": None,
        })
    return list(associations) + synthesized


def fetch_huaweicloud_alarm_data(ak: str, sk: str, *, page_size: int = 100,
                                 sleep_time: float = 0,
                                 regions: Optional[List[str]] = None) -> Dict[str, Any]:
    """拉取华为云 CES 告警规则清单 + 关联展开（逐地域规则、账号级展开）。

    华为规则按地域管理：regions 必须是非空地域列表（调用方从该账号 active
    资产的地域清单生成并剔除 'global'），缺失/为空抛 ValidationError。
    逐地域调 fetch_alarm_rules（CID 内部累积进同一客户端，铁律 3：客户端只
    新建一次），返回值自行归一化并注入来源地域。全部规则累积后再调一次
    fetch_alarms_associated_resources（N+1 逐规则，间隔下限 0.2 秒防限流，
    同腾讯先例）。展开行补 INSTANCE，再回读规则清单合成 ALL/GROUP 行。
    客户端 strict=True：CES 调用失败显式上抛 CIDError，由任务状态机 failed
    落库；0 规则（云侧成功返回空）由 service 层 warning 提示。
    """
    if not regions:
        raise ValidationError(
            "regions is required for huaweicloud alarm rule sync "
            "(alarm rules are managed per region and the region list comes from "
            "the account's active assets)")
    # 去重保序，兼容调用方传入重复/null 项
    region_list = []
    for region in regions:
        rid = _id_str(region)
        if rid and rid not in region_list:
            region_list.append(rid)

    from cloudinstancehandler.hwyun.CES import CES as HuaweiCES

    client = HuaweiCES(ak, sk)
    client.strict = True
    rules: List[Dict[str, Any]] = []
    for region in region_list:
        records = client.fetch_alarm_rules(region_id=region, limit=page_size)
        rules.extend(
            norm for norm in
            (_huaweicloud_normalize_rule(r, region) for r in (records or []))
            if norm["alarm_id"]
        )
    assoc_df = client.fetch_alarms_associated_resources(
        limit=page_size, sleep_time=max(sleep_time, 0.2))

    associations = _huaweicloud_normalize_associations(assoc_df)
    return {
        "rules": rules,
        "associations": _huaweicloud_synthesize_scope_rows(rules, associations),
    }


def fetch_alarm_data(provider: str, ak: str, sk: str, **kwargs) -> Dict[str, Any]:
    """告警规则同步统一入口（provider 分发）。"""
    if provider == "aliyun":
        return fetch_aliyun_alarm_data(ak, sk, **kwargs)
    if provider == "volcengine":
        return fetch_volcengine_alarm_data(ak, sk, **kwargs)
    if provider == "tencentcloud":
        return fetch_tencentcloud_alarm_data(ak, sk, **kwargs)
    if provider == "huaweicloud":
        return fetch_huaweicloud_alarm_data(ak, sk, **kwargs)
    raise _unsupported("alarm rule sync", provider, ALARM_SYNC_SUPPORTED_PROVIDERS)
