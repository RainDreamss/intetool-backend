# app/models/base.py — 模型层共享类型
#
# 时间契约（见 docs/development.md 与 app/utils/time_util.py）：库内一律 naive UTC。
# MySQL 默认 DATETIME(0) 会把微秒四舍五入到秒（2026-12-06 切库实测），
# 为保留精度统一使用 DATETIME(fsp=6)；SQLite 原生存微秒，variant 不影响。
from sqlalchemy import DateTime
from sqlalchemy.dialects.mysql import DATETIME as _MYSQL_DATETIME

DateTime6 = DateTime().with_variant(_MYSQL_DATETIME(fsp=6), "mysql")
