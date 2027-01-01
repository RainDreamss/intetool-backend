# app/schemas/email_forwarder_schema.py
from pydantic import BaseModel, field_validator, EmailStr, HttpUrl, ConfigDict
from typing import Optional, List, Union
from datetime import datetime
from app.schemas.common_schema import UTCDatetime, OptionalUTCDatetime
import re

# 常量
# NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$"  # for rule/bot name (max 100)
NAME_PATTERN = r"^[\w\u4e00-\u9fa5\s-]{1,100}$"
NAME_REGEX = re.compile(NAME_PATTERN)

EMAIL_LIST_MAX = 20
TEXT_FIELD_MAX = 1000  # for contain fields


def validate_optional_text(v: Optional[str], max_len: int = TEXT_FIELD_MAX) -> Optional[str]:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > max_len:
        raise ValueError(f"Text too long (max {max_len} chars)")
    return v


def validate_bot_type(v: str) -> str:
    allowed = {"dingtalk", "feishu", "wecom"}
    if v not in allowed:
        raise ValueError(f"bot_type must be one of {allowed}")
    return v


# ========================
# MAILBOX ACCOUNT
# ========================

class CreateMailboxRequest(BaseModel):
    email_address: EmailStr
    description: Optional[str] = None
    imap_server: str
    imap_username: str
    imap_password: str
    is_active: bool = True

    @field_validator('description')
    def _validate_desc(cls, v):
        if v and len(v) > 256:
            raise ValueError("Description too long (max 256)")
        return v

    @field_validator('imap_server', 'imap_username', 'imap_password')
    def _validate_non_empty(cls, v):
        if not v or not v.strip():
            raise ValueError("Field cannot be empty")
        v = v.strip()
        # 长度上限与列宽对齐（imap_password 加密存储，明文 ≤256 → 密文 ≤420 < 512）
        if len(v) > 256:
            raise ValueError("Field too long (max 256)")
        return v


class UpdateMailboxRequest(BaseModel):
    email_address: EmailStr = None
    description: Optional[str] = None
    imap_server: Optional[str] = None
    imap_username: Optional[str] = None
    imap_password: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator('description')
    def _validate_desc(cls, v):
        if v and len(v) > 256:
            raise ValueError("Description too long (max 256)")
        return v

    @field_validator('imap_server', 'imap_username', 'imap_password')
    def _validate_non_empty(cls, v):
        if v is not None:
            if not v.strip():
                raise ValueError("Field cannot be empty")
            v = v.strip()
            if len(v) > 256:
                raise ValueError("Field too long (max 256)")
            return v
        return v


class MailboxResponse(BaseModel):
    id: int
    email_address: str
    description: Optional[str] = None
    imap_server: str
    imap_username: str
    is_active: bool
    last_check_at: OptionalUTCDatetime = None
    last_error: Optional[str] = None
    auth_fail_count: int = 0
    next_retry_at: OptionalUTCDatetime = None
    created_at: UTCDatetime
    updated_at: UTCDatetime

    model_config = ConfigDict(from_attributes=True)


# ========================
# NOTIFICATION BOT
# ========================

class CreateNotificationBotRequest(BaseModel):
    name: str
    bot_type: str
    url: HttpUrl
    secret: Optional[str] = None
    max_message_bytes: int = 2500

    @field_validator('name')
    def _validate_name(cls, v):
        if not v or not v.strip():
            raise ValueError("Name required")
        v = v.strip()
        if len(v) > 100:
            raise ValueError("Name too long (max 100)")
        if not NAME_REGEX.match(v):
            raise ValueError("Invalid name format")
        return v

    @field_validator('bot_type')
    def _validate_type(cls, v):
        return validate_bot_type(v)

    @field_validator('url')
    def _validate_url(cls, v):
        # url 加密存储：明文 ≤500 → Fernet 密文 ≤760 < 列宽 1000
        if len(str(v)) > 500:
            raise ValueError("URL too long (max 500)")
        return v

    @field_validator('secret')
    def _validate_secret(cls, v):
        # secret 加密存储：明文 ≤256 → Fernet 密文 ≤420 < 列宽 512
        if v is not None and len(v) > 256:
            raise ValueError("Secret too long (max 256)")
        return v

    @field_validator('max_message_bytes')
    def _validate_max_bytes(cls, v):
        if v < 100 or v > 65536:
            raise ValueError("max_message_bytes must be between 100 and 65536")
        return v

