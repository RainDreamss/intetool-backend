# app/schemas/cloud_resource_schema.py
"""云资产清单模块（/api/resources）请求/响应契约。"""
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.common_schema import (OptionalUTCDatetime, PaginationQuery,
                                       UTCDatetime)


class ResourceSyncStartRequest(BaseModel):
    """POST /api/resources/sync 请求体：发起资产刷新（后台任务）。"""
    account: str = Field(..., min_length=1, max_length=100, description="云账号 en_name")
    page_size: Optional[int] = Field(default=None, ge=1, le=500,
                                     description="明细分页大小，缺省用各云默认值")
    sleep_seconds: Optional[float] = Field(default=None, ge=0, le=30,
                                           description="页间限流休眠秒数，缺省用各云默认值")


class ResourceListQuery(PaginationQuery):
    """GET /api/resources 查询参数。"""
    account: str = Field(..., min_length=1, max_length=100)
    resource_type: Optional[str] = Field(default=None, max_length=128)
    region: Optional[str] = Field(default=None, max_length=64)
    keyword: Optional[str] = Field(default=None, max_length=200,
                                   description="resource_id / resource_name 模糊匹配")
    status: Literal['active', 'gone', 'all'] = 'active'


class SyncListQuery(PaginationQuery):
    """GET /api/resources/syncs 查询参数。"""
    account: Optional[str] = Field(default=None, min_length=1, max_length=100)


class SummaryQuery(BaseModel):
    """GET /api/resources/summary 查询参数。"""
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
