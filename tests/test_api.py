"""REST endpoints through ASGITransport, scanning the local mock HTTPS server."""

import asyncio
import csv
import io
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from username_intel.api.app import create_app
from username_intel.api.config import ApiSettings
from username_intel.engine.scheduler import HostLimits, Scheduler, default_scheduler
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import UrlPolicy
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.storage.retention import StorageLimits

from api_support import ALICE, BOB, TOKENS, Api, api_dataset, auth, parse_sse
from conftest import FAST, ApiFactory
from factories import write
from mock_server import FakeDns, MockServer, users_api

pytestmark = pytest.mark.anyio

V1 = "/api/v1"


def other_tasks() -> set[asyncio.Task[Any]]:
    current = asyncio.current_task()
    return {t for t in asyncio.all_tasks() if t is not current}


def slow_sites(server: MockServer, delay: float = 2.0) -> None:
    for prefix in ("/a/*", "/b/*", "/c/*"):
        server.routes[prefix] = users_api("alice", delay=delay)


# --- health, docs, generic errors ---


async def test_health_is_public_and_minimal(api: Api) -> None:
    r = await api.client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_openapi_documents_every_endpoint(api: Api) -> None:
    spec = (await api.client.get("/openapi.json")).json()
    assert set(spec["paths"]) == {
        "/health",
        "/health/ready",
        f"{V1}/status",
        f"{V1}/sites",
        f"{V1}/categories",
        f"{V1}/datasets/readiness",
        f"{V1}/jobs",
        f"{V1}/jobs/{{job_id}}",
        f"{V1}/jobs/{{job_id}}/events",
        f"{V1}/jobs/{{job_id}}/cancel",
        f"{V1}/jobs/{{job_id}}/results",
        f"{V1}/jobs/{{job_id}}/export",
    }
    assert spec["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"


async def test_unknown_route_uses_error_envelope(api: Api) -> None:
    r = await api.client.get(f"{V1}/nope", headers=auth(ALICE))
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "not found"}}


