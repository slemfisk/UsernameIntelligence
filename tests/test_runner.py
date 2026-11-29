"""Scan runner against the local mock HTTPS server: orchestration, failures, cancellation."""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from username_intel.dataset import checksum
from username_intel.engine.check import check_site
from username_intel.engine.common import Verdict
from username_intel.engine.scheduler import HostLimits, Scheduler, default_scheduler
from username_intel.engine.transport import Fetcher
from username_intel.engine.url_policy import UrlPolicy
from username_intel.models import Category
from username_intel.scan.job import MAX_USERNAMES, ScanConfig, ScanConfigError
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobProgress, JobState
from username_intel.scan.runner import ScanRunner

from conftest import FetcherFactory
from factories import dataset, site, write
from mock_server import FakeDns, MockServer, users_api

pytestmark = pytest.mark.anyio


def mock_site(
    server: MockServer, name: str, prefix: str, *, host: str = "mock.test", **kw: Any
) -> dict[str, Any]:
    return site(
        name=name,
        uri_check=f"https://{host}:{server.port}/{prefix}/{{account}}",
        uri_pretty=None,
        e_string='"login":',
        m_string='"message": "Not Found"',
        **kw,
    )


RegistryFactory = Callable[..., SiteRegistry]


@pytest.fixture
def registry_of(tmp_path: Path, policy: UrlPolicy) -> RegistryFactory:
    def build(*sites: dict[str, Any]) -> SiteRegistry:
        return SiteRegistry.from_path(
            write(tmp_path / "sites.json", dataset(*sites)), policy=policy
        )

    return build


@pytest.fixture
async def three_sites(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> ScanRunner:
    server.routes["/a/*"] = users_api("alice")
    server.routes["/b/*"] = users_api("alice", "bob")
    server.routes["/c/*"] = users_api("bob")
    registry = registry_of(
        mock_site(server, "Alpha", "a", cat="coding"),
        mock_site(server, "Beta", "b", cat="social", host="alt.test"),
        mock_site(server, "Gamma", "c", cat="gaming"),
    )
    return ScanRunner(registry, fetcher)


def other_tasks() -> set[asyncio.Task[Any]]:
    current = asyncio.current_task()
    return {t for t in asyncio.all_tasks() if t is not current}


def verdicts(job: Any) -> dict[tuple[str, str], Verdict]:
    return {(r.site_id, r.result.username): r.result.verdict for r in job.results.records}


# --- orchestration ---


async def test_multiple_usernames_and_sites(three_sites: ScanRunner) -> None:
    before = other_tasks()
    job = await three_sites.run(ScanConfig(usernames=("alice", "bob", "carol")))
    assert job.state is JobState.COMPLETED
    assert verdicts(job) == {
        ("alpha", "alice"): Verdict.FOUND,
        ("beta", "alice"): Verdict.FOUND,
        ("gamma", "alice"): Verdict.NOT_FOUND,
        ("alpha", "bob"): Verdict.NOT_FOUND,
        ("beta", "bob"): Verdict.FOUND,
        ("gamma", "bob"): Verdict.FOUND,
        ("alpha", "carol"): Verdict.NOT_FOUND,
        ("beta", "carol"): Verdict.NOT_FOUND,
        ("gamma", "carol"): Verdict.NOT_FOUND,
    }
    assert job.total == 9
    assert job.started_at is not None
    assert job.finished_at is not None
    assert job.created_at <= job.started_at <= job.finished_at
    assert other_tasks() == before  # no orphaned tasks


async def test_result_records_preserve_details(three_sites: ScanRunner) -> None:
    job = await three_sites.run(ScanConfig(usernames=("alice",)))
    record = next(r for r in job.results.records if r.site_id == "alpha")
    assert record.category is Category.CODING
    assert record.result.http_status == 200
    assert record.result.confidence.level == "high"
    assert record.result.signals
    assert record.started_at <= record.finished_at


async def test_category_filtering(three_sites: ScanRunner, server: MockServer) -> None:
    job = await three_sites.run(
        ScanConfig(usernames=("alice",), categories=frozenset({Category.SOCIAL}))
    )
    assert [r.site_id for r in job.results.records] == ["beta"]
    assert {p.split("/")[1] for _, p, _, _ in server.log} == {"b"}


async def test_nsfw_is_opt_in(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/n/*"] = users_api()
    server.routes["/a/*"] = users_api()
    runner = ScanRunner(
        registry_of(
            mock_site(server, "Alpha", "a"), mock_site(server, "Adult", "n", cat="xx NSFW xx")
        ),
        fetcher,
    )
    default = await runner.run(ScanConfig(usernames=("x",)))
    opted_in = await runner.run(ScanConfig(usernames=("x",), include_nsfw=True))
    assert [r.site_id for r in default.results.records] == ["alpha"]
    assert {r.site_id for r in opted_in.results.records} == {"alpha", "adult"}


async def test_disabled_sites_are_never_contacted(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/a/*"] = users_api()
    server.routes["/off/*"] = users_api()
    registry = registry_of(
        mock_site(server, "Alpha", "a"), mock_site(server, "Off", "off", valid=False)
    )
    job = await ScanRunner(registry, fetcher).run(ScanConfig(usernames=("x",)))
    assert [r.site_id for r in job.results.records] == ["alpha"]
    assert server.hits("/off/x") == 0


async def test_skipped_checks_are_tracked_separately(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/a/*"] = users_api()
    server.routes["/l/*"] = users_api()
    registry = registry_of(
        mock_site(server, "Alpha", "a"),
        mock_site(server, "Lower", "l", charset="^[a-z]+$", known=["torvalds", "octocat"]),
    )
    job = await ScanRunner(registry, fetcher).run(ScanConfig(usernames=("Bob1",)))
    assert [(s.site_id, s.username) for s in job.results.skipped] == [("lower", "Bob1")]
    assert "charset" in job.results.skipped[0].reason
    assert [r.site_id for r in job.results.records] == ["alpha"]
    progress = job.progress()
    assert (progress.completed, progress.skipped, progress.total) == (2, 1, 2)
    assert server.hits("/l/Bob1") == 0


# --- input validation before any task ---


@pytest.mark.parametrize(
    ("usernames", "match"),
    [
        ((), "at least 1"),
        (tuple(f"user{i}" for i in range(MAX_USERNAMES + 1)), "at most 10"),
        (("alice", "bad name"), "whitespace"),
        (("ok", "nul\x00byte"), "control"),
        (("..",), "dots"),
    ],
)
async def test_invalid_usernames_rejected_before_tasks(
    usernames: tuple[str, ...], match: str, server: MockServer
) -> None:
    before = other_tasks()
    with pytest.raises(ValidationError, match=match):
        ScanConfig(usernames=usernames)
    assert other_tasks() == before
    assert server.log == []


def test_config_normalizes_and_deduplicates() -> None:
    config = ScanConfig(usernames=(" alice ", "alice", "Café", "café"))
    assert config.usernames == ("alice", "Café", "café")


@pytest.mark.parametrize("bad", [{"concurrency": 0}, {"concurrency": 65}, {"categories": ["nope"]}])
def test_invalid_config_values(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ScanConfig(usernames=("x",), **bad)


async def test_empty_selection_is_rejected_before_tasks(three_sites: ScanRunner) -> None:
    before = other_tasks()
    with pytest.raises(ScanConfigError, match="no enabled site"):
        three_sites.start(ScanConfig(usernames=("x",), categories=frozenset({Category.MUSIC})))
    assert other_tasks() == before


# --- partial failure ---


async def test_partial_failure_keeps_every_verdict(
    server: MockServer,
    registry_of: RegistryFactory,
    fetcher: Fetcher,
    dns: FakeDns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server.routes["/ok/*"] = users_api("alice")
    server.routes["/cf/*"] = lambda h: h.reply(403, b"", {"cf-mitigated": "challenge"})
    server.routes["/odd/*"] = lambda h: h.reply(200, b"<html>maintenance</html>")
    server.routes["/priv/*"] = users_api("alice")
    dns.set("private.test", ["10.0.0.7"])
    registry = registry_of(
        mock_site(server, "Ok", "ok"),
        mock_site(server, "Challenge", "cf"),
        mock_site(server, "Odd", "odd"),
        mock_site(server, "Private", "priv", host="private.test"),
        mock_site(server, "Buggy", "bug"),
    )

    async def flaky_check(site: Any, *args: Any, **kwargs: Any) -> Any:
        if site.name == "Buggy":
            raise RuntimeError("engine bug")
        return await check_site(site, *args, **kwargs)

    monkeypatch.setattr("username_intel.scan.runner.check_site", flaky_check)
    job = await ScanRunner(registry, fetcher).run(ScanConfig(usernames=("alice",)))
    assert job.state is JobState.COMPLETED
    assert {k[0]: v for k, v in verdicts(job).items()} == {
        "ok": Verdict.FOUND,
        "challenge": Verdict.BLOCKED,  # never folded into not_found
        "odd": Verdict.UNKNOWN,  # never folded into not_found
        "private": Verdict.ERROR,
        "buggy": Verdict.ERROR,
    }
    buggy = next(r for r in job.results.records if r.site_id == "buggy")
    assert buggy.result.reason == "internal error: RuntimeError"
    counts = job.progress().counts
    assert counts[Verdict.NOT_FOUND] == 0
    assert (counts[Verdict.BLOCKED], counts[Verdict.UNKNOWN], counts[Verdict.ERROR]) == (1, 1, 2)


# --- progress ---


async def test_progress_counters(three_sites: ScanRunner) -> None:
    snapshots: list[JobProgress] = []
    job = await three_sites.run(
        ScanConfig(usernames=("alice", "bob")), on_progress=snapshots.append
    )
    completed = [s.completed for s in snapshots]
    assert completed[:-1] == list(range(1, 7))  # one update per check, in order
    final = snapshots[-1]
    assert final.state is JobState.COMPLETED
    assert (final.total, final.completed, final.remaining, final.fraction) == (6, 6, 0, 1.0)
    assert sum(final.counts.values()) + final.skipped == final.total
    assert final.counts[Verdict.FOUND] == 4
    assert final.counts[Verdict.NOT_FOUND] == 2
    assert all(s.state is JobState.RUNNING for s in snapshots[:-1])
    assert not final.cancel_requested
    assert job.progress() == final


async def test_failing_progress_callback_fails_the_job(three_sites: ScanRunner) -> None:
    def explode(_: JobProgress) -> None:
        raise ValueError("ui bug")

    before = other_tasks()
    job = await three_sites.run(ScanConfig(usernames=("alice",)), on_progress=explode)
    assert job.state is JobState.FAILED
    assert job.error == "ValueError: ui bug"
    assert other_tasks() == before


# --- dataset checksum ---


async def test_dataset_checksum_preserved_on_job(
    server: MockServer, tmp_path: Path, policy: UrlPolicy, fetcher: Fetcher
) -> None:
    server.routes["/a/*"] = users_api()
    data = dataset(mock_site(server, "Alpha", "a"))
    registry = SiteRegistry.from_path(write(tmp_path / "d.json", data), policy=policy)
    job = await ScanRunner(registry, fetcher).run(ScanConfig(usernames=("x",)))
    assert job.dataset_sha256 == registry.sha256 == checksum(data)
    assert job.dataset_version == registry.version


# --- concurrency and the shared scheduler ---


async def test_concurrent_jobs_share_one_scheduler(
    server: MockServer, registry_of: RegistryFactory, make_fetcher: FetcherFactory
) -> None:
    scheduler = Scheduler(global_limit=20, default_limits=HostLimits(1, 0))
    fetcher = await make_fetcher(scheduler)
    server.routes["/slow/*"] = users_api("alice", delay=0.05)
    registry = registry_of(mock_site(server, "Slow", "slow"))
    runner = ScanRunner(registry, fetcher)
    before = other_tasks()
    job1 = runner.start(ScanConfig(usernames=("alice", "bob", "carol")))
    job2 = runner.start(ScanConfig(usernames=("dave", "erin", "frank")))
    await asyncio.gather(job1.wait(), job2.wait())
    assert runner.scheduler is scheduler is fetcher.scheduler
    assert job1.state is job2.state is JobState.COMPLETED
    assert server.peak_host[f"mock.test:{server.port}"] == 1  # per-host limit held across jobs
    order = [p.rsplit("/", 1)[-1] for _, p, _, _ in server.log]
    first_job2 = min(order.index(n) for n in ("dave", "erin", "frank"))
    assert first_job2 < 3  # round-robin: job 2 isn't queued behind all of job 1
    assert (scheduler.active, scheduler.queued) == (0, 0)
    assert other_tasks() == before


async def test_runner_uses_the_application_scheduler_by_default(
    three_sites: ScanRunner, policy: UrlPolicy
) -> None:
    async with Fetcher(policy) as fetcher:
        runner = ScanRunner(three_sites.registry, fetcher)
        assert runner.scheduler is default_scheduler()


async def test_job_concurrency_bounds_worker_tasks(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/a/*"] = users_api(delay=0.02)
    registry = registry_of(*(mock_site(server, f"S{i}", "a" + f"/{i}") for i in range(6)))
    runner = ScanRunner(registry, fetcher)
    peak = 0

    def watch(progress: JobProgress) -> None:
        nonlocal peak
        prefix = f"scan-{progress.job_id}-worker-"
        peak = max(peak, sum(1 for t in asyncio.all_tasks() if t.get_name().startswith(prefix)))

    job = await runner.run(ScanConfig(usernames=("x", "y"), concurrency=2), on_progress=watch)
    assert job.state is JobState.COMPLETED
    assert peak == 2  # 2 workers, regardless of 12 planned checks
    assert len(job.results.records) == 12


# --- cancellation ---


async def test_cancel_running_job_keeps_partial_results(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/a/*"] = users_api(delay=0.05)
    registry = registry_of(*(mock_site(server, f"S{i}", f"a/{i}") for i in range(10)))
    before = other_tasks()
    job = ScanRunner(registry, fetcher).start(ScanConfig(usernames=("x",), concurrency=1))
    while job.results.completed < 2:
        await asyncio.sleep(0.01)
    job.cancel()
    await job.wait()
    assert job.state is JobState.CANCELLED
    assert job.progress().cancel_requested
    assert 2 <= job.results.completed < job.total
    assert job.finished_at is not None
    assert other_tasks() == before


async def test_cancel_during_active_http_request(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/hang/*"] = users_api(delay=2.0)
    registry = registry_of(mock_site(server, "Hang", "hang"))
    before = other_tasks()
    job = ScanRunner(registry, fetcher).start(ScanConfig(usernames=("x",)))
    while server.hits("/hang/x") == 0:
        await asyncio.sleep(0.01)
    started = time.monotonic()
    job.cancel()
    await job.wait()
    assert time.monotonic() - started < 1.0  # didn't wait for the server
    assert job.state is JobState.CANCELLED
    assert job.results.completed == 0
    assert (fetcher.scheduler.active, fetcher.scheduler.queued) == (0, 0)
    assert other_tasks() == before


async def test_cancel_during_scheduler_wait(
    server: MockServer, registry_of: RegistryFactory, make_fetcher: FetcherFactory
) -> None:
    scheduler = Scheduler(global_limit=1, default_limits=HostLimits(1, 0))
    fetcher = await make_fetcher(scheduler)
    server.routes["/a/*"] = users_api()
    registry = registry_of(mock_site(server, "Alpha", "a"))
    before = other_tasks()
    async with scheduler.slot("someone-else", "busy.test"):  # the only global slot is taken
        job = ScanRunner(registry, fetcher).start(ScanConfig(usernames=("x", "y")))
        while scheduler.queued == 0:
            await asyncio.sleep(0.01)
        job.cancel()
        await job.wait()
    assert job.state is JobState.CANCELLED
    assert server.log == []  # nothing was sent
    assert (scheduler.active, scheduler.queued) == (0, 0)
    assert other_tasks() == before


async def test_cancel_before_job_starts(three_sites: ScanRunner, server: MockServer) -> None:
    job = three_sites.start(ScanConfig(usernames=("x",)))
    job.cancel()
    await job.wait()
    assert job.state is JobState.CANCELLED
    assert job.finished_at is not None
    assert server.log == []


async def test_cancelling_the_waiter_cancels_the_job(
    server: MockServer, registry_of: RegistryFactory, fetcher: Fetcher
) -> None:
    server.routes["/hang/*"] = users_api(delay=2.0)
    job = ScanRunner(registry_of(mock_site(server, "Hang", "hang")), fetcher).start(
        ScanConfig(usernames=("x",))
    )
    waiter = asyncio.create_task(job.wait())
    while server.hits("/hang/x") == 0:
        await asyncio.sleep(0.01)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert job.state is JobState.CANCELLED
