"""时间契约回归（2026-11-28 定，见 docs/development.md 编码红线）：

- 三路序列化出口（单对象 model_dump(mode="json")、分页 api_response_pagination、
  DAO 手工 to_iso_utc）输出均为带 +00:00 偏移的 ISO 8601；
- 用户提交的带时区时间（end_time +08:00）写库前归一化为 UTC，round-trip 不漂移。
"""
import re
from datetime import datetime

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00$")


def test_time_util_unit():
    from app.utils.time_util import to_iso_utc, to_naive_utc

    # naive 视为 UTC，补 +00:00
    assert to_iso_utc(datetime(2026, 11, 18, 5, 53, 38)) == "2026-11-18T05:53:38+00:00"
    assert to_iso_utc(None) is None
    # 带时区输入先换算再剥离
    tz8 = datetime.fromisoformat("2026-12-01T08:00:00+08:00")
    assert to_naive_utc(tz8) == datetime(2026, 12, 1, 0, 0, 0)
    assert to_naive_utc(datetime(2026, 12, 1)) == datetime(2026, 12, 1)


def test_single_object_time_iso_utc(client, user_headers):
    # 单对象路径：GET /api/me → UserResponse.model_dump(mode="json")
    data = client.get("/api/me", headers=user_headers).get_json()["data"]
    assert ISO_UTC.match(data["created_at"]), data["created_at"]


def test_pagination_time_iso_utc(client, admin_headers):
    # 分页路径：api_response_pagination 内部 model_dump(mode="json")
    body = client.get("/api/admin/users", headers=admin_headers).get_json()
    items = body["data"]["items"]
    assert items
    for u in items:
        assert ISO_UTC.match(u["created_at"]), u["created_at"]


def test_shield_rule_end_time_roundtrip(client, admin_headers):
    # +08:00 提交 → 归一化 UTC 存库 → 输出 +00:00，值等价 2026-12-01T00:00:00Z
    mb = client.post("/api/mailboxes", headers=admin_headers, json={
        "email_address": "tz-test@example.com",
        "imap_server": "imap.example.com",
        "imap_username": "tz-test",
        "imap_password": "secret",
    })
    assert mb.status_code == 201, mb.get_json()
    mb_data = mb.get_json()["data"]
    assert ISO_UTC.match(mb_data["created_at"]), mb_data["created_at"]

    rule = client.post("/api/shield-rules", headers=admin_headers, json={
        "mailbox_id": mb_data["id"],
        "end_time": "2026-12-01T08:00:00+08:00",
    })
    assert rule.status_code == 201, rule.get_json()
    rd = rule.get_json()["data"]
    assert rd["end_time"] == "2026-12-01T00:00:00+00:00", rd["end_time"]

    # 重新读取（DAO to_iso_utc 路径）仍为同一 UTC 瞬间，无 8 小时漂移
    got = client.get(f"/api/shield-rules/{rd['id']}", headers=admin_headers).get_json()["data"]
    assert got["end_time"] == "2026-12-01T00:00:00+00:00", got["end_time"]
    assert ISO_UTC.match(got["created_at"])

    # 更新路径同样归一化
    upd = client.put(f"/api/shield-rules/{rd['id']}", headers=admin_headers, json={
        "end_time": "2026-12-02T08:00:00+08:00",
    })
    assert upd.status_code == 200, upd.get_json()
    assert upd.get_json()["data"]["end_time"] == "2026-12-02T00:00:00+00:00"
