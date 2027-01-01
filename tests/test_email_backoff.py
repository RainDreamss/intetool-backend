"""邮件轮询认证失败退避（app/services/email_poll_service.py）测试。

覆盖：
- 首次认证失败计数 1 + next_retry_at ≈ now+60s；
- 连续认证失败指数增长并封顶 cap；
- 成功登录清零；
- 退避期内跳过且不建 IMAP 连接、不重复通知；
- 网络 / 超时 / 登录后阶段错误不计数；
- DB 列持久化（新 session 仍可读到）；跨重启保留依靠列持久化；
- 邮箱响应新增 auth_fail_count / next_retry_at 字段（+00:00 ISO 或 null）；
- base / cap 默认值、env 覆盖与服务侧可配。

全部假数据、一眼假占位；monkeypatch 外部依赖（假 IMAP / 假 requests.post），
不联网、不触碰真实库。
"""
import imaplib
import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

from app import db
from app.models.email_forwarder import MailboxAccount, NotificationBot
from app.models.scheduler import SchedulerSettings
from app.services import email_poll_service
from app.services.email_poll_service import run_email_poll_cycle
from app.utils.scheduler import is_scheduler_running
from settings import Settings

FAKE_MAILBOX_EMAIL = "fake-backoff-mailbox@example.com"
FAKE_IMAP_SERVER = "imap.example.com"
FAKE_IMAP_PASSWORD = "fake-imap-password"
FAKE_ERROR_BOT_URL = "https://fake-error-bot.example.com/robot/send?access_token=fake-error-token"
QQ_FREQ_LIMIT_MSG = b"[ALERT] login frequency limited, please try later"
AUTH_FAILED_MSG = b"[AUTHENTICATIONFAILED] Login fail. fake reason"


@pytest.fixture(autouse=True)
def _scheduler_must_be_off():
    assert not is_scheduler_running()
    yield
    assert not is_scheduler_running()


# ---------------------------------------------------------------------------
# 假外部依赖
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_imap(monkeypatch):
    """假 IMAP4_SSL：按 server 配置 login/connect 异常，记录连接实例与调用。"""
    state = SimpleNamespace(
        instances=[],
        connect_attempts=0,
        messages={},
        connect_errors={},   # server -> 异常实例或 callable
        login_errors={},     # server -> 异常实例或 callable
        select_errors={},    # server -> 异常实例或 callable
        fetch_error=None,    # 异常实例或 callable
        logout_count=0,
    )

    class FakeIMAP4SSL:
        def __init__(self, server, **kwargs):
            self.server = server
            self.kwargs = kwargs
            self.logged_out = False
            state.connect_attempts += 1
            err = state.connect_errors.get(server)
            if err is not None:
                raise err() if callable(err) else err
            state.instances.append(self)

        def login(self, username, password):
            err = state.login_errors.get(self.server)
            if err is not None:
                raise err() if callable(err) else err
            return "OK", [b"logged-in"]

        def select(self, mailbox):
            err = state.select_errors.get(self.server)
            if err is not None:
                raise err() if callable(err) else err
            return "OK", [b"1"]

        def search(self, charset, *criteria):
            raw = b" ".join(list(state.messages.keys()))
            return "OK", [raw]

        def fetch(self, email_id, spec):
            if state.fetch_error is not None:
                err = state.fetch_error
                raise err() if callable(err) else err
            data = state.messages.get(email_id)
            if data is None:
                return "NO", [None]
            return "OK", [(b"1 (RFC822)", data), b")"]

        def store(self, email_id, command, flags):
            return "OK", [None]

        def logout(self):
            self.logged_out = True
            state.logout_count += 1
            return "BYE", [b"logout"]

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP4SSL)
    return state


@pytest.fixture()
def fake_post(monkeypatch):
    """假 requests.post：记录钉钉调用，不联网。"""
    state = SimpleNamespace(calls=[])

    def _post(url, headers=None, data=None, timeout=None, **kwargs):
        state.calls.append({"url": url, "data": data, "timeout": timeout})

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"errcode": 0, "errmsg": "ok"}

        return FakeResponse()

    monkeypatch.setattr(requests, "post", _post)
    return state


