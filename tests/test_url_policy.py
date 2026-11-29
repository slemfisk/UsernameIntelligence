import asyncio
import ipaddress
import ssl
from collections.abc import Iterable
from typing import Any

import httpcore
import pytest

from username_intel.engine.url_policy import (
    AddressClass,
    DnsError,
    HostAllowlist,
    PinnedBackend,
    PolicyViolationError,
    Resolver,
    UrlPolicy,
    classify_address,
)

from factories import site_model

pytestmark = pytest.mark.anyio

ALLOW = HostAllowlist(frozenset({"api.github.com", "github.com"}), frozenset({"blogspot.com"}))
POLICY = UrlPolicy(ALLOW)


# --- address classification ----------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("8.8.8.8", AddressClass.GLOBAL),
        ("2606:4700:4700::1111", AddressClass.GLOBAL),
        ("0.0.0.0", AddressClass.UNSPECIFIED),
        ("::", AddressClass.UNSPECIFIED),
        ("127.0.0.1", AddressClass.LOOPBACK),
        ("127.8.9.10", AddressClass.LOOPBACK),
        ("::1", AddressClass.LOOPBACK),
        ("169.254.169.254", AddressClass.LINK_LOCAL),  # cloud metadata
        ("fe80::1", AddressClass.LINK_LOCAL),
        ("224.0.0.1", AddressClass.MULTICAST),
        ("ff02::1", AddressClass.MULTICAST),
        ("10.0.0.1", AddressClass.PRIVATE),
        ("172.16.5.4", AddressClass.PRIVATE),
        ("192.168.1.1", AddressClass.PRIVATE),
        ("fc00::1", AddressClass.PRIVATE),
        ("fd12:3456::1", AddressClass.PRIVATE),
        ("240.0.0.1", AddressClass.PRIVATE),  # 240/4 is listed as private by ipaddress
        ("100.64.0.1", AddressClass.NON_GLOBAL),  # CGNAT shared space
        ("::ffff:127.0.0.1", AddressClass.LOOPBACK),  # IPv4-mapped
        ("::ffff:10.1.2.3", AddressClass.PRIVATE),
        ("::ffff:8.8.8.8", AddressClass.GLOBAL),
        ("64:ff9b::7f00:1", AddressClass.LOOPBACK),  # NAT64 of 127.0.0.1
        ("2002:c0a8:0101::1", AddressClass.PRIVATE),  # 6to4 of 192.168.1.1
        # Phase 7 review: edge cases a resolver could return
        ("fec0::1", AddressClass.PRIVATE),  # deprecated site-local (was classified global)
        ("fe80::1%eth0", AddressClass.LINK_LOCAL),  # scoped link-local
        ("::127.0.0.1", AddressClass.RESERVED),  # IPv4-compatible (deprecated)
        ("64:ff9b:1::a00:1", AddressClass.PRIVATE),  # local-use NAT64 (RFC 8215)
        ("::ffff:0:7f00:1", AddressClass.RESERVED),  # IPv4-translated
        ("2001:db8::1", AddressClass.PRIVATE),  # documentation
        ("100::1", AddressClass.PRIVATE),  # discard-only
        ("255.255.255.255", AddressClass.PRIVATE),  # broadcast
        ("198.18.0.1", AddressClass.PRIVATE),  # benchmarking
    ],
)
def test_classify_address(address: str, expected: AddressClass) -> None:
    assert classify_address(ipaddress.ip_address(address)) is expected


def test_trusted_networks_is_an_explicit_exemption_only() -> None:
    policy = UrlPolicy(ALLOW, trusted_networks=(ipaddress.ip_network("127.0.0.1/32"),))
    assert str(policy.check_address("127.0.0.1")) == "127.0.0.1"
    with pytest.raises(PolicyViolationError, match="loopback"):
        policy.check_address("127.0.0.2")
    with pytest.raises(PolicyViolationError, match="loopback"):
        POLICY.check_address("127.0.0.1")


