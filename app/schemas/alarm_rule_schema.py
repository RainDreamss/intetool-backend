# app/schemas/alarm_rule_schema.py
"""告警规则模块（/api/alarm-rules）请求/响应契约。"""
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.schemas.common_schema import OptionalUTCDatetime, PaginationQuery


class AlarmSyncStartRequest(BaseModel):
    """POST /api/alarm-rules/sync 请求体：发起规则+关联展开同步（后台任务）。"""
    account: str = Field(..., min_length=1, max_length=100, description="云账号 en_name")
    page_size: Optional[int] = Field(default=None, ge=1, le=500,
                                     description="规则分页大小，缺省用服务端配置")
    sleep_seconds: Optional[float] = Field(default=None, ge=0, le=30,
                                           description="分页/展开限流休眠秒数（缺省 0）")


class AlarmSyncListQuery(PaginationQuery):
    """GET /api/alarm-rules/syncs 查询参数。"""
    account: Optional[str] = Field(default=None, min_length=1, max_length=100)
    status: Optional[Literal['pending', 'running', 'success', 'failed']] = None

    @field_validator('status', mode='before')
    @classmethod
    def _empty_status_as_none(cls, value):
        # 前端清空筛选框会提交空串；等价于不传（不过滤），避免误 400
        return None if value == '' else value


class AlarmRuleListQuery(PaginationQuery):
    """GET /api/alarm-rules 查询参数。"""
    account: str = Field(..., min_length=1, max_length=100)
    namespace: Optional[str] = Field(default=None, max_length=128,
                                     description="精确匹配（如 acs_ecs_dashboard / QCE.CVM）")
    keyword: Optional[str] = Field(default=None, max_length=200,
                                   description="alarm_id / alarm_name 模糊匹配")
    enabled: Optional[bool] = Field(default=None, description="按启停状态过滤")


class AlarmRuleResponse(BaseModel):
    """规则行出参（raw_json 不回显）。"""
    id: int
    account_en_name: str
    provider: Optional[str] = None
    sync_id: int
    alarm_id: str
    alarm_name: Optional[str] = None
    namespace: Optional[str] = None
    product_category: Optional[str] = None
    enabled: Optional[bool] = None
    rule_type_raw: Optional[str] = None
    regions: List[str] = Field(default_factory=list)


class AlarmRuleSyncResponse(BaseModel):
    """同步任务行出参（兼作前端轮询任务状态）。"""
    id: int
    account_en_name: str
    provider: Optional[str] = None
    status: str
    phase: Optional[str] = None
    progress: Optional[int] = 0
    rule_count: Optional[int] = 0
    assoc_count: Optional[int] = 0
    scope_counts: Optional[Dict[str, int]] = None
    error: Optional[str] = None
    warning: Optional[str] = None
    cancel_requested: bool = False
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    started_at: OptionalUTCDatetime = None
    finished_at: OptionalUTCDatetime = None
