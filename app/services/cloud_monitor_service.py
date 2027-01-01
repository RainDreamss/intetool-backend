# app/services/cloud_monitor_new_service.py
import datetime
import logging
import pandas as pd
import asyncio
from typing import Optional
from flask import current_app
from cloudinstancehandler.common.exceptions import CIDError
from app.dao.cloud_account_dao import CloudAccountDAO
from app.models.cloud_account import CloudAccount
from app.utils.api_response import api_response_custom
from app.exceptions import ResourceNotFoundError, ValidationError
from app.utils.cid_error import format_cid_error, translate_cid_error
from app.schemas.cloud_monitor_schema import (
    BandwidthRecord,
    AliyunBandwidthSummary,
    BandwidthQueryResponse
)
from cloudinstancehandler.common.funcs import get_time_range
from cloudinstancehandler.aliyun.VPC import EIP as AliyunEIP
from cloudinstancehandler.aliyun.VPC import CBWP as AliyunBWP
from cloudinstancehandler.hwyun.VPC import GEIP as HuaweiGEIP
from cloudinstancehandler.hwyun.VPC import GBWP as HuaweiGBWP
from cloudinstancehandler.volcengine.VPC import BandwidthPackage as VolcBandwidthPackage

logger = logging.getLogger("app.cloud_monitor")