async def test_unexpected_errors_are_generic(
    make_api: ApiFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api: Api = await make_api(raise_app_exceptions=False)

    def explode(*_: Any, **__: Any) -> Any:
        raise RuntimeError("secret detail about alice")

    monkeypatch.setattr(api.services.registry, "select", explode)
    with caplog.at_level(logging.ERROR, "username_intel.api"):
        r = await api.client.get(f"{V1}/sites", headers=auth(ALICE))
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal_error", "message": "internal server error"}}
    assert "secret detail" not in r.text
    assert "secret detail" not in caplog.text  # logged by type only
    assert "RuntimeError" in caplog.text


# --- authentication ---

JOB = "0" * 32
PROTECTED = [
    ("GET", f"{V1}/sites"),
    ("GET", f"{V1}/categories"),
    ("POST", f"{V1}/jobs"),
    ("GET", f"{V1}/jobs/{JOB}"),
    ("GET", f"{V1}/jobs/{JOB}/events"),
    ("POST", f"{V1}/jobs/{JOB}/cancel"),
    ("GET", f"{V1}/jobs/{JOB}/results"),
    ("GET", f"{V1}/jobs/{JOB}/export"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
async def test_missing_token_is_rejected(api: Api, method: str, path: str) -> None:
    r = await api.client.request(method, path, json={"usernames": ["x"]})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "header",
    [
        f"Bearer {ALICE}x",
        f"Bearer {ALICE[:-1]}",
        "Bearer ",
        f"Basic {ALICE}",
        ALICE,
        f"Bearer {'a' * 5000}",
        "Bearer \u00e6\u00f8\u00e5-not-ascii".encode("latin-1"),  # raw non-ASCII header bytes
    ],
)
async def test_invalid_tokens_are_rejected(make_api: ApiFactory, header: str | bytes) -> None:
    api: Api = await make_api(auth_failure_burst=50)
    value = header if isinstance(header, bytes) else header.encode()
    r = await api.client.get(f"{V1}/sites", headers={b"Authorization": value})
    assert r.status_code == 401
    assert r.json() == {
        "error": {"code": "unauthorized", "message": "missing or invalid bearer token"}
    }


async def test_valid_token_is_accepted(api: Api) -> None:
    for token in (ALICE, BOB):
        assert (await api.client.get(f"{V1}/sites", headers=auth(token))).status_code == 200


async def test_failed_authentication_locks_out_the_address(make_api: ApiFactory) -> None:
    api: Api = await make_api(auth_failure_burst=3, auth_failures_per_minute=1)
    for _ in range(3):
        assert (await api.client.get(f"{V1}/sites", headers=auth("x" * 40))).status_code == 401
    r = await api.client.get(f"{V1}/sites", headers=auth(ALICE))  # even a valid token now
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) >= 1
    assert "failed authentication" in r.json()["error"]["message"]


async def test_tokens_never_reach_the_logs(api: Api, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        await api.client.get(f"{V1}/sites", headers=auth(ALICE + "wrong"))
        created = await api.create(ALICE)
        await api.finish("alice", created.json()["id"])
    assert ALICE not in caplog.text
    assert "auth.failure" in caplog.text


# --- rate limits ---


async def test_request_rate_limit_per_principal(make_api: ApiFactory) -> None:
    api: Api = await make_api(request_burst=3, requests_per_minute=1)
    codes = [
        (await api.client.get(f"{V1}/sites", headers=auth(ALICE))).status_code for _ in range(4)
    ]
    assert codes == [200, 200, 200, 429]
    limited = await api.client.get(f"{V1}/sites", headers=auth(ALICE))
    assert int(limited.headers["retry-after"]) >= 1
    assert (await api.client.get(f"{V1}/sites", headers=auth(BOB))).status_code == 200


async def test_public_endpoint_rate_limit(make_api: ApiFactory) -> None:
    api: Api = await make_api(public_burst=2, public_requests_per_minute=1)
    codes = [(await api.client.get("/health")).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# --- sites ---


async def test_sites_listing_and_pagination(api: Api) -> None:
    r = await api.client.get(f"{V1}/sites", params={"limit": 2}, headers=auth(ALICE))
    body = r.json()
    assert [s["id"] for s in body["items"]] == ["alpha", "beta"]
    assert (body["total"], body["next_offset"], body["limit"]) == (3, 2, 2)  # NSFW excluded
    assert body["dataset_sha256"] == api.services.registry.sha256
    r = await api.client.get(f"{V1}/sites", params={"offset": 2}, headers=auth(ALICE))
    assert [s["id"] for s in r.json()["items"]] == ["gamma"]
    assert r.json()["next_offset"] is None


async def test_sites_filters(api: Api) -> None:
    social = await api.client.get(f"{V1}/sites", params={"category": "social"}, headers=auth(ALICE))
    assert [s["id"] for s in social.json()["items"]] == ["beta"]
    nsfw = await api.client.get(f"{V1}/sites", params={"include_nsfw": "true"}, headers=auth(ALICE))
    assert nsfw.json()["total"] == 4
    bad = await api.client.get(f"{V1}/sites", params={"category": "forums"}, headers=auth(ALICE))
    assert bad.status_code == 422
    big = await api.client.get(f"{V1}/sites", params={"limit": 201}, headers=auth(ALICE))
    assert big.status_code == 422
    assert big.json()["error"]["code"] == "limit_too_high"


async def test_dataset_readiness(api: Api) -> None:
    assert (await api.client.get(f"{V1}/datasets/readiness")).status_code == 401
    r = await api.client.get(f"{V1}/datasets/readiness", headers=auth(ALICE))
    body = r.json()
    assert r.status_code == 200
    assert body["dataset_sha256"] == api.services.registry.sha256
    assert body["live_report"] is None
    assert body["totals"]["verified"] == 0  # no live evidence is configured: never verified
    # judged under the policy the API runs with: the sites it scans are not "excluded" here
    assert body["totals"]["excluded"] == len(api.services.registry.excluded)
    assert body["totals"]["enabled"] == len(api.services.registry.sites)
    statuses = ("rejected", "excluded", "needs_work", "unverified", "verified")
    assert sum(body["totals"][s] for s in statuses) == body["totals"]["total"] == len(body["sites"])
    assert all(s["verification_gaps"] for s in body["sites"])


async def test_dataset_readiness_refuses_to_describe_another_dataset(api: Api) -> None:
    await api.client.get(f"{V1}/datasets/readiness", headers=auth(ALICE))
    assert api.services.readiness is not None
    api.services.readiness = api.services.readiness.model_copy(update={"dataset_sha256": "0" * 64})
    r = await api.client.get(f"{V1}/datasets/readiness", headers=auth(ALICE))
    assert (r.status_code, r.json()["error"]["code"]) == (503, "readiness_unavailable")


async def test_categories(api: Api) -> None:
    r = await api.client.get(f"{V1}/categories", headers=auth(ALICE))
    assert {c["category"]: c["sites"] for c in r.json()["items"]} == {
        "coding": 1, "social": 1, "gaming": 1, "xx NSFW xx": 1,
    }  # fmt: skip


# --- job creation and validation ---


async def test_create_job_and_follow_it_to_completion(api: Api) -> None:
    r = await api.create(usernames=["alice", "bob"])
    assert r.status_code == 201
    job = r.json()
    assert r.headers["location"] == f"{V1}/jobs/{job['id']}"
    assert job["config"]["usernames"] == ["alice", "bob"]
    assert job["config"]["concurrency"] == 8  # server default = configured maximum
    assert job["dataset_sha256"] == api.services.registry.sha256
    await api.finish("alice", job["id"])
    done = (await api.client.get(f"{V1}/jobs/{job['id']}", headers=auth(ALICE))).json()
    assert done["state"] == "completed"
    assert done["progress"]["total"] == done["progress"]["completed"] == 6
    assert done["progress"]["counts"]["found"] == 3  # alice@alpha, alice@beta, bob@beta
    assert done["failure"] is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"usernames": ["bad name"]}, "invalid_request"),
        ({"usernames": ["ok", "nul\u0000"]}, "invalid_request"),
        ({"usernames": []}, "invalid_request"),
        ({"usernames": "alice"}, "invalid_request"),  # strict: no str -> list coercion
        ({"usernames": ["alice"], "concurrency": "3"}, "invalid_request"),  # strict types
        ({"usernames": ["alice"], "include_nsfw": "yes"}, "invalid_request"),
        ({"usernames": ["alice"], "url": "https://evil.test/"}, "invalid_request"),  # no extras
        ({"usernames": ["alice"], "categories": ["forums"]}, "invalid_request"),
        ({"usernames": [f"u{i}" for i in range(11)]}, "invalid_request"),  # schema maximum
        ({"usernames": [f"u{i}" for i in range(6)]}, "too_many_usernames"),  # configured: 5
        ({"usernames": ["alice"], "concurrency": 9}, "concurrency_too_high"),  # configured: 8
        ({"usernames": ["alice"], "concurrency": 65}, "invalid_request"),
        ({"usernames": ["alice"], "categories": ["music"]}, "no_sites"),
        ({"usernames": ["x" * 201]}, "invalid_request"),
    ],
)
async def test_invalid_jobs_are_rejected_before_any_task(
    api: Api, server: MockServer, body: dict[str, Any], code: str
) -> None:
    before = other_tasks()
    r = await api.client.post(f"{V1}/jobs", json=body, headers=auth(ALICE))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == code
    assert "nul\u0000" not in r.text  # validation errors never echo the input
    assert api.services.jobs.retained() == 0
    assert other_tasks() == before
    assert server.log == []