@pytest.fixture()
def fake_clock(monkeypatch):
    """可控 UTC 时钟：patch 服务内 _naive_utcnow，保证退避时间断言确定。"""
    state = SimpleNamespace(now=datetime(2027, 1, 1, 0, 0, 0))

    def _now():
        return state.now

    monkeypatch.setattr(email_poll_service, "_naive_utcnow", _now)

    def advance(seconds):
        state.now = state.now + timedelta(seconds=seconds)

    state.advance = advance
    return state


# ---------------------------------------------------------------------------
# 数据构造
# ---------------------------------------------------------------------------

def _create_mailbox(server=FAKE_IMAP_SERVER, email=FAKE_MAILBOX_EMAIL):
    mailbox = MailboxAccount(
        email_address=email,
        description="pytest fake mailbox",
        imap_server=server,
        imap_username=email,
        is_active=True,
    )
    mailbox.imap_password = FAKE_IMAP_PASSWORD
    db.session.add(mailbox)
    db.session.commit()
    return mailbox


def _create_error_bot():
    bot = NotificationBot(
        name="pytest-backoff-error-bot", bot_type="dingtalk",
        url=FAKE_ERROR_BOT_URL, max_message_bytes=2500)
    db.session.add(bot)
    db.session.commit()
    return bot


def _create_settings(error_bot_id=None):
    row = SchedulerSettings(
        id=1,
        email_poll_enabled=True,
        email_poll_interval_seconds=60,
        error_notify_bot_id=error_bot_id,
    )
    db.session.add(row)
    db.session.commit()
    return row


def _run(app):
    with app.app_context():
        run_email_poll_cycle()


def _get_mailbox(app, mailbox_id):
    with app.app_context():
        return db.session.get(MailboxAccount, mailbox_id)


def _make_retry_due(app, mailbox_id, clock):
    """把 next_retry_at 拨到当前时钟之前，模拟退避到期后的下一轮尝试。"""
    with app.app_context():
        mb = db.session.get(MailboxAccount, mailbox_id)
        mb.next_retry_at = clock.now - timedelta(seconds=1)
        db.session.commit()


@pytest.fixture()
def auth_error():
    return imaplib.IMAP4.error(AUTH_FAILED_MSG)


# ---------------------------------------------------------------------------
# 1. 首次认证失败 → 计数 1 + next_retry_at == now + 60s
# ---------------------------------------------------------------------------

def test_first_auth_failure_sets_count_and_60s_backoff(
        app, fake_imap, fake_post, fake_clock, auth_error):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id
        assert mailbox.auth_fail_count == 0
        assert mailbox.next_retry_at is None

    fake_imap.login_errors[FAKE_IMAP_SERVER] = auth_error
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 1
    assert row.next_retry_at == fake_clock.now + timedelta(seconds=60)
    assert row.last_error == "[AUTHENTICATIONFAILED] Login fail. fake reason"
    assert row.last_check_at is None
    # 连接已 logout，不泄漏
    assert row.auth_fail_count == 1
    assert fake_imap.instances[0].logged_out is True


def test_qq_login_frequency_limited_counts_as_auth_failure(
        app, fake_imap, fake_post, fake_clock):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = imaplib.IMAP4.error(QQ_FREQ_LIMIT_MSG)
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 1
    assert row.next_retry_at == fake_clock.now + timedelta(seconds=60)
    assert "login frequency limited" in row.last_error


# ---------------------------------------------------------------------------
# 2. 连续失败指数增长并封顶 cap（60/120/240/480/960/1800/1800）
# ---------------------------------------------------------------------------