class CloudMonitorService:
    @classmethod
    def query_bandwidth_rank(
        cls,
        account: str,
        bwp_id: str,
        direction: str,
        query_time: datetime.datetime,
        statistics_approach: str = 'max',
        display_size: int = 100,
        region_id: Optional[str] = None
    ):
        """
        查询共享带宽包内EIP带宽排行（新版）

        Args:
            account: 云账号英文名
            bwp_id: 共享带宽包ID
            direction: 流量方向 'in' 或 'out'
            query_time: 已解析的查询时间（由路由层验证并解析）
            display_size: 返回结果数量
            region_id: 地域ID（阿里云、火山云需要；华为云全球带宽包不需要）

        Returns:
            API响应（已格式化为统一结构）
        """

        try:
            cred_model: CloudAccount = CloudAccountDAO.get_by_en_name(account)
            if not cred_model:
                raise ValidationError(f"云账号 '{account}' 不存在")

            provider = cred_model.cloud_provider
            ak, sk = cred_model.ak, cred_model.sk

            if provider == 'aliyun':
                return cls._query_aliyun_bwp_rank(
                    ak=ak,
                    sk=sk,
                    bwp_id=bwp_id,
                    direction=direction,
                    query_time=query_time,
                    display_size=display_size,
                    statistics_approach=statistics_approach,
                    region_id=region_id
                )
            elif provider == 'huaweicloud':
                return cls._query_huawei_bwp_rank(
                    ak=ak,
                    sk=sk,
                    bwp_id=bwp_id,  # Huawei Cloud uses GBWP (Global Bandwidth Package)
                    direction=direction,
                    query_time=query_time,
                    statistics_approach=statistics_approach,
                    display_size=display_size
                )
            elif provider == 'volcengine':
                return cls._query_volc_bwp_rank(
                    ak=ak,
                    sk=sk,
                    bwp_id=bwp_id,
                    direction=direction,
                    query_time=query_time,
                    display_size=display_size,
                    statistics_approach=statistics_approach,
                    region_id=region_id
                )
            else:
                raise ValidationError(f"不支持的云服务商：{provider}")
        except CIDError as exc:
            logger.warning("cloud monitor bandwidth rank query failed: %s",
                           format_cid_error(exc), extra={"cid_context": exc.to_dict()})
            raise translate_cid_error(exc) from exc

    @classmethod
    def list_bandwidth_packages(
        cls,
        account: str,
        region_id: Optional[str] = None
    ):
        """
        查询带宽包列表（一次性返回全部，供前端/用户选择，无需手动输入带宽包ID）

        - 阿里云（CBWP）：需要提供地域 region_id，返回该地域下全部共享带宽包
        - 华为云（GBWP）：全球带宽包不区分地域，忽略 region_id，一次性返回全部
        - 火山云（BandwidthPackage）：需要提供地域 region_id，返回该地域下全部共享带宽包

        Args:
            account: 云账号英文名
            region_id: 地域ID（阿里云、火山云需要；华为云不需要）

        Returns:
            API响应（统一结构：bandwidth_spec / id / name / isp / region）
        """
        try:
            cred_model: CloudAccount = CloudAccountDAO.get_by_en_name(account)
            if not cred_model:
                raise ValidationError(f"云账号 '{account}' 不存在")

            provider = cred_model.cloud_provider
            ak, sk = cred_model.ak, cred_model.sk

            if provider == 'aliyun':
                return cls._list_aliyun_bandwidth_packages(ak=ak, sk=sk, region_id=region_id)
            elif provider == 'huaweicloud':
                return cls._list_huawei_bandwidth_packages(ak=ak, sk=sk)
            elif provider == 'volcengine':
                return cls._list_volc_bandwidth_packages(ak=ak, sk=sk, region_id=region_id)
            else:
                raise ValidationError(f"不支持的云服务商：{provider}")
        except CIDError as exc:
            logger.warning("cloud monitor bandwidth packages query failed: %s",
                           format_cid_error(exc), extra={"cid_context": exc.to_dict()})
            raise translate_cid_error(exc) from exc

    @classmethod
    def _list_aliyun_bandwidth_packages(cls, ak: str, sk: str, region_id: Optional[str]):
        """获取阿里云指定地域下的全部共享带宽包（CBWP），并映射为统一结构"""
        if not region_id:
            raise ValidationError("查询共享带宽包列表时阿里云 region_id 必填")

        bwp_client = AliyunBWP(ak, sk)
        bwp_client.strict = True
        # instance_ids 传空 -> 拉取该地域下全部 CBWP
        raw_records = asyncio.run(
            bwp_client.fetch_instance_info(
                region_id=region_id,
                auto_accumulate=False
            )
        )

        items = [
            {
                "bandwidth_spec": int(record.get('Bandwidth', 0) or 0),
                "id": record.get('BandwidthPackageId'),
                "name": record.get('Name', ''),
                "isp": record.get('ISP'),
                "region": record.get('RegionId'),
            }
            for record in (raw_records or [])
        ]

        return api_response_custom(
            status=200,
            data={"items": items}
        )

    @classmethod
    def _list_huawei_bandwidth_packages(cls, ak: str, sk: str):
        """获取华为云全部全球带宽包（GBWP，不区分地域），并映射为统一结构"""
        bwp_client = HuaweiGBWP(ak, sk)
        bwp_client.strict = True
        # instance_ids 传空 -> 一次性拉取全部 GBWP（客户端内部固定 cn-north-4）
        raw_records = bwp_client.fetch_instance_info(auto_accumulate=False)

        items = [
            {
                "bandwidth_spec": int(record.get('size', 0) or 0),
                "id": record.get('id'),
                "name": record.get('name', ''),
                "isp": record.get('isp'),
                "region": record.get('access_site'),
            }
            for record in (raw_records or [])
        ]

        return api_response_custom(
            status=200,
            data={"items": items}
        )

    @classmethod
    def _list_volc_bandwidth_packages(cls, ak: str, sk: str, region_id: Optional[str]):
        """获取火山云指定地域下的全部共享带宽包（BandwidthPackage），并映射为统一结构"""
        if not region_id:
            raise ValidationError("查询共享带宽包列表时火山引擎 region_id 必填")

        bwp_client = VolcBandwidthPackage(ak, sk)
        bwp_client.strict = True
        # instance_ids 传空 -> 拉取该地域下全部带宽包
        raw_records = asyncio.run(
            bwp_client.fetch_instance_info(
                region_id=region_id,
                auto_accumulate=False
            )
        )

        items = [
            {
                "bandwidth_spec": int(record.get('bandwidth', 0) or 0),
                "id": record.get('bandwidth_package_id'),
                "name": record.get('bandwidth_package_name', ''),
                "isp": record.get('isp'),
                "region": record.get('region_id'),
            }
            for record in (raw_records or [])
        ]

        return api_response_custom(
            status=200,
            data={"items": items}
        )

    @classmethod
    def _query_aliyun_bwp_rank(
        cls,
        ak: str,
        sk: str,
        bwp_id: str,
        direction: str,
        query_time: datetime.datetime,
        statistics_approach: str,
        display_size: int,
        region_id: Optional[str]
    ):
        """查询阿里云共享带宽包EIP带宽排行"""
        # 校验地域（与列表接口/火山排行一致：存在性校验）
        if not region_id:
            raise ValidationError("查询带宽排行时阿里云 region_id 必填")

        eip_client = AliyunEIP(ak, sk)
        eip_client.strict = True
        bwp_client = AliyunBWP(ak, sk)
        bwp_client.strict = True

        # 异步查询 BWP 信息
        asyncio.run(
            bwp_client.fetch_instance_info(
                region_id=region_id,
                instance_ids=[bwp_id],
                auto_accumulate=True
            )
        )
        
        if bwp_client.instance_info.empty:
            raise ResourceNotFoundError("共享带宽包", bwp_id)

        cbwp_info = bwp_client.instance_info.iloc[0]
        bandwidth_spec = int(cbwp_info.get('Bandwidth', 0))
        cbwp_name = str(cbwp_info.get('Name', ''))

        eips_df = bwp_client.extract_eip_from_ins_info()
        if eips_df.empty:
            raise ResourceNotFoundError("共享带宽包中的 EIP")

        eip_ids = eips_df['AllocationId'].tolist()

        asyncio.run(
            eip_client.fetch_instance_info(
                region_id=region_id,
                instance_ids=eip_ids,
                auto_accumulate=True
            )
        )

        if eip_client.instance_info.empty:
            raise ResourceNotFoundError("共享带宽包的 EIP 信息")

        time_range = get_time_range(
            start_offset_minutes=current_app.config["CLOUD_MONITOR_START_OFFSET_MINUTES"],
            end_datetime=query_time,
        )
        df_rank = asyncio.run(
            eip_client.get_eip_bandwidth_rank(
                time_range=time_range,
                direction=direction,
                # CID 2026-11 统一签名：Optional[List[str]]；对外 API 仍为 str，此处包成 list
                statistics_approach=[statistics_approach],
                display_size=display_size
            )
        )
        
        df_rank['proportion'] = (df_rank['query_bandwidth'] / bandwidth_spec * 100).round(2)
        queried_bandwidth_sum = df_rank['query_bandwidth'].sum().round(2)
        queried_bandwidth_proportion = (queried_bandwidth_sum/bandwidth_spec * 100).round(2)

        df_rank = cls._normalize_aliyun_dataframe(df_rank)
        df_rank = cls._filter_required_fields(df_rank)

        return api_response_custom(
            status=200,
            data={
                "bandwidth_package_attrs": {
                    "bandwidth_spec": bandwidth_spec,
                    "name": cbwp_name,
                    "id": bwp_id,
                    "queried_bandwidth_proportion": queried_bandwidth_proportion,
                    "queried_bandwidth_sum": queried_bandwidth_sum
                },
                "items": df_rank.to_dict(orient='records'),
            },
            
        )

    @classmethod
    def _query_huawei_bwp_rank(
        cls,
        ak: str,
        sk: str,
        bwp_id: str,
        direction: str,
        query_time: datetime.datetime,
        statistics_approach: str,
        display_size: int
    ):
        
        eip_client = HuaweiGEIP(ak, sk)
        eip_client.strict = True
        bwp_client = HuaweiGBWP(ak, sk)
        bwp_client.strict = True
        
        bwp_client.fetch_instance_info(
            instance_ids=[bwp_id]
        )
        
        if bwp_client.instance_info.empty:
            raise ResourceNotFoundError("共享带宽包", bwp_id)
        
        gbwp_info = bwp_client.instance_info.iloc[0]
        bandwidth_spec = int(gbwp_info.get('size', 0))
        cbwp_name = str(gbwp_info.get('name', ''))
        
        eip_client.fetch_instance_info(bandwidth_id_list=[bwp_id], auto_accumulate=True)

        time_range = get_time_range(
            start_offset_minutes=current_app.config["CLOUD_MONITOR_START_OFFSET_MINUTES"],
            end_datetime=query_time,
        )

        if eip_client.instance_info.empty:
            raise ResourceNotFoundError("华为云共享带宽中的 IP")
            
        df_rank = eip_client.get_eip_bandwidth_rank(
            time_range=time_range,
            direction=direction,
            # CID 2026-11 统一签名：Optional[List[str]]；对外 API 仍为 str，此处包成 list
            statistics_approach=[statistics_approach],
            display_size=display_size
        )
        
        df_rank['proportion'] = (df_rank['query_bandwidth'] / bandwidth_spec * 100).round(2)
        queried_bandwidth_sum = df_rank['query_bandwidth'].sum()
        queried_bandwidth_proportion = (queried_bandwidth_sum/bandwidth_spec * 100).round(2)

        df_rank = cls._normalize_huawei_dataframe(df_rank)
        df_rank = cls._filter_required_fields(df_rank)
        

        return api_response_custom(
            status=200,
            data={
                "bandwidth_package_attrs": {
                    "bandwidth_spec": bandwidth_spec,
                    "name": cbwp_name,
                    "id": bwp_id,
                    "queried_bandwidth_proportion": queried_bandwidth_proportion,
                    "queried_bandwidth_sum": queried_bandwidth_sum
                },
                "items": df_rank.to_dict(orient='records')
            }
        )

    @classmethod
    def _query_volc_bwp_rank(
        cls,
        ak: str,
        sk: str,
        bwp_id: str,
        direction: str,
        query_time: datetime.datetime,
        statistics_approach: str,
        display_size: int,
        region_id: Optional[str]
    ):
        """查询火山云共享带宽包EIP带宽排行"""
        if not region_id:
            raise ValidationError("查询带宽排行时火山引擎 region_id 必填")

        bwp_client = VolcBandwidthPackage(ak, sk)
        bwp_client.strict = True

        # 查询带宽包信息（异步）
        asyncio.run(
            bwp_client.fetch_instance_info(
                region_id=region_id,
                instance_ids=[bwp_id],
                auto_accumulate=True
            )
        )

        if bwp_client.instance_info.empty:
            raise ResourceNotFoundError("共享带宽包", bwp_id)

        cbwp_info = bwp_client.instance_info.iloc[0]
        bandwidth_spec = int(cbwp_info.get('bandwidth', 0) or 0)
        cbwp_name = str(cbwp_info.get('bandwidth_package_name', '') or '')

        # 火山云 get_eip_bandwidth_rank 内部已完成 EIP 展开、指标拉取与绑定信息补充
        time_range = get_time_range(
            start_offset_minutes=current_app.config["CLOUD_MONITOR_START_OFFSET_MINUTES"],
            end_datetime=query_time,
        )
        df_rank = asyncio.run(
            bwp_client.get_eip_bandwidth_rank(
                time_range=time_range,
                direction=direction,
                # CID 2026-11 统一签名：Optional[List[str]]；对外 API 仍为 str，此处包成 list
                statistics_approach=[statistics_approach],
                display_size=display_size
            )
        )

        # 带宽包内无EIP、或查询时段无指标数据时，底层返回空表（无列），需提前拦截避免 KeyError
        if df_rank.empty:
            raise ResourceNotFoundError("共享带宽包中的 EIP 或带宽监控数据")

        df_rank['proportion'] = (df_rank['query_bandwidth'] / bandwidth_spec * 100).round(2)
        queried_bandwidth_sum = df_rank['query_bandwidth'].sum().round(2)
        queried_bandwidth_proportion = (queried_bandwidth_sum / bandwidth_spec * 100).round(2)

        df_rank = cls._normalize_volc_dataframe(df_rank)
        df_rank = cls._filter_required_fields(df_rank)

        return api_response_custom(
            status=200,
            data={
                "bandwidth_package_attrs": {
                    "bandwidth_spec": bandwidth_spec,
                    "name": cbwp_name,
                    "id": bwp_id,
                    "queried_bandwidth_proportion": queried_bandwidth_proportion,
                    "queried_bandwidth_sum": queried_bandwidth_sum
                },
                "items": df_rank.to_dict(orient='records'),
            }
        )

    @classmethod
    def _normalize_aliyun_dataframe(cls, df):
        column_mapping = {
            'AllocationId': 'eip_id',
            'IpAddress': 'eip_address',
            'Name': 'eip_name',
            'InstanceType': 'instance_type',
        }
        df = df.rename(columns=column_mapping)
        return df

    @classmethod
    def _normalize_huawei_dataframe(cls, df):
        # 字段映射：将华为云原字段名映射为统一字段名
        column_mapping = {
            'id': 'eip_id',
            'ip_address': 'eip_address',
            'name': 'eip_name',
            'associate_instance_type': 'instance_type',
        }
        df = df.rename(columns=column_mapping)
        return df

    @classmethod
    def _normalize_volc_dataframe(cls, df):
        # 字段映射：将火山云原字段名映射为统一字段名
        column_mapping = {
            'allocation_id': 'eip_id',
            'eip_address': 'eip_address',
            'name': 'eip_name',          # 若底层保留了 EIP name 则映射
            'instance_type': 'instance_type',
        }
        df = df.rename(columns=column_mapping)
        # 兜底：底层 get_eip_bandwidth_rank 已回查并合并完整 EIP 详情（含 name），
        # 正常会映射出 eip_name；此处仅在极端情况下补空列，保证与阿里云/华为云响应结构一致
        if 'eip_name' not in df.columns:
            df['eip_name'] = None
        return df

    @classmethod
    def _filter_required_fields(cls, df):
        required_columns = [
            'eip_id',
            'eip_address',
            'eip_name',
            'target_instance_id',
            'target_instance_name',
            'instance_type',
            'query_bandwidth', # Mbps
            'previous_day_bandwidth', # Mbps
            'bandwidth_delta', # Mbps
            'proportion' # %
        ]

        # 只保留存在的列，避免 KeyError
        existing_columns = [col for col in required_columns if col in df.columns]
        df = df[existing_columns]

        # 将 NaN 值替换为 None，以便在 JSON 序列化时转换为 null
        df = df.replace({pd.NA: None, pd.NaT: None, float('nan'): None})
        df = df.where(pd.notnull(df), None)

        return df

    # @classmethod
    # def _convert_to_response(cls, df, display_size: int) -> BandwidthQueryResponse:
    #     """将DataFrame转换为响应对象"""
    #     if df.empty:
    #         return BandwidthQueryResponse(has_data=False, table_data=[])

    #     # 截取指定数量
    #     df = df.head(display_size)

    #     # 将 DataFrame 转换为字典列表（自动处理 NaN -> null）
    #     records_data = df.to_dict(orient='records')
    #     records = [BandwidthRecord(**record) for record in records_data]

    #     # 阿里云有汇总信息（从第一行提取）
    #     summary = None
    #     if 'total_current_mbps' in df.columns and not df['total_current_mbps'].isna().all():
    #         summary = AliyunBandwidthSummary(**df.iloc[0][['total_current_mbps', 'total_ratio_percent', 'bandwidth_spec_mbps', 'cbwp_name']].to_dict())

    #     return BandwidthQueryResponse(
    #         has_data=True,
    #         table_data=records,
    #         summary=summary
    #     )
