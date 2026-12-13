"""邮件转发 / 屏蔽规则列表搜索过滤（GET /api/forward-rules、/api/shield-rules）测试。

覆盖本版新增的两个可选查询参数：
    - forward-rules：rule_name 对 ForwardRule.rule_name 做子串模糊匹配
    - shield-rules：search 对 10 个匹配条件字段做 OR 子串模糊匹配
两者均与 mailbox_id / is_active / 分页组合，且用户输入的 LIKE 通配符
（% 与 _）按字面量匹配；不传参数时保持原有全量分页行为。

全部假数据、一眼假占位；SQLite 临时库由 conftest 隔离，不触碰真实库。
"""
from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.models.email_forwarder import (
    ForwardRule,
    MailboxAccount,
    NotificationBot,
    ShieldRule,
)

FAKE_IMAP_SERVER = "imap.example.com"
FAKE_IMAP_PASSWORD = "fake-imap-password"
FAKE_BOT_URL = "https://fake-bot.example.com/robot/send?access_token=fake-token"
FAKE_MAILBOX_EMAIL = "fake-list-mailbox@example.com"

FORWARD_ITEM_KEYS = {
    "id", "rule_name", "exec_order", "mailbox_id",
    "from_contain", "from_not_contain", "to_contain", "to_not_contain",
    "cc_contain", "cc_not_contain", "subject_contain", "subject_not_contain",
    "body_contain", "body_not_contain", "at_mobiles", "enable_translator",
    "is_break", "is_active", "bot_id", "created_at", "updated_at",
}

SHIELD_ITEM_KEYS = {
    "id", "mailbox_id", "end_time", "is_active",
    "body_contain", "subject_contain", "from_contain", "body_not_contain",
    "subject_not_contain", "from_not_contain", "to_contain", "to_not_contain",
    "cc_contain", "cc_not_contain", "created_at", "updated_at",
}


# ---------------------------------------------------------------------------
# 数据构造（假数据占位）
# ---------------------------------------------------------------------------

def _create_mailbox(email=FAKE_MAILBOX_EMAIL):
    mailbox = MailboxAccount(
        email_address=email,
        description="pytest fake mailbox",
        imap_server=FAKE_IMAP_SERVER,
        imap_username=email,
        is_active=True,
    )
    mailbox.imap_password = FAKE_IMAP_PASSWORD
    db.session.add(mailbox)
    db.session.commit()
    return mailbox


def _create_bot():
    bot = NotificationBot(
        name="pytest-list-bot",
        bot_type="dingtalk",
        url=FAKE_BOT_URL,
        max_message_bytes=2500,
    )
    db.session.add(bot)
    db.session.commit()
    return bot


def _create_forward_rule(mailbox_id, bot_id, *, order, rule_name,
                         is_active=True, subject_contain="ALERT"):
    rule = ForwardRule(
        rule_name=rule_name,
        mailbox_id=mailbox_id,
        exec_order=order,
        is_break=False,
        is_active=is_active,
        enable_translator=False,
        bot_id=bot_id,
        subject_contain=subject_contain,
    )
    db.session.add(rule)
    db.session.commit()
    return rule


def _create_shield_rule(mailbox_id, *, subject_contain=None,
                        from_contain=None, body_not_contain=None,
                        is_active=True):
    rule = ShieldRule(
        mailbox_id=mailbox_id,
        end_time=(datetime.now(timezone.utc).replace(tzinfo=None)
                  + timedelta(days=7)),
        is_active=is_active,
        subject_contain=subject_contain,
        from_contain=from_contain,
        body_not_contain=body_not_contain,
    )
    db.session.add(rule)
    db.session.commit()
    return rule