def test_check_address_rejects_garbage() -> None:
    with pytest.raises(PolicyViolationError, match="non-IP"):
        POLICY.check_address("not-an-ip")


# --- allowlist -----------------------------------------------------------------------------


def test_allowlist_from_sites() -> None:
    sites = [
        site_model(),
        site_model(name="Blog", uri_check="https://{account}.blogspot.com/", uri_pretty=None),
        site_model(name="Old", uri_check="http://plain.example/{account}", uri_pretty=None),
    ]
    allow = HostAllowlist.from_sites(sites)
    assert allow.exact == frozenset({"api.github.com", "github.com"})  # http:// site excluded
    assert allow.label_parents == frozenset({"blogspot.com"})


@pytest.mark.parametrize(
    ("host", "ok"),
    [
        ("github.com", True),
        ("GitHub.com", True),
        ("www.github.com", False),  # exact, no implicit subdomains
        ("github.com.evil.test", False),
        ("alice.blogspot.com", True),
        ("a.b.blogspot.com", False),  # exactly one label
        ("-bad.blogspot.com", False),
        ("blogspot.com", False),
    ],
)
def test_allowlist_permits(host: str, ok: bool) -> None:
    assert ALLOW.permits(host) is ok


# --- URL checks ------------------------------------------------------------------------------


def test_check_url_accepts_allowlisted_https() -> None:
    assert POLICY.check_url("https://api.github.com/users/x").host == "api.github.com"


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("http://github.com/x", "not https"),
        ("ftp://github.com/x", "not https"),
        ("https://user:pw@github.com/x", "credentials"),
        ("https://user@github.com/x", "credentials"),
        ("https://github.com:8443/x", "port 8443"),
        ("https://127.0.0.1/x", "IP-literal"),
        ("https://[::1]/x", "IP-literal"),
        ("https://evil.test/x", "not allowlisted"),
        ("https://github.com./x", "invalid host"),
        ("https://github.com:99999/x", "port 99999"),
    ],
)
def test_check_url_rejections(url: str, match: str) -> None:
    with pytest.raises(PolicyViolationError, match=match):
        POLICY.check_url(url)


def test_check_url_site_scope() -> None:
    with pytest.raises(PolicyViolationError, match="not allowed for this site"):
        POLICY.check_url("https://github.com/x", frozenset({"api.github.com"}))


# --- pinned backend ----------------------------------------------------------------------------


class FakeStream(httpcore.AsyncNetworkStream):
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        return None

    async def aclose(self) -> None:
        return None


class RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, fail: set[str] | None = None) -> None:
        self.connected: list[tuple[str, int]] = []
        self.fail = fail or set()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.connected.append((host, port))
        if host in self.fail:
            raise httpcore.ConnectError("refused")
        return FakeStream()


def resolver_for(*answers: list[str]) -> tuple[list[str], Resolver]:
    calls: list[str] = []
    queue = list(answers)

    async def resolve(host: str, port: int) -> list[str]:
        calls.append(host)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return calls, resolve


async def test_backend_connects_to_validated_ip_not_hostname() -> None:
    inner = RecordingBackend()
    calls, resolve = resolver_for(["8.8.8.8"])
    backend = PinnedBackend(POLICY, resolve, inner)
    await backend.connect_tcp("github.com", 443)
    assert calls == ["github.com"]
    assert inner.connected == [("8.8.8.8", 443)]


@pytest.mark.parametrize(
    "answers",
    [
        ["127.0.0.1"],
        ["10.0.0.1"],
        ["169.254.169.254"],
        ["::1"],
        ["fe80::1"],
        ["fc00::1"],
        ["::ffff:127.0.0.1"],
        ["64:ff9b::a00:1"],
        ["8.8.8.8", "10.0.0.1"],  # one bad answer poisons the whole set
        ["2606:4700:4700::1111", "::1"],
    ],
)
async def test_backend_rejects_non_global_answers_before_connecting(answers: list[str]) -> None:
    inner = RecordingBackend()
    _, resolve = resolver_for(answers)
    backend = PinnedBackend(POLICY, resolve, inner)
    with pytest.raises(PolicyViolationError):
        await backend.connect_tcp("github.com", 443)
    assert inner.connected == []


