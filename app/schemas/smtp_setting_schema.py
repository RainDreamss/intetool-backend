# app/schemas/smtp_setting_schema.py
"""SMTP 发信配置（/api/smtp-settings）契约。

字段级错误消息用英文（机器层）；service 层用户可见消息用中文。
"""
from typing import Literal, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.schemas.common_schema import OptionalUTCDatetime, PaginationQuery

SecurityMode = Literal['ssl', 'starttls', 'none']


class SmtpSettingCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    host: str = Field(..., min_length=1, max_length=256)
    port: int = Field(default=465, ge=1, le=65535)
    security_mode: SecurityMode = 'ssl'
    username: str = Field(..., min_length=1, max_length=256)
    password: str = Field(..., min_length=1, max_length=256)
    from_name: Optional[str] = Field(default=None, max_length=128)
    is_active: bool = True

    @field_validator('from_name')
    def _normalize_from_name(cls, v):
        if v is None:
            return None
        v = v.strip()
        return v or None


class SmtpSettingUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    host: Optional[str] = Field(default=None, min_length=1, max_length=256)
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    security_mode: Optional[SecurityMode] = None
    username: Optional[str] = Field(default=None, min_length=1, max_length=256)
    password: Optional[str] = Field(default=None, max_length=256)
    from_name: Optional[str] = Field(default=None, max_length=128)
    is_active: Optional[bool] = None

    @field_validator('from_name')
    def _normalize_from_name(cls, v):
        if v is None:
            return None
        v = v.strip()
        return v or None

    @model_validator(mode='after')
    def _require_effective_field(self):
        if not self.model_fields_set:
            raise ValueError('至少提供一个要修改的字段')
        return self


class SmtpSettingTestRequest(BaseModel):
    to: EmailStr
    subject: Optional[str] = Field(default=None, max_length=200)
    content: Optional[str] = Field(default=None, max_length=2000)


class SmtpSettingListQuery(PaginationQuery):
    is_active: Optional[bool] = None


class SmtpSettingResponse(BaseModel):
    id: int
    name: str
    host: str
    port: int
    security_mode: str
    username: str
    from_name: Optional[str] = None
    is_active: bool
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None
    # 无任何密码字段