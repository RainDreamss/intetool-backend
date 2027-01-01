# app/schemas/cloud_account_schema.py
from pydantic import BaseModel, field_validator, ConfigDict
from typing import Optional, List
import re

EN_NAME_PATTERN = r"^[a-z][a-z0-9_-]{2,63}$"
EN_NAME_REGEX = re.compile(EN_NAME_PATTERN)

class CloudAccountBase(BaseModel):
    @staticmethod
    def validate_en_name(v: str) -> str:
        if not EN_NAME_REGEX.match(v):
            raise ValueError("English name must be 3-64 chars, start with lowercase letter, and contain only lowercase letters, digits, underscores or hyphens.")
        return v

    @staticmethod
    def validate_cn_name(v: str) -> str:
        v = v.strip()
        if not v or len(v) > 64:
            raise ValueError("Chinese name must be 1–64 characters")
        return v

    @staticmethod
    def validate_ak_sk(v: str, field: str) -> str:
        if not v or len(v) < 8 or len(v) > 128:
            raise ValueError(f"{field} must be between 8 and 128 characters")
        return v

    @staticmethod
    def validate_allowed_roles(v: Optional[List[str]]) -> List[str]:
        if v is None:
            return ["admin"]
        if not isinstance(v, list) or not all(isinstance(r, str) for r in v):
            raise ValueError("allowed_roles must be a list of strings")
        valid_roles = {"admin", "oper", "user", "guest", "anonymous"}
        if not set(v).issubset(valid_roles):
            raise ValueError(f"Roles must be subset of {valid_roles}")
        return v

class CloudAccountCreateRequest(CloudAccountBase):
    cn_name: str
    en_name: str
    ak: str
    sk: str
    cloud_provider: Optional[str] = None
    allowed_roles: Optional[List[str]] = None

    @field_validator('en_name')
    def _validate_en_name(cls, v):
        return cls.validate_en_name(v)

    @field_validator('cn_name')
    def _validate_cn_name(cls, v):
        return cls.validate_cn_name(v)

    @field_validator('ak')
    def _validate_ak(cls, v):
        return cls.validate_ak_sk(v, "Access Key")

    @field_validator('sk')
    def _validate_sk(cls, v):
        return cls.validate_ak_sk(v, "Secret Key")

    @field_validator('allowed_roles')
    def _validate_allowed_roles(cls, v):
        return cls.validate_allowed_roles(v)

    @field_validator('cloud_provider')
    def _validate_cloud_provider(cls, v):
        if v is not None:
            valid_providers = {"huaweicloud", "aliyun", "tencentcloud", "volcengine"}
            if v not in valid_providers:
                raise ValueError(f"cloud_provider must be one of: {', '.join(sorted(valid_providers))}")
        return v

class CloudAccountUpdateRequest(CloudAccountBase):
    cn_name: Optional[str] = None
    ak: Optional[str] = None
    sk: Optional[str] = None
    cloud_provider: Optional[str] = None
    allowed_roles: Optional[List[str]] = None

    @field_validator('cn_name')
    def _validate_cn_name(cls, v):
        if v is not None:
            return cls.validate_cn_name(v)
        return v

    @field_validator('ak')
    def _validate_ak(cls, v):
        if v is not None:
            return cls.validate_ak_sk(v, "Access Key")
        return v

    @field_validator('sk')
    def _validate_sk(cls, v):
        if v is not None:
            return cls.validate_ak_sk(v, "Secret Key")
        return v

    @field_validator('allowed_roles')
    def _validate_allowed_roles(cls, v):
        return cls.validate_allowed_roles(v)

    @field_validator('cloud_provider')
    def _validate_cloud_provider(cls, v):
        if v is not None:
            valid_providers = {"huaweicloud", "aliyun", "tencentcloud", "volcengine"}
            if v not in valid_providers:
                raise ValueError(f"cloud_provider must be one of: {', '.join(sorted(valid_providers))}")
        return v

class CloudAccountResponse(BaseModel):
    id: int
    cn_name: str
    en_name: str
    cloud_provider: Optional[str] = None
    allowed_roles: List[str]
    created_at: Optional[str] = None  # +00:00 ISO；2027-01-01 补列前的存量行为 null

    model_config = ConfigDict(from_attributes=True)