"""ping_util 纯逻辑单测：只喂罐装 ping 输出字符串，subprocess 全部 mock，不真跑 ping。"""
import subprocess
from types import SimpleNamespace

import pytest

from app.utils import ping_util


def _completed(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


@pytest.fixture()
def fake_ping(monkeypatch):
    """让 shutil.which 认为 ping 存在，并接管 subprocess.run。"""
    monkeypatch.setattr(ping_util.shutil, "which", lambda name: "/usr/bin/ping")
    calls = {}

    def _install(run_impl):
        def _fake_run(cmd, **kwargs):
            calls["cmd"] = cmd
            calls["kwargs"] = kwargs
            result = run_impl(cmd, **kwargs)
            if isinstance(result, BaseException):
                raise result
            return result

        monkeypatch.setattr(ping_util.subprocess, "run", _fake_run)
        return calls

    return _install


_OK_OUTPUT = """PING 203.0.113.10 (203.0.113.10) 56(84) bytes of data.
64 bytes from 203.0.113.10: icmp_seq=1 ttl=64 time=8.10 ms
64 bytes from 203.0.113.10: icmp_seq=2 ttl=64 time=9.20 ms

--- 203.0.113.10 ping statistics ---
3 packets transmitted, 2 received, 33.3333% packet loss, time 2003ms
rtt min/avg/max/mdev = 8.100/9.200/10.500/0.900 ms
"""

_LOST_OUTPUT = """--- 203.0.113.99 ping statistics ---
3 packets transmitted, 0 received, 100% packet loss, time 2041ms
"""


def test_ping_command_unavailable(monkeypatch):
    monkeypatch.setattr(ping_util.shutil, "which", lambda name: None)
    result = ping_util.ping_ip("203.0.113.10")
    assert result["ip"] == "203.0.113.10"
    assert result["reachable"] is False
    assert result["error"] == "ping command not available on server"
    assert result["packets_sent"] == 0
    assert result["packet_loss"] is None


def test_ping_success_parses_output(fake_ping):
    calls = fake_ping(lambda cmd, **kw: _completed(stdout=_OK_OUTPUT, returncode=0))
    result = ping_util.ping_ip("203.0.113.10", count=3, wait_sec=2)

    assert result["ip"] == "203.0.113.10"
    assert result["reachable"] is True
    assert result["packets_sent"] == 3
    assert result["packets_received"] == 2
    assert result["packet_loss"] == pytest.approx(33.3333)
    assert result["rtt_min_ms"] == 8.1
    assert result["rtt_avg_ms"] == 9.2
    assert result["rtt_max_ms"] == 10.5
    assert result["error"] is None

    # 安全约定：参数列表形式、shell=False、带硬性超时
    assert calls["cmd"] == ["ping", "-c", "3", "-W", "2", "203.0.113.10"]
    assert calls["kwargs"]["shell"] is False
    assert calls["kwargs"]["timeout"] == 3 * (2 + 1) + 3


def test_ping_all_packets_lost(fake_ping):
    fake_ping(lambda cmd, **kw: _completed(stdout=_LOST_OUTPUT, returncode=1))
    result = ping_util.ping_ip("203.0.113.99", count=3)
    assert result["reachable"] is False
    assert result["packets_received"] == 0
    assert result["packet_loss"] == 100.0
    assert result["rtt_min_ms"] is None
    assert result["error"] is None


def test_ping_timeout(fake_ping):
    fake_ping(
        lambda cmd, **kw: subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout"))
    )
    result = ping_util.ping_ip("203.0.113.10", count=1, wait_sec=1)
    assert result["reachable"] is False
    assert result["error"] == "ping did not finish within 5s"


def test_ping_os_error(fake_ping):
    def _raise_os_error(cmd, **kw):
        raise OSError("permission denied")

    fake_ping(_raise_os_error)
    result = ping_util.ping_ip("203.0.113.10")
    assert result["reachable"] is False
    assert result["packets_sent"] == 0
    assert result["error"] == "failed to execute ping: permission denied"


def test_ping_returncode_error_uses_stderr_last_line(fake_ping):
    stderr = "ping: first line\nping: destination unreachable\n"
    fake_ping(lambda cmd, **kw: _completed(stdout="", stderr=stderr, returncode=2))
    result = ping_util.ping_ip("203.0.113.10", count=1)
    assert result["reachable"] is False
    assert result["error"] == "ping: destination unreachable"


def test_ping_returncode_error_truncates_200_chars(fake_ping):
    long_err = "x" * 300
    fake_ping(lambda cmd, **kw: _completed(stdout="", stderr=long_err, returncode=2))
    result = ping_util.ping_ip("203.0.113.10", count=1)
    assert result["error"] == "x" * 200


def test_ping_missing_stats_fields_default(fake_ping):
    fake_ping(lambda cmd, **kw: _completed(stdout="irrelevant output", returncode=0))
    result = ping_util.ping_ip("203.0.113.10", count=2)
    assert result["reachable"] is False
    assert result["packets_sent"] == 2
    assert result["packets_received"] == 0
    assert result["packet_loss"] is None
    assert result["rtt_min_ms"] is None
    assert result["error"] is None
