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

    # --- 日志轮转与文件名（app/utils/logger.py）---
    # 磁盘预算按 100MB × (backup_count + 1) 计算：主/调试各 6 份、审计 8 份
    log_max_bytes: int = 104857600          # 单文件轮转阈值（字节），100MB
    log_backup_count: int = 5               # 主/调试日志备份份数（不含当前文件）
    log_audit_max_bytes: int = 104857600    # 审计日志单文件轮转阈值（字节），100MB
    log_audit_backup_count: int = 7         # 审计日志备份份数（不含当前文件）
    log_file_name: str = "InteTool.log"
    log_debug_file_name: str = "InteTool_Debug.log"
    log_audit_file_name: str = "InteTool_Audit.log"

    # --- 认证（app/services/auth_service.py）---
    jwt_expire_hours: int = 24              # JWT 有效期（小时），expires_in = 该值 × 3600

    # --- 网络拨测 / 连接超时与并发（dns_util / ping_util / op_system_service / remote_host_service）---
    dns_default_server: str = "223.5.5.5"   # 默认 DNS 服务器（system=强制系统解析器由请求参数指定）
    dns_timeout_seconds: int = 2            # 单次 DNS 查询超时（秒）
    dns_max_workers: int = 20               # 批量 DNS 检查线程池上限
    ping_default_count: int = 3             # ping 默认探测包数量
    ping_default_wait_seconds: int = 1      # ping 单包等待响应超时（秒）
    ping_slot_wait_seconds: int = 2         # 批量拨测等待全局并发额度的最长时间（秒）
    ping_max_concurrency: int = 30          # 全服共享 ping 并发额度
    ping_max_workers: int = 30              # 单批 ping 线程池上限
    ssh_connect_timeout_seconds: int = 10   # 远程主机 SSH 建连超时（秒）

    # --- 云监控 / 云工具查询参数 ---
    cloud_monitor_start_offset_minutes: int = 5   # 带宽排行查询时间窗口起始偏移（分钟）
    cloud_tool_query_limit: int = 15              # 腾讯云批量查用户每账号 limit
    cloud_tool_max_concurrency: int = 10          # 火山引擎批量查用户并发上限

    # --- 数据库连接池 ---
    db_pool_recycle_seconds: int = 3600     # 业务库与 OP 老库连接回收间隔（秒）

    # --- admin 引导（首次启动创建默认管理员）---
    admin_bootstrap_username: str = "admin"
    admin_bootstrap_nickname: str = "管理员"
    admin_bootstrap_email: str = "admin@example.com"
    admin_bootstrap_password_length: int = 12
    admin_bootstrap_password_with_special: bool = False

    # --- 阿里云地域缓存（app/utils/aliyun_regions.py）---
    aliyun_regions_upgrade_cooldown_seconds: int = 300   # 兜底态尝试实时升级的最小间隔（秒）

    # --- 邮件轮询超时（app/services/email_poll_service.py，协议级安全阀）---
    email_imap_timeout_seconds: int = 30          # IMAP 连接/操作超时（秒）
    email_ding_http_timeout_seconds: int = 10     # 钉钉 webhook HTTP 超时（秒）
    email_translate_http_timeout_seconds: int = 15  # 翻译库 HTTP 超时（秒）

    # --- 邮件轮询认证失败退避（app/services/email_poll_service.py）---
    # 仅 IMAP 登录/认证阶段被服务器拒绝（授权码错误、QQ 登录频率限制等）计入；
    # 第 n 次连续认证失败后延迟 = min(base × 2^(n-1), cap) 秒（默认 1/2/4/8/16/30... 分钟）
    email_backoff_base_seconds: int = 60          # 首次认证失败后的退避基数（秒）
    email_backoff_cap_seconds: int = 1800         # 退避上限（秒）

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
