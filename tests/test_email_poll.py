"""平台内置邮件轮询（app/services/email_poll_service.py）行为测试。

全部假数据、一眼假占位；monkeypatch 三处外部依赖：
    imaplib.IMAP4_SSL   —— 假 IMAP（记录构造 kwargs / fetch / store / logout）
    requests.post       —— 捕获钉钉 payload / url / kwargs，不联网
    translate.Translator —— 假翻译器，防真实公网请求

测试直接调用 run_email_poll_cycle()（app context 内），不经调度器；
autouse fixture 断言调度器未运行，确保 apply 路径不被触发。
"""
import imaplib
import json
import socket
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from types import SimpleNamespace

import pytest
import requests
import translate

from app import db
from app.models.email_forwarder import (
    ForwardRule,
    MailboxAccount,
    NotificationBot,
    ShieldRule,
)
from app.models.scheduler import SchedulerSettings
from app.services.email_poll_service import run_email_poll_cycle
from app.utils.scheduler import is_scheduler_running

FAKE_MAILBOX_EMAIL = "fake-mailbox@example.com"
FAKE_IMAP_SERVER = "imap.example.com"
FAKE_IMAP_USER = "fake-mailbox@example.com"
FAKE_IMAP_PASSWORD = "fake-imap-password"
FAKE_BOT_URL = "https://fake-bot.example.com/robot/send?access_token=fake-token"
FAKE_BOT_SECRET = "SECfake-signing-secret"
FAKE_ERROR_BOT_URL = "https://fake-error-bot.example.com/robot/send?access_token=fake-error-token"


@pytest.fixture(autouse=True)
def _scheduler_must_be_off():
    """测试不拉调度线程；apply 路径不参与。"""
    assert not is_scheduler_running()
    yield
    assert not is_scheduler_running()


# ---------------------------------------------------------------------------
# 假外部依赖
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_imap(monkeypatch):
    """假 IMAP4_SSL。state.messages: bytes email_id -> RFC822 bytes。"""
    state = SimpleNamespace(
        instances=[],
        messages={},
        fetch_error=None,          # 异常实例或 callable
        fail_login_servers=set(),  # 这些 server 的 login 直接抛错（多邮箱隔离测试用）
        login_error=None,          # 设置后所有 login 抛此异常（bytes repr 测试用）
        search_status="OK",
        store_calls=[],
        logout_count=0,
    )

    class FakeIMAP4SSL:
        def __init__(self, server, **kwargs):
            self.server = server
            self.kwargs = kwargs
            self.selected = None
            self.store_calls = []
            self.fetch_calls = []
            self.logged_out = False
            state.instances.append(self)

        def login(self, username, password):
            if state.login_error is not None:
                raise state.login_error
            if self.server in state.fail_login_servers:
                raise ConnectionRefusedError("fake connection refused")
            self.login_args = (username, password)
            return "OK", [b"logged-in"]

        def select(self, mailbox):
            self.selected = mailbox
            return "OK", [b"1"]

        def search(self, charset, *criteria):
            if state.search_status != "OK":
                return state.search_status, []
            raw = b" ".join(list(state.messages.keys()))
            return "OK", [raw]

        def fetch(self, email_id, spec):
            self.fetch_calls.append((email_id, spec))
            if state.fetch_error is not None:
                err = state.fetch_error
                raise err() if callable(err) else err
            data = state.messages.get(email_id)
            if data is None:
                return "NO", [None]
            return "OK", [(b"1 (RFC822)", data), b")"]

        def store(self, email_id, command, flags):
            self.store_calls.append((email_id, command, flags))
            state.store_calls.append((email_id, command, flags))
            return "OK", [None]

        def logout(self):
            self.logged_out = True
            state.logout_count += 1
            return "BYE", [b"logout"]

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP4SSL)
    return state


@pytest.fixture()
def fake_post(monkeypatch):
    """假 requests.post：记录调用，返回可配置的 JSON 响应。"""
    state = SimpleNamespace(
        calls=[],
        status_code=200,
        response={"errcode": 0, "errmsg": "ok"},
    )

    def _post(url, headers=None, data=None, timeout=None, **kwargs):
        state.calls.append({
            "url": url, "headers": headers, "data": data,
            "timeout": timeout, "kwargs": kwargs,
        })

        class FakeResponse:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        return FakeResponse(state.status_code, state.response)

    monkeypatch.setattr(requests, "post", _post)
    return state


