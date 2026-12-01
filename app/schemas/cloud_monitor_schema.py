# app/schemas/cloud_monitor_schema.py
"""Schema for Cloud Monitor (BWP/EIP Bandwidth)"""

from pydantic import BaseModel, Field, field_validator
from typing import Optional, Union, List
from datetime import datetime


# ==================== Request Schemas ==================== #

class BandwidthQueryRequest(BaseModel):
    """查询带宽排行请求参数"""
    account: str = Field(..., description="云账号英文名")
    id: str = Field(..., description="共享带宽包/全球带宽包 ID")
    direction: str = Field(..., description="流量方向：in（入）或 out（出）")
    datetime: Optional[str] = Field(
        None,
        description="查询时间，格式：YYYY-MM-DDTHH:MM（如 2024-06-15T14:30）。为空则使用当前时间"
    )
    display_size: int = Field(100, ge=1, le=1000, description="返回结果数量限制")
    keyword: str = Field("", description="实例名称关键字过滤")
    match_type: str = Field("contain", description="匹配类型：prefix（前缀匹配）或 contain（包含匹配）")
    region_id: Optional[str] = Field(None, description="地域ID（阿里云、火山云需要；华为云全球带宽包不需要）")
    statistics_approach: str = Field("max", description="统计方式：last（最新值）、max（最大值）、min（最小值）、avg（平均值）、max_95（95分位值）、sum（总和）、all（全部）")

    @field_validator('direction')
    def validate_direction(cls, v):
        if v not in ['in', 'out']:
            raise ValueError("方向必须为 'in' 或 'out'")
        return v

    @field_validator('datetime')
    def validate_datetime(cls, v):
        if v:
            try:
                dt = datetime.strptime(v, "%Y-%m-%dT%H:%M")
            except ValueError:
                raise ValueError("时间格式错误，应为 YYYY-MM-DDTHH:MM")

            # 校验时间不能超过当前时间
            now = datetime.now()
            if dt > now:
                raise ValueError("查询时间不能超过当前时间")

            # 校验时间范围（默认限制为最近 30 天，具体限制由服务层根据云厂商决定）
            time_diff = now - dt
            if time_diff.days > 30:
                raise ValueError("查询时间不能早于 30 天前（建议不超过 30 天，具体限制取决于云厂商）")

            return v
        return v

    @field_validator('match_type')
    def validate_match_type(cls, v):
        if v not in ['prefix', 'contain']:
            raise ValueError("匹配类型必须为 'prefix' 或 'contain'")
        return v

    @field_validator('statistics_approach')
    def validate_statistics_approach(cls, v):
        allowed_approaches = ['last', 'max', 'min', 'avg', 'max_95', 'sum']
        if v not in allowed_approaches:
            raise ValueError(f"统计方式必须是 {allowed_approaches} 中的一个")
        return v

    def get_query_time(self) -> datetime:
        """解析并返回查询时间"""
        if self.datetime:
            return datetime.strptime(self.datetime, "%Y-%m-%dT%H:%M")
        return datetime.now()


class BandwidthPackageListRequest(BaseModel):
    """查询带宽包列表请求参数（一次性返回全部，供前端/用户选择，无需手动输入ID）"""
    account: str = Field(..., description="云账号英文名")
    region_id: Optional[str] = Field(
        None,
        description="地域ID（阿里云、火山云必填；华为云全球带宽包不区分地域，忽略此参数，一次性获取全部）"
    )


# ==================== Response Schemas ==================== #

class BandwidthPackageItem(BaseModel):
    """单条带宽包记录（统一阿里云 CBWP 与华为云 GBWP 字段）"""
    bandwidth_spec: Optional[int] = Field(None, description="带宽包规格 (Mbps)")
    id: Optional[str] = Field(None, description="带宽包ID")
    name: Optional[str] = Field(None, description="带宽包名称")
    isp: Optional[str] = Field(None, description="运营商/线路")
    region: Optional[str] = Field(
        None,
        description="地域（阿里云 RegionId / 华为云 access_site）"
    )


class BandwidthRecord(BaseModel):
    """单条带宽记录（统一阿里云和华为云字段）"""
    # 核心字段（所有云厂商必须有）
    eip_id: str = Field(..., description="EIP/GEIP ID")
    eip_address: str = Field(..., description="IP 地址")
    eip_name: Optional[str] = Field(None, description="EIP/GEIP 名称")

    # 绑定实例信息
    target_instance_id: Optional[str] = Field(None, description="绑定实例/设备 ID")
    target_instance_name: Optional[str] = Field(None, description="绑定实例/设备名称")
    instance_type: Optional[str] = Field(None, description="实例类型（ECS/PORT/ELB等）")

    # 带宽指标
    query_bandwidth: Optional[float] = Field(None, description="查询时段带宽峰值 (Mbps)")
    previous_day_bandwidth: Optional[float] = Field(None, description="昨日同时段带宽峰值 (Mbps)")
    bandwidth_delta: Optional[float] = Field(None, description="带宽差值 (Mbps)")

    # 扩展字段（云厂商特有）
    access_site: Optional[str] = Field(None, description="接入点（华为云）")


class AliyunBandwidthSummary(BaseModel):
    """阿里云带宽汇总信息"""
    total_current_mbps: float = Field(..., description="当前总带宽 (Mbps)")
    total_ratio_percent: float = Field(..., description="总占比 (%)")
    bandwidth_spec_mbps: int = Field(..., description="带宽包规格 (Mbps)")
    cbwp_name: str = Field(..., description="带宽包名称")


class BandwidthQueryResponse(BaseModel):
    """带宽查询响应"""
    has_data: bool = Field(..., description="是否有数据")
    table_data: List[BandwidthRecord] = Field([], description="带宽记录列表")
    summary: Optional[AliyunBandwidthSummary] = Field(
        None,
        description="汇总信息（华为云暂无）"
    )
