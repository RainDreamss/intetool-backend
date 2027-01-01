# app/service/cloud_tool_service.py
import asyncio
import logging
from typing import List, Dict, Any, Optional
from flask import current_app
from cloudinstancehandler.aliyun.RAM import RAM
from cloudinstancehandler.hwyun.IAM import IAM as HwyunIAM
from cloudinstancehandler.tencentcloud.CAM import CAM
from cloudinstancehandler.volcengine.IAM import IAM as VolcIAM
from cloudinstancehandler.volcengine.ECS import ECS as VolcECS
from cloudinstancehandler.aliyun.VPC import EIP as AliyunEIP, IPv6 as AliyunIPv6
from cloudinstancehandler.aliyun.AntiDDoS import AntiDDoS
from cloudinstancehandler.common.exceptions import CIDError
from app.dao.cloud_account_dao import CloudAccountDAO
from app.utils.audit_logger import log_user_action
from app.utils.cid_error import format_cid_error, translate_cid_error
from app.exceptions import ResourceNotFoundError,ValidationError
import pandas as pd

logger = logging.getLogger("app.cloud_tool")


def normalize_user_data(cloud_provider: str, raw_users: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    统一不同云厂商的用户数据格式

    统一字段定义：
    - user_name: 用户名
    - user_id: 用户唯一标识
    - description: 描述/备注
    - display_name: 显示名称（如无则为空）
    - phone_number: 手机号（如无则为空）
    - email: 邮箱（如无则为空）
    - last_login_date: 最后登录时间（如无则为空）
    # - raw_data: 原始数据（保留所有原始字段供后续扩展）
    """
    normalized = []

    for user in raw_users:
        if cloud_provider == "aliyun":
            normalized_user = {
                "user_name": user.get("UserName", ""),
                "user_id": user.get("UserId", ""),
                "description": user.get("Comments", ""),
                "display_name": user.get("DisplayName", ""),
                "phone_number": user.get("MobilePhone", ""),
                "email": user.get("Email", ""),
                "last_login_date": user.get("LastLoginDate", ""),
                # "raw_data": user
            }

        elif cloud_provider == "huaweicloud":
            normalized_user = {
                "user_name": user.get("name", ""),
                "user_id": user.get("id", ""),
                "description": user.get("description", ""),
                "display_name": "",
                "phone_number": "",
                "email": "",
                "last_login_date": "",
                # "raw_data": user
            }

        elif cloud_provider == "tencentcloud":
            normalized_user = {
                "user_name": user.get("Name", ""),
                "user_id": str(user.get("Uin", "")),
                "description": user.get("Remark", ""),
                "display_name": "",
                "phone_number": user.get("PhoneNum", ""),
                "email": user.get("Email", ""),
                "last_login_date": user.get("RecentlyLoginTime", ""),
                # "raw_data": user
            }

        elif cloud_provider == "volcengine":
            # 火山引擎字段映射
            normalized_user = {
                "user_name": user.get("user_name", ""),
                "user_id": str(user.get("id", "")),
                "description": user.get("description", ""),
                "display_name": user.get("display_name", ""),
                "phone_number": user.get("mobile_phone", ""),
                "email": user.get("email", ""),
                "last_login_date": user.get("update_date", "") or user.get("create_date", ""),
                # "raw_data": user
            }

        else:
            continue

        normalized.append(normalized_user)

    return normalized

def batch_query_users_by_account_ids_async(
    operator_id: int,
    account_ids: List[int],
    user_names: List[str]
) -> List[Dict[str, Any]]:
    """并发执行：为每个账号启动一个异步任务，同时查询用户"""
    # 先批量获取所有账号信息（减少 DB 查询次数）
    accounts_map: Dict[int, Optional[Any]] = {
        acc_id: CloudAccountDAO.get_by_id(acc_id) for acc_id in account_ids
    }

    # 分离出有效的 aliyun/huaweicloud/tencentcloud/volcengine 账号，用于并发查询
    valid_accounts = [
        acc for acc in accounts_map.values()
        if acc is not None and acc.cloud_provider in ["aliyun", "huaweicloud", "tencentcloud", "volcengine"]
    ]

    # 非 aliyun/huawei/tencentcloud/volcengine 或不存在的账号，直接构造错误结果
    results = []
    all_errors = []
    for acc_id in account_ids:
        account = accounts_map[acc_id]
        if not account or account.cloud_provider not in ["aliyun", "huaweicloud", "tencentcloud", "volcengine"]:
            error_msg = f"Account {acc_id} not found or unsupported cloud provider"
            results.append({
                "account_id": acc_id,
                "en_name": getattr(account, 'en_name', None),
                "cn_name": getattr(account, 'cn_name', None),
                "cloud_provider": getattr(account, 'cloud_provider', None),
                "users": [],
                "error": error_msg
            })
            all_errors.append(f"[{acc_id}] {error_msg}")

    # 如果没有有效的账号，直接返回
    if not valid_accounts:
        return results
    async def _run_concurrent_queries():
        tasks = []
        metadata_list = []

        for account in valid_accounts:
            if account.cloud_provider == "aliyun":
                client = RAM(access_key=account.ak, secret_key=account.sk)
                client.strict = True
                coro = client.fetch_users_batch_async(user_names)
            elif account.cloud_provider == "huaweicloud":
                client = HwyunIAM(access_key=account.ak, secret_key=account.sk)
                client.strict = True
                coro = client.fetch_users_batch_async(user_names)
            elif account.cloud_provider == "tencentcloud":
                client = CAM(access_key=account.ak, secret_key=account.sk)
                client.strict = True
                coro = client.fetch_users_batch_async(
                    user_names, limit=current_app.config["CLOUD_TOOL_QUERY_LIMIT"])
            elif account.cloud_provider == "volcengine":
                # 火山引擎需要指定 region_id
                client = VolcIAM(access_key=account.ak, secret_key=account.sk, region_id="cn-beijing")
                client.strict = True
                coro = client.fetch_users_batch_async(
                    user_names,
                    max_concurrency=current_app.config["CLOUD_TOOL_MAX_CONCURRENCY"])

            tasks.append(coro)
            metadata_list.append({
                "account_id": account.id,
                "en_name": account.en_name,
                "cn_name": account.cn_name,
                "cloud_provider": account.cloud_provider
            })

        # 并发执行，允许部分失败
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        success_count_inner = 0
        for meta, resp in zip(metadata_list, responses):
            if isinstance(resp, Exception):
                error_str = (format_cid_error(resp) if isinstance(resp, CIDError)
                             else str(resp))
                results.append({**meta, "users": [], "error": error_str})
                all_errors.append(f"[{meta['account_id']}] {error_str}")
            else:
                # 统一字段格式
                normalized_users = normalize_user_data(meta["cloud_provider"], resp)
                results.append({**meta, "users": normalized_users, "error": None})
                success_count_inner += 1

        return success_count_inner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        success_count = loop.run_until_complete(_run_concurrent_queries())
    finally:
        loop.close()

    total_accounts = len(account_ids)
    if success_count == total_accounts:
        status = "success"
        error_detail = None
    else:
        status = "partial_success" if success_count > 0 else "failed"
        error_detail = "; ".join(all_errors) if all_errors else None

    log_user_action(
        action='batch_query_users',
        operator_id=operator_id,
        status=status,
        details={
            "queried_account_ids": account_ids,
            "queried_usernames": user_names,
            "success_count": success_count,
            "total_accounts": total_accounts
        },
        error=error_detail
    )

    return results


# 那我觉得阿里云的get_users_batch_async和华为云的fetch_users_batch其实都可以移除
# 统一控制并发数为10，一个账号最多查30个用户
# 好像也没有校验输入的用户名类型


def _query_ip_instance_info_internal(
    account: Any,
    ip_version: str,  # "ipv4" or "ipv6"
    region_id: str,
    instance_ids: Optional[List[str]] = None,
    ip_addresses: Optional[List[str]] = None
) -> List[Dict[str, Any]]:
    """
    内部函数：查询 IP (EIP/IPv6) 实例详细信息（不包含审计日志）
    用于在多线程环境中调用，避免 Flask 应用上下文问题
    """
    import pandas as pd

    if not account or account.cloud_provider != "aliyun":
        return []

    # 创建客户端
    client = AliyunEIP(account.ak, account.sk) if ip_version == "ipv4" else AliyunIPv6(account.ak, account.sk)
    client.strict = True

    # 查询实例信息
    raw_records = _fetch_ip_info_async(
        client=client,
        region_id=region_id,
        instance_ids=instance_ids,
        ip_addresses=ip_addresses,
        ip_version=ip_version
    )

    # 查询绑定信息并返回
    if not raw_records:
        items = []
    else:
        # 如果是 IPv6，需要提取带宽信息
        if ip_version == "ipv6":
            client.extract_bandwidth_info()
            df = client.instance_info.copy()
        # else:
        #     df = pd.DataFrame(raw_records)

        _fetch_binding_info_async(
            client=client,
            ip_version=ip_version
        )
        df_normalized = _normalize_ip_dataframe(client.instance_info, ip_version)
        df_filtered = _filter_ip_fields(df_normalized)
        items = df_filtered.to_dict(orient='records')

    return items


def query_ip_instance_info(
    operator_id: int,
    account_id: int,
    ip_version: str,  # "ipv4" or "ipv6"
    region_id: str,
    instance_ids: Optional[List[str]] = None,
    ip_addresses: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    查询 IP (EIP/IPv6) 实例信息并获取绑定实例信息
    注意：此接口仅支持阿里云单个账号查询

    Args:
        operator_id: 操作用户ID
        account_id: 云账号ID（必须是阿里云账号）
        ip_version: IP 版本 ("ipv4" 或 "ipv6")
        region_id: 地域ID
        instance_ids: 实例ID列表（EIP的AllocationId或IPv6的Ipv6AddressId）
        ip_addresses: IP 地址列表

    Returns:
        {
            "total": int,
            "items": List[Dict]  # 统一格式的 IP 实例信息
        }
    """
    # 获取账号信息
    account = CloudAccountDAO.get_by_id(account_id)
    if not account:
        raise ResourceNotFoundError(resource_type="云账号", resource_id=account_id)
    if account.cloud_provider != "aliyun":
        raise ValidationError(message="仅支持阿里云账号")

    # 调用内部函数获取数据（CID strict 下上游错误显式翻译为 502 中文报错）
    try:
        items = _query_ip_instance_info_internal(
            account=account,
            ip_version=ip_version,
            region_id=region_id,
            instance_ids=instance_ids,
            ip_addresses=ip_addresses
        )
    except CIDError as exc:
        logger.warning("ip instance query failed (account_id=%s): %s",
                       account_id, format_cid_error(exc),
                       extra={"cid_context": exc.to_dict()})
        raise translate_cid_error(exc) from exc

    # 统一审计日志
    log_user_action(
        action='query_ip_instances',
        operator_id=operator_id,
        status='success',
        details={
            "account_id": account_id,
            "ip_version": ip_version,
            "region_id": region_id,
            "instance_ids_count": len(instance_ids) if instance_ids else 0,
            "ip_addresses_count": len(ip_addresses) if ip_addresses else 0,
            "results_count": len(items)
        }
    )

    return {
        "total": len(items),
        "items": items
    }


def _fetch_ip_info_async(
    client: Any,
    region_id: str,
    instance_ids: Optional[List[str]],
    ip_addresses: Optional[List[str]],
    ip_version: str
) -> List[Dict[str, Any]]:
    """异步查询 IP 实例信息"""
    async def _fetch():
        if ip_version == "ipv4":
            # EIP 查询
            return await client.fetch_instance_info(
                region_id=region_id,
                instance_ids=instance_ids,
                ip_address_list=ip_addresses,
                auto_accumulate=True
            )
        else:
            # IPv6 查询
            return await client.fetch_instance_info(
                region_id=region_id,
                instance_ids=instance_ids,
                ipv6_addresses=ip_addresses,
                auto_accumulate=True
            )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_fetch())
    finally:
        loop.close()