def test_repeated_auth_failures_exponential_until_cap(
        app, fake_imap, fake_post, fake_clock, auth_error):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = auth_error

    expected_delays = [60, 120, 240, 480, 960, 1800, 1800]
    for index, delay in enumerate(expected_delays, start=1):
        _run(app)
        row = _get_mailbox(app, mailbox_id)
        assert row.auth_fail_count == index
        assert row.next_retry_at == fake_clock.now + timedelta(seconds=delay)
        # 退避未到期前继续运行同一轮不应重试
        _run(app)
        assert fake_imap.connect_attempts == index
        # 时间推进到退避到期后再尝试
        fake_clock.advance(delay)
        _make_retry_due(app, mailbox_id, fake_clock)

    assert fake_imap.connect_attempts == len(expected_delays)


# ---------------------------------------------------------------------------
# 3. 成功登录清零
# ---------------------------------------------------------------------------

def test_successful_login_resets_backoff(app, fake_imap, fake_post, fake_clock):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox.auth_fail_count = 3
        mailbox.next_retry_at = fake_clock.now - timedelta(seconds=1)
        db.session.commit()
        mailbox_id = mailbox.id

    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 0
    assert row.next_retry_at is None
    assert row.last_error is None
    assert row.last_check_at == fake_clock.now


# ---------------------------------------------------------------------------
# 4. 退避期内跳过：不建连接、不算错误、不重复通知
# ---------------------------------------------------------------------------

def test_backoff_skips_without_imap_connection_or_notification(
        app, fake_imap, fake_post, fake_clock, auth_error):
    with app.app_context():
        error_bot = _create_error_bot()
        mailbox = _create_mailbox()
        _create_settings(error_bot_id=error_bot.id)
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = auth_error
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 1
    assert fake_imap.connect_attempts == 1
    assert len(fake_post.calls) == 1
    first_error = row.last_error
    first_retry_at = row.next_retry_at

    # 退避期内（时钟未推进）再次轮询：直接跳过
    _run(app)
    _run(app)

    assert fake_imap.connect_attempts == 1  # 未新建 IMAP 连接
    assert len(fake_post.calls) == 1        # 不重复通知
    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 1
    assert row.next_retry_at == first_retry_at
    assert row.last_error == first_error
    assert row.last_check_at is None

    # 退避到期后恢复尝试；同一错误持续存在仍不重复通知（防刷屏语义不变）
    fake_clock.advance(61)
    fake_imap.login_errors.pop(FAKE_IMAP_SERVER)
    _run(app)
    assert fake_imap.connect_attempts == 2
    assert len(fake_post.calls) == 1
    assert _get_mailbox(app, mailbox_id).auth_fail_count == 0


# ---------------------------------------------------------------------------
# 5. 网络 / 超时 / 登录后阶段错误不计数
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("exc_factory", [
    lambda: ConnectionRefusedError("fake connection refused"),
    lambda: socket.timeout("fake login timeout"),
    lambda: TimeoutError("fake timeout"),
    lambda: imaplib.IMAP4.abort("socket error: EOF"),
])
def test_login_network_errors_do_not_count(
        app, fake_imap, fake_post, fake_clock, exc_factory):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = exc_factory()
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 0
    assert row.next_retry_at is None
    assert row.last_error is not None
    # 未进入退避：下一轮仍会尝试建连
    _run(app)
    assert fake_imap.connect_attempts == 2


def test_imap_connect_network_error_does_not_count(
        app, fake_imap, fake_post, fake_clock):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.connect_errors[FAKE_IMAP_SERVER] = socket.timeout("fake connect timeout")
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 0
    assert row.next_retry_at is None
    assert row.last_error == "fake connect timeout"


def test_select_error_does_not_count_and_clears_stale_counter(
        app, fake_imap, fake_post, fake_clock):
    """登录成功后 select 抛 IMAP4.error：属后续阶段错误，不计退避；成功登录即清零旧计数。"""
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox.auth_fail_count = 2
        mailbox.next_retry_at = fake_clock.now - timedelta(seconds=1)
        db.session.commit()
        mailbox_id = mailbox.id

    fake_imap.select_errors[FAKE_IMAP_SERVER] = imaplib.IMAP4.error(b"SELECT failed")
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 0
    assert row.next_retry_at is None
    assert row.last_error == "SELECT failed"


