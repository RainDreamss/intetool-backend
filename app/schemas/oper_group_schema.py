# app/schemas/oper_group.py
from pydantic import BaseModel, field_validator, ConfigDict
from typing import Optional, List


def validate_nickname_like(v: Optional[str], field_name: str = "Field") -> Optional[str]:
    """
    类似 usernick 的校验：允许中文、英文、数字、空格、常见符号
    """
    if v is None:
        return v
    v = v.strip()
    if not v:
        raise ValueError(f"{field_name} cannot be empty")
    if len(v) > 64:
        raise ValueError(f"{field_name} must not exceed 64 characters")
    return v


def validate_str_length(value: Optional[str], max_len: int, field_name: str) -> Optional[str]:
    if value is not None and len(value) > max_len:
        raise ValueError(f"{field_name} must not exceed {max_len} characters")
    return value


# ================== Request Schemas ==================

class OperGroupBase(BaseModel):
    op_group: str
    owner: str
    backup_oper: Optional[str] = None
    description: Optional[str] = None

    @field_validator('op_group')
    def _validate_op_group(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Oper group name cannot be empty")
        if len(v) > 100:
            raise ValueError("Oper group name must not exceed 100 characters")
        return v

    @field_validator('owner')
    def _validate_owner(cls, v):
        return validate_nickname_like(v, "Owner")

    @field_validator('backup_oper')
    def _validate_backup_oper(cls, v):
        # backup_oper 可为空，但如果提供，也按 nickname 规则校验
        return validate_nickname_like(v, "Backup owner") if v is not None else v

    @field_validator('description')
    def _validate_description(cls, v):
        return validate_str_length(v, 1000, "Description")


class OperGroupCreateRequest(OperGroupBase):
    gid: int

    @field_validator('gid')
    def _validate_gid(cls, v):
        if v <= 0:
            raise ValueError("GID must be a positive integer")
        return v


class OperGroupUpdateRequest(BaseModel):
    op_group: Optional[str] = None
    owner: Optional[str] = None
    backup_oper: Optional[str] = None
    description: Optional[str] = None

    @field_validator('op_group')
    def _validate_op_group(cls, v):
        if v is not None:
            v = v.strip()
            if not v:
                raise ValueError("Oper group name cannot be empty")
            if len(v) > 100:
                raise ValueError("Oper group name must not exceed 100 characters")
        return v

    @field_validator('owner')
    def _validate_owner(cls, v):
        return validate_nickname_like(v, "Owner") if v is not None else v

    @field_validator('backup_oper')
    def _validate_backup_oper(cls, v):
        return validate_nickname_like(v, "Backup owner") if v is not None else v

    @field_validator('description')
    def _validate_description(cls, v):
        return validate_str_length(v, 1000, "Description")


# ================== Response Schema ==================

class OperGroupResponse(BaseModel):
    gid: int
    op_group: str
    owner: str
    backup_oper: Optional[str] = None
    description: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)