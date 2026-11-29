"""Transport behaviour against the local mock HTTPS server (no external sites)."""

import asyncio
import itertools
import json
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import (
    ErrorKind,
    Fetcher,
    PinnedTransport,
    default_ssl_context,
    retry_after_seconds,
)
from username_intel.engine.url_policy import PinnedBackend, PolicyViolationError, UrlPolicy

from conftest import FetcherFactory
from mock_server import FakeDns, Handler, MockServer, Route, closed_port, prepare

pytestmark = pytest.mark.anyio


def slow(seconds: float, status: int, body: bytes) -> Route:
    def route(h: Handler) -> None:
        time.sleep(seconds)
        h.reply(status, body)

    return route


def ok_json(h: Handler) -> None:
    h.reply(200, b'{"login":"alice"}', {"Content-Type": "application/json"})


# --- basics, TLS and pinning --------------------------------------------------------------


async def test_get_success(server: MockServer, fetcher: Fetcher, policy: UrlPolicy) -> None:
    server.routes["/u/alice"] = ok_json
    out = await fetcher.fetch(prepare(policy, server.port, "/u/{account}"), job="j")
    assert out.error is None
    assert out.final is not None
    assert (out.final.status, out.final.body) == (200, b'{"login":"alice"}')
    assert out.attempts == 1
    _, _, headers, _ = server.log[0]
    assert headers["Host"] == f"mock.test:{server.port}"
    assert headers["User-Agent"].startswith("UsernameIntel/")


async def test_connects_to_pinned_ip_with_hostname_sni(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns
) -> None:
    server.routes["/u/alice"] = ok_json
    await fetcher.fetch(prepare(policy, server.port, "/u/{account}"), job="j")
    assert dns.calls == ["mock.test"]  # resolved once, by the pinned backend
    assert server.sni == ["mock.test"]  # TLS still presents the hostname, not the IP


def test_transport_installs_pinned_backend(policy: UrlPolicy) -> None:
    transport = PinnedTransport(policy)
    assert isinstance(transport._pool._network_backend, PinnedBackend)


async def test_sni_override_is_refused(policy: UrlPolicy) -> None:
    transport = PinnedTransport(policy)
    request = httpx.Request("GET", "https://mock.test/", extensions={"sni_hostname": "evil.test"})
    with pytest.raises(PolicyViolationError):
        await transport.handle_async_request(request)


