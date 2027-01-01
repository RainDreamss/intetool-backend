"""dns_util 纯逻辑单测：mock dns.resolver，不真发任何 DNS 查询。"""
from types import SimpleNamespace

import dns.exception
import dns.resolver
import pytest

from app.utils import dns_util


class _FakeResolver:
    def __init__(self, answer=None, exc=None):
        self._answer = answer
        self._exc = exc
        self.calls = []

    def resolve(self, name, rdtype):
        self.calls.append((name, rdtype))
        if self._exc is not None:
            raise self._exc
        return self._answer


class _FakeSystemResolverClass:
    created = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.nameservers = None
        self.lifetime = None
        self.timeout = None
        _FakeSystemResolverClass.created.append(self)


# ---------------------------------------------------------------------------
# determine_nameservers
# ---------------------------------------------------------------------------

def test_determine_nameservers_default_with_resolved_custom_dns(monkeypatch):
    monkeypatch.setattr(dns_util, "_resolve_via_system", lambda name: ["203.0.113.53"])
    ips, desc = dns_util.determine_nameservers(None)
    assert ips == ["203.0.113.53"]
    assert desc == f"{dns_util.DEFAULT_CUSTOM_DNS} (203.0.113.53)"


def test_determine_nameservers_default_fallback_to_system(monkeypatch):
    monkeypatch.setattr(dns_util, "_resolve_via_system", lambda name: [])
    ips, desc = dns_util.determine_nameservers(None)
    assert ips is None
    assert desc == f"system ({dns_util.DEFAULT_CUSTOM_DNS} 不可用，已回退系统解析器)"


@pytest.mark.parametrize("value", ["system", "SYSTEM", "  System  "])
def test_determine_nameservers_explicit_system(value):
    ips, desc = dns_util.determine_nameservers(value)
    assert ips is None
    assert desc == "system"


def test_determine_nameservers_explicit_ip():
    ips, desc = dns_util.determine_nameservers("203.0.113.53")
    assert ips == ["203.0.113.53"]
    assert desc == "203.0.113.53"


def test_determine_nameservers_explicit_ipv6():
    ips, desc = dns_util.determine_nameservers("2001:db8::53")
    assert ips == ["2001:db8::53"]
    assert desc == "2001:db8::53"


def test_determine_nameservers_explicit_domain_resolves(monkeypatch):
    monkeypatch.setattr(
        dns_util, "_resolve_via_system", lambda name: ["203.0.113.1", "203.0.113.2"]
    )
    ips, desc = dns_util.determine_nameservers(" dns.example.com ")
    assert ips == ["203.0.113.1", "203.0.113.2"]
    assert desc == "dns.example.com (203.0.113.1, 203.0.113.2)"


def test_determine_nameservers_explicit_domain_unresolvable_raises(monkeypatch):
    monkeypatch.setattr(dns_util, "_resolve_via_system", lambda name: [])
    with pytest.raises(ValueError) as exc_info:
        dns_util.determine_nameservers("dns.invalid.example")
    assert "无法解析 DNS 服务器 'dns.invalid.example'" in str(exc_info.value)


# ---------------------------------------------------------------------------
# _resolve_via_system
# ---------------------------------------------------------------------------

def test_resolve_via_system_success(monkeypatch):
    def fake_resolve(name, rdtype, lifetime=None):
        assert name == "dns.example.com"
        assert rdtype == "A"
        return [SimpleNamespace(address="203.0.113.1"), SimpleNamespace(address="203.0.113.2")]

    monkeypatch.setattr(dns_util.dns.resolver, "resolve", fake_resolve)
    assert dns_util._resolve_via_system("dns.example.com") == ["203.0.113.1", "203.0.113.2"]


@pytest.mark.parametrize("exc", [dns.exception.DNSException("boom"), OSError("net down")])
def test_resolve_via_system_failure_returns_empty(monkeypatch, exc):
    def fake_resolve(name, rdtype, lifetime=None):
        raise exc

    monkeypatch.setattr(dns_util.dns.resolver, "resolve", fake_resolve)
    assert dns_util._resolve_via_system("dns.example.com") == []