async def test_username_cannot_redirect_requests_elsewhere(
    api: Api, server: MockServer, dns: FakeDns
) -> None:
    r = await api.create(usernames=["https://evil.test/x"])
    await api.finish("alice", r.json()["id"])
    assert "evil.test" not in dns.calls
    assert all("https%3A%2F%2Fevil.test%2Fx" in path for _, path, _, _ in server.log)


# --- limits ---


async def test_active_job_limit_per_owner(make_api: ApiFactory, server: MockServer) -> None:
    api: Api = await make_api(max_active_jobs_per_owner=1)
    slow_sites(server)
    assert (await api.create(ALICE)).status_code == 201
    second = await api.create(ALICE)
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "too_many_active_jobs"
    assert (await api.create(BOB)).status_code == 201  # other owners are unaffected


async def test_global_active_job_limit(make_api: ApiFactory, server: MockServer) -> None:
    api: Api = await make_api(max_active_jobs_global=1)
    slow_sites(server)
    assert (await api.create(ALICE)).status_code == 201
    r = await api.create(BOB)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "server_busy"


async def test_concurrent_job_creation_cannot_exceed_limits(
    make_api: ApiFactory, server: MockServer
) -> None:
    api: Api = await make_api(max_active_jobs_per_owner=2, max_active_jobs_global=3)
    slow_sites(server)
    responses = await asyncio.gather(*(api.create(ALICE if i % 2 else BOB) for i in range(12)))
    codes = sorted(r.status_code for r in responses)
    assert codes.count(201) == 3  # global cap 3, each owner at most 2
    assert codes.count(429) == 9
    assert api.services.jobs.active_count() == 3
    assert api.services.jobs.active_count("alice") <= 2
    assert api.services.jobs.active_count("bob") <= 2


