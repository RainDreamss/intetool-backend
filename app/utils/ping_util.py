# app/utils/ping_util.py
"""
简单 ping 拨测工具。

安全约定:
  - 调用方必须保证 ip 已通过 IPv4 格式校验（schema 层负责）
  - subprocess 使用参数列表形式（shell=False），不存在命令注入风险
  - 单次 ping 有硬性超时，防止线程被挂死
"""
import re
import shutil
import subprocess
from typing import Dict, Optional

from settings import Settings

_settings = Settings()
PING_DEFAULT_COUNT = _settings.ping_default_count
PING_DEFAULT_WAIT_SECONDS = _settings.ping_default_wait_seconds

# Linux ping 输出解析
_LOSS_RE = re.compile(r'(\d+(?:\.\d+)?)% packet loss')
_RECV_RE = re.compile(r'(\d+) received')
_RTT_RE = re.compile(
    r'(?:rtt|round-trip) min/avg/max(?:/mdev)? = ([\d.]+)/([\d.]+)/([\d.]+)'
)


def _result(ip: str, error: Optional[str] = None, **kw) -> Dict:
    base = {
        "ip": ip,
        "reachable": False,
        "packets_sent": 0,
        "packets_received": 0,
        "packet_loss": None,      # 百分比，如 33.3
        "rtt_min_ms": None,
        "rtt_avg_ms": None,
        "rtt_max_ms": None,
        "error": error,
    }
    base.update(kw)
    return base


def ping_ip(ip: str, count: int = PING_DEFAULT_COUNT,
            wait_sec: int = PING_DEFAULT_WAIT_SECONDS) -> Dict:
    """
    对单个 IPv4 地址执行 ping 拨测。

    :param ip: 已通过校验的 IPv4 字符串
    :param count: 发送探测包数量（-c）
    :param wait_sec: 每个探测包等待响应的超时秒数（-W）
    :return: 拨测结果 dict（见 _result 字段）
    """
    if not shutil.which("ping"):
        return _result(ip, error="ping command not available on server")

    # 硬性超时兜底: count 个包各 wait_sec + 默认 1s 发包间隔 + 余量
    hard_timeout = count * (wait_sec + 1) + 3
    try:
        proc = subprocess.run(
            ["ping", "-c", str(count), "-W", str(wait_sec), ip],
            capture_output=True,
            text=True,
            timeout=hard_timeout,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return _result(ip, error=f"ping did not finish within {hard_timeout}s")
    except OSError as e:
        return _result(ip, error=f"failed to execute ping: {e}")

    stdout = proc.stdout or ""

    loss_m = _LOSS_RE.search(stdout)
    recv_m = _RECV_RE.search(stdout)
    rtt_m = _RTT_RE.search(stdout)

    packet_loss = float(loss_m.group(1)) if loss_m else None
    received = int(recv_m.group(1)) if recv_m else 0

    result = _result(
        ip,
        # returncode 0 = 至少收到一个回包；1 = 全部丢失；2/其他 = 执行错误
        reachable=(proc.returncode == 0 and received > 0),
        packets_sent=count,
        packets_received=received,
        packet_loss=packet_loss,
    )

    if rtt_m:
        result["rtt_min_ms"] = float(rtt_m.group(1))
        result["rtt_avg_ms"] = float(rtt_m.group(2))
        result["rtt_max_ms"] = float(rtt_m.group(3))

    if proc.returncode not in (0, 1):
        # 执行层面的错误（如主机不可达、参数问题），附带 stderr 摘要便于排障
        err = (proc.stderr or stdout).strip().splitlines()
        result["error"] = err[-1][:200] if err else f"ping exit code {proc.returncode}"

    return result