async def test_certificate_for_other_name_fails_tls_without_retry(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    out = await fetcher.fetch(
        prepare(policy, server.port, "/u/{account}", host="wrong.test"), job="j"
    )
    assert out.error is not None
    assert out.error.kind is ErrorKind.TLS
    assert out.attempts == 1


async def test_untrusted_ca_fails_tls(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(ssl_context=default_ssl_context())  # system trust only
    out = await fetcher.fetch(prepare(policy, server.port, "/u/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TLS


async def test_site_headers_replace_defaults(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/u/alice"] = ok_json
    req = prepare(policy, server.port, "/u/{account}", headers={"user-agent": "SiteSpecific/1"})
    await fetcher.fetch(req, job="j")
    _, _, headers, _ = server.log[0]
    assert headers.get_all("User-Agent") == ["SiteSpecific/1"]


async def test_cookies_are_never_persisted(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/c/alice"] = lambda h: h.reply(200, b"x", {"Set-Cookie": "sid=secret; Path=/"})
    for _ in range(2):
        await fetcher.fetch(prepare(policy, server.port, "/c/{account}"), job="j")
    assert all("Cookie" not in headers for _, _, headers, _ in server.log)


# --- address policy at connect time -----------------------------------------------------------


@pytest.mark.parametrize(
    "answer", ["10.0.0.5", "192.168.1.10", "169.254.169.254", "::1", "fd00::1", "fe80::1"]
)
async def test_private_answers_are_refused_before_connecting(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns, answer: str
) -> None:
    server.routes["/u/alice"] = ok_json
    dns.set("private.test", [answer])
    out = await fetcher.fetch(
        prepare(policy, server.port, "/u/{account}", host="private.test"), job="j"
    )
    assert out.error is not None
    assert out.error.kind is ErrorKind.POLICY
    assert out.attempts == 1  # policy violations are never retried
    assert server.log == []


async def test_dns_rebinding_cannot_redirect_a_connection(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns
) -> None:
    """1st answer: the allowed server; 2nd answer: a private address (rebinding).
    The first request uses the IP it validated; the next lookup is validated on its own."""
    server.routes["/u/alice"] = ok_json
    dns.set("rebind.test", ["127.0.0.1"], ["10.0.0.9"])
    req = prepare(policy, server.port, "/u/{account}", host="rebind.test")
    first = await fetcher.fetch(req, job="j")
    second = await fetcher.fetch(req, job="j")
    assert first.final is not None
    assert first.final.status == 200
    assert second.error is not None
    assert second.error.kind is ErrorKind.POLICY
    assert "10.0.0.9" in second.error.message
    assert dns.calls == ["rebind.test", "rebind.test"]  # one lookup per connection
    assert server.hits("/u/alice") == 1


async def test_dns_failure_fails_closed(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns
) -> None:
    dns.set("private.test", [])
    out = await fetcher.fetch(
        prepare(policy, server.port, "/u/{account}", host="private.test"), job="j"
    )
    assert out.error is not None
    assert out.error.kind is ErrorKind.DNS


# --- redirects -------------------------------------------------------------------------------


def redirect(location: str, status: int = 302) -> Route:
    return lambda h: h.reply(status, b"", {"Location": location})


async def test_redirect_on_allowed_host_is_followed(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/r/alice"] = redirect("/profile/alice", 301)
    server.routes["/profile/alice"] = ok_json
    out = await fetcher.fetch(prepare(policy, server.port, "/r/{account}"), job="j")
    assert [r.status for r in out.responses] == [301, 200]
    assert out.final is not None
    assert out.final.url.endswith("/profile/alice")


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("https://evil.test/alice", "not allowlisted"),
        ("https://alt.test:{port}/alice", "not allowed for this site"),  # allowlisted, other site
        ("https://127.0.0.1:{port}/alice", "IP-literal"),
        ("http://mock.test:{port}/alice", "not https"),
        ("https://user:pw@mock.test:{port}/alice", "credentials"),
        ("https://mock.test:1/alice", "port 1"),
    ],
)
async def test_redirect_to_disallowed_target_is_not_followed(
    server: MockServer,
    fetcher: Fetcher,
    policy: UrlPolicy,
    dns: FakeDns,
    location: str,
    reason: str,
) -> None:
    server.routes["/r/alice"] = redirect(location.format(port=server.port))
    out = await fetcher.fetch(prepare(policy, server.port, "/r/{account}"), job="j")
    assert out.error is None
    assert [r.status for r in out.responses] == [302]
    assert out.redirect_rejected is not None
    assert reason in out.redirect_rejected
    assert dns.calls == ["mock.test"]  # the target was never resolved or contacted


async def test_unparseable_redirect_fails_closed(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns
) -> None:
    """Phase 7 review finding (documented, not changed): a Location httpx can't parse makes
    fetch() raise InvalidURL instead of returning redirect_rejected. It fails closed: nothing is
    resolved or contacted, and the runner turns it into an ``error`` result that stores only
    the exception type, never the attacker-controlled text."""
    server.routes["/r/alice"] = redirect("//[::1")
    with pytest.raises(httpx.InvalidURL):
        await fetcher.fetch(prepare(policy, server.port, "/r/{account}"), job="j")
    assert dns.calls == ["mock.test"]
    assert [path for _, path, _, _ in server.log] == ["/r/alice"]


async def test_redirect_to_host_resolving_to_private_ip(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy, dns: FakeDns
) -> None:
    dns.set("private.test", ["10.1.2.3"])
    server.routes["/r/alice"] = redirect(f"https://private.test:{server.port}/alice")
    req = prepare(
        policy,
        server.port,
        "/r/{account}",
        uri_pretty=f"https://private.test:{server.port}/{{account}}",
    )
    out = await fetcher.fetch(req, job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.POLICY
    assert [r.status for r in out.responses] == [302]


async def test_redirect_loop(server: MockServer, fetcher: Fetcher, policy: UrlPolicy) -> None:
    server.routes["/loop/alice"] = redirect("/loop2")
    server.routes["/loop2"] = redirect("/loop/alice")
    out = await fetcher.fetch(prepare(policy, server.port, "/loop/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.REDIRECT_LOOP


async def test_too_many_redirects(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(max_redirects=3)
    server.routes["/hop/alice"] = redirect("/hop1")
    for i in range(1, 10):
        server.routes[f"/hop{i}"] = redirect(f"/hop{i + 1}")
    out = await fetcher.fetch(prepare(policy, server.port, "/hop/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TOO_MANY_REDIRECTS
    assert len(out.responses) == 4  # initial + 3 followed


async def test_signal_redirect_status_is_not_followed(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/m/alice"] = redirect("/home")
    out = await fetcher.fetch(prepare(policy, server.port, "/m/{account}", m_code=302), job="j")
    assert [r.status for r in out.responses] == [302]
    assert server.hits("/home") == 0


async def test_post_303_becomes_get(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/api/check"] = redirect("/api/result", 303)
    server.routes["/api/result"] = ok_json
    req = prepare(
        policy,
        server.port,
        "/api/check",
        post_body='{"u":"{account}"}',
        headers={"Content-Type": "application/json"},
    )
    out = await fetcher.fetch(req, job="j")
    assert [(m, p) for m, p, _, _ in server.log] == [("POST", "/api/check"), ("GET", "/api/result")]
    assert json.loads(server.log[0][3]) == {"u": "alice"}
    assert out.final is not None
    assert out.final.status == 200


# --- timeouts, connection errors, size ----------------------------------------------------------


async def test_read_timeout_is_retried_then_reported(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(read_timeout=0.2, max_attempts=2)
    server.routes["/slow/alice"] = slow(1.0, 200, b"late")
    out = await fetcher.fetch(prepare(policy, server.port, "/slow/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TIMEOUT
    assert out.attempts == 2
    assert server.hits("/slow/alice") == 2


async def test_total_deadline_stops_slow_drip_body(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(read_timeout=1.0, deadline=0.4, max_attempts=1)

    def drip(h: Handler) -> None:
        h.send_response(200)
        h.send_header("Content-Length", "40")
        h.end_headers()
        for _ in range(40):
            h.wfile.write(b"x")
            h.wfile.flush()
            time.sleep(0.05)  # each read is quick; the whole body is not

    server.routes["/drip/alice"] = drip
    start = time.monotonic()
    out = await fetcher.fetch(prepare(policy, server.port, "/drip/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TIMEOUT
    assert "deadline" in out.error.message
    assert time.monotonic() - start < 1.5


async def test_connection_error_is_retried_then_reported(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    port = closed_port()
    widened = UrlPolicy(policy.allowlist, policy.allowed_ports | {port}, policy.trusted_networks)
    # Windows retries SYNs to a closed local port for ~2 s before refusing; allow for that.
    fetcher = await make_fetcher(url_policy=widened, max_attempts=2, connect_timeout=5, deadline=6)
    out = await fetcher.fetch(prepare(widened, port, "/u/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.CONNECT
    assert out.attempts == 2


async def test_oversized_declared_length(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(max_body_bytes=1000)
    server.routes["/big/alice"] = lambda h: h.reply(200, b"x" * 5000)
    out = await fetcher.fetch(prepare(policy, server.port, "/big/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TOO_LARGE
    assert out.attempts == 1


async def test_oversized_streamed_body_without_length(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(max_body_bytes=1000)
    server.routes["/stream/alice"] = lambda h: h.reply(200, b"x" * 50_000, content_length=False)
    out = await fetcher.fetch(prepare(policy, server.port, "/stream/{account}"), job="j")
    assert out.error is not None
    assert out.error.kind is ErrorKind.TOO_LARGE


# --- retries, 429 and Retry-After --------------------------------------------------------------


def sequence(*steps: tuple[int, dict[str, str]]) -> Route:
    calls = {"n": 0}

    def route(h: Handler) -> None:
        status, headers = steps[min(calls["n"], len(steps) - 1)]
        calls["n"] += 1
        h.reply(status, b"{}" if status == 200 else b"retry", headers)

    return route


async def test_429_waits_for_retry_after(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/rl/alice"] = sequence((429, {"Retry-After": "1"}), (200, {}))
    start = time.monotonic()
    out = await fetcher.fetch(prepare(policy, server.port, "/rl/{account}"), job="j")
    assert out.final is not None
    assert out.final.status == 200
    assert out.attempts == 2
    assert time.monotonic() - start >= 1.0 - 0.02


async def test_retry_after_pauses_the_host_for_other_jobs(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/rl/alice"] = sequence((429, {"Retry-After": "1"}), (200, {}))
    server.routes["/other/alice"] = ok_json
    first = asyncio.create_task(
        fetcher.fetch(prepare(policy, server.port, "/rl/{account}"), job="a")
    )
    while server.hits("/rl/alice") == 0:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    paused_at = time.monotonic()
    await fetcher.fetch(prepare(policy, server.port, "/other/{account}"), job="b")
    assert time.monotonic() - paused_at >= 0.8  # job b waited for job a's Retry-After
    await first


async def test_retry_after_beyond_cap_gives_up_but_keeps_host_paused(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/rl/alice"] = lambda h: h.reply(429, b"", {"Retry-After": "120"})
    out = await fetcher.fetch(prepare(policy, server.port, "/rl/{account}"), job="j")
    assert out.final is not None
    assert out.final.status == 429
    assert out.attempts == 1
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            fetcher.fetch(prepare(policy, server.port, "/rl/{account}"), job="k"), 0.3
        )


async def test_5xx_is_retried(server: MockServer, fetcher: Fetcher, policy: UrlPolicy) -> None:
    server.routes["/flaky/alice"] = sequence((503, {}), (502, {}), (200, {}))
    out = await fetcher.fetch(prepare(policy, server.port, "/flaky/{account}"), job="j")
    assert out.final is not None
    assert out.final.status == 200
    assert out.attempts == 3


async def test_5xx_exhausted_returns_last_response(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/down/alice"] = lambda h: h.reply(500, b"boom")
    out = await fetcher.fetch(prepare(policy, server.port, "/down/{account}"), job="j")
    assert out.error is None
    assert out.final is not None
    assert out.final.status == 500
    assert out.attempts == 3


async def test_challenge_is_never_retried(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/cf/alice"] = lambda h: h.reply(
        503, b"<title>Just a moment...</title>", {"cf-mitigated": "challenge"}
    )
    out = await fetcher.fetch(prepare(policy, server.port, "/cf/{account}"), job="j")
    assert out.attempts == 1
    assert server.hits("/cf/alice") == 1


def test_retry_after_parsing() -> None:
    assert retry_after_seconds("3") == 3.0
    assert retry_after_seconds(None) is None
    assert retry_after_seconds("soon") is None
    future = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    parsed = retry_after_seconds(future)
    assert parsed is not None
    assert 25 <= parsed <= 30
    past = format_datetime(datetime.now(UTC) - timedelta(days=1), usegmt=True)
    assert retry_after_seconds(past) == 0.0


# --- scheduler integration and cancellation ----------------------------------------------------


async def test_per_host_concurrency_seen_by_server(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(Scheduler(global_limit=20, default_limits=HostLimits(2, 0)))
    server.routes["/slow/alice"] = slow(0.2, 200, b"{}")
    req = prepare(policy, server.port, "/slow/{account}")
    await asyncio.gather(*(fetcher.fetch(req, job=f"job{i}") for i in range(6)))
    assert server.peak_host[f"mock.test:{server.port}"] == 2


async def test_global_concurrency_seen_by_server(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(Scheduler(global_limit=3, default_limits=HostLimits(10, 0)))
    server.routes["/slow/alice"] = slow(0.2, 200, b"{}")
    reqs = [
        prepare(policy, server.port, "/slow/{account}", host=h) for h in ("mock.test", "alt.test")
    ]
    await asyncio.gather(*(fetcher.fetch(reqs[i % 2], job=f"job{i}") for i in range(8)))
    assert server.peak_total == 3


async def test_min_interval_seen_by_server(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    fetcher = await make_fetcher(Scheduler(global_limit=20, default_limits=HostLimits(5, 0.15)))
    server.routes["/u/alice"] = ok_json
    req = prepare(policy, server.port, "/u/{account}")
    await asyncio.gather(*(fetcher.fetch(req, job=f"job{i}") for i in range(3)))
    times = sorted(t for _, t in server.starts)
    assert all(b - a >= 0.15 - 0.02 for a, b in itertools.pairwise(times)), times


async def test_cancel_during_active_request(
    server: MockServer, fetcher: Fetcher, policy: UrlPolicy
) -> None:
    server.routes["/hang/alice"] = slow(2, 200, b"")
    task = asyncio.create_task(
        fetcher.fetch(prepare(policy, server.port, "/hang/{account}"), job="j")
    )
    while server.hits("/hang/alice") == 0:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (fetcher.scheduler.active, fetcher.scheduler.queued) == (0, 0)
    assert server.hits("/hang/alice") == 1  # no retry after cancellation


async def test_cancel_while_queued_sends_nothing(
    server: MockServer, make_fetcher: FetcherFactory, policy: UrlPolicy
) -> None:
    scheduler = Scheduler(global_limit=1, default_limits=HostLimits(1, 0))
    fetcher = await make_fetcher(scheduler)
    server.routes["/u/alice"] = ok_json
    async with scheduler.slot("holder", "other.test"):
        task = asyncio.create_task(
            fetcher.fetch(prepare(policy, server.port, "/u/{account}"), job="j")
        )
        await asyncio.sleep(0.05)
        assert scheduler.queued == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (scheduler.active, scheduler.queued) == (0, 0)
    assert server.log == []