async def test_request_body_size_limit(make_api: ApiFactory) -> None:
    api: Api = await make_api(max_request_bytes=256)
    big = {"usernames": ["alice"], "pad": "x" * 1000}
    r = await api.client.post(f"{V1}/jobs", json=big, headers=auth(ALICE))
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"

    async def chunks() -> AsyncIterator[bytes]:  # no Content-Length: streamed body
        for _ in range(10):
            yield b'{"usernames": ["alice"], "pad": "' + b"x" * 100

    streamed = await api.client.post(
        f"{V1}/jobs", content=chunks(), headers=auth(ALICE) | {"content-type": "application/json"}
    )
    assert streamed.status_code == 413
    assert streamed.json()["error"]["code"] == "payload_too_large"
    assert streamed.headers["cache-control"] == "no-store"
    assert api.services.jobs.retained() == 0


# --- ownership and enumeration ---


async def test_other_owners_cannot_see_or_touch_a_job(api: Api, server: MockServer) -> None:
    slow_sites(server, delay=0.3)
    job_id = (await api.create(ALICE)).json()["id"]
    not_found = {"error": {"code": "not_found", "message": "job not found"}}
    for method, suffix in [
        ("GET", ""),
        ("POST", "/cancel"),
        ("GET", "/results"),
        ("GET", "/export"),
        ("GET", "/events"),
    ]:
        r = await api.client.request(method, f"{V1}/jobs/{job_id}{suffix}", headers=auth(BOB))
        assert r.status_code == 404, suffix
        assert r.json() == not_found
    managed = api.managed("alice", job_id)
    assert not managed.job.cancel_requested  # bob's cancel had no effect
    await api.finish("alice", job_id)
    assert managed.job.state is JobState.COMPLETED


@pytest.mark.parametrize(
    "job_id", [uuid.uuid4().hex, "0" * 32, "ABCDEF" * 5 + "AB", "nope", "%2e%2e"]
)
async def test_unknown_and_malformed_ids_look_identical(api: Api, job_id: str) -> None:
    r = await api.client.get(f"{V1}/jobs/{job_id}", headers=auth(ALICE))
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "job not found"}}


async def test_path_traversal_ids_get_a_plain_404(api: Api) -> None:
    r = await api.client.get(f"{V1}/jobs/..%2F..%2Fetc", headers=auth(ALICE))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


async def test_category_selection(api: Api, server: MockServer) -> None:
    r = await api.create(ALICE, categories=["social"], include_nsfw=False)
    assert r.status_code == 201
    assert r.json()["config"]["categories"] == ["social"]
    await api.finish("alice", r.json()["id"])
    assert {p.split("/")[1] for _, p, _, _ in server.log} == {"b"}


# --- cancellation ---


