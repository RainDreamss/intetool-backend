"""time_util / UTCDatetime 序列化单测：+00:00、null、naive==UTC 约定、写入归一化。"""
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel

from app.schemas.common_schema import OptionalUTCDatetime, UTCDatetime
from app.utils.time_util import to_iso_utc, to_naive_utc


def test_to_iso_utc_naive_treated_as_utc():
    assert to_iso_utc(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05+00:00"


def test_to_iso_utc_preserves_microseconds():
    dt = datetime(2026, 1, 2, 3, 4, 5, 123456)
    assert to_iso_utc(dt) == "2026-01-02T03:04:05.123456+00:00"


def test_to_iso_utc_none():
    assert to_iso_utc(None) is None


def test_to_iso_utc_aware_utc():
    dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert to_iso_utc(dt) == "2026-01-02T03:04:05+00:00"


def test_to_naive_utc_none_and_naive_unchanged():
    assert to_naive_utc(None) is None
    naive = datetime(2026, 1, 2, 3, 4, 5, 654321)
    assert to_naive_utc(naive) == naive
    assert to_naive_utc(naive).tzinfo is None


def test_to_naive_utc_converts_aware_to_naive_utc():
    tz8 = timezone(timedelta(hours=8))
    dt = datetime(2026, 1, 2, 11, 4, 5, tzinfo=tz8)
    converted = to_naive_utc(dt)
    assert converted == datetime(2026, 1, 2, 3, 4, 5)
    assert converted.tzinfo is None

    utc_dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert to_naive_utc(utc_dt) == datetime(2026, 1, 2, 3, 4, 5)


class _Payload(BaseModel):
    created_at: UTCDatetime
    updated_at: OptionalUTCDatetime = None


def test_utcdatetime_model_dump_json_and_python():
    model = _Payload(created_at=datetime(2026, 1, 2, 3, 4, 5, 500000))
    dumped = model.model_dump(mode="json")
    assert dumped == {
        "created_at": "2026-01-02T03:04:05.500000+00:00",
        "updated_at": None,
    }
    python_dumped = model.model_dump()
    assert isinstance(python_dumped["created_at"], datetime)
    assert python_dumped["created_at"].tzinfo is None


def test_optional_utcdatetime_serializes_none_and_value():
    model = _Payload(
        created_at=datetime(2026, 1, 2, 3, 4, 5),
        updated_at=datetime(2026, 1, 2, 4, 5, 6),
    )
    dumped = model.model_dump(mode="json")
    assert dumped["updated_at"] == "2026-01-02T04:05:06+00:00"
    assert model.model_dump(mode="json")["created_at"].endswith("+00:00")
