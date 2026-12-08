# settings.py — 配置项唯一声明处（2026-12-03 配置统一一期）
#
# 所有配置项在本文件的 Settings 类中声明，取值优先级（pydantic-settings）：
#     进程环境变量 > 根目录 .env 文件 > 字段默认值
# 三种部署形态（systemd unit / shell 手跑 / 容器 compose）因此共用同一套配置：
# unit 用 EnvironmentFile、容器用 environment/env_file、手跑直接 source .env。
#
# 约定：
# - 新增配置项：在此加字段（给默认值与注释）→ 同步 .env.example → 代码经
#   Flask config（create_app 注入）或直接构造 Settings 读取；不要在业务代码里散落 os.getenv
# - 密钥（secret_key / data_encryption_key）一律 None，不给代码默认值；
#   解析与自动生成见 app/utils/keys.py，缺失即启动失败，严禁静默回退
# - 本文件放在项目根而非 app/ 内：config.py 需要 import 它，而 app/__init__.py
#   又 import config.py，放 app 包内会形成导入环
from pathlib import Path
from typing import Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录（本文件所在处）。.env 与默认数据目录以此为锚，不依赖进程 CWD
BASE_DIR = Path(__file__).resolve().parent

# 旧 FLASK_CONFIG 取值 → APP_PROFILE 映射（过渡兼容，各处 unit/文档更新完后可删）
LEGACY_PROFILE_MAP = {"development": "test", "production": "standalone"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",  # .env 里允许存在注释性/记录性行与未声明变量
    )

    # --- 运行形态 ---
    # test=本机测试（DEBUG 开，SQLite 友好）；standalone=单机部署；container=容器部署
    app_profile: Literal["test", "standalone", "container"] = "test"
    # None → 由 profile 推断（test 为 True，其余 False）；显式设置则覆盖
    debug: Optional[bool] = None

    # --- 密钥（无默认值；解析顺序 env → database/.secret_keys → 自动生成，见 app/utils/keys.py）---
    secret_key: Optional[str] = None            # JWT 签名密钥
    data_encryption_key: Optional[str] = None   # 库内数据加密的 Fernet 密钥（32 字节 urlsafe base64）

    # --- 数据库 ---
    # 显式开关，废弃旧的「MYSQL_PASSWORD 有值即切 MySQL」隐式语义：
    # .env 被自动加载后，隐式切换会在库未建好时把服务打挂
    db_backend: Literal["sqlite", "mysql"] = "sqlite"
    mysql_host: str = "localhost"
    mysql_port: int = 3306
    mysql_user: str = ""
    mysql_password: str = ""
    mysql_database_prefix: str = "intetool"     # 库名拼为 {prefix}_InteTool

    # OP 老库（op_system 模块只读直连；user/pass/name 未配置时模块不可用）
    op_system_db_host: str = "localhost"
    op_system_db_port: int = 3306
    op_system_db_user: str = ""
    op_system_db_pass: str = ""
    op_system_db_name: str = ""

    # --- 服务监听（run.py 与 systemd gunicorn --bind 共用同一来源）---
    server_host: str = "0.0.0.0"
    server_port: int = 5000

    # --- 目录（默认相对 BASE_DIR；单机/容器形态经 env 覆盖为绝对路径）---
    log_dir: Optional[str] = None       # 默认 BASE_DIR/log
    data_dir: Optional[str] = None      # 默认 BASE_DIR/database（SQLite 库与密钥文件所在）
    download_dir: Optional[str] = None  # 默认 BASE_DIR/download

    # --- 开关 ---
    enable_debug_log: bool = True

    # --- 云数据同步（资产清单/告警规则同步任务）---
    # 明细行数低于概览计数 ×(1-容忍度) 时任务标记 partial（CID 权限/限流错误
    # 会容错返回部分结果，"假 0/假全量"必须显式警示，见交接文档 2.5-1）
    sync_consistency_tolerance: float = 0.05
    sync_default_page_size: int = 100       # 明细分页大小（各云上限不同，适配层钳制）
    sync_default_sleep_seconds: float = 2.0  # 页间限流休眠

    # --- 调度基建（app/utils/scheduler.py，进程内 APScheduler 定时器）---
    # 常驻周期任务总开关（邮件轮询 / 定时扫描触发）。APP_PROFILE=test 时另有
    # init_scheduler 内部门禁强制不启动（pytest 隔离红线：不拉线程连真实 IMAP/云 API）
    scheduler_enabled: bool = True
    # 邮件轮询间隔的出厂默认（秒）。仅 scheduler_settings 表无行时使用；
    # 运行值以库内为准，前端经 PUT /api/scheduler/settings 修改（校验下限 5 上限 3600）
    email_poll_default_interval_seconds: int = 60

    # --- 派生值（不从 env 读）---
    @property
    def resolved_debug(self) -> bool:
        return self.debug if self.debug is not None else (self.app_profile == "test")

    _DIR_DEFAULTS = {"log_dir": "log", "data_dir": "database", "download_dir": "download"}

    def resolved_dir(self, name: str) -> Path:
        """目录类配置的统一解析：显式值优先，否则 BASE_DIR 下的约定默认。"""
        raw = getattr(self, name)
        return Path(raw) if raw else BASE_DIR / self._DIR_DEFAULTS[name]
