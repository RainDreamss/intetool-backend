"""配置收编（二期日志 + 三期超时限额）默认值与 env 覆盖验证。

直接实例化 Settings(_env_file=None) 隔离本机 .env，不 reload 全局模块。
"""
from settings import Settings


def _settings_without_env(monkeypatch, *env_keys):
    """删除指定 env 后实例化 Settings，确保断言的是代码默认值。"""
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)
    return Settings(_env_file=None)


def test_log_defaults_match_legacy_constants(monkeypatch):
    s = _settings_without_env(
        monkeypatch,
        "LOG_MAX_BYTES", "LOG_BACKUP_COUNT",
        "LOG_AUDIT_MAX_BYTES", "LOG_AUDIT_BACKUP_COUNT",
        "LOG_FILE_NAME", "LOG_DEBUG_FILE_NAME", "LOG_AUDIT_FILE_NAME",
    )
    assert s.log_max_bytes == 104857600
    assert s.log_backup_count == 5
    assert s.log_audit_max_bytes == 104857600
    assert s.log_audit_backup_count == 7
    assert s.log_file_name == "InteTool.log"
    assert s.log_debug_file_name == "InteTool_Debug.log"
    assert s.log_audit_file_name == "InteTool_Audit.log"


def test_jwt_default(monkeypatch):
    s = _settings_without_env(monkeypatch, "JWT_EXPIRE_HOURS")
    assert s.jwt_expire_hours == 24
    assert s.jwt_expire_hours * 3600 == 86400


def test_dns_and_ping_defaults(monkeypatch):
    s = _settings_without_env(
        monkeypatch,
        "DNS_DEFAULT_SERVER", "DNS_TIMEOUT_SECONDS", "DNS_MAX_WORKERS",
        "PING_DEFAULT_COUNT", "PING_DEFAULT_WAIT_SECONDS",
        "PING_SLOT_WAIT_SECONDS", "PING_MAX_CONCURRENCY", "PING_MAX_WORKERS",
    )
    assert s.dns_default_server == "223.5.5.5"
    assert s.dns_timeout_seconds == 2
    assert s.dns_max_workers == 20
    assert s.ping_default_count == 3
    assert s.ping_default_wait_seconds == 1
    assert s.ping_slot_wait_seconds == 2
    assert s.ping_max_concurrency == 30
    assert s.ping_max_workers == 30


def test_cloud_admin_and_misc_defaults(monkeypatch):
    s = _settings_without_env(
        monkeypatch,
        "CLOUD_MONITOR_START_OFFSET_MINUTES",
        "CLOUD_TOOL_QUERY_LIMIT", "CLOUD_TOOL_MAX_CONCURRENCY",
        "SSH_CONNECT_TIMEOUT_SECONDS", "DB_POOL_RECYCLE_SECONDS",
        "ALIYUN_REGIONS_UPGRADE_COOLDOWN_SECONDS",
        "ADMIN_BOOTSTRAP_USERNAME", "ADMIN_BOOTSTRAP_EMAIL",
        "ADMIN_BOOTSTRAP_PASSWORD_LENGTH",
        "ADMIN_BOOTSTRAP_PASSWORD_WITH_SPECIAL",
    )
    assert s.cloud_monitor_start_offset_minutes == 5
    assert s.cloud_tool_query_limit == 15
    assert s.cloud_tool_max_concurrency == 10
    assert s.ssh_connect_timeout_seconds == 10
    assert s.db_pool_recycle_seconds == 3600
    assert s.aliyun_regions_upgrade_cooldown_seconds == 300
    assert s.admin_bootstrap_username == "admin"
    assert s.admin_bootstrap_email == "admin@example.com"
    assert s.admin_bootstrap_password_length == 12
    assert s.admin_bootstrap_password_with_special is False


def test_email_timeout_defaults(monkeypatch):
    s = _settings_without_env(
        monkeypatch,
        "EMAIL_IMAP_TIMEOUT_SECONDS",
        "EMAIL_DING_HTTP_TIMEOUT_SECONDS",
        "EMAIL_TRANSLATE_HTTP_TIMEOUT_SECONDS",
    )
    assert s.email_imap_timeout_seconds == 30
    assert s.email_ding_http_timeout_seconds == 10
    assert s.email_translate_http_timeout_seconds == 15


def test_env_overrides_take_effect(monkeypatch):
    monkeypatch.setenv("LOG_MAX_BYTES", "2048")
    monkeypatch.setenv("JWT_EXPIRE_HOURS", "12")
    monkeypatch.setenv("DNS_DEFAULT_SERVER", "192.0.2.53")
    monkeypatch.setenv("CLOUD_TOOL_QUERY_LIMIT", "7")
    monkeypatch.setenv("EMAIL_IMAP_TIMEOUT_SECONDS", "45")
    s = Settings(_env_file=None)
    assert s.log_max_bytes == 2048
    assert s.jwt_expire_hours == 12
    assert s.dns_default_server == "192.0.2.53"
    assert s.cloud_tool_query_limit == 7
    assert s.email_imap_timeout_seconds == 45