class UpdateNotificationBotRequest(BaseModel):
    name: Optional[str] = None
    bot_type: Optional[str] = None
    url: Optional[HttpUrl] = None
    secret: Optional[str] = None
    max_message_bytes: Optional[int] = None

    @field_validator('name')
    def _validate_name(cls, v):
        if v is None:
            return v
        if not v.strip():
            raise ValueError("Name required")
        v = v.strip()
        if len(v) > 100:
            raise ValueError("Name too long (max 100)")
        if not NAME_REGEX.match(v):
            raise ValueError("Invalid name format")
        return v

    @field_validator('bot_type')
    def _validate_type(cls, v):
        if v is None:
            return v
        return validate_bot_type(v)

    @field_validator('url')
    def _validate_url(cls, v):
        if v is not None and len(str(v)) > 500:
            raise ValueError("URL too long (max 500)")
        return v

    @field_validator('secret')
    def _validate_secret(cls, v):
        if v is not None and len(v) > 256:
            raise ValueError("Secret too long (max 256)")
        return v

    @field_validator('max_message_bytes')
    def _validate_max_bytes(cls, v):
        if v is not None:
            if v < 100 or v > 65536:
                raise ValueError("max_message_bytes must be between 100 and 65536")
        return v


class NotificationBotResponse(BaseModel):
    id: int
    name: str
    bot_type: str
    url: str
    has_secret: bool
    secret: Optional[str] = None
    max_message_bytes: int
    created_at: UTCDatetime

    model_config = ConfigDict(from_attributes=True)


# ========================
# FORWARD RULE
# ========================

