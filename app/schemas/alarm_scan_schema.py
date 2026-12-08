# app/schemas/alarm_scan_schema.py
"""告警扫描模块（/api/scans、/api/scan-profiles、/api/alarm-ns-type-map）契约。"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common_schema import OptionalUTCDatetime, PaginationQuery

_VALID_PROVIDERS = {"huaweicloud", "aliyun", "tencentcloud", "volcengine"}


class ScanProfileConfig(BaseModel):
    """profile 配置结构（与老脚本业务过滤规则一一对应，见计划文档 1.5 节）。"""
    resource_type_mode: Literal['exclude', 'include'] = 'exclude'
    resource_types: List[str] = Field(default_factory=list, max_length=1000)
    regions_excluded: List[str] = Field(default_factory=list, max_length=200)
    tag_substrings_excluded: List[str] = Field(default_factory=list, max_length=100)
    status_excluded: List[str] = Field(default_factory=list, max_length=100)
    resource_ids_excluded: List[str] = Field(default_factory=list, max_length=5000)
    # "视为已监控"白名单，支持 fnmatch 通配（如 ark-auto-*）
    resource_ids_treated_as_monitored: List[str] = Field(default_factory=list, max_length=5000)
    name_prefixes_excluded: List[str] = Field(default_factory=list, max_length=200)
    # 火山"全局规则覆盖类型"（老脚本临时黑名单语义），恒从扫描范围排除
    types_covered_by_global_rules: List[str] = Field(default_factory=list, max_length=1000)
    # 老脚本不区分规则启停（禁用规则关联也算已配置）；默认保持老行为
    require_rule_enabled: bool = False
    show_limit_per_type: int = Field(default=20, ge=1, le=500)


class ScanProfileCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    provider: str = Field(..., min_length=1)
    account_en_name: Optional[str] = Field(default=None, max_length=100,
                                           description="为空 = 云级默认 profile")
    config: ScanProfileConfig = Field(default_factory=ScanProfileConfig)
    is_active: bool = True

    @field_validator('provider')
    def _validate_provider(cls, v):
        if v not in _VALID_PROVIDERS:
            raise ValueError(f"provider must be one of: {', '.join(sorted(_VALID_PROVIDERS))}")
        return v


class ScanProfileUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    config: Optional[ScanProfileConfig] = None
    is_active: Optional[bool] = None


class ScanProfileListQuery(PaginationQuery):
    provider: Optional[str] = None
    account: Optional[str] = Field(default=None, max_length=100)


class ScanProfileResponse(BaseModel):
    id: int
    name: str
    provider: str
    account_en_name: Optional[str] = None
    config: ScanProfileConfig
    is_active: bool
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None


class ScanScope(BaseModel):
    """扫描范围：all=全量 / filtered=存筛选条件（万级全选） / selected=显式 id。"""
    mode: Literal['all', 'filtered', 'selected'] = 'all'
    resource_types: Optional[List[str]] = Field(default=None, max_length=1000)
    regions: Optional[List[str]] = Field(default=None, max_length=200)
    keyword: Optional[str] = Field(default=None, max_length=200)
    resource_ids: Optional[List[str]] = Field(default=None, max_length=1000)
    excluded_resource_ids: Optional[List[str]] = Field(default=None, max_length=1000)

    @model_validator(mode='after')
    def _check_selected_ids(self):
        if self.mode == 'selected' and not self.resource_ids:
            raise ValueError("scope.mode='selected' requires non-empty resource_ids")
        return self


class ScanStartRequest(BaseModel):
    account: str = Field(..., min_length=1, max_length=100)
    profile_id: Optional[int] = Field(default=None,
                                      description="缺省自动解析：账号级 active → 云级默认 → 空配置")
    scope: ScanScope = Field(default_factory=ScanScope)


class ScanScheduleCreateRequest(BaseModel):
    """创建定时扫描计划（每账号一条）。"""
    account: str = Field(..., min_length=1, max_length=100)
    interval_minutes: int = Field(..., ge=5, le=10080,
                                  description="扫描间隔（分钟），5 分钟 - 7 天")
    profile_id: Optional[int] = None
    scope: Optional[ScanScope] = Field(
        default=None, description="缺省 = ScanScope 默认值（mode=all）")
    enabled: bool = True


class ScanScheduleUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    interval_minutes: Optional[int] = Field(default=None, ge=5, le=10080)
    profile_id: Optional[int] = None
    scope: Optional[ScanScope] = None

    @model_validator(mode='after')
    def _require_effective_field(self):
        # profile_id / scope 的显式 null 是「清除」这一有效操作（可单独提交）；
        # enabled / interval_minutes 为 NOT NULL 列，null 只视为未提供
        if all(value is None for value in (
                self.enabled, self.interval_minutes,
                self.profile_id, self.scope)) and not (
                {'profile_id', 'scope'} & self.model_fields_set):
            raise ValueError('至少提供一个可更新字段')
        return self


class ScanScheduleListQuery(PaginationQuery):
    account: Optional[str] = Field(default=None, max_length=100)


class ScanScheduleResponse(BaseModel):
    id: int
    account_en_name: str
    enabled: bool
    interval_minutes: int
    profile_id: Optional[int] = None
    scope: Optional[ScanScope] = None
    last_run_at: OptionalUTCDatetime = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None


class ScanListQuery(PaginationQuery):
    account: Optional[str] = Field(default=None, max_length=100)


class FindingListQuery(PaginationQuery):
    finding_type: Optional[Literal['UNCOVERED', 'SUSPECTED_COVERED']] = None
    resource_type: Optional[str] = Field(default=None, max_length=128)
    region: Optional[str] = Field(default=None, max_length=64)
    keyword: Optional[str] = Field(default=None, max_length=200)


class ScanResponse(BaseModel):
    id: int
    account_en_name: str
    provider: Optional[str] = None
    resource_sync_id: Optional[int] = None
    alarm_sync_id: Optional[int] = None
    profile_id: Optional[int] = None
    scope: Optional[ScanScope] = None
    status: str
    phase: Optional[str] = None
    progress: Optional[int] = 0
    error: Optional[str] = None
    warning: Optional[str] = None
    cancel_requested: bool = False
    stats: Optional[Dict[str, Any]] = None
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    started_at: OptionalUTCDatetime = None
    finished_at: OptionalUTCDatetime = None


class ScanExportQuery(BaseModel):
    """GET /api/scans/<id>/export 查询参数。"""
    finding_type: Optional[Literal['UNCOVERED', 'SUSPECTED_COVERED']] = Field(
        default=None, description="缺省导出全部 finding")


class ScanFindingResponse(BaseModel):
    id: int
    scan_id: int
    resource_id: str
    resource_name: Optional[str] = None
    resource_type: Optional[str] = None
    region: Optional[str] = None
    finding_type: str
    suspect_reason: Optional[List[Dict[str, Any]]] = None


class NsTypeMapCreateRequest(BaseModel):
    provider: str = Field(..., min_length=1)
    namespace: str = Field(..., min_length=1, max_length=128)
    resource_type_pattern: str = Field(..., min_length=1, max_length=256,
                                       description="SQL LIKE 通配（% 任意串、_ 单字符）")
    note: Optional[str] = Field(default=None, max_length=512)

    @field_validator('provider')
    def _validate_provider(cls, v):
        if v not in _VALID_PROVIDERS:
            raise ValueError(f"provider must be one of: {', '.join(sorted(_VALID_PROVIDERS))}")
        return v


class NsTypeMapUpdateRequest(BaseModel):
    namespace: Optional[str] = Field(default=None, min_length=1, max_length=128)
    resource_type_pattern: Optional[str] = Field(default=None, min_length=1, max_length=256)
    note: Optional[str] = Field(default=None, max_length=512)


class NsTypeMapResponse(BaseModel):
    id: int
    provider: str
    namespace: str
    resource_type_pattern: str
    note: Optional[str] = None