def test_fetch_network_error_after_login_not_counted_and_clears_counter(
        app, fake_imap, fake_post, fake_clock):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox.auth_fail_count = 2
        mailbox.next_retry_at = fake_clock.now - timedelta(seconds=1)
        db.session.commit()
        mailbox_id = mailbox.id

    fake_imap.messages[b"1"] = b"fake raw email"
    fake_imap.fetch_error = socket.timeout("fake fetch timeout")
    _run(app)

    row = _get_mailbox(app, mailbox_id)
    assert row.auth_fail_count == 0
    assert row.next_retry_at is None
    assert row.last_error == "fake fetch timeout"
    assert row.last_check_at is None


# ---------------------------------------------------------------------------
# 6. 持久化：DB 列跨 session（重启等价）保留
# ---------------------------------------------------------------------------

def test_backoff_columns_persist_across_new_session(
        app, fake_imap, fake_post, fake_clock, auth_error):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = auth_error
    _run(app)
    expected_retry_at = fake_clock.now + timedelta(seconds=60)

    # 清空 session 缓存后在全新 session 读取，验证值来自 DB 列而非内存对象
    with app.app_context():
        db.session.remove()
        row = db.session.get(MailboxAccount, mailbox_id)
        assert row.auth_fail_count == 1
        assert row.next_retry_at == expected_retry_at

    # 新 session 里仍处于退避期 → 跳过不建连接
    _run(app)
    assert fake_imap.connect_attempts == 1


# ---------------------------------------------------------------------------
# 7. 响应新增字段序列化（+00:00 ISO 或 null）
# ---------------------------------------------------------------------------

