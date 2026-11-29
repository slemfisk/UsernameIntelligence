"""SSRF policy: exact host allowlist, address classification, DNS-pinned connections.

DNS rebinding protection: name resolution happens *only* inside ``PinnedBackend.connect_tcp``.
Every resolved address is validated, and the socket is opened to that validated IP literal.
httpcore then starts TLS with ``server_hostname=<original hostname>``, so SNI and certificate
verification still use the real name. No second lookup exists that an attacker could rebind.
"""

import asyncio
import ipaddress
import re
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpcore
import httpx

from username_intel.models import ACCOUNT, Site

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
Resolver = Callable[[str, int], Awaitable[list[str]]]
"""async (host, port) -> list of IP address strings."""

DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


class PolicyViolationError(Exception):
    """A URL, host, port or address was refused. Never retried."""


class DnsError(Exception):
    """Name resolution failed or returned nothing; the connection is refused (fail closed)."""


class AddressClass(StrEnum):
    GLOBAL = "global"
    UNSPECIFIED = "unspecified"
    LOOPBACK = "loopback"
    LINK_LOCAL = "link-local"
    MULTICAST = "multicast"
    PRIVATE = "private"
    RESERVED = "reserved"
    NON_GLOBAL = "non-global"  # e.g. CGNAT 100.64/10, documentation, benchmarking ranges