@pytest.fixture()
def seeded(app):
    """一个邮箱 + 一条 bot，播种 7 条转发规则、5 条屏蔽规则。"""
    with app.app_context():
        mailbox = _create_mailbox()
        bot = _create_bot()

        forward_rules = [
            _create_forward_rule(
                mailbox.id, bot.id, order=10,
                rule_name="pytest-alpha-active", is_active=True),
            _create_forward_rule(
                mailbox.id, bot.id, order=20,
                rule_name="pytest-alpha-stopped", is_active=False),
            _create_forward_rule(
                mailbox.id, bot.id, order=30,
                rule_name="pytest-beta-report"),
            # % / _ 字面量测试对：仅大小写/通配符解释不同
            _create_forward_rule(
                mailbox.id, bot.id, order=40,
                rule_name="pytest-gamma-100%literal"),
            _create_forward_rule(
                mailbox.id, bot.id, order=50,
                rule_name="pytest-gamma-100Xliteral"),
            _create_forward_rule(
                mailbox.id, bot.id, order=60,
                rule_name="pytest-delta_under"),
            _create_forward_rule(
                mailbox.id, bot.id, order=70,
                rule_name="pytest-deltaXunder"),
        ]

        shield_rules = [
            _create_shield_rule(
                mailbox.id, subject_contain="pytest-subject-token"),
            _create_shield_rule(
                mailbox.id, from_contain="fake-sender-token@example.com"),
            _create_shield_rule(
                mailbox.id, body_not_contain="blocked-body-token"),
            _create_shield_rule(
                mailbox.id, subject_contain="pytest-inactive-token",
                is_active=False),
            _create_shield_rule(
                mailbox.id, from_contain="pytest-other-token"),
        ]

        # id 必须在 app_context 内取出：退出上下文后 ORM 实例处于 detached 状态
        return {
            "mailbox_id": mailbox.id,
            "forward_ids": [r.id for r in forward_rules],
            "shield_ids": [r.id for r in shield_rules],
        }


# ---------------------------------------------------------------------------
# 请求辅助与外壳断言
# ---------------------------------------------------------------------------

def _get_forward(client, headers, mailbox_id, **params):
    query = {"mailbox_id": mailbox_id}
    query.update(params)
    resp = client.get("/api/forward-rules", query_string=query, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _get_shield(client, headers, mailbox_id, **params):
    query = {"mailbox_id": mailbox_id}
    query.update(params)
    resp = client.get("/api/shield-rules", query_string=query, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _assert_envelope(body, item_keys):
    assert body["code"] == "success"
    data = body["data"]
    assert set(data) == {"items", "pagination"}
    assert set(data["pagination"]) == {"page", "per_page", "total", "total_pages"}
    for item in data["items"]:
        assert set(item) == item_keys
    return data


def _names(data):
    return {item["rule_name"] for item in data["items"]}


# ---------------------------------------------------------------------------
# forward-rules：rule_name
# ---------------------------------------------------------------------------

def test_forward_rule_name_exact_and_substring_hit(client, admin_headers, seeded):
    exact = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="pytest-beta-report"),
        FORWARD_ITEM_KEYS)
    assert exact["pagination"]["total"] == 1
    assert _names(exact) == {"pytest-beta-report"}

    substring = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="beta"),
        FORWARD_ITEM_KEYS)
    assert substring["pagination"]["total"] == 1
    assert _names(substring) == {"pytest-beta-report"}


def test_forward_rule_name_no_match(client, admin_headers, seeded):
    data = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="no-such-fake-rule"),
        FORWARD_ITEM_KEYS)
    assert data["items"] == []
    assert data["pagination"]["total"] == 0


def test_forward_rule_name_combines_with_is_active(client, admin_headers, seeded):
    active = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="pytest-alpha", is_active="true"),
        FORWARD_ITEM_KEYS)
    assert _names(active) == {"pytest-alpha-active"}
    assert active["pagination"]["total"] == 1

    inactive = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="pytest-alpha", is_active="false"),
        FORWARD_ITEM_KEYS)
    assert _names(inactive) == {"pytest-alpha-stopped"}
    assert inactive["pagination"]["total"] == 1