def test_mailbox_response_includes_backoff_fields(app, client, admin_headers):
    retry_at = datetime(2027, 1, 1, 0, 1, 0)  # naive UTC
    with app.app_context():
        mailbox = _create_mailbox()
        mailbox_id = mailbox.id

    # 非退避态：auth_fail_count=0，next_retry_at=null
    resp = client.get(f"/api/mailboxes/{mailbox_id}", headers=admin_headers)
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["auth_fail_count"] == 0
    assert data["next_retry_at"] is None

    with app.app_context():
        row = db.session.get(MailboxAccount, mailbox_id)
        row.auth_fail_count = 2
        row.next_retry_at = retry_at
        db.session.commit()

    # 单个查询
    resp = client.get(f"/api/mailboxes/{mailbox_id}", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()["data"]
    assert data["auth_fail_count"] == 2
    assert data["next_retry_at"] == "2027-01-01T00:01:00+00:00"
    assert data["next_retry_at"].endswith("+00:00")

    # 列表查询
    resp = client.get("/api/mailboxes", headers=admin_headers)
    assert resp.status_code == 200
    items = resp.get_json()["data"]["items"]
    item = next(i for i in items if i["id"] == mailbox_id)
    assert item["auth_fail_count"] == 2
    assert item["next_retry_at"] == "2027-01-01T00:01:00+00:00"


# ---------------------------------------------------------------------------
# 7b. 修改邮箱凭据立即清零退避（no-op 更新不清零）
# ---------------------------------------------------------------------------

_RETRY_AT = datetime(2027, 1, 1, 0, 30, 0)


def _seed_backoff_mailbox(app, count=3, retry_at=_RETRY_AT):
    with app.app_context():
        mailbox = _create_mailbox()
        mailbox.auth_fail_count = count
        mailbox.next_retry_at = retry_at
        db.session.commit()
        return mailbox.id


def test_update_password_resets_backoff(app, client, admin_headers):
    mailbox_id = _seed_backoff_mailbox(app)

    resp = client.put(
        f"/api/mailboxes/{mailbox_id}", headers=admin_headers,
        json={"imap_password": "fake-new-imap-password"})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["auth_fail_count"] == 0
    assert data["next_retry_at"] is None

    with app.app_context():
        row = db.session.get(MailboxAccount, mailbox_id)
        assert row.auth_fail_count == 0
        assert row.next_retry_at is None
        assert row.imap_password == "fake-new-imap-password"


def test_update_username_resets_backoff(app, client, admin_headers):
    mailbox_id = _seed_backoff_mailbox(app)

    resp = client.put(
        f"/api/mailboxes/{mailbox_id}", headers=admin_headers,
        json={"imap_username": "fake-new-imap-user"})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["auth_fail_count"] == 0
    assert data["next_retry_at"] is None

    with app.app_context():
        row = db.session.get(MailboxAccount, mailbox_id)
        assert row.auth_fail_count == 0
        assert row.next_retry_at is None


def test_update_server_resets_backoff(app, client, admin_headers):
    mailbox_id = _seed_backoff_mailbox(app)

    resp = client.put(
        f"/api/mailboxes/{mailbox_id}", headers=admin_headers,
        json={"imap_server": "imap-new.example.com"})
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["data"]["auth_fail_count"] == 0
    assert resp.get_json()["data"]["next_retry_at"] is None


def test_noop_update_keeps_backoff(app, client, admin_headers):
    mailbox_id = _seed_backoff_mailbox(app)

    # 仅改描述 / 提交相同凭据（密码按解密明文比对）均不清零退避
    payloads = [
        {"description": "pytest updated description"},
        {"imap_password": FAKE_IMAP_PASSWORD},
        {"imap_username": FAKE_MAILBOX_EMAIL},
        {"imap_server": FAKE_IMAP_SERVER},
    ]
    for payload in payloads:
        resp = client.put(
            f"/api/mailboxes/{mailbox_id}", headers=admin_headers, json=payload)
        assert resp.status_code == 200, resp.get_json()
        data = resp.get_json()["data"]
        assert data["auth_fail_count"] == 3
        assert data["next_retry_at"] == "2027-01-01T00:30:00+00:00"

    with app.app_context():
        row = db.session.get(MailboxAccount, mailbox_id)
        assert row.auth_fail_count == 3
        assert row.next_retry_at == _RETRY_AT


# ---------------------------------------------------------------------------
# 8. base / cap 默认值、env 覆盖与服务侧可配
# ---------------------------------------------------------------------------

def test_backoff_settings_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("EMAIL_BACKOFF_BASE_SECONDS", raising=False)
    monkeypatch.delenv("EMAIL_BACKOFF_CAP_SECONDS", raising=False)
    s = Settings(_env_file=None)
    assert s.email_backoff_base_seconds == 60
    assert s.email_backoff_cap_seconds == 1800

    monkeypatch.setenv("EMAIL_BACKOFF_BASE_SECONDS", "10")
    monkeypatch.setenv("EMAIL_BACKOFF_CAP_SECONDS", "25")
    s = Settings(_env_file=None)
    assert s.email_backoff_base_seconds == 10
    assert s.email_backoff_cap_seconds == 25


def test_service_uses_configurable_base_and_cap(
        app, fake_imap, fake_post, fake_clock, monkeypatch, auth_error):
    monkeypatch.setattr(email_poll_service, "EMAIL_BACKOFF_BASE_SECONDS", 10)
    monkeypatch.setattr(email_poll_service, "EMAIL_BACKOFF_CAP_SECONDS", 25)

    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_errors[FAKE_IMAP_SERVER] = auth_error

    for index, delay in enumerate([10, 20, 25], start=1):
        _run(app)
        row = _get_mailbox(app, mailbox_id)
        assert row.auth_fail_count == index
        assert row.next_retry_at == fake_clock.now + timedelta(seconds=delay)
        fake_clock.advance(delay)
        _make_retry_due(app, mailbox_id, fake_clock)