@pytest.fixture()
def fake_translator(monkeypatch):
    """假 translate.Translator，防真实联网。"""
    state = SimpleNamespace(init_calls=[], translate_calls=[])

    class FakeTranslator:
        def __init__(self, to_lang):
            state.init_calls.append(to_lang)

        def translate(self, text):
            state.translate_calls.append(text)
            return f"[mock-zh] {text}"

    monkeypatch.setattr(translate, "Translator", FakeTranslator)
    return state


# ---------------------------------------------------------------------------
# 数据构造
# ---------------------------------------------------------------------------

def _email_bytes(subject="[ALERT] fake subject", body="fake body line",
                 sender="fake-sender@example.com", to=FAKE_MAILBOX_EMAIL):
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to
    return msg.as_bytes()


def _create_bot(name="pytest-forward-bot", url=FAKE_BOT_URL,
                secret=FAKE_BOT_SECRET, max_bytes=2500):
    bot = NotificationBot(
        name=name, bot_type="dingtalk", url=url, max_message_bytes=max_bytes)
    if secret is not None:
        bot.secret = secret
    db.session.add(bot)
    db.session.commit()
    return bot


def _create_mailbox(server=FAKE_IMAP_SERVER, email=FAKE_MAILBOX_EMAIL,
                    username=None):
    mailbox = MailboxAccount(
        email_address=email,
        description="pytest fake mailbox",
        imap_server=server,
        imap_username=username or email,
        is_active=True,
    )
    mailbox.imap_password = FAKE_IMAP_PASSWORD
    db.session.add(mailbox)
    db.session.commit()
    return mailbox


def _create_settings(enabled=True, error_bot_id=None):
    row = SchedulerSettings(
        id=1,
        email_poll_enabled=enabled,
        email_poll_interval_seconds=60,
        error_notify_bot_id=error_bot_id,
    )
    db.session.add(row)
    db.session.commit()
    return row


def _create_forward_rule(mailbox_id, bot_id, *, order=10, is_break=False,
                         subject_contain="ALERT", enable_translator=False,
                         rule_name="pytest-forward-rule"):
    rule = ForwardRule(
        rule_name=rule_name,
        mailbox_id=mailbox_id,
        exec_order=order,
        is_break=is_break,
        is_active=True,
        enable_translator=enable_translator,
        bot_id=bot_id,
        subject_contain=subject_contain,
    )
    db.session.add(rule)
    db.session.commit()
    return rule


def _create_shield_rule(mailbox_id, *, subject_contain="ALERT"):
    rule = ShieldRule(
        mailbox_id=mailbox_id,
        end_time=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1),
        is_active=True,
        subject_contain=subject_contain,
    )
    db.session.add(rule)
    db.session.commit()
    return rule


def _run(app):
    with app.app_context():
        run_email_poll_cycle()


def _payload(call):
    return json.loads(call["data"])


def _text(call):
    return _payload(call)["markdown"]["text"]


# ---------------------------------------------------------------------------
# 1. IMAP 构造超时哨兵（必改项 #1）
# ---------------------------------------------------------------------------

def test_imap_constructor_gets_timeout_30(app, fake_imap, fake_post):
    with app.app_context():
        _create_mailbox()
        _create_settings()

    _run(app)

    assert len(fake_imap.instances) == 1
    instance = fake_imap.instances[0]
    assert instance.server == FAKE_IMAP_SERVER
    assert instance.kwargs.get("timeout") == 30
    assert instance.logged_out is True


# ---------------------------------------------------------------------------
# 2. happy path
# ---------------------------------------------------------------------------

def test_happy_path_forwards_and_marks_seen(app, fake_imap, fake_post):
    with app.app_context():
        bot = _create_bot()
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot.id)
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    assert len(fake_post.calls) == 1
    call = fake_post.calls[0]
    assert call["url"].startswith(FAKE_BOT_URL)
    assert "&timestamp=" in call["url"]
    assert "&sign=" in call["url"]

    payload = _payload(call)
    assert payload["msgtype"] == "markdown"
    assert payload["markdown"]["title"] == "[ALERT] fake subject"
    text = payload["markdown"]["text"]
    assert "### [ALERT] fake subject" in text
    assert "From: fake-sender@example.com" in text
    assert "fake body line" in text
    assert "> HitRule: pytest-forward-rule" in text
    assert f"Account: {FAKE_IMAP_USER}" in text
    # 页脚不再泄漏主机信息 / 路径
    assert "Via: InteTool EmailForwarder" in text
    assert "ens34" not in text
    assert "ExecLoc" not in text
    assert "EmailForwarder_V2.py" not in text

    # \Seen 已标记
    assert (b"1", "+FLAGS", "\\Seen") in fake_imap.store_calls
    assert fake_imap.instances[0].logged_out is True

    with app.app_context():
        mb = db.session.get(MailboxAccount, mailbox_id)
        assert mb.last_check_at is not None
        assert mb.last_error is None