# ---------------------------------------------------------------------------
# _make_resolver
# ---------------------------------------------------------------------------

def test_make_resolver_with_explicit_nameservers(monkeypatch):
    _FakeSystemResolverClass.created.clear()
    monkeypatch.setattr(dns_util.dns.resolver, "Resolver", _FakeSystemResolverClass)
    resolver = dns_util._make_resolver(["203.0.113.53"], timeout_sec=4)
    assert resolver.kwargs == {"configure": False}
    assert resolver.nameservers == ["203.0.113.53"]
    assert resolver.lifetime == 4
    assert resolver.timeout == 4


def test_make_resolver_without_nameservers_uses_system(monkeypatch):
    _FakeSystemResolverClass.created.clear()
    monkeypatch.setattr(dns_util.dns.resolver, "Resolver", _FakeSystemResolverClass)
    resolver = dns_util._make_resolver(None)
    assert resolver.args == () and resolver.kwargs == {}
    assert resolver.lifetime == dns_util.DEFAULT_TIMEOUT_SEC
    assert resolver.timeout == dns_util.DEFAULT_TIMEOUT_SEC


# ---------------------------------------------------------------------------
# resolve_a
# ---------------------------------------------------------------------------

def test_resolve_a_success_sorts_and_dedups(monkeypatch):
    answer = [
        SimpleNamespace(address="203.0.113.2"),
        SimpleNamespace(address="203.0.113.1"),
        SimpleNamespace(address="203.0.113.2"),
    ]
    resolver = _FakeResolver(answer=answer)
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)

    result = dns_util.resolve_a("www.example.com", ["203.0.113.53"])
    assert result == {
        "resolved": True,
        "addresses": ["203.0.113.1", "203.0.113.2"],
        "error": None,
    }
    assert resolver.calls == [("www.example.com", "A")]


@pytest.mark.parametrize("exc", [dns.resolver.NXDOMAIN(), dns.resolver.NoAnswer()])
def test_resolve_a_no_answer_is_not_error(monkeypatch, exc):
    resolver = _FakeResolver(exc=exc)
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    assert dns_util.resolve_a("no-such.example", None) == {
        "resolved": False,
        "addresses": [],
        "error": None,
    }


def test_resolve_a_no_nameservers(monkeypatch):
    resolver = _FakeResolver(exc=dns.resolver.NoNameservers())
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    result = dns_util.resolve_a("www.example.com", ["203.0.113.53"])
    assert result["resolved"] is False
    assert result["addresses"] == []
    assert result["error"].startswith("no reachable nameserver: ")


def test_resolve_a_timeout(monkeypatch):
    resolver = _FakeResolver(exc=dns.exception.Timeout())
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    result = dns_util.resolve_a("www.example.com", None, timeout_sec=7)
    assert result["resolved"] is False
    assert result["error"] == "DNS query timed out (7s)"


def test_resolve_a_generic_dns_exception(monkeypatch):
    class _WeirdError(dns.exception.DNSException):
        pass

    resolver = _FakeResolver(exc=_WeirdError("weird"))
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    result = dns_util.resolve_a("www.example.com", None)
    assert result["resolved"] is False
    assert result["error"].startswith("_WeirdError: weird")


def test_resolve_a_os_error(monkeypatch):
    resolver = _FakeResolver(exc=OSError("network unreachable"))
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    result = dns_util.resolve_a("www.example.com", None)
    assert result["resolved"] is False
    assert result["error"] == "network error: network unreachable"


def test_resolve_a_empty_answer_not_resolved(monkeypatch):
    resolver = _FakeResolver(answer=[])
    monkeypatch.setattr(dns_util, "_make_resolver", lambda ns, timeout=None: resolver)
    result = dns_util.resolve_a("empty.example", None)
    assert result == {"resolved": False, "addresses": [], "error": None}
