"""SQLite persistence: initialization, migrations, integrity, repository, recovery, retention."""

import asyncio
import sqlite3
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from username_intel.engine.common import Verdict
from username_intel.models import Category
from username_intel.scan.events import EventType, JobEvent
from username_intel.scan.export import Evidence, ReportConfig, ResultRow, SkippedRow
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.storage.database import Database
from username_intel.storage.errors import (
    CorruptRecordError,
    DatabaseCorruptError,
    JobNotActiveError,
    RecordTooLargeError,
    SchemaVersionError,
    StorageError,
)
from username_intel.storage.migrations import LATEST_VERSION, MIGRATIONS, apply_migrations
from username_intel.storage.models import OPERATOR, JobRecord, JobUpdate
from username_intel.storage.repository import EVENT_ID_RESERVE, Repository
from username_intel.storage.retention import StorageLimits

from factories import dataset, site, write

pytestmark = pytest.mark.anyio
T0 = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "test.db")
    yield database
    await database.close()


@pytest.fixture
def registry(tmp_path: Path) -> SiteRegistry:
    data = dataset(site(), site(name="Other", uri_check="https://other.test/{account}"))
    return SiteRegistry.from_path(write(tmp_path / "sites.json", data))


@pytest.fixture
async def repo(db: Database, registry: SiteRegistry) -> Repository:
    repository = Repository(db)
    await repository.register_dataset(registry)
    return repository


def record(
    registry: SiteRegistry,
    *,
    owner: str = "alice",
    state: JobState = JobState.RUNNING,
    created: datetime = T0,
    total: int = 10,
) -> JobRecord:
    return JobRecord(
        job_id=uuid.uuid4().hex,
        owner_id=owner,
        state=state,
        created_at=created,
        started_at=created,
        finished_at=None,
        updated_at=created,
        dataset_sha256=registry.sha256,
        dataset_version=registry.version,
        config=ReportConfig(
            usernames=("alice",),
            categories=None,
            include_nsfw=False,
            with_control=False,
            concurrency=4,
        ),
        total=total,
        schema_version=LATEST_VERSION,
    )


def result(
    username: str = "alice", site_id: str = "github", verdict: Verdict = Verdict.FOUND
) -> ResultRow:
    return ResultRow(
        site_id=site_id,
        site=site_id.title(),
        category=Category.CODING,
        username=username,
        verdict=verdict,
        reason="status and existence signature match",
        confidence=0.9,
        confidence_level="high",
        evidence=(
            Evidence(
                signal="status_matches_e_code", effect="supports", weight=0.35, detail="HTTP 200"
            ),
        ),
        http_status=200,
        url=f"https://example.test/{username}",
        attempts=1,
        error_kind=None,
        started_at=T0,
        finished_at=T0,
    )


def event(
    job_id: str, event_id: int, kind: EventType = EventType.PROGRESS, **data: Any
) -> JobEvent:
    return JobEvent(
        id=event_id, job_id=job_id, type=kind, timestamp=T0, data=data or {"n": event_id}
    )


async def finish(
    repo: Repository, job: JobRecord, state: JobState = JobState.COMPLETED, *, at: datetime = T0
) -> None:
    await repo.update_job_state(job.job_id, JobUpdate(state=state, finished_at=at))


# --- initialization and migrations ---


async def pragma(conn: aiosqlite.Connection, name: str) -> Any:
    rows = list(await conn.execute_fetchall(f"PRAGMA {name}"))
    return rows[0][0]


async def test_connections_are_configured_consistently(db: Database) -> None:
    for conn in (db._writer, db._reader):
        assert await pragma(conn, "foreign_keys") == 1
        assert await pragma(conn, "busy_timeout") == 5000
    assert await pragma(db._writer, "journal_mode") == "wal"
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        await db._reader.execute("CREATE TABLE nope (x INTEGER)")


async def test_schema_version_and_history(db: Database) -> None:
    assert (await db.fetchone("PRAGMA user_version"))[0] == LATEST_VERSION  # type: ignore[index]
    rows = await db.fetchall("SELECT version FROM schema_migrations ORDER BY version")
    assert [r[0] for r in rows] == [m.version for m in MIGRATIONS]


async def test_reopening_does_not_reapply_migrations(tmp_path: Path) -> None:
    path = tmp_path / "again.db"
    await (await Database.open(path)).close()  # creates and migrates
    second = await Database.open(path)
    rows = await second.fetchall("SELECT COUNT(*) FROM schema_migrations")
    assert rows[0][0] == len(MIGRATIONS)
    await second.close()


