"""funcs 纯逻辑单测：generate_password 长度/字符集边界、pivot 统计表、过期文件清理。"""
import os
import string
import time

import pandas as pd
import pytest

from app.utils.funcs import (
    check_mod_time_to_clear_files,
    generate_password,
    get_pivot_table,
)

SPECIAL_CHARS = set("!@#$%^&*()_+-=")
LOWER = set(string.ascii_lowercase)
UPPER = set(string.ascii_uppercase)
DIGITS = set(string.digits)


def test_generate_password_default_shape():
    pwd = generate_password()
    assert len(pwd) == 12
    chars = set(pwd)
    assert chars & LOWER
    assert chars & UPPER
    assert chars & DIGITS
    assert chars <= (LOWER | UPPER | DIGITS | SPECIAL_CHARS)


@pytest.mark.parametrize("length", [8, 9, 12, 32, 128])
def test_generate_password_lengths_with_special(length):
    pwd = generate_password(length=length, with_special=True)
    assert len(pwd) == length
    chars = set(pwd)
    assert chars & LOWER
    assert chars & UPPER
    assert chars & DIGITS
    assert chars & SPECIAL_CHARS
    assert chars <= (LOWER | UPPER | DIGITS | SPECIAL_CHARS)


@pytest.mark.parametrize("length", [8, 12, 32])
def test_generate_password_without_special_excludes_special_chars(length):
    pwd = generate_password(length=length, with_special=False)
    assert len(pwd) == length
    chars = set(pwd)
    assert chars & LOWER
    assert chars & UPPER
    assert chars & DIGITS
    assert not (chars & SPECIAL_CHARS)
    assert chars <= (LOWER | UPPER | DIGITS)


@pytest.mark.parametrize("length", [0, 1, 7, -5])
def test_generate_password_too_short_raises(length):
    with pytest.raises(ValueError):
        generate_password(length=length)


def test_generate_password_is_random():
    generated = {generate_password(24) for _ in range(10)}
    assert len(generated) > 1


def test_get_pivot_table_counts_and_total_row():
    df = pd.DataFrame({"role": ["admin", "user", "user", "guest", "user"]})
    table = get_pivot_table(df, "role")
    assert list(table.columns) == ["role", "count"]
    counts = dict(zip(table["role"], table["count"]))
    assert counts["user"] == 3
    assert counts["admin"] == 1
    assert counts["guest"] == 1
    assert counts["Total"] == 5
    assert table.iloc[-1]["role"] == "Total"


def test_check_mod_time_to_clear_files_missing_dir(tmp_path):
    assert check_mod_time_to_clear_files(str(tmp_path / "nope"), time.time(), 7) == []


def test_check_mod_time_to_clear_files_requires_at_least_ten_files(tmp_path):
    now = time.time()
    old_ts = now - 10 * 86400
    for i in range(9):
        p = tmp_path / f"f{i}.txt"
        p.write_text("x")
        os.utime(p, (old_ts, old_ts))
    # 文件数不足 10 时即使全部过期也不清理
    assert check_mod_time_to_clear_files(str(tmp_path), now, 7) == []
    assert len(list(tmp_path.iterdir())) == 9


def test_check_mod_time_to_clear_files_removes_only_expired(tmp_path):
    now = time.time()
    old_ts = now - 10 * 86400
    new_ts = now - 1 * 86400
    old_files = []
    for i in range(3):
        p = tmp_path / f"old{i}.txt"
        p.write_text("x")
        os.utime(p, (old_ts, old_ts))
        old_files.append(str(p))
    for i in range(7):
        p = tmp_path / f"new{i}.txt"
        p.write_text("x")
        os.utime(p, (new_ts, new_ts))
    # 目录项 >= 10：3 个过期被删，7 个保留
    removed = check_mod_time_to_clear_files(str(tmp_path), now, 7)
    assert sorted(removed) == sorted(old_files)
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert remaining == [f"new{i}.txt" for i in range(7)]
