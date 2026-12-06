# app/schemas/cloud_resource_schema.py
"""云资产清单模块（/api/resources）请求/响应契约。"""
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.schemas.common_schema import (OptionalUTCDatetime, PaginationQuery,
                                       UTCDatetime)

# 多值筛选单值上限（IN 子句长度防御；各云资源类型/地域总数远低于此）
_MULTI_VALUE_LIMIT = 100
_ResourceTypeValue = Annotated[str, StringConstraints(min_length=1, max_length=128)]
_RegionValue = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class ResourceSyncStartRequest(BaseModel):
    """POST /api/resources/sync 请求体：发起资产刷新（后台任务）。"""
    account: str = Field(..., min_length=1, max_length=100, description="云账号 en_name")
    page_size: Optional[int] = Field(default=None, ge=1, le=500,
                                     description="明细分页大小，缺省用各云默认值")
    sleep_seconds: Optional[float] = Field(default=None, ge=0, le=30,
                                           description="页间限流休眠秒数，缺省用各云默认值")


class ResourceFilterQuery(BaseModel):
    """资产列表 / 概览共用的筛选参数（两接口语义一致）。

    resource_type / region 为多值筛选（IN 语义）：
    - 重复同名参数：`?resource_type=A&resource_type=B`
    - 逗号分隔：`?resource_type=A,B`（两种写法可混用）
    - 单值即单元素列表，与原精确匹配行为兼容
    路由层用 request.args.getlist 取全量同名参数后传入；逗号拆分、去空白、
    空值归 None 在本层 validator 完成（校验只在 schemas 层）。
    """
    resource_type: Optional[List[_ResourceTypeValue]] = Field(
        default=None, max_length=_MULTI_VALUE_LIMIT,
        description="资源类型多值筛选（IN），缺省不过滤")
    region: Optional[List[_RegionValue]] = Field(
        default=None, max_length=_MULTI_VALUE_LIMIT,
        description="地域多值筛选（IN），缺省不过滤")
    keyword: Optional[str] = Field(default=None, max_length=200,
                                   description="resource_id / resource_name 模糊匹配")
    status: Literal['active', 'gone', 'all'] = 'active'

    @field_validator('resource_type', 'region', mode='before')
    @classmethod
    def _split_multi_value(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            v = [v]
        items = [part.strip() for item in v for part in str(item).split(',')]
        items = [part for part in items if part]
        return items or None  # `?resource_type=`（空串/纯逗号）视为未筛选


class ResourceListQuery(ResourceFilterQuery, PaginationQuery):
    """GET /api/resources 查询参数。"""
    account: str = Field(..., min_length=1, max_length=100)


class SyncListQuery(PaginationQuery):
    """GET /api/resources/syncs 查询参数。"""
    account: Optional[str] = Field(default=None, min_length=1, max_length=100)


class SummaryQuery(ResourceFilterQuery):
    """GET /api/resources/summary 查询参数。

    筛选参数与列表接口同语义，用于分布图随筛选联动（聚合在服务端 SQL 完成，
    万级资源不阻塞）。注意：active_count/gone_count 不受 status 参数影响
    （它们本身就是按 status 的拆分计数）；latest_sync 不受任何筛选影响。
    """
    account: str = Field(..., min_length=1, max_length=100)


class TagItem(BaseModel):
    key: str
    value: str = ""


class CountItem(BaseModel):
    group_name: Optional[str] = None
    count: int = 0


class CloudResourceResponse(BaseModel):
    """资产行出参（raw_json 不回显）。"""
    id: int
    account_en_name: str
    provider: Optional[str] = None
    resource_id: str
    resource_name: Optional[str] = None
    resource_type: Optional[str] = None
    region: Optional[str] = None
    zone: Optional[str] = None
    status_native: Optional[str] = None
    created_at_resource: OptionalUTCDatetime = None
    tags: List[TagItem] = Field(default_factory=list)
    status: str
    first_seen_at: OptionalUTCDatetime = None
    last_seen_at: OptionalUTCDatetime = None


class ResourceSyncResponse(BaseModel):
    """同步任务行出参（兼作前端轮询任务状态）。"""
    id: int
    account_en_name: str
    provider: Optional[str] = None
    status: str
    phase: Optional[str] = None
    progress: Optional[int] = 0
    expected_total: Optional[int] = None
    fetched_total: Optional[int] = None
    upserted_count: Optional[int] = None
    gone_count: Optional[int] = None
    summary_by_type: Optional[List[CountItem]] = None
    summary_by_region: Optional[List[CountItem]] = None
    error: Optional[str] = None
    cancel_requested: bool = False
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    started_at: OptionalUTCDatetime = None
    finished_at: OptionalUTCDatetime = None


class ResourceSummaryResponse(BaseModel):
    """GET /api/resources/summary 出参：概览计数 + 最近可用同步。"""
    account_en_name: str
    provider: Optional[str] = None
    active_count: int = 0
    gone_count: int = 0
    by_type: List[CountItem] = Field(default_factory=list)
    by_region: List[CountItem] = Field(default_factory=list)
    latest_sync: Optional[ResourceSyncResponse] = None