def _fetch_binding_info_async(
    client: Any,
    ip_version: str
) -> Any:  # pd.DataFrame
    """异步查询绑定实例信息"""
    async def _fetch():
        return await client.query_binded_info(
            return_raw=False,
        )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(_fetch())
    finally:
        loop.close()


# ========================================
# IP 地理位置查询功能 (通过 IP 反查账号和地域)
# ========================================

def batch_query_ip_location_by_accounts_async(
    operator_id: int,
    account_ids: List[int],
    ip_addresses: List[str]
) -> List[Dict[str, Any]]:
    """
    批量查询多个账号下 IP 的地理位置信息（并发执行）

    注意：参数校验已在 Schema 层完成（ip_addresses 长度 <= 10）

    Args:
        operator_id: 操作用户ID
        account_ids: 阿里云账号ID列表
        ip_addresses: IP 地址列表（最多10个，受阿里云 API 限制）

    Returns:
        [
            {
                "account_id": int,
                "en_name": str,
                "cn_name": str,
                "cloud_provider": str,
                "items": [  # 字段名改为 items
                    {
                        "InstanceId": str,  # 实例ID (EIP/IPv6/ECS)
                        "InstanceType": str,  # eip/ipv6/ecs
                        "InternetIp": str,  # IP地址
                        "Region": str  # 地域ID
                    }
                ],
                "error": str | None
            }
        ]
    """
    # 先批量获取所有账号信息
    accounts_map: Dict[int, Optional[Any]] = {
        acc_id: CloudAccountDAO.get_by_id(acc_id) for acc_id in account_ids
    }

    # 分离出有效的阿里云账号，用于并发查询
    valid_accounts = [
        acc for acc in accounts_map.values()
        if acc is not None and acc.cloud_provider == "aliyun"
    ]

    # 非阿里云或不存在的账号，直接构造错误结果
    results = []
    all_errors = []
    for acc_id in account_ids:
        account = accounts_map[acc_id]
        if not account or account.cloud_provider != "aliyun":
            error_msg = f"Account {acc_id} not found or not aliyun"
            results.append({
                "account_id": acc_id,
                "en_name": getattr(account, 'en_name', None),
                "cn_name": getattr(account, 'cn_name', None),
                "cloud_provider": getattr(account, 'cloud_provider', None),
                "items": [],  # 改为 items
                "error": error_msg
            })
            all_errors.append(f"[{acc_id}] {error_msg}")

    # 如果没有有效的账号，直接返回
    if not valid_accounts:
        return results

    async def _run_concurrent_queries():
        tasks = []
        metadata_list = []

        for account in valid_accounts:
            client = AntiDDoS(access_key=account.ak, secret_key=account.sk)
            client.strict = True
            # 注意：fetch_eip_location_batch_async 默认在 cn-hangzhou 区域调用
            # 因为 Anti-DDoS Public 服务的 API 不需要指定区域
            coro = client.fetch_eip_location_batch_async(
                ip_addresses=ip_addresses,
                region_id="cn-hangzhou",
                auto_accumulate=False
            )

            tasks.append(coro)
            metadata_list.append({
                "account_id": account.id,
                "en_name": account.en_name,
                "cn_name": account.cn_name,
                "cloud_provider": account.cloud_provider
            })

        # 并发执行，允许部分失败
        responses = await asyncio.gather(*tasks, return_exceptions=True)

        success_count_inner = 0
        for meta, resp in zip(metadata_list, responses):
            if isinstance(resp, Exception):
                error_str = (format_cid_error(resp) if isinstance(resp, CIDError)
                             else str(resp))
                results.append({**meta, "items": [], "error": error_str})  # 改为 items
                all_errors.append(f"[{meta['account_id']}] {error_str}")
            else:
                results.append({**meta, "items": resp, "error": None})  # 改为 items
                success_count_inner += 1

        return success_count_inner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        success_count = loop.run_until_complete(_run_concurrent_queries())
    finally:
        loop.close()

    total_accounts = len(account_ids)
    if success_count == total_accounts:
        status = "success"
        error_detail = None
    else:
        status = "partial_success" if success_count > 0 else "failed"
        error_detail = "; ".join(all_errors) if all_errors else None

    # 统一审计日志
    log_user_action(
        action='batch_query_ip_location',
        operator_id=operator_id,
        status=status,
        details={
            "queried_account_ids": account_ids,
            "queried_ip_addresses": ip_addresses,
            "success_count": success_count,
            "total_accounts": total_accounts
        },
        error=error_detail
    )

    return results


