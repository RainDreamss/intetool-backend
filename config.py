# config.py — settings → Flask config 的桥接层
#
# 配置项的唯一声明处是根目录 settings.py（pydantic-settings，取值优先级
# 进程 env > .env > 默认值）。本文件只做三件事：
#   1) build_flask_config()：构造 Settings、解析密钥、产出 create_app 用的 dict
#   2) 拼装数据库 URI（业务库 / OP 老库）
#   3) 保留 OP_SYSTEM_DB_URI 模块级常量，供 op_system_dao 的既有模块级 import
# 不要再往这里添加配置项，也不要在这里写死任何环境相关值。
import os
from urllib.parse import quote_plus  # 防止密码含特殊字符

from settings import BASE_DIR, LEGACY_PROFILE_MAP, Settings


def build_op_system_uri(s: Settings) -> str:
    """OP 老库连接串（op_system 模块只读直连；未配置账号时为一个连不通的 URI，
    模块调用时报错——这是预期行为，注入 OP_SYSTEM_DB_* 即可用）。"""
    return (
        f"mysql+pymysql://{s.op_system_db_user}:{quote_plus(s.op_system_db_pass)}"
        f"@{s.op_system_db_host}:{s.op_system_db_port}/{s.op_system_db_name}"
        "?charset=latin1"
    )


# 模块级常量：op_system_dao 在 import 时取用（与旧行为一致，取值来自进程 env 与 .env）
OP_SYSTEM_DB_URI = build_op_system_uri(Settings())


def build_db_uri(db_name: str, s: Settings) -> str:
    """业务库连接串。DB_BACKEND 显式开关（废弃旧的 MYSQL_PASSWORD 隐式切换）：
    sqlite → DATA_DIR/{db_name}.db（自动建目录）；mysql → 缺账号口令即启动失败。"""
    if s.db_backend == "mysql":
        if not s.mysql_user or not s.mysql_password:
            raise RuntimeError(
                "DB_BACKEND=mysql 但 MYSQL_USER / MYSQL_PASSWORD 未配置"
                "（经 .env 或环境变量注入）；未就绪前请保持 DB_BACKEND=sqlite"
            )
        pwd = quote_plus(s.mysql_password)
        return (
            f"mysql+pymysql://{s.mysql_user}:{pwd}@{s.mysql_host}:{s.mysql_port}/"
            f"{s.mysql_database_prefix}_{db_name}?charset=utf8mb4"
        )
    db_path = s.resolved_dir("data_dir") / f"{db_name}.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_path}"


def build_flask_config(config_name: str = None) -> dict:
    """create_app 的唯一配置入口。

    config_name：显式指定 profile（兼容旧值 development/production，经
    LEGACY_PROFILE_MAP 映射）；None 时依次看旧 FLASK_CONFIG 环境变量、APP_PROFILE。
    密钥解析（含自动生成/持久化，见 app/utils/keys.py）在此完成，缺失且不可生成
    时抛 RuntimeError 拒绝启动。
    """
    profile = config_name
    if profile in LEGACY_PROFILE_MAP:
        profile = LEGACY_PROFILE_MAP[profile]
    if profile is None:
        legacy = os.getenv("FLASK_CONFIG")  # 过渡兼容：旧 unit/旧习惯仍可能设它
        profile = LEGACY_PROFILE_MAP.get(legacy) if legacy else None

    s = Settings(app_profile=profile) if profile else Settings()

    # 延迟到函数内 import：app.utils 属 app 包，模块顶层 import 会与
    # app/__init__.py → config.py 形成导入环（调用时 app 包必已加载完毕）
    from app.utils.keys import resolve_keys
    secret_key, data_encryption_key = resolve_keys(s)

    db_uri = build_db_uri("InteTool", s)
    return {
        "SECRET_KEY": secret_key,
        "DATA_ENCRYPTION_KEY": data_encryption_key,
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SQLALCHEMY_ENGINE_OPTIONS": {
            "pool_pre_ping": True,
            "pool_recycle": s.db_pool_recycle_seconds,
            "echo": False,
        },
        "SQLALCHEMY_BINDS": {"InteTool": db_uri},
        "SQLALCHEMY_DATABASE_URI": db_uri,
        "LOG_DIR": str(s.resolved_dir("log_dir")),
        "DATA_DIR": str(s.resolved_dir("data_dir")),
        "DOWNLOAD_DIR": str(s.resolved_dir("download_dir")),
        "ENABLE_DEBUG_LOG": s.enable_debug_log,
        # 日志轮转与文件名（app/utils/logger.py），声明见 settings.py
        "LOG_MAX_BYTES": s.log_max_bytes,
        "LOG_BACKUP_COUNT": s.log_backup_count,
        "LOG_AUDIT_MAX_BYTES": s.log_audit_max_bytes,
        "LOG_AUDIT_BACKUP_COUNT": s.log_audit_backup_count,
        "LOG_FILE_NAME": s.log_file_name,
        "LOG_DEBUG_FILE_NAME": s.log_debug_file_name,
        "LOG_AUDIT_FILE_NAME": s.log_audit_file_name,
        "DEBUG": s.resolved_debug,
        "SERVER_HOST": s.server_host,
        "SERVER_PORT": s.server_port,
        "APP_PROFILE": s.app_profile,
        "DB_BACKEND": s.db_backend,
        # 认证 / 远程连接 / 云查询 / admin 引导，声明见 settings.py
        "JWT_EXPIRE_HOURS": s.jwt_expire_hours,
        "SSH_CONNECT_TIMEOUT_SECONDS": s.ssh_connect_timeout_seconds,
        "CLOUD_MONITOR_START_OFFSET_MINUTES": s.cloud_monitor_start_offset_minutes,
        "CLOUD_TOOL_QUERY_LIMIT": s.cloud_tool_query_limit,
        "CLOUD_TOOL_MAX_CONCURRENCY": s.cloud_tool_max_concurrency,
        "ADMIN_BOOTSTRAP_USERNAME": s.admin_bootstrap_username,
        "ADMIN_BOOTSTRAP_NICKNAME": s.admin_bootstrap_nickname,
        "ADMIN_BOOTSTRAP_EMAIL": s.admin_bootstrap_email,
        "ADMIN_BOOTSTRAP_PASSWORD_LENGTH": s.admin_bootstrap_password_length,
        "ADMIN_BOOTSTRAP_PASSWORD_WITH_SPECIAL": s.admin_bootstrap_password_with_special,
        # 云数据同步任务（资产清单/告警规则），声明见 settings.py
        "SYNC_CONSISTENCY_TOLERANCE": s.sync_consistency_tolerance,
        "SYNC_DEFAULT_PAGE_SIZE": s.sync_default_page_size,
        "SYNC_DEFAULT_SLEEP_SECONDS": s.sync_default_sleep_seconds,
        # 调度基建（进程内 APScheduler），声明见 settings.py
        "SCHEDULER_ENABLED": s.scheduler_enabled,
        # SCHEDULER_ENABLED 是否被显式设置（env/.env，经 model_fields_set 判定）：
        # test profile 下调度器默认关，显式 true 视为本地测试机的 opt-in 覆盖
        # （真实邮件轮询测试用；pytest 由 conftest 注入 false 锁死，不受本机 .env 影响）
        "SCHEDULER_ENABLED_EXPLICIT": "scheduler_enabled" in s.model_fields_set,
        "EMAIL_POLL_DEFAULT_INTERVAL_SECONDS": s.email_poll_default_interval_seconds,
    }
