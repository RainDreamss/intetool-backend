# app/schemas/cloud_tool_schema.py
from pydantic import BaseModel, field_validator, model_validator, Field
from typing import List, Optional

class BatchQueryRAMUsersRequest(BaseModel):
    account_ids: List[int]
    user_names: List[str]

    @field_validator('account_ids')
    def validate_account_ids(cls, v):
        if not v:
            raise ValueError("account_ids must not be empty")
        if len(v) > 10:
            raise ValueError("account_ids length must be <= 10")
        if len(set(v)) != len(v):
            raise ValueError("account_ids must not contain duplicates")
        return v

    @field_validator('user_names')
    def validate_user_names(cls, v):
        if not v:
            raise ValueError("user_names must not be empty")
        if len(v) > 30:
            raise ValueError("user_names length must be <= 30")
        if len(set(v)) != len(v):
            raise ValueError("user_names must not contain duplicates")

        # 只校验类型：必须是字符串，不能为空
        for name in v:
            if not isinstance(name, str):
                raise ValueError(f"Invalid username type: {type(name).__name__}, expected string")
            if not name.strip():
                raise ValueError("user_names must not contain empty strings")
        return v


class QueryIPInstanceInfoRequest(BaseModel):
    account_id: int
    ip_version: str = Field(..., description="IP version: 'ipv4' or 'ipv6'")
    region_id: str
    instance_ids: Optional[List[str]] = None
    ip_addresses: Optional[List[str]] = None

    @field_validator('ip_version')
    def validate_ip_version(cls, v):
        if v not in ["ipv4", "ipv6"]:
            raise ValueError("ip_version must be 'ipv4' or 'ipv6'")
        return v

    @field_validator('instance_ids', 'ip_addresses')
    def validate_lists(cls, v):
        if v is not None:
            if len(v) == 0:
                raise ValueError("List must not be empty")
            if len(v) > 100:
                raise ValueError("List length must be <= 100")
        return v

    # 跨字段的「二选一」校验必须用 model_validator(mode='after')，不能用 field_validator。
    #
    # 原因：instance_ids / ip_addresses 都声明为 Optional[...] = None，
    # 而 Pydantic v2 中「请求体未提供的字段」其默认值**不参与** field_validator
    # （除非显式 validate_default=True）。所以原先那两个 field_validator 永不执行 ——
    # 实测「两个过滤条件都不传」的请求会校验通过，进而走到
    # cloudinstancehandler/aliyun/VPC.py 的 else 分支，
    # 分页拉取该地域**全部** EIP，与本接口「查询指定 EIP」的本意相悖，
    # 且白白消耗云 API 配额、拖慢响应。
    #
    # model_validator(mode='after') 在全部字段校验完成后执行、能拿到完整实例，
    # 不受「默认值是否参与校验」的影响，是 Pydantic v2 官方推荐的跨字段校验方式。
    @model_validator(mode='after')
    def validate_has_at_least_one_filter(self):
        if self.instance_ids is None and self.ip_addresses is None:
            raise ValueError("Either instance_ids or ip_addresses must be provided")
        return self


class BatchQueryIPLocationRequest(BaseModel):
    account_ids: List[int]
    ip_addresses: List[str]

    @field_validator('account_ids')
    def validate_account_ids(cls, v):
        if not v:
            raise ValueError("account_ids must not be empty")
        if len(v) > 20:
            raise ValueError("account_ids length must be <= 20")
        if len(set(v)) != len(v):
            raise ValueError("account_ids must not contain duplicates")
        return v

    @field_validator('ip_addresses')
    def validate_ip_addresses(cls, v):
        if not v:
            raise ValueError("ip_addresses must not be empty")
        if len(v) > 10:
            raise ValueError("ip_addresses length must be <= 10 (Aliyun Anti-DDoS API limit)")
        if len(set(v)) != len(v):
            raise ValueError("ip_addresses must not contain duplicates")
        return v


class BatchQueryIPLocationWithDetailsRequest(BaseModel):
    """
    批量查询 IP 地理位置并自动获取详细信息
    """
    account_ids: List[int]
    ip_addresses: List[str]

    @field_validator('account_ids')
    def validate_account_ids(cls, v):
        if not v:
            raise ValueError("account_ids must not be empty")
        if len(v) > 20:
            raise ValueError("account_ids length must be <= 20")
        if len(set(v)) != len(v):
            raise ValueError("account_ids must not contain duplicates")
        return v

    @field_validator('ip_addresses')
    def validate_ip_addresses(cls, v):
        if not v:
            raise ValueError("ip_addresses must not be empty")
        if len(v) > 10:
            raise ValueError("ip_addresses length must be <= 10 (Aliyun Anti-DDoS API limit)")
        if len(set(v)) != len(v):
            raise ValueError("ip_addresses must not contain duplicates")
        return v