def classify_address(ip: IPAddress) -> AddressClass:
    """Classify an address; IPv4 embedded in IPv6 (mapped, NAT64, 6to4, Teredo) is unwrapped."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded: list[ipaddress.IPv4Address] = []
        if ip.ipv4_mapped is not None:
            embedded.append(ip.ipv4_mapped)
        if ip in _NAT64:
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None:
            embedded.append(ip.sixtofour)
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        for inner in embedded:
            if (cls := classify_address(inner)) is not AddressClass.GLOBAL:
                return cls
        if ip.ipv4_mapped is not None:
            return AddressClass.GLOBAL  # ::ffff:<global v4> is that v4 address
    checks = (
        (ip.is_unspecified, AddressClass.UNSPECIFIED),
        (ip.is_loopback, AddressClass.LOOPBACK),
        (ip.is_link_local, AddressClass.LINK_LOCAL),
        (ip.is_multicast, AddressClass.MULTICAST),
        (ip.is_private, AddressClass.PRIVATE),
        # fec0::/10 (deprecated site-local, RFC 3879): ipaddress calls it neither private nor
        # non-global, so without this a DNS answer in that range would count as public (Phase 7)
        (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local, AddressClass.PRIVATE),
        (ip.is_reserved, AddressClass.RESERVED),
        (not ip.is_global, AddressClass.NON_GLOBAL),
    )
    return next((cls for hit, cls in checks if hit), AddressClass.GLOBAL)


def template_host(template: str) -> tuple[str, bool] | None:
    """(ascii host, has_account_label) for a https URL template, or None if unusable."""
    parts = urlsplit(template)
    if parts.scheme != "https":
        return None
    netloc_host = (parts.hostname or "").lower()
    has_label = netloc_host.startswith(ACCOUNT + ".")
    if ACCOUNT in netloc_host and not has_label:
        return None  # {account} elsewhere in the host: unsupported, fails closed
    try:
        host = httpx.URL(template.replace(ACCOUNT, "a")).raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, UnicodeDecodeError):
        return None
    return (host.partition(".")[2] if has_label else host), has_label


@dataclass(frozen=True)
class HostAllowlist:
    """Hosts the engine may ever connect to, derived from the dataset (never from users)."""

    exact: frozenset[str] = frozenset()
    label_parents: frozenset[str] = frozenset()
    """Parents of ``{account}.<parent>`` templates: exactly one DNS label below them is allowed."""

    @classmethod
    def from_sites(cls, sites: Iterable[Site]) -> "HostAllowlist":
        exact: set[str] = set()
        parents: set[str] = set()
        for site in sites:
            for template in (site.uri_check, site.uri_pretty):
                if template and (parsed := template_host(template)):
                    (parents if parsed[1] else exact).add(parsed[0])
        return cls(frozenset(exact), frozenset(parents))

    def permits(self, host: str) -> bool:
        host = host.lower()
        if host in self.exact:
            return True
        label, _, parent = host.partition(".")
        return parent in self.label_parents and DNS_LABEL.fullmatch(label) is not None


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class UrlPolicy:
    allowlist: HostAllowlist
    allowed_ports: frozenset[int] = frozenset({443})
    trusted_networks: tuple[IPNetwork, ...] = ()
    """Explicit exemptions from the global-address rule. Keep empty in production; tests use
    it to reach a local mock server. Every other rule still applies to trusted addresses."""

    def check_port(self, port: int) -> None:
        if port not in self.allowed_ports:
            raise PolicyViolationError(f"port {port} is not allowed")

    def check_url(self, url: str, allowed_hosts: frozenset[str] | None = None) -> httpx.URL:
        """Validate a URL before any request. ``allowed_hosts`` narrows to one site's hosts."""
        try:
            parsed = httpx.URL(url)
            host = parsed.raw_host.decode("ascii").lower()
        except (httpx.InvalidURL, UnicodeDecodeError) as e:
            raise PolicyViolationError(f"invalid URL: {e}") from e
        if parsed.scheme != "https":
            raise PolicyViolationError(f"scheme {parsed.scheme!r} is not https")
        if parsed.userinfo:
            raise PolicyViolationError("credentials in URL are not allowed")
        if not host or host.endswith("."):
            raise PolicyViolationError(f"invalid host {host!r}")
        if _is_ip_literal(host):
            raise PolicyViolationError(f"IP-literal host {host!r} is not allowed")
        self.check_port(parsed.port or 443)
        if not self.allowlist.permits(host):
            raise PolicyViolationError(f"host {host!r} is not allowlisted")
        if allowed_hosts is not None and host not in allowed_hosts:
            raise PolicyViolationError(f"host {host!r} is not allowed for this site")
        return parsed

    def check_address(self, address: str) -> IPAddress:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as e:
            raise PolicyViolationError(f"resolver returned a non-IP value {address!r}") from e
        if any(ip in net for net in self.trusted_networks):
            return ip
        cls = classify_address(ip)
        if cls is not AddressClass.GLOBAL:
            raise PolicyViolationError(f"address {ip} is {cls}")
        return ip


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _CloseOnFailedTls(httpcore.AsyncNetworkStream):
    """Closes the TCP stream when the TLS upgrade fails for *any* reason.

    httpcore 1.0.x doesn't close the plain stream if ``start_tls`` raises (it only retries on
    ConnectError), so a task cancelled during the handshake leaked its socket until garbage
    collection. Added in Phase 5, after shutdown-time cancellations exposed it."""

    def __init__(self, inner: httpcore.AsyncNetworkStream) -> None:
        self._inner = inner

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            return await self._inner.start_tls(ssl_context, server_hostname, timeout)
        except BaseException:
            with anyio.CancelScope(shield=True):  # close even while being cancelled
                await self._inner.aclose()
            raise

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Network backend that validates every resolved address and connects to that exact IP."""

    def __init__(
        self,
        policy: UrlPolicy,
        resolver: Resolver = system_resolver,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._policy = policy
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if _is_ip_literal(host) or not self._policy.allowlist.permits(host):
            raise PolicyViolationError(f"connection to {host!r} is not allowlisted")
        self._policy.check_port(port)
        try:
            async with asyncio.timeout(timeout):
                addresses = await self._resolver(host, port)
        except TimeoutError as e:
            raise DnsError(f"DNS lookup for {host!r} timed out") from e
        except OSError as e:
            raise DnsError(f"DNS lookup for {host!r} failed: {e}") from e
        if not addresses:
            raise DnsError(f"DNS lookup for {host!r} returned no addresses")
        validated = [self._policy.check_address(a) for a in addresses]  # all must pass

        last_error: httpcore.ConnectError | None = None
        for ip in validated:
            try:
                stream = await self._inner.connect_tcp(
                    str(ip), port, timeout, local_address, socket_options
                )
            except httpcore.ConnectError as e:
                last_error = e
            else:
                return _CloseOnFailedTls(stream)
        assert last_error is not None
        raise last_error

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise PolicyViolationError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)
