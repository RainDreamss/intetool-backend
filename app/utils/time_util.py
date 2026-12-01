# app/utils/time_util.py
"""时间序列化工具：全项目时区语义契约的唯一收口点。

契约（2026-11-28 定，详见 docs/development.md 编码红线）：
- 库内一律存 naive UTC（列类型等同 MySQL DATETIME，禁用 TIMESTAMP——
  其会话时区隐转行为与 SQLite 分叉）；
- 对外一律输出带 +00:00 偏移的 ISO 8601 字符串；
- 「库内 naive datetime == UTC」为全局约定：序列化出口（DAO 手工 /
  Pydantic 响应模型）统一走 to_iso_utc，禁止裸 .isoformat()；
- 用户提交的带时区时间在写库前经 to_naive_utc 归一化，防止
  SQLAlchemy naive 列剥离偏移导致墙钟错位（曾致东八区显示早 8 小时）。
"""
from datetime import datetime, timezone
from typing import Optional


def to_iso_utc(dt: Optional[datetime]) -> Optional[str]:
    """序列化出口：naive datetime 按约定视为 UTC，输出带 +00:00 的 ISO 8601。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """写库入口：带时区的时间归一化为 naive UTC（先换算再剥离 tzinfo）。"""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt
