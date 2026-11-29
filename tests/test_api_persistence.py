"""Durability through real restarts: separate application lifespans on the same SQLite file."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from username_intel.api.app import create_app
from username_intel.api.config import ApiSettings, Limits
from username_intel.api.services.job_service import JobNotFoundError
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import UrlPolicy
from username_intel.scan.registry import SiteRegistry
from username_intel.storage.errors import DatabaseCorruptError, StorageError
from username_intel.storage.repository import EVENT_ID_RESERVE
from username_intel.storage.retention import StorageLimits

from api_support import ALICE, BOB, TOKENS, Api, api_dataset, auth, parse_sse
from conftest import FAST
from factories import write
from mock_server import FakeDns, MockServer, users_api

pytestmark = pytest.mark.anyio
V1 = "/api/v1"
AppFactory = Callable[..., AbstractAsyncContextManager[Api]]


@pytest.fixture
def start_app(
    server: MockServer, policy: UrlPolicy, dns: FakeDns, client_ssl: Any, tmp_path: Path
) -> AppFactory:
    """Each call is a *new process* as far as the app is concerned: new lifespan, new
    registry, scheduler, fetcher and service; only the database file is shared."""
    db_path = tmp_path / "jobs.db"
    sites_path = write(tmp_path / "sites.json", api_dataset(server.port))
    for prefix, existing in (("/a/*", ("alice",)), ("/b/*", ("alice", "bob")), ("/c/*", ())):
        server.routes.setdefault(prefix, users_api(*existing))

    @asynccontextmanager
    async def run(storage: StorageLimits | None = None, **limits: Any) -> AsyncIterator[Api]:
        registry = SiteRegistry.from_path(sites_path, policy=policy)
        settings = ApiSettings.from_keys(
            TOKENS,
            limits=Limits(**({"progress_event_interval": 0} | limits)),
            database_path=db_path,
            storage=storage or StorageLimits(flush_interval_seconds=0.05),
        )
        scheduler = Scheduler(global_limit=20, default_limits=HostLimits(10, 0))
        app = create_app(
            settings,
            registry=registry,
            fetcher_factory=lambda reg: Fetcher(
                reg.policy, scheduler, FAST, resolver=dns, ssl_context=client_ssl
            ),
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
                yield Api(app, c)

    return run


async def get(api: Api, path: str, token: str = ALICE, **headers: str) -> httpx.Response:
    return await api.client.get(f"{V1}{path}", headers=auth(token) | headers)


def frames_of(text: str) -> list[tuple[int | None, str, dict[str, Any]]]:
    return [(f["id"], f["event"], f["data"]["data"]) for f in parse_sse(text)]


async def wait_for_saved_results(api: Api, job_id: str, at_least: int) -> int:
    async with asyncio.timeout(5):
        while True:
            record = await api.services.jobs.repo.get_job(job_id)
            if record is not None and record.result_count >= at_least:
                return record.result_count
            await asyncio.sleep(0.02)


# --- completed history survives ---


async def test_completed_job_survives_restart(start_app: AppFactory) -> None:
    async with start_app() as first:
        job_id = (await first.create(ALICE, usernames=["alice", "bob"])).json()["id"]
        await first.finish("alice", job_id)
        status = (await get(first, f"/jobs/{job_id}")).json()
        results = (await get(first, f"/jobs/{job_id}/results")).json()
        report = (await get(first, f"/jobs/{job_id}/export")).json()
        events = frames_of((await get(first, f"/jobs/{job_id}/events")).text)

    async with start_app() as second:  # a fresh process: nothing in memory
        with pytest.raises(JobNotFoundError):
            second.managed("alice", job_id)
        assert (await get(second, f"/jobs/{job_id}")).json() == status
        assert (await get(second, f"/jobs/{job_id}/results")).json() == results
        restored = (await get(second, f"/jobs/{job_id}/export")).json()
        assert {k: v for k, v in restored.items() if k != "exported_at"} == {
            k: v for k, v in report.items() if k != "exported_at"
        }
        assert frames_of((await get(second, f"/jobs/{job_id}/events")).text) == events
        resumed = frames_of(
            (await get(second, f"/jobs/{job_id}/events", **{"Last-Event-ID": "3"})).text
        )
        assert resumed == [e for e in events if e[0] is not None and e[0] > 3]
        csv_export = await get(second, f"/jobs/{job_id}/export?format=csv")
        assert csv_export.status_code == 200
        assert csv_export.content.startswith(b"\xef\xbb\xbf")


async def test_owner_isolation_holds_after_restart(start_app: AppFactory) -> None:
    async with start_app() as first:
        job_id = (await first.create(ALICE)).json()["id"]
        await first.finish("alice", job_id)
    async with start_app() as second:
        for suffix in ("", "/results", "/export", "/events"):
            r = await get(second, f"/jobs/{job_id}{suffix}", token=BOB)
            assert r.status_code == 404, suffix
            assert r.json() == {"error": {"code": "not_found", "message": "job not found"}}
        assert (
            await second.client.post(f"{V1}/jobs/{job_id}/cancel", headers=auth(BOB))
        ).status_code == 404
        assert (await get(second, "/jobs", token=BOB)).json()["items"] == []
        assert [j["id"] for j in (await get(second, "/jobs")).json()["items"]] == [job_id]


async def test_job_history_listing(start_app: AppFactory) -> None:
    async with start_app() as first:
        ids = []
        for _ in range(3):
            job_id = (await first.create(ALICE)).json()["id"]
            await first.finish("alice", job_id)
            ids.append(job_id)
    async with start_app() as second:
        page = (await get(second, "/jobs?limit=2")).json()
        assert [j["id"] for j in page["items"]] == ids[::-1][:2]  # newest first
        assert (page["total"], page["next_offset"]) == (3, 2)
        rest = (await get(second, "/jobs?offset=2")).json()
        assert [j["id"] for j in rest["items"]] == [ids[0]]


# --- interrupted jobs ---


async def test_crashed_job_becomes_interrupted_with_partial_results(
    start_app: AppFactory, server: MockServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for prefix in ("/a/*", "/b/*", "/c/*"):
        server.routes[prefix] = users_api("alice", delay=0.15)
    async with start_app() as first:
        body = {"usernames": ["alice", "bob"], "concurrency": 1}
        job_id = (await first.create(ALICE, **body)).json()["id"]
        saved = await wait_for_saved_results(first, job_id, at_least=2)

        async def crashed(*_: Any, **__: Any) -> None:
            raise StorageError("the process died before this write")

        # from here on nothing reaches the database: like a crash, the final state is lost
        monkeypatch.setattr(first.services.jobs.repo, "flush_job", crashed)
        last_saved_event = await first.services.jobs.repo.get_latest_event_id(job_id)
    monkeypatch.undo()

    async with start_app() as second:
        status = (await get(second, f"/jobs/{job_id}")).json()
        assert status["state"] == "interrupted"  # never "completed"
        assert status["finished_at"] is not None
        assert saved <= status["progress"]["completed"] < 6
        results = (await get(second, f"/jobs/{job_id}/results")).json()
        assert results["total"] == status["progress"]["completed"] - status["progress"]["skipped"]
        events = frames_of((await get(second, f"/jobs/{job_id}/events")).text)
        last_id, last_type, last_data = events[-1]
        assert last_type == "job_interrupted"
        assert last_id == last_saved_event + EVENT_ID_RESERVE
        assert "not restarted" in last_data["reason"]
        report = (await get(second, f"/jobs/{job_id}/export")).json()
        assert report["state"] == "interrupted"

        # a client that saw a few events that were never saved still gets the final state
        unsaved_cursor = str(last_saved_event + 3)
        tail = frames_of(
            (await get(second, f"/jobs/{job_id}/events", **{"Last-Event-ID": unsaved_cursor})).text
        )
        assert [t for _, t, _ in tail] == ["job_interrupted"]
        beyond = frames_of(
            (
                await get(second, f"/jobs/{job_id}/events", **{"Last-Event-ID": str(last_id + 50)})
            ).text
        )
        assert beyond[0][0] is None
        assert beyond[0][2]["resync"] is True
        assert beyond[0][2]["state"] == "interrupted"

    async with start_app() as third:  # interrupted stays interrupted on later restarts
        assert (await get(third, f"/jobs/{job_id}")).json()["state"] == "interrupted"


async def test_shutdown_persists_cancelled_jobs(start_app: AppFactory, server: MockServer) -> None:
    for prefix in ("/a/*", "/b/*", "/c/*"):
        server.routes[prefix] = users_api("alice", delay=2.0)
    async with start_app() as first:
        job_id = (await first.create(ALICE)).json()["id"]
        while server.hits("/a/alice") == 0:
            await asyncio.sleep(0.01)
    async with start_app() as second:
        status = (await get(second, f"/jobs/{job_id}")).json()
        assert status["state"] == "cancelled"  # a clean shutdown is not an interruption
        assert (
            frames_of((await get(second, f"/jobs/{job_id}/events")).text)[-1][1] == "job_cancelled"
        )


# --- write path ---


async def test_job_is_persisted_before_it_starts(
    start_app: AppFactory, server: MockServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with start_app() as api:

        async def refuse(*_: Any, **__: Any) -> None:
            raise StorageError("disk full")

        monkeypatch.setattr(api.services.jobs.repo, "create_job", refuse)
        r = await api.create(ALICE)
        assert r.status_code == 503
        assert r.json() == {
            "error": {
                "code": "storage_unavailable",
                "message": "storage is temporarily unavailable",
            }
        }
        assert server.log == []  # the scan never started
        assert api.services.jobs.active_count() == 0  # the reservation was released
        assert api.services.jobs.retained() == 0


async def test_progress_is_written_in_batches(start_app: AppFactory) -> None:
    async with start_app(storage=StorageLimits(flush_interval_seconds=0.2)) as api:
        names = ["alice", "bob", "carol", "dave", "erin"]
        job_id = (await api.create(ALICE, usernames=names)).json()["id"]
        managed = await api.finish("alice", job_id)
        progress_events = sum(1 for e in managed.events.after(0)[0] if e.type.value == "progress")
        assert progress_events == 16  # one per check + the final one with the terminal state
        assert managed.recorder.flushes < progress_events  # not one transaction per update
        stored = await api.services.jobs.repo.get_job(job_id)
        assert stored is not None
        assert stored.result_count == 15


async def test_memory_and_database_agree_on_the_final_state(start_app: AppFactory) -> None:
    async with start_app() as api:
        job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
        managed = await api.finish("alice", job_id)
        repo = api.services.jobs.repo
        stored = await repo.get_job(job_id)
        assert stored is not None
        assert managed.persisted is True
        assert stored.state is managed.job.state
        assert stored.last_event_id == managed.events.last_id
        last_db = (await repo.get_events_after("alice", job_id, managed.events.last_id - 1))[-1]
        last_memory = managed.events.after(managed.events.last_id - 1)[0][-1]
        assert last_db == last_memory
        assert stored.result_count == len(managed.job.results.records)


@pytest.mark.parametrize("which", ["final", "periodic"])
async def test_final_state_survives_an_ambiguous_commit(
    start_app: AppFactory, server: MockServer, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    """A flush that commits although its caller sees an error (e.g. interrupted right after
    COMMIT) must not wedge the job: the recorder re-aligns with the stored rows and finishes."""
    interval = 60.0 if which == "final" else 0.02
    if which == "periodic":
        for prefix in ("/a/*", "/b/*", "/c/*"):
            server.routes[prefix] = users_api("alice", delay=0.05)
    async with start_app(storage=StorageLimits(flush_interval_seconds=interval)) as api:
        repo = api.services.jobs.repo
        real = repo.flush_job
        tripped: list[str] = []

        async def ambiguous(job_id: str, **kwargs: Any) -> None:
            await real(job_id, **kwargs)  # the write really commits ...
            final = kwargs["update"].state.value != "running"
            if not tripped and kwargs.get("results") and final == (which == "final"):
                tripped.append(which)
                raise StorageError("connection lost after COMMIT")  # ... but we see a failure

        monkeypatch.setattr(repo, "flush_job", ambiguous)
        body = {"usernames": ["alice", "bob"], "concurrency": 1}
        job_id = (await api.create(ALICE, **body)).json()["id"]
        managed = await api.finish("alice", job_id)
        assert tripped == [which]
        assert managed.persisted is True
        stored = await repo.get_job(job_id)
        assert stored is not None
        assert stored.state.value == "completed"
        assert stored.result_count == len(managed.job.results.records)  # nothing duplicated
        assert stored.last_event_id == managed.events.last_id


async def test_unsaved_final_state_is_never_silent(
    start_app: AppFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async with start_app() as api:
        job_id = (await api.create(ALICE)).json()["id"]
        managed = api.managed("alice", job_id)
        await managed.job.wait()

        async def broken(*_: Any, **__: Any) -> None:
            raise StorageError("disk full")

        monkeypatch.setattr(api.services.jobs.repo, "flush_job", broken)
        with caplog.at_level(logging.ERROR, "username_intel"):
            assert managed.watcher is not None
            await managed.watcher
        terminal = managed.events.after(managed.events.last_id - 1)[0][-1]
        assert terminal.data["persisted"] is False
        assert managed.persisted is False
        assert "final state is not saved" in caplog.text
        api.services.jobs._evict()
        assert api.managed("alice", job_id) is managed  # kept in memory: still served


async def test_storage_limit_refuses_new_jobs(start_app: AppFactory) -> None:
    async with start_app() as api:
        api.services.jobs.storage_full = True
        r = await api.create(ALICE)
        assert r.status_code == 507
        assert r.json()["error"]["code"] == "storage_full"


# --- failures are contained ---


async def test_corrupt_database_fails_startup_closed(start_app: AppFactory, tmp_path: Path) -> None:
    (tmp_path / "jobs.db").write_bytes(b"definitely not sqlite" * 500)
    with pytest.raises(DatabaseCorruptError):
        async with start_app():
            pass


async def test_storage_errors_are_not_exposed(
    start_app: AppFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with start_app() as first:
        job_id = (await first.create(ALICE)).json()["id"]
        await first.finish("alice", job_id)
    async with start_app() as api:

        async def fail(*_: Any, **__: Any) -> None:
            raise StorageError("C:\\secret\\path.db is locked by alice")

        monkeypatch.setattr(api.services.jobs.repo, "get_job_for_owner", fail)
        r = await get(api, f"/jobs/{job_id}")
        assert r.status_code == 503
        assert "secret" not in r.text
        assert "alice" not in r.text


async def test_tampered_rows_give_a_generic_error(start_app: AppFactory) -> None:
    async with start_app() as first:
        job_id = (await first.create(ALICE)).json()["id"]
        await first.finish("alice", job_id)
    async with start_app() as api:
        async with api.services.jobs.repo.db.transaction() as conn:
            await conn.execute("UPDATE results SET evidence_json = '{\"oops\": true}'")
        r = await get(api, f"/jobs/{job_id}/results")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "storage_unavailable"
        assert "oops" not in r.text


async def test_maintenance_never_touches_live_jobs(
    start_app: AppFactory, server: MockServer
) -> None:
    async with start_app() as first:
        old = (await first.create(ALICE)).json()["id"]
        await first.finish("alice", old)
    for prefix in ("/a/*", "/b/*", "/c/*"):
        server.routes[prefix] = users_api("alice", delay=1.0)
    await asyncio.sleep(0.01)
    async with start_app(storage=StorageLimits(retention_seconds=0.001)) as api:
        repo = api.services.jobs.repo
        assert await repo.get_job(old) is None  # expired: removed by the startup cleanup
        live = (await api.create(ALICE)).json()["id"]
        await asyncio.sleep(0.01)  # older than retention, but still running
        result = await api.services.jobs.run_maintenance()
        assert result.jobs_deleted == 0
        assert await repo.get_job(live) is not None
        api.managed("alice", live).job.cancel()


# --- additive API capabilities used by the dashboard (Phase 6) ---


async def test_job_owner_and_state_filter(start_app: AppFactory, server: MockServer) -> None:
    async with start_app() as first:
        done = (await first.create(ALICE)).json()["id"]
        await first.finish("alice", done)
        for prefix in ("/a/*", "/b/*", "/c/*"):
            server.routes[prefix] = users_api("alice", delay=2.0)
        running = (await first.create(ALICE)).json()
        assert running["owner"] == "alice"
        # one query: the stored state may still be "pending" for up to one flush interval
        active = (await get(first, "/jobs?state=pending&state=running")).json()
        assert active["total"] == 1
        async with asyncio.timeout(2):
            while True:
                listed = (await get(first, "/jobs?state=running")).json()
                if listed["total"]:
                    break
                await asyncio.sleep(0.01)
        assert [j["id"] for j in listed["items"]] == [running["id"]]
        assert (await get(first, "/jobs?state=completed")).json()["total"] == 1
        assert (await get(first, "/jobs?state=nonsense")).status_code == 422
    async with start_app() as second:
        assert (await get(second, f"/jobs/{done}")).json()["owner"] == "alice"
        assert (await get(second, "/jobs?state=cancelled")).json()["total"] == 1  # shutdown
        assert (await get(second, "/jobs?state=completed", token=BOB)).json()["total"] == 0


@pytest.mark.parametrize("stored", [False, True])
async def test_result_filters(start_app: AppFactory, stored: bool) -> None:
    async def check(api: Api, job_id: str) -> None:
        async def items(query: str) -> list[tuple[str, str]]:
            body = (await get(api, f"/jobs/{job_id}/results?{query}")).json()
            return sorted((i["username"], i["site_id"]) for i in body["items"])

        assert await items("username=bob") == [("bob", "alpha"), ("bob", "beta"), ("bob", "gamma")]
        assert await items("site_id=beta") == [("alice", "beta"), ("bob", "beta")]
        assert await items("category=social") == [("alice", "beta"), ("bob", "beta")]
        assert await items("username=alice&verdict=found") == [
            ("alice", "alpha"),
            ("alice", "beta"),
        ]
        assert await items("username=nobody") == []
        assert (await get(api, f"/jobs/{job_id}/results?category=forums")).status_code == 422
        assert (await get(api, f"/jobs/{job_id}/results?username={'x' * 201}")).status_code == 422
        assert (
            await get(api, f"/jobs/{job_id}/results?username=bob", token=BOB)
        ).status_code == 404

    async with start_app() as first:
        job_id = (await first.create(ALICE, usernames=["alice", "bob"])).json()["id"]
        await first.finish("alice", job_id)
        if not stored:
            await check(first, job_id)  # live job, filtered in memory
    if stored:
        async with start_app() as second:
            await check(second, job_id)  # same semantics from SQLite
