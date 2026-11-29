"""End-to-end: build -> pinned fetch -> detect -> score, against the local mock server."""

from typing import Any

import pytest

from username_intel.engine.builder import NotApplicableError
from username_intel.engine.check import check_site, random_username
from username_intel.engine.common import SignalKind, Verdict
from username_intel.engine.transport import ErrorKind, Fetcher
from username_intel.models import Site

from factories import site_model
from mock_server import Handler, MockServer

pytestmark = pytest.mark.anyio


def mock_site(server: MockServer, **overrides: Any) -> Site:
    base: dict[str, Any] = {
        "uri_check": f"https://mock.test:{server.port}/api/users/{{account}}",
        "uri_pretty": f"https://mock.test:{server.port}/{{account}}",
        "e_string": '"login":',
        "m_string": '"message":"Not Found"',
    }
    return site_model(**(base | overrides))


def users_api(h: Handler) -> None:
    name = h.path.rsplit("/", 1)[-1]
    if name == "alice":
        h.reply(200, b'{"login": "alice", "id": 7}', {"Content-Type": "application/json"})
    else:
        h.reply(404, b'{"message": "Not Found"}', {"Content-Type": "application/json"})


async def test_found(server: MockServer, fetcher: Fetcher) -> None:
    server.routes["/api/users/alice"] = users_api
    result = await check_site(mock_site(server), "alice", fetcher, job="j")
    assert result.verdict is Verdict.FOUND
    assert result.confidence.level == "high"
    assert {c.kind for c in result.confidence.contributions} == {
        SignalKind.STATUS_EXISTS,
        SignalKind.E_STRING_JSON,
    }
    assert result.url == f"https://mock.test:{server.port}/alice"
    assert result.http_status == 200


async def test_not_found(server: MockServer, fetcher: Fetcher) -> None:
    server.routes["/api/users/nobody"] = users_api
    result = await check_site(mock_site(server), "nobody", fetcher, job="j")
    assert result.verdict is Verdict.NOT_FOUND
    assert result.confidence.score >= 0.8


async def test_found_with_distinct_control(server: MockServer, fetcher: Fetcher) -> None:
    server.routes["/api/users/alice"] = users_api
    control = random_username()
    server.routes[f"/api/users/{control}"] = users_api
    result = await check_site(mock_site(server), "alice", fetcher, job="j", with_control=True)
    assert result.verdict is Verdict.FOUND
    assert sum(1 for _, p, _, _ in server.log if p.startswith("/api/users/")) == 2


async def test_catch_all_site_is_unknown_with_control(
    server: MockServer, fetcher: Fetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = mock_site(
        server,
        uri_check=f"https://mock.test:{server.port}/any/{{account}}",
        e_string="<body>",
        m_string="",
    )

    def catch_all(h: Handler) -> None:
        name = h.path.rsplit("/", 1)[-1]
        page = f"<html><title>Search: {name}</title><body>Results for {name}: none</body></html>"
        h.reply(200, page.encode(), {"Content-Type": "text/html"})

    monkeypatch.setattr("username_intel.engine.check.random_username", lambda: "zqcontrol123")
    server.routes["/any/alice"] = catch_all
    server.routes["/any/zqcontrol123"] = catch_all
    without_control = await check_site(site, "alice", fetcher, job="j")
    with_control = await check_site(site, "alice", fetcher, job="j", with_control=True)
    assert without_control.verdict is Verdict.FOUND  # the signature alone is fooled ...
    assert with_control.verdict is Verdict.UNKNOWN  # ... the random-username control is not
    assert SignalKind.GENERIC_RESPONSE in {s.kind for s in with_control.signals}


async def test_blocked(server: MockServer, fetcher: Fetcher) -> None:
    server.routes["/api/users/alice"] = lambda h: h.reply(
        403, b"<title>Just a moment...</title>", {"Content-Type": "text/html"}
    )
    result = await check_site(mock_site(server), "alice", fetcher, job="j")
    assert result.verdict is Verdict.BLOCKED
    assert result.confidence.score == 0.0
    assert result.attempts == 1


async def test_policy_violation_is_an_error_result(server: MockServer, fetcher: Fetcher) -> None:
    site = mock_site(server, uri_check="http://mock.test/{account}", uri_pretty=None)
    result = await check_site(site, "alice", fetcher, job="j")
    assert result.verdict is Verdict.ERROR
    assert "not https" in result.reason
    assert server.log == []


async def test_transport_error_is_an_error_result(
    server: MockServer, fetcher: Fetcher, dns: Any
) -> None:
    dns.set("mock.test", ["10.0.0.1"])
    result = await check_site(mock_site(server), "alice", fetcher, job="j")
    assert result.verdict is Verdict.ERROR
    assert result.error is not None
    assert result.error.kind is ErrorKind.POLICY


async def test_not_applicable_raises(server: MockServer, fetcher: Fetcher) -> None:
    with pytest.raises(NotApplicableError):
        await check_site(mock_site(server, charset="^[a-z]+$"), "Alice99", fetcher, job="j")
    assert server.log == []
