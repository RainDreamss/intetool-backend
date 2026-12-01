# app/schemas/common_schema.py
from datetime import datetime
from typing import Annotated, Optional

from pydantic import BaseModel, Field, PlainSerializer

from app.utils.time_util import to_iso_utc

# 时间契约（2026-11-28 定，见 docs/development.md）：库内 naive UTC，
# 对外输出带 +00:00 的 ISO 8601。响应模型的 datetime 字段一律使用下面
# 两个类型（PlainSerializer 仅在 mode="json" 序列化时生效，不影响请求解析）；
# 请求模型仍用裸 datetime。
UTCDatetime = Annotated[datetime, PlainSerializer(to_iso_utc, return_type=str, when_used="json")]
OptionalUTCDatetime = Annotated[Optional[datetime], PlainSerializer(to_iso_utc, return_type=str, when_used="json")]

class PaginationQuery(BaseModel):
    """
    分页查询参数 Schema

    注意：这里**只用 Field 约束**，不要再加 field_validator 重复校验。
    原先有 3 个 validator 检查 `page < 1` / `per_page < 1` / `per_page > 100`，
    但 Pydantic v2 中 Field 的 ge/le 约束在自定义 validator（after 模式）**之前**执行，
    越界值会先被内置约束拦截（错误 type 为 greater_than_equal / less_than_equal），
    validator 内的分支永远不可达 —— 属死代码，故删除。
    实测验证：per_page=0/101、page=0 均由 Field 约束拦截，删除前后响应完全一致。
    """
    page: int = Field(default=1, ge=1, description="页码，从1开始")
    per_page: int = Field(default=20, ge=1, le=100, description="每页数量，1-100")