# ---------------------------------------------------------------------------
# 3. requests.post 超时哨兵（必改项 #2）
# ---------------------------------------------------------------------------

def test_requests_post_gets_timeout_10(app, fake_imap, fake_post):
    with app.app_context():
        bot = _create_bot()
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot.id)
        _create_settings()

    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    assert len(fake_post.calls) == 1
    assert fake_post.calls[0]["timeout"] == 10


# ---------------------------------------------------------------------------
# 4. 屏蔽规则优先
# ---------------------------------------------------------------------------

def test_shield_rule_blocks_forward(app, fake_imap, fake_post):
    with app.app_context():
        bot = _create_bot()
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot.id)
        _create_shield_rule(mailbox.id)
        _create_settings()

    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    assert fake_post.calls == []
    # 邮件在 fetch 时已标已读（增量水位），只是不再转发
    assert (b"1", "+FLAGS", "\\Seen") in fake_imap.store_calls


# ---------------------------------------------------------------------------
# 5. is_break 只发第一条命中规则
# ---------------------------------------------------------------------------

def test_is_break_stops_after_first_rule(app, fake_imap, fake_post):
    with app.app_context():
        bot1 = _create_bot(name="pytest-bot-one",
                           url="https://fake-bot-one.example.com/robot/send?access_token=fake-token-one")
        bot2 = _create_bot(name="pytest-bot-two",
                           url="https://fake-bot-two.example.com/robot/send?access_token=fake-token-two")
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot1.id, order=10, is_break=True,
                             rule_name="first-rule")
        _create_forward_rule(mailbox.id, bot2.id, order=20, is_break=False,
                             rule_name="second-rule")
        _create_settings()

    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    assert len(fake_post.calls) == 1
    assert "> HitRule: first-rule" in _text(fake_post.calls[0])


# ---------------------------------------------------------------------------
# 6. bot_id 无效：不崩溃、继续处理
# ---------------------------------------------------------------------------

def test_invalid_bot_id_does_not_crash(app, fake_imap, fake_post):
    with app.app_context():
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, 999999)
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    assert fake_post.calls == []
    with app.app_context():
        mb = db.session.get(MailboxAccount, mailbox_id)
        assert mb.last_check_at is not None
        assert mb.last_error is None


# ---------------------------------------------------------------------------
# 7. 网络错误：不标已读、last_error、错误通知防刷屏
# ---------------------------------------------------------------------------

def test_network_error_keeps_unread_and_notifies_once(app, fake_imap, fake_post):
    with app.app_context():
        error_bot = _create_bot(name="pytest-error-bot", url=FAKE_ERROR_BOT_URL)
        mailbox = _create_mailbox()
        _create_settings(error_bot_id=error_bot.id)
        mailbox_id = mailbox.id

    fake_imap.messages[b"1"] = _email_bytes()
    fake_imap.fetch_error = socket.timeout("fake socket timeout")

    _run(app)
    _run(app)

    # 不标已读，留待下轮重试
    assert (b"1", "+FLAGS", "\\Seen") not in fake_imap.store_calls
    # 同一错误持续存在：只通知一次
    assert len(fake_post.calls) == 1
    assert "### 邮箱处理失败" in _text(fake_post.calls[0])

    with app.app_context():
        mb = db.session.get(MailboxAccount, mailbox_id)
        assert mb.last_error == "fake socket timeout"
        assert mb.last_check_at is None


# ---------------------------------------------------------------------------
# 8. 失败后成功一轮：last_error 清空
# ---------------------------------------------------------------------------

def test_one_mailbox_failure_does_not_block_others(app, fake_imap, fake_post):
    """同轮多邮箱异常隔离：前一个 login 失败记 last_error，后一个照常轮询转发。"""
    with app.app_context():
        bot = _create_bot()
        bad = _create_mailbox(server="imap-bad.example.com",
                              email="fake-bad@example.com")
        good = _create_mailbox(server="imap-good.example.com",
                               email="fake-good@example.com")
        _create_forward_rule(bad.id, bot.id)
        _create_forward_rule(good.id, bot.id)
        _create_settings()
        bad_id, good_id = bad.id, good.id

    fake_imap.fail_login_servers.add("imap-bad.example.com")
    fake_imap.messages[b"1"] = _email_bytes()
    _run(app)

    with app.app_context():
        bad_row = db.session.get(MailboxAccount, bad_id)
        good_row = db.session.get(MailboxAccount, good_id)
        assert bad_row.last_check_at is None
        assert "fake connection refused" in bad_row.last_error
        assert good_row.last_check_at is not None
        assert good_row.last_error is None
    # 失败邮箱之后的邮箱邮件照常转发
    assert len(fake_post.calls) == 1
    assert "> HitRule:" in _text(fake_post.calls[0])


