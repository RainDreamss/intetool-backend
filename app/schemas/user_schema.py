# app/schemas/user.py
from pydantic import BaseModel, field_validator, EmailStr, ConfigDict
from typing import Optional
from datetime import datetime
from app.schemas.common_schema import UTCDatetime, OptionalUTCDatetime
import re

USERNAME_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_]{2,63}$"
USERNAME_REGEX = re.compile(USERNAME_PATTERN)

# Request #
class UserBaseSchema(BaseModel):
    @staticmethod
    def validate_username(v: str) -> str:
        if not USERNAME_REGEX.match(v):
            raise ValueError("Username must be 3-64 characters long, start with a letter, and contain only letters, digits, or underscores.")
        return v
    
    @staticmethod
    def validate_password_strength(v: str) -> str:
        if len(v) < 8 or len(v) > 128:
            raise ValueError("Password must be between 8 and 128 characters")
        
        has_lower = any(c.islower() for c in v)
        has_upper = any(c.isupper() for c in v)
        has_digit = any(c.isdigit() for c in v)
        has_special = any(c in "!@#$%^&*()_+-=[]{}|;:,.<>?/~`" for c in v)
        
        if sum([has_lower, has_upper, has_digit, has_special]) < 2:
            raise ValueError("Password must contain at least two of: uppercase, lowercase, digit, or special character")
        return v
    
    @staticmethod
    def validate_usernick(v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("Nickname cannot be empty")
        if len(v) > 64:
            raise ValueError("Nickname must not exceed 64 characters")
        return v
    
    @staticmethod
    def validate_role(v: str) -> str:
        allowed = {"admin", "oper", "user", "guest"}
        if v not in allowed:
            raise ValueError(f"Role must be one of {allowed}")
        return v

    # @staticmethod
    # def validate_description(v: Optional[str]) -> Optional[str]:
    #     if v and len(v) > 256:
    #         raise ValueError("Description must not exceed 256 characters")
    #     return v
    
    @staticmethod
    def validate_str_length(value: Optional[str], max_len: int, field_name: str) -> Optional[str]:
        if value is not None and len(value) > max_len:
            raise ValueError(f"{field_name} must not exceed {max_len} characters")
        return value

class UserLoginRequest(BaseModel):
    username: str
    password: str

class UserResetPasswordRequest(UserBaseSchema):
    old_password: str
    new_password: str

    @field_validator('old_password')
    def _validate_old_password(cls, v):
        if len(v) < 1 or len(v) > 128:
            raise ValueError("Invalid old password length")
        return v

    @field_validator('new_password')
    def validate_new_password(cls, v):
        return cls.validate_password_strength(v)

class UserUpdateProfileRequest(UserBaseSchema):
    """用户更新自己的数据"""
    usernick: Optional[str] = None
    email: Optional[EmailStr] = None
    descript: Optional[str] = None

    @field_validator('usernick')
    def _validate_usernick(cls, v):
        return cls.validate_usernick(v)
    
    @field_validator('email')
    def _validate_email_length(cls, v):
        return cls.validate_str_length(v, 256, 'Email')
    
    @field_validator('descript')
    def _validate_descript(cls, v):
        return cls.validate_str_length(v, 256, 'Description')

class AdminCreateUserRequest(UserBaseSchema):
    username: str
    password: str
    usernick: str = "User"
    role: str = "user"
    email: Optional[EmailStr] = None
    descript: Optional[str] = None
    # 是否将凭据发送到用户邮箱，默认关（前端勾选控制）
    notify_email: bool = False

    @field_validator('username')
    def _validate_username(cls, v):
        return cls.validate_username(v)

    @field_validator('password')
    def _validate_password(cls, v):
        return cls.validate_password_strength(v)
    
    @field_validator('usernick')
    def _validate_usernick(cls, v):
        return cls.validate_usernick(v)
        
    @field_validator('role')
    def _validate_role(cls, v):
        return cls.validate_role(v)
    
    @field_validator('email')
    def _validate_email_length(cls, v):
        return cls.validate_str_length(v, 256, 'Email')
    
    @field_validator('descript')
    def validate_descript_length(cls, v):
        return cls.validate_str_length(v, 256, 'Description')

class AdminResetPasswordRequest(UserBaseSchema):
    """管理员允许更新所有用户的密码"""
    new_password: Optional[str] = None
    # 是否将新密码发送到用户邮箱，默认关（前端勾选控制）
    notify_email: bool = False

    @field_validator('new_password')
    def _validate_password(cls, v):
        # 字段声明为 Optional[str] = None，但**显式传 null** 时 Pydantic 仍会执行本 validator
        # （仅「完全不提供该键」时才因默认值不参与校验而跳过）。
        # 此时 v 为 None，validate_password_strength 内的 len(v) 会抛 TypeError -> 500。
        # 前置守卫把它拉回语义正确的 400。
        # 注意：不改成必填字段 —— 那会让「请求缺 new_password 键」也变 400，属额外行为变更。
        if v is None:
            raise ValueError("new_password is required")
        return cls.validate_password_strength(v)

class AdminUpdateProfileRequest(UserBaseSchema):
    """管理员允许更新所有用户除username外的信息"""
    usernick: Optional[str] = None
    role: Optional[str] = None
    email: Optional[EmailStr] = None
    descript: Optional[str] = None
    is_active: Optional[bool] = None  # 允许直接启用/停用

    @field_validator('usernick')
    def _validate_usernick(cls, v):
        return cls.validate_usernick(v)

    @field_validator('role')
    def _validate_role(cls, v):
        return cls.validate_role(v)
    
    @field_validator('email')
    def _validate_email(cls, v):
        return cls.validate_str_length(v, 256, 'Email')
    
    @field_validator('descript')
    def _validate_descript(cls, v):
        return cls.validate_str_length(v, 256, 'Description')
        
# Response #
class UserResponse(BaseModel):
    id: int
    username: str
    usernick: str
    role: str
    email: Optional[str] = None
    descript: Optional[str] = None
    is_active: bool
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None
    last_login_at: OptionalUTCDatetime = None

    model_config = ConfigDict(from_attributes=True)

class TokenResponse(BaseModel):
    token: str
    token_type: str = "bearer"


class AuthUserResponse(BaseModel):
    id: int
    username: str
    usernick: str
    role: str
    email: Optional[str] = None
    descript: Optional[str] = None
    is_active: bool
    created_at: OptionalUTCDatetime = None
    updated_at: OptionalUTCDatetime = None
    last_login_at: OptionalUTCDatetime = None

    model_config = ConfigDict(from_attributes=True)
