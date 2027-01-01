# app/schemas/alarm_scan_schema.py
"""告警扫描模块（/api/scans、/api/scan-profiles、/api/alarm-ns-type-map、
/api/scan-schedules、/api/scan-shields）契约。"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.common_schema import OptionalUTCDatetime, PaginationQuery

Disposition = Literal['new', 'shielded', 'expired']


def _split_disposition_filter(value):
    """查询参数 disposition：逗号分隔多值 → list（缺省 new,expired）。"""
    if value is None or value == '':
        return ['new', 'expired']
    if isinstance(value, str):
        return [p.strip() for p in value.split(',') if p.strip()]
    return value


def _validate_future_expires_at(value):
    """非空 expires_at 必须晚于当前时间；naive 输入按 UTC 解释。"""
    if value is None:
        return value
    now = datetime.now(timezone.utc)
    candidate = (value if value.tzinfo is not None
                 else value.replace(tzinfo=timezone.utc))
    if candidate <= now:
        raise ValueError('expires_at 必须晚于当前时间')
    return value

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


class ScanProfileResolveQuery(BaseModel):
    account: str = Field(..., min_length=1, max_length=100)


class ScanProfileResolveResponse(BaseModel):
    """账号当前生效 profile 的显式解析结果（同自动解析链，只读）。"""
    account_en_name: str
    provider: str
    resolved: Optional[ScanProfileResponse] = None
    source: Literal['account', 'provider_default', 'none']


# 模式 × 字段矩阵：字段「携带」= 值非 None 且非空（空列表 / 空串视为未提供）。
# all 不消费任何条件字段；filtered 按条件筛选并支持例外项；selected 按显式 id
# 并在其基础上扣减例外项。excluded_resource_ids 对 filtered/selected 两模式生效。
_MODE_ALLOWED_FIELDS = {
    'all': frozenset(),
    'filtered': frozenset({'resource_types', 'regions', 'keyword',
                           'excluded_resource_ids'}),
    'selected': frozenset({'resource_ids', 'excluded_resource_ids'}),
}
_SCOPE_CONDITION_FIELDS = ('resource_types', 'regions', 'keyword',
                           'resource_ids', 'excluded_resource_ids')


def _is_provided(value):
    """空值（None / 空列表 / 空串）一律视为未提供条件。"""
    return value is not None and value != '' and value != []


class ScanScope(BaseModel):
    """扫描范围：all=全量 / filtered=存筛选条件（万级全选） / selected=显式 id。

    各模式消费与禁用的字段（携带=值非空，空值视为未提供）：
      - all：不消费任何条件字段；携带任一条件字段返回 400；
      - filtered：消费 resource_types / regions / keyword / excluded_resource_ids；
        禁止 resource_ids；
      - selected：必须携带非空 resource_ids，消费 excluded_resource_ids；
        禁止 resource_types / regions / keyword。

    excluded_resource_ids 在 filtered 与 selected 下均作为例外项扣减候选集。
    """
    mode: Literal['all', 'filtered', 'selected'] = 'all'
    resource_types: Optional[List[str]] = Field(default=None, max_length=1000)
    regions: Optional[List[str]] = Field(default=None, max_length=200)
    keyword: Optional[str] = Field(default=None, max_length=200)
    resource_ids: Optional[List[str]] = Field(default=None, max_length=1000)
    excluded_resource_ids: Optional[List[str]] = Field(default=None, max_length=1000)

    @model_validator(mode='after')
    def _check_mode_fields(self):
        if self.mode == 'selected' and not self.resource_ids:
            raise ValueError("scope.mode='selected' requires non-empty resource_ids")
        allowed = _MODE_ALLOWED_FIELDS[self.mode]
        for name in _SCOPE_CONDITION_FIELDS:
            if name in allowed or not _is_provided(getattr(self, name)):
                continue
            raise ValueError(
                f"scope field '{name}' is not allowed when mode='{self.mode}'")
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


class ScanShieldCreateRequest(BaseModel):
    """创建屏蔽（POST 为 upsert：同账号+资源已有行时复活并覆盖字段）。"""
    account_en_name: str = Field(..., min_length=1, max_length=100)
    resource_id: str = Field(..., min_length=1, max_length=255)
    resource_name: Optional[str] = Field(default=None, max_length=512)
    reason: str = Field(..., min_length=1)
    expires_at: OptionalUTCDatetime = Field(
        default=None, description="NULL = 永久屏蔽；非空必须晚于当前时间")

    @field_validator('expires_at')
    @classmethod
    def _check_expires_at(cls, v):
        return _validate_future_expires_at(v)


class ScanShieldUpdateRequest(BaseModel):
    """更新屏蔽：只更新显式提供的字段。

    expires_at 显式 null = 转为永久屏蔽；resource_name 显式 null = 清空快照。
    """
    reason: Optional[str] = Field(default=None, min_length=1)
    expires_at: OptionalUTCDatetime = None
    resource_name: Optional[str] = Field(default=None, max_length=512)

    @field_validator('expires_at')
    @classmethod
    def _check_expires_at(cls, v):
        return _validate_future_expires_at(v)

    @model_validator(mode='after')
    def _require_effective_field(self):
        # reason 为 NOT NULL 列，显式 null 视为未提供；expires_at / resource_name
        # 的显式 null 是有效操作（转永久 / 清空快照）
        if (self.reason is None
                and 'expires_at' not in self.model_fields_set
                and 'resource_name' not in self.model_fields_set):
            raise ValueError('至少提供一个要修改的字段')
        return self


class ScanShieldListQuery(PaginationQuery):
    account_en_name: Optional[str] = Field(default=None, max_length=100)
    resource_id: Optional[str] = Field(default=None, max_length=255,
                                       description="资源 ID 精确过滤（按键定位单行用）")
    status: Literal['active', 'expired', 'released', 'revoked', 'all'] = 'all'


class ScanShieldResponse(BaseModel):
    id: int
    account_en_name: str
    resource_id: str
    resource_name: Optional[str] = None
    reason: str
    expires_at: OptionalUTCDatetime = None
    status: str
    effective_status: str
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None


class ScanListQuery(PaginationQuery):
    account: Optional[str] = Field(default=None, max_length=100)
    status: Optional[Literal['pending', 'running', 'success', 'failed']] = None

    @field_validator('status', mode='before')
    @classmethod
    def _empty_status_as_none(cls, value):
        # 前端清空筛选框会提交空串；等价于不传（不过滤），避免误 400
        return None if value == '' else value


class FindingListQuery(PaginationQuery):
    finding_type: Optional[Literal['UNCOVERED', 'SUSPECTED_COVERED']] = None
    resource_type: Optional[str] = Field(default=None, max_length=128)
    region: Optional[str] = Field(default=None, max_length=64)
    keyword: Optional[str] = Field(default=None, max_length=200)
    disposition: List[Disposition] = Field(
        default_factory=lambda: ['new', 'expired'],
        description="逗号分隔多值 new/shielded/expired；缺省 new,expired（隐藏已屏蔽）")

    @field_validator('disposition', mode='before')
    @classmethod
    def _split_disposition(cls, v):
        return _split_disposition_filter(v)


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
    # 详情接口追加（additive）：finding 派生态三桶计数，随当前屏蔽与时间实时计算
    disposition_summary: Optional[Dict[str, int]] = None
    created_by: Optional[int] = None
    created_at: OptionalUTCDatetime = None
    started_at: OptionalUTCDatetime = None
    finished_at: OptionalUTCDatetime = None


class ScanExportQuery(BaseModel):
    """GET /api/scans/<id>/export 查询参数。"""
    finding_type: Optional[Literal['UNCOVERED', 'SUSPECTED_COVERED']] = Field(
        default=None, description="缺省导出全部 finding")
    disposition: List[Disposition] = Field(
        default_factory=lambda: ['new', 'expired'],
        description="逗号分隔多值 new/shielded/expired；缺省 new,expired（隐藏已屏蔽）")

    @field_validator('disposition', mode='before')
    @classmethod
    def _split_disposition(cls, v):
        return _split_disposition_filter(v)


class ScanFindingResponse(BaseModel):
    id: int
    scan_id: int
    resource_id: str
    resource_name: Optional[str] = None
    resource_type: Optional[str] = None
    region: Optional[str] = None
    finding_type: str
    suspect_reason: Optional[List[Dict[str, Any]]] = None
    # 读取时派生态（additive）：new / shielded / expired
    disposition: str = 'new'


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