def test_forward_rule_name_like_wildcards_are_literal(client, admin_headers, seeded):
    # % 若不转义，"100%" 会同时命中 "100%literal" 与 "100Xliteral"
    percent = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="100%literal"),
        FORWARD_ITEM_KEYS)
    assert _names(percent) == {"pytest-gamma-100%literal"}
    assert percent["pagination"]["total"] == 1

    # _ 若不转义，"delta_under" 会命中 "deltaXunder"
    underscore = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"],
                     rule_name="delta_under"),
        FORWARD_ITEM_KEYS)
    assert _names(underscore) == {"pytest-delta_under"}
    assert underscore["pagination"]["total"] == 1


def test_forward_without_filters_returns_all(client, admin_headers, seeded):
    data = _assert_envelope(
        _get_forward(client, admin_headers, seeded["mailbox_id"], per_page=100),
        FORWARD_ITEM_KEYS)
    assert data["pagination"]["total"] == len(seeded["forward_ids"]) == 7
    assert len(data["items"]) == 7
    assert data["pagination"]["page"] == 1
    assert data["pagination"]["total_pages"] == 1


def test_forward_missing_mailbox_id_still_400(client, admin_headers):
    resp = client.get("/api/forward-rules", headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "mailbox_id is required" in body["message"]


def test_forward_rule_name_overlong_400(client, admin_headers, seeded):
    resp = client.get(
        "/api/forward-rules",
        query_string={"mailbox_id": seeded["mailbox_id"],
                      "rule_name": "x" * 201},
        headers=admin_headers,
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "200" in body["message"]


# ---------------------------------------------------------------------------
# shield-rules：search
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("term,index", [
    ("pytest-subject-token", 0),          # subject_contain
    ("fake-sender-token", 1),             # from_contain
    ("blocked-body-token", 2),            # body_not_contain
])
def test_shield_search_hits_each_field(client, admin_headers, seeded, term, index):
    data = _assert_envelope(
        _get_shield(client, admin_headers, seeded["mailbox_id"], search=term),
        SHIELD_ITEM_KEYS)
    assert data["pagination"]["total"] == 1
    assert [item["id"] for item in data["items"]] == [
        seeded["shield_ids"][index]]


def test_shield_search_no_match(client, admin_headers, seeded):
    data = _assert_envelope(
        _get_shield(client, admin_headers, seeded["mailbox_id"],
                    search="no-such-fake-token"),
        SHIELD_ITEM_KEYS)
    assert data["items"] == []
    assert data["pagination"]["total"] == 0


def test_shield_search_combines_with_is_active_and_pagination(
        client, admin_headers, seeded):
    inactive = _assert_envelope(
        _get_shield(client, admin_headers, seeded["mailbox_id"],
                    search="token", is_active="false"),
        SHIELD_ITEM_KEYS)
    assert inactive["pagination"]["total"] == 1
    assert [item["id"] for item in inactive["items"]] == [
        seeded["shield_ids"][3]]

    paged = _assert_envelope(
        _get_shield(client, admin_headers, seeded["mailbox_id"],
                    search="token", page=1, per_page=2),
        SHIELD_ITEM_KEYS)
    assert paged["pagination"]["total"] == 5
    assert paged["pagination"]["per_page"] == 2
    assert paged["pagination"]["total_pages"] == 3
    assert len(paged["items"]) == 2


def test_shield_without_filters_returns_all(client, admin_headers, seeded):
    data = _assert_envelope(
        _get_shield(client, admin_headers, seeded["mailbox_id"], per_page=100),
        SHIELD_ITEM_KEYS)
    assert data["pagination"]["total"] == len(seeded["shield_ids"]) == 5
    assert len(data["items"]) == 5


def test_shield_missing_mailbox_id_still_400(client, admin_headers):
    resp = client.get("/api/shield-rules", headers=admin_headers)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "mailbox_id is required" in body["message"]


def test_shield_search_overlong_400(client, admin_headers, seeded):
    resp = client.get(
        "/api/shield-rules",
        query_string={"mailbox_id": seeded["mailbox_id"],
                      "search": "x" * 201},
        headers=admin_headers,
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "Validation_Error"
    assert "200" in body["message"]