async def test_migration_from_v1_keeps_data(tmp_path: Path, registry: SiteRegistry) -> None:
    path = tmp_path / "old.db"
    conn = await aiosqlite.connect(path, isolation_level=None)
    await apply_migrations(conn, target=1)
    await conn.execute(
        "INSERT INTO dataset_versions VALUES (?, ?, ?, '{}')",
        (registry.sha256, registry.version, T0.isoformat()),
    )
    await conn.close()
    db = await Database.open(path)
    try:
        assert (await db.fetchone("PRAGMA user_version"))[0] == LATEST_VERSION  # type: ignore[index]
        assert (await db.fetchone("SELECT dataset_version FROM dataset_versions"))[
            0
        ] == registry.version  # type: ignore[index]
        assert await db.fetchall("SELECT * FROM site_identities") == []
    finally:
        await db.close()


async def test_migration_can_be_refused(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = await aiosqlite.connect(path, isolation_level=None)
    await apply_migrations(conn, target=1)
    await conn.close()
    with pytest.raises(SchemaVersionError, match="needs migration"):
        await Database.open(path, migrate=False)


async def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    conn = await aiosqlite.connect(path, isolation_level=None)
    await conn.execute("PRAGMA user_version = 99")
    await conn.close()
    with pytest.raises(SchemaVersionError, match="newer"):
        await Database.open(path)


@pytest.mark.parametrize(
    "content", [b"this is not a database at all" * 100, b"SQLite format 3\x00" + b"\xff" * 4096]
)
async def test_corrupt_files_are_detected(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "broken.db"
    path.write_bytes(content)
    with pytest.raises(DatabaseCorruptError):
        await Database.open(path)


async def test_closed_database_refuses_work(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "c.db")
    await db.close()
    await db.close()  # idempotent
    with pytest.raises(StorageError, match="closed"):
        await db.fetchall("SELECT 1")


# --- integrity ---


async def test_foreign_keys_and_cascade(repo: Repository, registry: SiteRegistry) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        async with repo.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO job_events VALUES ('0000000000000000000000000000000f', 1,"
                " 'progress', 'x', '{}')"
            )
    job = record(registry)
    await repo.create_job(job, [event(job.job_id, 1, EventType.JOB_STARTED)])
    await repo.insert_results_batch(job.job_id, [(0, result())])
    async with repo.db.transaction() as conn:
        await conn.execute("DELETE FROM jobs WHERE job_id = ?", (job.job_id,))
    for table in ("results", "job_events"):
        assert (await repo.db.fetchone(f"SELECT COUNT(*) FROM {table}"))[0] == 0  # type: ignore[index]


@pytest.mark.parametrize("state", list(JobState))
async def test_every_state_is_storable(
    repo: Repository, registry: SiteRegistry, state: JobState
) -> None:
    await repo.create_job(record(registry, state=state))


async def test_check_constraints_reject_unknown_values(
    repo: Repository, registry: SiteRegistry
) -> None:
    job = record(registry)
    await repo.create_job(job)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        async with repo.db.transaction() as conn:
            await conn.execute("UPDATE jobs SET state = 'paused' WHERE job_id = ?", (job.job_id,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        async with repo.db.transaction() as conn:
            await conn.execute(
                "UPDATE jobs SET configuration_json = 'not json' WHERE job_id = ?", (job.job_id,)
            )


async def test_no_column_can_hold_secrets_or_raw_responses(db: Database) -> None:
    tables = [
        r[0] for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    columns = {
        f"{t}.{c[1]}"
        for t in tables
        for c in await db.fetchall("SELECT * FROM pragma_table_info(?)", (t,))
    }
    forbidden = ("token", "cookie", "header", "body", "password", "secret")
    assert not [c for c in columns if any(f in c.lower() for f in forbidden)]


# --- jobs, ownership, pagination ---


async def test_owner_isolation(repo: Repository, registry: SiteRegistry) -> None:
    alice, bob = record(registry), record(registry, owner="bob")
    for job in (alice, bob):
        await repo.create_job(job)
    await repo.insert_results_batch(alice.job_id, [(0, result())])
    await repo.append_event(alice.job_id, event(alice.job_id, 1))
    assert await repo.get_job_for_owner("bob", alice.job_id) is None
    assert (await repo.get_job_for_owner("alice", alice.job_id)) is not None
    assert await repo.list_results("bob", alice.job_id) == ([], 0)
    assert await repo.get_events_after("bob", alice.job_id, 0) == []
    assert await repo.load_report("bob", alice.job_id) is None
    jobs, total = await repo.list_jobs_for_owner("alice", limit=10)
    assert ([j.job_id for j in jobs], total) == ([alice.job_id], 1)
    _, everyone = await repo.list_jobs_for_owner(OPERATOR, limit=10)
    assert everyone == 2
    with pytest.raises(ValueError, match="owner"):
        await repo.list_jobs_for_owner("", limit=10)


async def test_batch_insert_pagination_filter_and_counters(
    repo: Repository, registry: SiteRegistry
) -> None:
    job = record(registry)
    await repo.create_job(job)
    rows = [
        (i, result(f"user{i}", verdict=Verdict.ERROR if i % 3 == 0 else Verdict.FOUND))
        for i in range(10)
    ]
    await repo.insert_results_batch(job.job_id, rows)
    await repo.insert_skipped_check(
        job.job_id,
        0,
        SkippedRow(
            site_id="github",
            site="GitHub",
            category=Category.CODING,
            username="x",
            reason="charset",
        ),
    )
    page, total = await repo.list_results("alice", job.job_id, offset=4, limit=3)
    assert [r.username for r in page] == ["user4", "user5", "user6"]
    assert total == 10
    errors, n = await repo.list_results("alice", job.job_id, limit=100, verdict=Verdict.ERROR)
    assert n == 4
    assert all(r.verdict is Verdict.ERROR for r in errors)
    stored = await repo.get_job(job.job_id)
    assert stored is not None
    assert (stored.result_count, stored.skipped_count, stored.error_count) == (10, 1, 4)
    assert stored.counts[Verdict.FOUND] == 6
    assert page[0] == rows[4][1]  # round-trips exactly


async def test_flush_is_one_transaction(repo: Repository, registry: SiteRegistry) -> None:
    job = record(registry)
    await repo.create_job(job)
    await repo.flush_job(job.job_id, results=[(0, result("a"))], events=[event(job.job_id, 1)])
    with pytest.raises(StorageError):  # duplicate seq 0 makes the whole flush fail
        await repo.flush_job(
            job.job_id,
            results=[(1, result("b")), (0, result("c"))],
            events=[event(job.job_id, 2)],
            update=JobUpdate(state=JobState.COMPLETED, finished_at=T0),
        )
    stored = await repo.get_job(job.job_id)
    assert stored is not None
    assert (stored.state, stored.result_count, stored.last_event_id) == (JobState.RUNNING, 1, 1)
    assert [r.username for r in (await repo.list_results("alice", job.job_id))[0]] == ["a"]


async def test_finished_jobs_cannot_be_written(repo: Repository, registry: SiteRegistry) -> None:
    job = record(registry)
    await repo.create_job(job)
    await finish(repo, job)
    with pytest.raises(JobNotActiveError):
        await repo.insert_results_batch(job.job_id, [(0, result())])
    with pytest.raises(JobNotActiveError):
        await repo.update_job_state(job.job_id, JobUpdate(state=JobState.RUNNING))


async def test_concurrent_writes_and_reads(repo: Repository, registry: SiteRegistry) -> None:
    jobs = [record(registry) for _ in range(10)]
    await asyncio.gather(*(repo.create_job(j) for j in jobs))
    await asyncio.gather(
        *(repo.flush_job(j.job_id, results=[(i, result(f"u{i}")) for i in range(20)]) for j in jobs)
    )
    pages = await asyncio.gather(
        *(repo.list_results("alice", j.job_id, limit=100) for j in jobs * 5)
    )
    assert all(total == 20 for _, total in pages)


class _AbortError(Exception):
    pass


async def test_reads_never_see_uncommitted_writes_and_errors_roll_back(
    repo: Repository, registry: SiteRegistry
) -> None:
    job = record(registry)
    await repo.create_job(job)
    seen: list[JobRecord | None] = []

    async def write_then_fail() -> None:
        async with repo.db.transaction() as conn:
            await conn.execute(
                "UPDATE jobs SET state = 'completed', finished_at = 'x' WHERE job_id = ?",
                (job.job_id,),
            )
            seen.append(await repo.get_job(job.job_id))  # reader, while the write is open
            raise _AbortError

    with pytest.raises(_AbortError):
        await write_then_fail()
    assert seen[0] is not None
    assert seen[0].state is JobState.RUNNING  # uncommitted write invisible to readers
    after = await repo.get_job(job.job_id)
    assert after is not None
    assert after.state is JobState.RUNNING  # rolled back


# --- events ---


async def test_event_replay_and_trimming(repo: Repository, registry: SiteRegistry) -> None:
    job = record(registry)
    await repo.create_job(job, [event(job.job_id, 1, EventType.JOB_STARTED)])
    await repo.flush_job(
        job.job_id, events=[event(job.job_id, i) for i in range(2, 31)], max_events=10
    )
    assert await repo.get_latest_event_id(job.job_id) == 30
    assert await repo.get_oldest_event_id("alice", job.job_id) == 21
    after = await repo.get_events_after("alice", job.job_id, 25)
    assert [e.id for e in after] == [26, 27, 28, 29, 30]
    assert after[0].data == {"n": 26}


async def test_heartbeats_and_oversized_payloads_are_refused(
    repo: Repository, registry: SiteRegistry
) -> None:
    job = record(registry)
    await repo.create_job(job)
    with pytest.raises(ValueError, match="heartbeat"):
        await repo.append_event(job.job_id, event(job.job_id, 1, EventType.HEARTBEAT))
    with pytest.raises(RecordTooLargeError):
        await repo.append_event(job.job_id, event(job.job_id, 1, blob="x" * 20_000))
    assert await repo.get_latest_event_id(job.job_id) == 0


# --- recovery ---


async def test_recovery_marks_unfinished_jobs_interrupted(
    repo: Repository, registry: SiteRegistry
) -> None:
    running, done = record(registry), record(registry)
    await repo.create_job(running, [event(running.job_id, 1, EventType.JOB_STARTED)])
    await repo.create_job(done)
    await repo.flush_job(
        running.job_id,
        results=[(0, result("a")), (1, result("b"))],
        events=[event(running.job_id, 2)],
    )
    await finish(repo, done)
    assert await repo.recover_interrupted() == [running.job_id]
    stored = await repo.get_job(running.job_id)
    assert stored is not None
    assert stored.state is JobState.INTERRUPTED
    assert stored.finished_at is not None
    assert stored.result_count == 2  # partial results kept
    last = (await repo.get_events_after("alice", running.job_id, 2))[-1]
    assert last.type is EventType.JOB_INTERRUPTED
    assert last.id == 2 + EVENT_ID_RESERVE
    assert last.data["state"] == "interrupted"
    assert (await repo.get_job(done.job_id)).state is JobState.COMPLETED  # type: ignore[union-attr]
    assert await repo.recover_interrupted() == []  # idempotent


async def test_load_report_round_trip(repo: Repository, registry: SiteRegistry) -> None:
    job = record(registry, total=3)
    await repo.create_job(job)
    await repo.flush_job(
        job.job_id,
        results=[(0, result("a")), (1, result("b", verdict=Verdict.BLOCKED))],
        skipped=[
            (
                0,
                SkippedRow(
                    site_id="github",
                    site="GitHub",
                    category=Category.CODING,
                    username="c!",
                    reason="charset",
                ),
            )
        ],
        update=JobUpdate(state=JobState.COMPLETED, finished_at=T0),
    )
    report = await repo.load_report("alice", job.job_id)
    assert report is not None
    assert report.state is JobState.COMPLETED
    assert (report.total, report.completed, report.skipped_count) == (3, 3, 1)
    assert report.counts[Verdict.BLOCKED] == 1
    assert [r.username for r in report.results] == ["a", "b"]
    assert report.dataset_sha256 == registry.sha256


# --- malformed records ---


async def test_malformed_rows_raise_corrupt_record(
    repo: Repository, registry: SiteRegistry
) -> None:
    job = record(registry)
    await repo.create_job(job)
    await repo.insert_results_batch(job.job_id, [(0, result())])
    async with repo.db.transaction() as conn:
        await conn.execute("UPDATE results SET evidence_json = '{\"oops\": 1}'")
        await conn.execute("UPDATE jobs SET configuration_json = '{\"usernames\": 5}'")
    with pytest.raises(CorruptRecordError):
        await repo.list_results("alice", job.job_id)
    with pytest.raises(CorruptRecordError):
        await repo.get_job(job.job_id)


# --- retention ---


async def test_retention_policy(repo: Repository, registry: SiteRegistry) -> None:
    now = T0 + timedelta(days=100)
    old = record(registry, created=T0)
    active = record(registry, created=T0)
    keep = [record(registry, created=now - timedelta(minutes=i)) for i in range(4)]
    bob = record(registry, owner="bob", created=now)
    for job in (old, active, *keep, bob):
        await repo.create_job(job)
        await repo.insert_results_batch(job.job_id, [(0, result())])
    await finish(repo, old, at=T0)
    for i, job in enumerate(keep):
        await finish(repo, job, at=now - timedelta(minutes=i))
    await finish(repo, bob, at=now)
    limits = StorageLimits(retention_seconds=30 * 86400, max_jobs_per_owner=3)
    result_ = await repo.delete_expired_jobs(limits, now=now)
    remaining = {j.job_id for j in (await repo.list_jobs_for_owner(OPERATOR, limit=100))[0]}
    assert old.job_id not in remaining  # too old
    assert keep[3].job_id not in remaining  # alice's 4th newest finished job
    assert active.job_id in remaining  # never deletes active jobs, even when old
    assert {keep[0].job_id, keep[1].job_id, keep[2].job_id, bob.job_id} <= remaining
    assert (result_.jobs_deleted, result_.results_deleted) == (2, 2)


async def test_total_results_cap_and_exclusions(repo: Repository, registry: SiteRegistry) -> None:
    jobs = [record(registry) for _ in range(4)]
    for i, job in enumerate(jobs):
        await repo.create_job(job)
        await repo.insert_results_batch(job.job_id, [(k, result(f"u{k}")) for k in range(5)])
        await finish(repo, job, at=T0 + timedelta(minutes=i))
    limits = StorageLimits(max_total_results=10)
    result_ = await repo.delete_expired_jobs(limits, now=T0, exclude={jobs[0].job_id})
    remaining = {j.job_id for j in (await repo.list_jobs_for_owner(OPERATOR, limit=100))[0]}
    assert remaining == {jobs[0].job_id, jobs[3].job_id}  # oldest non-excluded removed first
    assert result_.results_deleted == 10


async def test_statistics(repo: Repository, registry: SiteRegistry) -> None:
    job = record(registry)
    await repo.create_job(job)
    await repo.insert_results_batch(job.job_id, [(0, result())])
    stats = await repo.get_database_statistics()
    assert stats.schema_version == LATEST_VERSION
    assert (stats.jobs, stats.results, stats.dataset_versions, stats.site_identities) == (
        1,
        1,
        1,
        2,
    )
    assert stats.jobs_by_state == {"running": 1}
    assert stats.size_bytes > 0


# --- datasets and stable identities ---


async def test_dataset_registration_is_idempotent(db: Database, registry: SiteRegistry) -> None:
    repo = Repository(db)
    first = await repo.register_dataset(registry)
    second = await repo.register_dataset(registry)
    assert (first.new, second.new) == (True, False)
    assert first.warnings == second.warnings == ()


async def test_renames_are_reported_not_remapped(db: Database, tmp_path: Path) -> None:
    repo = Repository(db)
    v1 = dataset(
        site(id="gh", name="GitHub"),
        site(name="Old Name", uri_check="https://old.test/{account}"),
    )
    await repo.register_dataset(SiteRegistry.from_path(write(tmp_path / "v1.json", v1)))
    v2 = dataset(
        site(id="gh", name="GitHub Inc"),  # explicit ID: same identity, new name
        site(name="New Name", uri_check="https://old.test/{account}"),  # derived ID changes
    )
    reg = await repo.register_dataset(SiteRegistry.from_path(write(tmp_path / "v2.json", v2)))
    assert any("'gh' renamed 'GitHub' -> 'GitHub Inc'" in w for w in reg.warnings)
    assert any(
        "'old-name'" in w and "'new-name'" in w and "probably a rename" in w for w in reg.warnings
    )
    stored = await db.fetchall("SELECT site_id FROM site_identities ORDER BY site_id")
    assert [r[0] for r in stored] == ["gh", "new-name", "old-name"]  # history is never remapped
    assert (await db.fetchone("SELECT COUNT(*) FROM dataset_versions"))[0] == 2  # type: ignore[index]