class CreateForwardRuleRequest(BaseModel):
    mailbox_id: int
    rule_name: str
    exec_order: int

    # Matching conditions
    from_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    body_contain: Optional[str] = None
    body_not_contain: Optional[str] = None

    # Actions
    is_break: bool = False
    is_active: bool = True
    at_mobiles: Optional[List[str]] = None
    enable_translator: bool = False  # ← 新增！
    bot_id: int

    @field_validator('rule_name')
    def _validate_name(cls, v):
        if not v or not v.strip():
            raise ValueError("Rule name required")
        v = v.strip()
        if len(v) > 100:
            raise ValueError("Rule name too long (max 100)")
        if not NAME_REGEX.match(v):
            raise ValueError("Invalid rule name format")
        return v

    @field_validator('at_mobiles')
    def validate_at_mobiles(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        
        if not isinstance(v, list):
            raise ValueError("at_mobiles must be an array of strings or null")
        
        # 验证每个手机号格式（简单验证）
        for mobile in v:
            if not isinstance(mobile, str) or not mobile.strip():
                raise ValueError(f"Each mobile number must be a non-empty string, got: {mobile}")
            
            # 可选：更严格的手机号验证
            # import re
            # if not re.match(r'^1[3-9]\d{9}$', mobile.strip()):
            #     raise ValueError(f"Invalid mobile format: {mobile}")
        
        # 限制数量（可选）
        if len(v) > 20:  # 最多 20 个手机号
            raise ValueError("Maximum 20 mobile numbers allowed")
        
        return [m.strip() for m in v]
    
    @field_validator(
        'from_contain', 'from_not_contain',
        'to_contain', 'to_not_contain',
        'cc_contain', 'cc_not_contain',
        'subject_contain', 'subject_not_contain',
        'body_contain', 'body_not_contain'
    )
    def _validate_text_fields(cls, v):
        return validate_optional_text(v, max_len=500)
    
class UpdateForwardRuleRequest(BaseModel):
    rule_name: Optional[str] = None
    exec_order: Optional[int] = None

    from_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    body_contain: Optional[str] = None
    body_not_contain: Optional[str] = None
    at_mobiles: Optional[List[str]] = None
    enable_translator: Optional[bool] = None

    is_break: Optional[bool] = None
    is_active: Optional[bool] = None
    bot_id: Optional[int] = None

    @field_validator('at_mobiles')
    def validate_at_mobiles(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        
        if not isinstance(v, list):
            raise ValueError("at_mobiles must be an array of strings or null")
        
        for mobile in v:
            if not isinstance(mobile, str) or not mobile.strip():
                raise ValueError(f"Each mobile number must be a non-empty string, got: {mobile}")
        
        if len(v) > 20:
            raise ValueError("Maximum 20 mobile numbers allowed")
        
        return [m.strip() for m in v]

    @field_validator('rule_name')
    def _validate_name(cls, v):
        if v is None:
            return v
        if not v.strip():
            raise ValueError("Rule name required")
        v = v.strip()
        if len(v) > 100:
            raise ValueError("Rule name too long (max 100)")
        if not NAME_REGEX.match(v):
            raise ValueError("Invalid rule name format")
        return v

    @field_validator(
        'from_contain', 'from_not_contain',
        'to_contain', 'to_not_contain',
        'cc_contain', 'cc_not_contain',
        'subject_contain', 'subject_not_contain',
        'body_contain', 'body_not_contain'
    )
    def _validate_text_fields(cls, v):
        return validate_optional_text(v, max_len=500)


class ForwardRuleResponse(BaseModel):
    id: int
    rule_name: str
    exec_order: int
    mailbox_id: int

    from_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    body_contain: Optional[str] = None
    body_not_contain: Optional[str] = None
    at_mobiles: Optional[List[str]] = None
    enable_translator: Optional[bool] = None

    is_break: bool
    is_active: bool
    bot_id: int

    created_at: UTCDatetime
    updated_at: UTCDatetime

    model_config = ConfigDict(from_attributes=True)


# ========================
# SHIELD RULE
# ========================

class CreateShieldRuleRequest(BaseModel):
    mailbox_id: int
    end_time: datetime  # UTC time

    body_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    from_contain: Optional[str] = None
    body_not_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None
    

    is_active: bool = True

    @field_validator(
        'body_contain', 'subject_contain', 'from_contain',
        'to_contain', 'to_not_contain', 'cc_contain', 'cc_not_contain',
        'body_not_contain', 'subject_not_contain', 'from_not_contain'
    )
    def _validate_text_fields(cls, v):
        return validate_optional_text(v, max_len=500)

class UpdateShieldRuleRequest(BaseModel):
    end_time: Optional[datetime] = None

    body_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    from_contain: Optional[str] = None
    body_not_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None

    is_active: Optional[bool] = None

    @field_validator(
        'body_contain', 'subject_contain', 'from_contain',
        'to_contain', 'to_not_contain', 'cc_contain', 'cc_not_contain',
        'body_not_contain', 'subject_not_contain', 'from_not_contain'
    )
    def _validate_text_fields(cls, v):
        return validate_optional_text(v, max_len=500)


class ShieldRuleResponse(BaseModel):
    id: int
    mailbox_id: int
    end_time: UTCDatetime
    is_active: bool

    body_contain: Optional[str] = None
    subject_contain: Optional[str] = None
    from_contain: Optional[str] = None
    body_not_contain: Optional[str] = None
    subject_not_contain: Optional[str] = None
    from_not_contain: Optional[str] = None
    to_contain: Optional[str] = None
    to_not_contain: Optional[str] = None
    cc_contain: Optional[str] = None
    cc_not_contain: Optional[str] = None

    created_at: UTCDatetime
    updated_at: UTCDatetime

    model_config = ConfigDict(from_attributes=True)
