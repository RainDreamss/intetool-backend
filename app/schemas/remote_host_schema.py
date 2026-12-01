from pydantic import BaseModel, field_validator, ConfigDict
from typing import Optional, List
from datetime import datetime
from app.schemas.common_schema import UTCDatetime, OptionalUTCDatetime
import re

# 常量与校验函数
HOST_PATTERN = r"^(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$|^([a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$"
HOST_REGEX = re.compile(HOST_PATTERN)

USERNAME_PATTERN = r"^[a-zA-Z][a-zA-Z0-9._-]{0,63}$"
USERNAME_REGEX = re.compile(USERNAME_PATTERN)


class RemoteHostBaseSchema(BaseModel):
    @staticmethod
    def validate_host(v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Host cannot be empty")
        if len(v) > 255:
            raise ValueError("Host must not exceed 255 characters")
        if not HOST_REGEX.match(v):
            raise ValueError("Host must be a valid IPv4 address or domain name")
        return v

    @staticmethod
    def validate_username(v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Username cannot be empty")
        if len(v) > 64:
            raise ValueError("Username must not exceed 64 characters")
        if not USERNAME_REGEX.match(v):
            raise ValueError("Username must start with a letter and contain only letters, digits, dots, underscores, or hyphens")
        return v

    @staticmethod
    def validate_password(v: str) -> str:
        if not v:
            raise ValueError("Password cannot be empty")
        if len(v) < 1 or len(v) > 256:
            raise ValueError("Password length must be between 1 and 256 characters")
        return v

    @staticmethod
    def validate_remark(v: Optional[str]) -> Optional[str]:
        if v is not None:
            v = v.strip()
            if len(v) > 256:
                raise ValueError("Remark must not exceed 256 characters")
        return v


# ==================== REQUEST SCHEMAS ====================

class RemoteHostCreateRequest(RemoteHostBaseSchema):
    host: str
    username: str
    password: str
    remark: Optional[str] = None

    @field_validator('host')
    def _validate_host(cls, v):
        return cls.validate_host(v)

    @field_validator('username')
    def _validate_username(cls, v):
        return cls.validate_username(v)

    @field_validator('password')
    def _validate_password(cls, v):
        return cls.validate_password(v)

    @field_validator('remark')
    def _validate_remark(cls, v):
        return cls.validate_remark(v)


class RemoteHostUpdateRequest(RemoteHostBaseSchema):
    host: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    remark: Optional[str] = None

    @field_validator('host')
    def _validate_host(cls, v):
        return cls.validate_host(v) if v is not None else v

    @field_validator('username')
    def _validate_username(cls, v):
        return cls.validate_username(v) if v is not None else v

    @field_validator('password')
    def _validate_password(cls, v):
        return cls.validate_password(v) if v is not None else v

    @field_validator('remark')
    def _validate_remark(cls, v):
        return cls.validate_remark(v)


# ==================== RESPONSE SCHEMAS ====================

class RemoteHostResponse(BaseModel):
    id: int
    host: str
    username: str
    remark: Optional[str] = None
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None

    model_config = ConfigDict(from_attributes=True)


# ==================== REMOTE /etc/hosts RECORD SCHEMAS ====================

class HostsRecord(BaseModel):
    ip: str
    hostname: str


class AddHostsResult(BaseModel):
    ip: str
    hostname: str
    status: str  # "success", "skipped", "failed"
    reason: str


class DeleteHostsResult(AddHostsResult):
    pass


class ReadHostsResponse(BaseModel):
    records: List[HostsRecord]
    pagination: dict  # 可进一步细化为 PaginationSchema，但当前保持简单


class SearchHostsResponse(BaseModel):
    records: List[HostsRecord]
    pagination: dict