def test_last_error_decodes_imap_bytes(app, fake_imap, fake_post):
    """imaplib 异常 args 是 bytes：last_error 不得泄漏 b'' repr（前端原样展示）。"""
    with app.app_context():
        mailbox = _create_mailbox()
        _create_settings()
        mailbox_id = mailbox.id

    fake_imap.login_error = imaplib.IMAP4.error(
        b"[AUTHENTICATIONFAILED] Login fail. fake reason")
    _run(app)

    with app.app_context():
        row = db.session.get(MailboxAccount, mailbox_id)
        assert row.last_error == "[AUTHENTICATIONFAILED] Login fail. fake reason"
        assert "b'" not in row.last_error


def test_translator_session_gets_timeout():
    """translate 库自身零超时 → holder 构造后注入 session 默认 timeout（挂死护栏）。"""
    import functools

    from app.services.email_poll_service import (
        TRANSLATE_HTTP_TIMEOUT_SECONDS, _TranslatorHolder)

    translator = _TranslatorHolder().get()   # 真实构造，仅建对象不联网
    session = translator.provider.session
    assert isinstance(session.request, functools.partial)
    assert session.request.keywords.get('timeout') == TRANSLATE_HTTP_TIMEOUT_SECONDS


def test_success_after_failure_clears_last_error(app, fake_imap, fake_post):
    with app.app_context():
        _create_mailbox()
        _create_settings()
        mailbox_id = db.session.query(MailboxAccount.id).scalar()

    fake_imap.messages[b"1"] = _email_bytes()
    fake_imap.fetch_error = socket.timeout("fake transient timeout")
    _run(app)

    with app.app_context():
        assert db.session.get(MailboxAccount, mailbox_id).last_error == "fake transient timeout"

    fake_imap.fetch_error = None
    _run(app)

    with app.app_context():
        mb = db.session.get(MailboxAccount, mailbox_id)
        assert mb.last_error is None
        assert mb.last_check_at is not None


# ---------------------------------------------------------------------------
# 9. 总开关关闭：整轮 no-op，不建 IMAP 连接
# ---------------------------------------------------------------------------

def test_disabled_poll_is_noop(app, fake_imap, fake_post):
    with app.app_context():
        _create_mailbox()
        _create_settings(enabled=False)

    _run(app)

    assert fake_imap.instances == []
    assert fake_post.calls == []


def test_missing_settings_row_uses_factory_defaults(app, fake_imap, fake_post):
    """无配置行 = 出厂默认（enabled、无错误 bot），与 GET 接口/注册逻辑口径一致。"""
    with app.app_context():
        _create_mailbox()
        # 故意不建 scheduler_settings 行

    _run(app)

    assert len(fake_imap.instances) == 1   # 默认开启，照常轮询
    assert fake_post.calls == []           # 无未读邮件、无错误 → 无外发


# ---------------------------------------------------------------------------
# 10. 翻译分支
# ---------------------------------------------------------------------------

def test_translator_branch_uses_mock_translation(app, fake_imap, fake_post,
                                                 fake_translator):
    with app.app_context():
        bot = _create_bot()
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot.id, enable_translator=True)
        _create_settings()

    fake_imap.messages[b"1"] = _email_bytes(body="fake body to translate")
    _run(app)

    assert fake_translator.init_calls == ["zh"]
    assert len(fake_translator.translate_calls) == 1
    assert fake_translator.translate_calls[0].endswith("...")
    assert len(fake_post.calls) == 1
    assert "[mock-zh]" in _text(fake_post.calls[0])


# ---------------------------------------------------------------------------
# 11. bot.max_message_bytes 字节预算截断
# ---------------------------------------------------------------------------

def test_body_truncated_to_bot_max_message_bytes(app, fake_imap, fake_post):
    with app.app_context():
        bot = _create_bot(max_bytes=100)
        mailbox = _create_mailbox()
        _create_forward_rule(mailbox.id, bot.id)
        _create_settings()

    fake_imap.messages[b"1"] = _email_bytes(body="X" * 1000)
    _run(app)

    assert len(fake_post.calls) == 1
    text = _text(fake_post.calls[0])
    assert "X" * 100 in text
    assert "X" * 101 not in text