async def test_backend_rejects_host_and_port_before_resolving() -> None:
    inner = RecordingBackend()
    calls, resolve = resolver_for(["8.8.8.8"])
    backend = PinnedBackend(POLICY, resolve, inner)
    for host, port in [("evil.test", 443), ("127.0.0.1", 443), ("github.com", 80)]:
        with pytest.raises(PolicyViolationError):
            await backend.connect_tcp(host, port)
    assert calls == []
    assert inner.connected == []


async def test_backend_fails_closed_on_dns_failure() -> None:
    async def broken(host: str, port: int) -> list[str]:
        raise OSError("NXDOMAIN")

    async def empty(host: str, port: int) -> list[str]:
        return []

    for resolver in (broken, empty):
        inner = RecordingBackend()
        with pytest.raises(DnsError):
            await PinnedBackend(POLICY, resolver, inner).connect_tcp("github.com", 443)
        assert inner.connected == []


async def test_backend_dns_timeout() -> None:
    async def slow(host: str, port: int) -> list[str]:
        await asyncio.sleep(5)
        return ["8.8.8.8"]

    with pytest.raises(DnsError, match="timed out"):
        await PinnedBackend(POLICY, slow, RecordingBackend()).connect_tcp("github.com", 443, 0.05)


async def test_backend_tries_next_validated_address() -> None:
    inner = RecordingBackend(fail={"8.8.8.8"})
    _, resolve = resolver_for(["8.8.8.8", "8.8.4.4"])
    await PinnedBackend(POLICY, resolve, inner).connect_tcp("github.com", 443)
    assert inner.connected == [("8.8.8.8", 443), ("8.8.4.4", 443)]


async def test_dns_rebinding_each_connection_validates_its_own_answer() -> None:
    """Simulated rebinding: 1st answer is public, 2nd answer is loopback. The 1st connection
    goes to the IP that was validated; the 2nd lookup is refused before any connect."""
    inner = RecordingBackend()
    calls, resolve = resolver_for(["8.8.8.8"], ["127.0.0.1"])
    backend = PinnedBackend(POLICY, resolve, inner)
    await backend.connect_tcp("github.com", 443)
    with pytest.raises(PolicyViolationError, match="loopback"):
        await backend.connect_tcp("github.com", 443)
    assert calls == ["github.com", "github.com"]  # exactly one lookup per connection
    assert inner.connected == [("8.8.8.8", 443)]


async def test_backend_refuses_unix_sockets() -> None:
    with pytest.raises(PolicyViolationError):
        await PinnedBackend(POLICY).connect_unix_socket("/var/run/docker.sock")


class TlsFailingStream(FakeStream):
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.closed = False

    async def start_tls(
        self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.AsyncNetworkStream:
        raise self.error

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("error", [httpcore.ConnectError("bad cert"), asyncio.CancelledError()])
async def test_failed_or_cancelled_tls_upgrade_closes_the_socket(error: BaseException) -> None:
    raw = TlsFailingStream(error)

    class Backend(RecordingBackend):
        async def connect_tcp(self, *args: Any, **kwargs: Any) -> httpcore.AsyncNetworkStream:
            return raw

    _, resolve = resolver_for(["8.8.8.8"])
    stream = await PinnedBackend(POLICY, resolve, Backend()).connect_tcp("github.com", 443)
    with pytest.raises(type(error)):
        await stream.start_tls(ssl.create_default_context(), "github.com")
    assert raw.closed  # httpcore alone would leave this socket open