async def test_cancel_is_idempotent(api: Api, server: MockServer) -> None:
    slow_sites(server)
    job_id = (await api.create(ALICE)).json()["id"]
    first = await api.client.post(f"{V1}/jobs/{job_id}/cancel", headers=auth(ALICE))
    assert first.status_code == 202
    assert first.json()["cancel_requested"] is True
    await api.finish("alice", job_id)
    for _ in range(3):
        again = await api.client.post(f"{V1}/jobs/{job_id}/cancel", headers=auth(ALICE))
        assert again.status_code == 202
        assert again.json()["state"] == "cancelled"


async def test_cancelling_a_finished_job_changes_nothing(api: Api) -> None:
    job_id = (await api.create(ALICE)).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.post(f"{V1}/jobs/{job_id}/cancel", headers=auth(ALICE))
    assert r.json()["state"] == "completed"
    assert r.json()["cancel_requested"] is False


async def test_failed_job_exposes_no_internal_details(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise ValueError("internal secret path C:\\secret")

    monkeypatch.setattr(api.services.jobs, "_on_progress", broken)
    job_id = (await api.create(ALICE)).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(f"{V1}/jobs/{job_id}", headers=auth(ALICE))
    assert r.json()["state"] == "failed"
    assert r.json()["failure"] == "internal error"
    events = await api.client.get(f"{V1}/jobs/{job_id}/events", headers=auth(ALICE))
    assert "secret" not in r.text + events.text
    assert parse_sse(events.text)[-1]["event"] == "job_failed"


# --- results and export ---


async def test_results_pagination_and_filter(api: Api) -> None:
    job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
    await api.finish("alice", job_id)
    url = f"{V1}/jobs/{job_id}/results"
    first = (await api.client.get(url, params={"limit": 4}, headers=auth(ALICE))).json()
    assert (len(first["items"]), first["total"], first["next_offset"]) == (4, 6, 4)
    rest = (await api.client.get(url, params={"offset": 4}, headers=auth(ALICE))).json()
    assert (len(rest["items"]), rest["next_offset"]) == (2, None)
    ids = [(i["site_id"], i["username"]) for i in first["items"] + rest["items"]]
    assert len(set(ids)) == 6
    found = (await api.client.get(url, params={"verdict": "found"}, headers=auth(ALICE))).json()
    assert {(i["site_id"], i["username"]) for i in found["items"]} == {
        ("alpha", "alice"), ("beta", "alice"), ("beta", "bob"),
    }  # fmt: skip
    item = found["items"][0]
    assert {"verdict", "confidence", "evidence", "http_status", "started_at"} <= set(item)
    too_big = await api.client.get(url, params={"limit": 500}, headers=auth(ALICE))
    assert too_big.status_code == 422


async def test_export_json(api: Api) -> None:
    job_id = (await api.create(ALICE)).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(f"{V1}/jobs/{job_id}/export", headers=auth(ALICE))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    assert r.headers["content-disposition"] == f'attachment; filename="scan-{job_id}.json"'
    report = r.json()
    assert report["job_id"] == job_id
    assert report["dataset_sha256"] == api.services.registry.sha256
    assert report["format"] == "username-intel-scan/1"


async def test_export_csv_neutralizes_formulas(api: Api) -> None:
    job_id = (await api.create(ALICE, usernames=["=HYPERLINK1", "alice"])).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(f"{V1}/jobs/{job_id}/export?format=csv", headers=auth(ALICE))
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert len(rows) == 6
    assert {row["username"] for row in rows} == {"'=HYPERLINK1", "alice"}


async def test_export_size_limit(make_api: ApiFactory) -> None:
    api: Api = await make_api(max_export_bytes=1024)
    job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(f"{V1}/jobs/{job_id}/export", headers=auth(ALICE))
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "export_too_large"


async def test_export_rejects_unknown_format(api: Api) -> None:
    job_id = (await api.create(ALICE)).json()["id"]
    r = await api.client.get(f"{V1}/jobs/{job_id}/export?format=xlsx", headers=auth(ALICE))
    assert r.status_code == 422


# --- SSE over ASGITransport (streams that end) ---


async def test_sse_framing_for_a_completed_job(api: Api) -> None:
    job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(f"{V1}/jobs/{job_id}/events", headers=auth(ALICE))
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.text.startswith("retry: 3000\n\n")
    frames = parse_sse(r.text)
    assert frames[0]["event"] == "job_started"
    assert frames[-1]["event"] == "job_completed"
    assert {f["event"] for f in frames[1:-1]} == {"progress"}
    ids = [f["id"] for f in frames]
    assert ids == list(range(1, len(frames) + 1))
    for f in frames:
        data = f["data"]
        assert data["id"] == f["id"]
        assert data["job_id"] == job_id
        assert data["type"] == f["event"]
        assert data["timestamp"]
    assert frames[-1]["data"]["data"]["completed"] == 6


async def test_sse_resumes_after_last_event_id(api: Api) -> None:
    job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
    await api.finish("alice", job_id)
    url = f"{V1}/jobs/{job_id}/events"
    everything = parse_sse((await api.client.get(url, headers=auth(ALICE))).text)
    resumed = parse_sse(
        (await api.client.get(url, headers=auth(ALICE) | {"Last-Event-ID": "3"})).text
    )
    assert [f["id"] for f in resumed] == [f["id"] for f in everything if f["id"] > 3]


@pytest.mark.parametrize("value", ["abc", "-1", "1e3", "9" * 40, ""])
async def test_sse_ignores_malformed_last_event_id(api: Api, value: str) -> None:
    job_id = (await api.create(ALICE)).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(
        f"{V1}/jobs/{job_id}/events", headers=auth(ALICE) | {"Last-Event-ID": value}
    )
    assert parse_sse(r.text)[0]["event"] == "job_started"


async def test_sse_replays_from_storage_when_memory_history_was_evicted(
    make_api: ApiFactory,
) -> None:
    api: Api = await make_api(event_history=10)
    names = ["alice", "bob", "carol", "dave", "erin"]
    job_id = (await api.create(ALICE, usernames=names)).json()["id"]
    await api.finish("alice", job_id)
    oldest = api.managed("alice", job_id).events.oldest_id
    assert oldest is not None
    assert oldest > 2  # memory kept only the last 10
    r = await api.client.get(
        f"{V1}/jobs/{job_id}/events", headers=auth(ALICE) | {"Last-Event-ID": "1"}
    )
    frames = parse_sse(r.text)
    ids = [f["id"] for f in frames]
    assert ids == list(range(2, ids[-1] + 1))  # older events replayed from SQLite, no gaps
    assert frames[-1]["event"] == "job_completed"
    assert all(f["data"]["data"].get("resync") is None for f in frames)


async def test_sse_resync_when_storage_was_trimmed_too(make_api: ApiFactory) -> None:
    api: Api = await make_api(event_history=10, storage=StorageLimits(max_events_per_job=10))
    names = ["alice", "bob", "carol", "dave", "erin"]
    job_id = (await api.create(ALICE, usernames=names)).json()["id"]
    await api.finish("alice", job_id)
    r = await api.client.get(
        f"{V1}/jobs/{job_id}/events", headers=auth(ALICE) | {"Last-Event-ID": "1"}
    )
    frames = parse_sse(r.text)
    assert frames[0]["id"] is None  # synthetic snapshot: no SSE id line
    assert frames[0]["event"] == "progress"
    assert frames[0]["data"]["data"]["resync"] is True
    assert len(frames) == 11  # snapshot + the 10 retained events
    assert frames[-1]["event"] == "job_completed"


async def test_sse_events_belong_to_one_owner_and_job(api: Api) -> None:
    alice_job = (await api.create(ALICE)).json()["id"]
    bob_job = (await api.create(BOB)).json()["id"]
    await api.finish("alice", alice_job)
    await api.finish("bob", bob_job)
    alice_events = await api.client.get(f"{V1}/jobs/{alice_job}/events", headers=auth(ALICE))
    assert {f["data"]["job_id"] for f in parse_sse(alice_events.text)} == {alice_job}
    assert bob_job not in alice_events.text
    cross = await api.client.get(f"{V1}/jobs/{bob_job}/events", headers=auth(ALICE))
    assert cross.status_code == 404


async def test_sse_connection_limit_per_owner(make_api: ApiFactory) -> None:
    api: Api = await make_api(max_sse_per_owner=1)
    job_id = (await api.create(ALICE)).json()["id"]
    bob_job = (await api.create(BOB)).json()["id"]
    await api.finish("alice", job_id)
    await api.finish("bob", bob_job)
    assert api.services.jobs.sse_acquire("alice")  # simulate one open stream
    try:
        r = await api.client.get(f"{V1}/jobs/{job_id}/events", headers=auth(ALICE))
        assert r.status_code == 429
        assert r.json()["error"]["message"] == "too many open event streams"
        ok = await api.client.get(f"{V1}/jobs/{bob_job}/events", headers=auth(BOB))
        assert ok.status_code == 200
    finally:
        api.services.jobs.sse_release("alice")
    assert api.services.jobs.sse_count("alice") == 0
    assert api.services.jobs.sse_count("bob") == 0  # bob's finished stream released its slot


# --- lifecycle ---


async def test_one_fetcher_and_scheduler_for_the_app(make_api: ApiFactory) -> None:
    scheduler = Scheduler(global_limit=5, default_limits=HostLimits(2, 0))
    api: Api = await make_api(scheduler)
    runner = api.services.jobs.runner
    assert runner.scheduler is scheduler
    first = (await api.create(ALICE)).json()["id"]
    second = (await api.create(BOB)).json()["id"]
    await api.finish("alice", first)
    await api.finish("bob", second)
    assert api.services.jobs.runner is runner  # no per-job runner/fetcher/scheduler


async def test_default_app_uses_the_application_scheduler(
    server: MockServer, policy: UrlPolicy, tmp_path: Any
) -> None:
    registry = SiteRegistry.from_path(
        write(tmp_path / "s.json", api_dataset(server.port)), policy=policy
    )
    settings = ApiSettings.from_keys(TOKENS, database_path=tmp_path / "default.db")
    app = create_app(settings, registry=registry)
    async with app.router.lifespan_context(app):
        assert app.state.services.jobs.runner.scheduler is default_scheduler()
    assert app.state.services is None


async def test_shutdown_cancels_active_jobs_and_leaves_no_tasks(
    server: MockServer, policy: UrlPolicy, dns: FakeDns, client_ssl: Any, tmp_path: Any
) -> None:
    slow_sites(server)
    before = other_tasks()
    registry = SiteRegistry.from_path(
        write(tmp_path / "s.json", api_dataset(server.port)), policy=policy
    )
    scheduler = Scheduler(global_limit=10, default_limits=HostLimits(5, 0))
    app = create_app(
        ApiSettings.from_keys(TOKENS, database_path=tmp_path / "shutdown.db"),
        registry=registry,
        fetcher_factory=lambda reg: Fetcher(
            reg.policy, scheduler, FAST, resolver=dns, ssl_context=client_ssl
        ),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            created = await client.post(
                f"{V1}/jobs", json={"usernames": ["alice"]}, headers=auth(ALICE)
            )
            job_id = created.json()["id"]
            managed = app.state.services.jobs.live("alice", job_id)
            while server.hits("/a/alice") == 0:  # wait for the request to be in flight
                await asyncio.sleep(0.01)
    assert managed.job.state is JobState.CANCELLED
    assert managed.events.closed
    assert [e.type.value for e in managed.events.after(0)[0]][-1] == "job_cancelled"
    assert (scheduler.active, scheduler.queued) == (0, 0)
    assert other_tasks() == before
    assert app.state.services is None


async def test_no_new_jobs_while_shutting_down(api: Api) -> None:
    api.services.jobs.accepting = False
    health = await api.client.get("/health")
    assert health.status_code == 503
    assert health.json() == {"status": "shutting_down"}
    r = await api.create(ALICE)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "unavailable"