# ========================================
# IP 地理位置查询 + 自动获取详细信息（新接口）
# ========================================

def batch_query_ip_location_with_details(
    operator_id: int,
    account_ids: List[int],
    ip_addresses: List[str]
) -> List[Dict[str, Any]]:
    """
    批量查询多个账号下 IP 的地理位置并自动获取详细信息（每个账号一个线程）

    注意：此接口会先调用 AntiDDoS 定位 IP，然后自动调用 query_ip_instance_info 获取详细信息
    参数校验已在 Schema 层完成（ip_addresses 长度 <= 10）

    Args:
        operator_id: 操作用户ID
        account_ids: 阿里云账号ID列表
        ip_addresses: IP 地址列表（最多10个，受阿里云 API 限制）

    Returns:
        [
            {
                "account_id": int,
                "en_name": str,
                "cn_name": str,
                "cloud_provider": str,
                "items": [
                    {
                        "eip_id": str,  # 实例ID
                        "eip_address": str,  # IP地址
                        "eip_name": str,  # 名称
                        "target_instance_id": str | None,  # 绑定实例ID
                        "target_instance_name": str | None,  # 绑定实例名称
                        "instance_type": str,  # eip/ipv6/ecs
                        "region_id": str  # 地域ID
                    }
                ],
                "error": str | None
            }
        ]
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # 先批量获取所有账号信息
    accounts_map: Dict[int, Optional[Any]] = {
        acc_id: CloudAccountDAO.get_by_id(acc_id) for acc_id in account_ids
    }

    # 先调用 batch_query_ip_location_by_accounts_async 定位 IP
    location_results = batch_query_ip_location_by_accounts_async(
        operator_id=operator_id,
        account_ids=account_ids,
        ip_addresses=ip_addresses
    )

    def _query_account_details(loc_result):
        """单个账号查询详细信息"""
        account_id = loc_result["account_id"]
        account = accounts_map.get(account_id)

        if loc_result.get("error") or not loc_result.get("items") or not account:
            return loc_result

        # 收集每个地域下的 IP 地址（按地域分组）
        region_ip_map: Dict[str, List[str]] = {}
        for item in loc_result["items"]:
            region_id = item.get("Region")
            ip_address = item.get("InternetIp")

            if region_id and ip_address:
                if region_id not in region_ip_map:
                    region_ip_map[region_id] = []
                region_ip_map[region_id].append(ip_address)

        # 按地域查询详细信息
        all_items = []
        detailed_ips = set()
        for region_id, ips in region_ip_map.items():
            try:
                # 判断 IP 版本（根据第一个 IP 判断）
                ip_version = "ipv6" if ":" in ips[0] else "ipv4"

                # 直接调用内部函数，避免 Flask 应用上下文问题
                items = _query_ip_instance_info_internal(
                    account=account,
                    ip_version=ip_version,
                    region_id=region_id,
                    ip_addresses=ips
                )
                all_items.extend(items)
                detailed_ips.update(
                    str(it["eip_address"]) for it in items if it.get("eip_address")
                )
            except Exception as e:
                # 记录错误但不中断（CIDError 用结构化英文摘要，其余维持原样）
                error_str = format_cid_error(e) if isinstance(e, CIDError) else str(e)
                loc_result["error"] = f"Query details for region {region_id} failed: {error_str}"
                return loc_result

        # 详情查不到 ≠ 条目不存在：ECS 直挂公网 IP 等非 EIP 地址在 EIP/IPv6 表
        # 查不到详情，用定位条目兜底映射为同一契约结构，避免条目被静默丢弃
        # （2026-11-29 前端「定位有数据、with-details 为空」的根因）
        for item in loc_result["items"]:
            ip = item.get("InternetIp")
            if ip and ip not in detailed_ips:
                all_items.append({
                    "eip_id": None,
                    "eip_address": ip,
                    "eip_name": None,
                    "target_instance_id": item.get("InstanceId"),
                    "target_instance_name": item.get("InstanceName"),
                    "instance_type": item.get("InstanceType"),
                    "region_id": item.get("Region"),
                    "real_bandwidth": None,
                    "bandwidth_package_id": None,
                    "bandwidth_package_bandwidth": None,
                    "isp": None,
                })

        # 用详细信息（含兜底映射条目）替换原有的 items
        loc_result["items"] = all_items
        return loc_result

    # 使用线程池，并发查询每个账号的详细信息
    success_count = 0
    all_errors = []

    with ThreadPoolExecutor(max_workers=len(account_ids)) as executor:
        future_to_result = {
            executor.submit(_query_account_details, loc_result): loc_result
            for loc_result in location_results
        }

        for future in as_completed(future_to_result):
            try:
                result = future.result()
                idx = location_results.index(future_to_result[future])
                location_results[idx] = result

                if result.get("error") is None and result.get("items"):
                    success_count += 1
                elif result.get("error"):
                    all_errors.append(f"[{result['account_id']}] {result['error']}")
            except Exception as e:
                loc_result = future_to_result[future]
                error_msg = format_cid_error(e) if isinstance(e, CIDError) else str(e)
                loc_result["error"] = error_msg
                all_errors.append(f"[{loc_result['account_id']}] {error_msg}")

    total_accounts = len(account_ids)
    status = "success" if success_count == total_accounts else "partial_success" if success_count > 0 else "failed"

    error_detail = "; ".join(all_errors) if all_errors else None

    # 审计日志
    log_user_action(
        action='batch_query_ip_location_with_details',
        operator_id=operator_id,
        status=status,
        details={
            "queried_account_ids": account_ids,
            "queried_ip_addresses": ip_addresses,
            "success_count": success_count,
            "total_accounts": total_accounts
        },
        error=error_detail
    )

    return location_results


def _normalize_ip_dataframe(df: Any, ip_version: str) -> Any:
    """统一字段名称"""
    if ip_version == "ipv4":
        # 阿里云 EIP 字段映射
        column_mapping = {
            'AllocationId': 'eip_id',
            'IpAddress': 'eip_address',
            'Name': 'eip_name',
            'InstanceType': 'instance_type',
            'RegionId': 'region_id',
            'Bandwidth': 'real_bandwidth',
            'BandwidthPackageId': 'bandwidth_package_id',
            'BandwidthPackageBandwidth': 'bandwidth_package_bandwidth',
            'ISP': 'isp',
        }
    else:
        # 阿里云 IPv6 字段映射
        column_mapping = {
            'Ipv6AddressId': 'eip_id',
            'Ipv6Address': 'eip_address',
            'Ipv6AddressName': 'eip_name',
            'AssociatedInstanceType': 'instance_type',
            'InstanceId': 'target_instance_id',
            'InstanceName': 'target_instance_name',
            'RegionId': 'region_id',
            'RealBandwidth': 'real_bandwidth',
            # 'Bandwidth_Ipv6InternetBandwidthId': 'bandwidth_package_id',
            'Ipv6GatewayId': 'bandwidth_package_id',
            'Bandwidth_Bandwidth': 'bandwidth_package_bandwidth',
            'Ipv6Isp': 'isp',
        }

    return df.rename(columns=column_mapping)

def _filter_ip_fields(df: Any) -> Any:
    """过滤指定字段并处理空值"""
    import pandas as pd

    required_columns = [
        'eip_id',
        'eip_address',
        'eip_name',
        'target_instance_id',
        'target_instance_name',
        'instance_type',
        'region_id',
        'real_bandwidth',
        'bandwidth_package_id',
        'bandwidth_package_bandwidth',
        'isp'
    ]

    # 只保留存在的列，避免 KeyError
    existing_columns = [col for col in required_columns if col in df.columns]
    df = df[existing_columns]

    # 将 NaN 值替换为 None，以便在 JSON 序列化时转换为 null
    df = df.replace({pd.NA: None, pd.NaT: None, float('nan'): None})
    df = df.where(pd.notnull(df), None)

    return df


def query_volcengine_regions(account: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    获取火山云地域列表（调用 CloudInstanceHandler volcengine ECS.fetch_regions）

    地域列表为火山云全局数据，与具体账号无关：
    - 传入 account 时使用该账号凭证（必须为火山云账号）
    - 未传入时自动使用系统中第一个火山云账号

    Args:
        account: 云账号英文名（可选）

    Returns:
        List[Dict]: 地域列表，形如 [{'region_id': 'cn-beijing'}, ...]，按 region_id 排序。
                    火山云该接口不返回地域显示名，前端可直接以 region_id 作为展示值。
    """
    if account:
        cred_model = CloudAccountDAO.get_by_en_name(account)
        if not cred_model:
            raise ValidationError(f"云账号 '{account}' 不存在")
        if cred_model.cloud_provider != 'volcengine':
            raise ValidationError(f"账号 '{account}' 不是火山引擎账号")
    else:
        accounts, _ = CloudAccountDAO.list_accounts(cloud_provider='volcengine', page=1, per_page=1)
        if not accounts:
            raise ResourceNotFoundError("火山引擎账号")
        cred_model = accounts[0]

    client = VolcECS(access_key=cred_model.ak, secret_key=cred_model.sk)
    client.strict = True
    try:
        regions = asyncio.run(client.fetch_regions(raw_data=True))
    except CIDError as exc:
        logger.warning("volcengine regions query failed: %s",
                       format_cid_error(exc), extra={"cid_context": exc.to_dict()})
        raise translate_cid_error(exc) from exc
    # 排序保证前端下拉列表稳定
    return sorted(regions or [], key=lambda r: r.get('region_id', ''))


