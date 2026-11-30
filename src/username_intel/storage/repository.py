"""Typed async repository. Every statement is parameterized (identifiers are code constants).

Owner filtering is done in SQL: every job-scoped read takes an ``Owner`` (a principal ID, or
the explicit ``OPERATOR`` marker for operator tools). Writes run in one transaction each; job
writes are refused once the stored state is terminal, so a finished job can't be modified.
"""

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic import ValidationError

from username_intel.engine.common import Verdict
from username_intel.models import Category, effective_site_ids
from username_intel.scan.events import EventType, JobEvent
from username_intel.scan.export import ReportConfig, ResultRow, ScanReport, SkippedRow
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.results import JobState
from username_intel.storage.database import Database, is_corruption
from username_intel.storage.errors import (
    CorruptRecordError,
    DatabaseBusyError,
    DatabaseCorruptError,
    DiskFullError,
    JobNotActiveError,
    RecordTooLargeError,
    StorageError,
)
from username_intel.storage.migrations import LATEST_VERSION
from username_intel.storage.models import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    CleanupResult,
    DatabaseStatistics,
    DatasetRegistration,
    JobRecord,
    JobUpdate,
    OperatorAccess,
    Owner,
)
from username_intel.storage.retention import StorageLimits

MAX_CONFIG_JSON = 16 * 1024
MAX_EVIDENCE_JSON = 32 * 1024
MAX_EVENT_JSON = 16 * 1024
MAX_METADATA_JSON = 64 * 1024
EVENT_ID_RESERVE = 1000
"""Startup recovery numbers its ``job_interrupted`` event this far beyond the last *saved* event,
so it can't collide with IDs a client saw from events that were never saved (a crash between
flushes). The recorder flushes long before that many events are buffered."""

_ACTIVE = tuple(sorted(s.value for s in ACTIVE_STATES))
_TERMINAL = tuple(sorted(s.value for s in TERMINAL_STATES))
_CHUNK = 500  # stays well below SQLite's bound-parameter limit


def _now() -> datetime:
    return datetime.now(UTC)


def _ts(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _dumps(value: Any, limit: int, what: str) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text.encode()) > limit:
        raise RecordTooLargeError(f"{what} exceeds {limit} bytes")
    return text


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _owner_sql(owner: Owner, column: str = "owner_id") -> tuple[str, list[Any]]:
    if isinstance(owner, OperatorAccess):
        return "", []
    if not isinstance(owner, str) or not owner:
        raise ValueError("owner must be a principal ID or OPERATOR")
    return f" AND {column} = ?", [owner]


class _Counters:
    storage_errors = 0
    """Database errors since this process started (for the operator status endpoint)."""


COUNTERS = _Counters()


@asynccontextmanager
async def _errors() -> AsyncIterator[None]:
    """Translate driver and parsing errors into StorageError subclasses (no row contents)."""
    try:
        yield
    except StorageError:
        raise
    except sqlite3.Error as e:
        COUNTERS.storage_errors += 1
        if is_corruption(e):
            raise DatabaseCorruptError("the database file is damaged") from e
        code = getattr(e, "sqlite_errorcode", None)
        if code == sqlite3.SQLITE_FULL:
            raise DiskFullError("the database or disk is full") from e
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise DatabaseBusyError("the database is locked by another process") from e
        raise StorageError(f"database error: {type(e).__name__}") from e
    except (ValidationError, ValueError, KeyError, TypeError) as e:
        raise CorruptRecordError(f"stored record is invalid: {type(e).__name__}") from e


def _job_from_row(row: sqlite3.Row) -> JobRecord:
    counts = json.loads(row["counts_json"])
    return JobRecord(
        job_id=row["job_id"],
        owner_id=row["owner_id"],
        state=JobState(row["state"]),
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        updated_at=row["updated_at"],
        dataset_sha256=row["dataset_sha256"],
        dataset_version=row["dataset_version"],
        config=ReportConfig.model_validate_json(row["configuration_json"]),
        total=row["total"],
        result_count=row["result_count"],
        skipped_count=row["skipped_count"],
        error_count=row["error_count"],
        counts={v: int(counts.get(v.value, 0)) for v in Verdict},
        cancel_requested=bool(row["cancel_requested"]),
        failure=row["failure"],
        last_event_id=row["last_event_id"],
        schema_version=row["schema_version"],
    )


def _result_from_row(row: sqlite3.Row) -> ResultRow:
    return ResultRow.model_validate(
        {
            "site_id": row["site_id"],
            "site": row["site_name"],
            "category": row["category"],
            "username": row["username"],
            "verdict": row["verdict"],
            "reason": row["reason"],
            "confidence": row["confidence"],
            "confidence_level": row["confidence_level"],
            "evidence": json.loads(row["evidence_json"]),
            "http_status": row["http_status"],
            "url": row["url"],
            "attempts": row["attempts"],
            "error_kind": row["error_kind"],
            "started_at": row["started_at"],
            "finished_at": row["checked_at"],
            "explanation": (
                json.loads(row["explanation_json"]) if row["explanation_json"] else None
            ),
        }
    )


def _skipped_from_row(row: sqlite3.Row) -> SkippedRow:
    return SkippedRow.model_validate(
        {
            "site_id": row["site_id"],
            "site": row["site_name"],
            "category": row["category"],
            "username": row["username"],
            "reason": row["reason"],
        }
    )


def _event_from_row(row: sqlite3.Row) -> JobEvent:
    return JobEvent(
        id=row["event_id"],
        job_id=row["job_id"],
        type=EventType(row["event_type"]),
        timestamp=row["timestamp"],
        data=json.loads(row["payload_json"]),
    )


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # --- datasets and stable site identities ---

    async def register_dataset(
        self, registry: SiteRegistry, *, now: datetime | None = None
    ) -> DatasetRegistration:
        """Record the dataset version and every site's identity.

        Returns warnings for identity changes: an ID whose site name changed, and a site that
        disappeared while a *new* ID appeared with the same URL template (likely a rename that
        created a different identity). Historical rows are never rewritten."""
        now = now or _now()
        sites = registry.loaded.dataset.sites
        sha, version = registry.sha256, registry.version
        async with _errors():
            existing = await self.db.fetchone(
                "SELECT metadata_json FROM dataset_versions WHERE dataset_sha256 = ?", (sha,)
            )
            if existing is not None:
                stored = json.loads(existing["metadata_json"])
                warnings = tuple(str(w) for w in stored.get("identity_warnings", ()))
                return DatasetRegistration(
                    dataset_sha256=sha, dataset_version=version, new=False, warnings=warnings
                )
            async with self.db.transaction() as conn:
                await conn.execute(
                    "INSERT INTO dataset_versions (dataset_sha256, dataset_version, imported_at,"
                    " metadata_json) VALUES (?, ?, ?, '{}')",
                    (sha, version, _ts(now)),
                )
                warnings_list = await self._register_identities(conn, sites, sha, now)
                metadata = {
                    "site_count": len(sites),
                    "enabled": len(registry.sites),
                    "excluded": len(registry.excluded),
                    "identity_warnings": warnings_list[:200],
                }
                await conn.execute(
                    "UPDATE dataset_versions SET metadata_json = ? WHERE dataset_sha256 = ?",
                    (_dumps(metadata, MAX_METADATA_JSON, "dataset metadata"), sha),
                )
        return DatasetRegistration(
            dataset_sha256=sha, dataset_version=version, new=True, warnings=tuple(warnings_list)
        )

    async def _register_identities(
        self, conn: aiosqlite.Connection, sites: Sequence[Any], sha: str, now: datetime
    ) -> list[str]:
        known = {
            row["site_id"]: row
            for row in await conn.execute_fetchall(
                "SELECT site_id, current_name, uri_fingerprint FROM site_identities"
            )
        }
        ids = effective_site_ids(sites)
        warnings: list[str] = []
        new_by_fingerprint: dict[str, tuple[str, str]] = {}
        for sid, site in zip(ids, sites, strict=True):
            fingerprint = hashlib.sha256(site.uri_check.encode()).hexdigest()[:16]
            old = known.get(sid)
            if old is None:
                new_by_fingerprint[fingerprint] = (sid, site.name)
                await conn.execute(
                    "INSERT INTO site_identities (site_id, current_name, uri_fingerprint,"
                    " explicit_id, first_seen_sha256, last_seen_sha256, first_seen_at,"
                    " last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sid,
                        site.name,
                        fingerprint,
                        int(site.id is not None),
                        sha,
                        sha,
                        _ts(now),
                        _ts(now),
                    ),
                )
                continue
            if old["current_name"] != site.name:
                warnings.append(
                    f"site {sid!r} renamed {old['current_name']!r} -> {site.name!r}; "
                    "history keeps the name recorded at check time"
                )
            await conn.execute(
                "UPDATE site_identities SET current_name = ?, uri_fingerprint = ?,"
                " explicit_id = ?, last_seen_sha256 = ?, last_seen_at = ? WHERE site_id = ?",
                (site.name, fingerprint, int(site.id is not None), sha, _ts(now), sid),
            )
        current = set(ids)
        for sid, row in known.items():
            match = new_by_fingerprint.get(row["uri_fingerprint"])
            if sid not in current and match is not None:
                warnings.append(
                    f"site {sid!r} ({row['current_name']!r}) is gone and new id {match[0]!r} "
                    f"({match[1]!r}) has the same URL template: probably a rename. History "
                    f'stays under {sid!r}; set "id": "{sid}" on that site to keep one identity'
                )
        return warnings

    # --- jobs ---

    async def create_job(self, record: JobRecord, initial_events: Sequence[JobEvent] = ()) -> None:
        config = _dumps(record.config.model_dump(mode="json"), MAX_CONFIG_JSON, "configuration")
        events = [self._event_params(record.job_id, e) for e in initial_events]
        async with _errors(), self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO jobs (job_id, owner_id, state, created_at, started_at, finished_at,"
                " updated_at, dataset_sha256, dataset_version, configuration_json, total,"
                " cancel_requested, failure, last_event_id, schema_version)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.job_id,
                    record.owner_id,
                    record.state.value,
                    _ts(record.created_at),
                    _ts(record.started_at),
                    _ts(record.finished_at),
                    _ts(record.updated_at),
                    record.dataset_sha256,
                    record.dataset_version,
                    config,
                    record.total,
                    int(record.cancel_requested),
                    record.failure,
                    max((e.id for e in initial_events), default=0),
                    LATEST_VERSION,
                ),
            )
            await self._insert_events(conn, events)

    async def get_job(self, job_id: str) -> JobRecord | None:
        """Operator lookup (no owner filter)."""
        return await self._get(job_id, OperatorAccess())

    async def get_job_for_owner(self, owner_id: str, job_id: str) -> JobRecord | None:
        return await self._get(job_id, owner_id)

    async def _get(self, job_id: str, owner: Owner) -> JobRecord | None:
        clause, params = _owner_sql(owner)
        async with _errors():
            row = await self.db.fetchone(
                f"SELECT * FROM jobs WHERE job_id = ?{clause}", (job_id, *params)
            )
            return _job_from_row(row) if row is not None else None

    async def list_jobs_for_owner(
        self,
        owner: Owner,
        *,
        limit: int,
        offset: int = 0,
        state: JobState | Iterable[JobState] | None = None,
    ) -> tuple[list[JobRecord], int]:
        """Newest first. ``state`` may be one state or several (matched with IN)."""
        clause, params = _owner_sql(owner)
        if state is not None:
            states = sorted(
                {state.value} if isinstance(state, JobState) else {s.value for s in state}
            )
            if not states:
                return [], 0
            clause += f" AND state IN ({_marks(len(states))})"
            params.extend(states)
        async with _errors(), self.db.snapshot() as conn:  # page and total must agree
            rows = await conn.execute_fetchall(
                f"SELECT * FROM jobs WHERE 1 = 1{clause}"
                " ORDER BY created_at DESC, job_id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            total = list(
                await conn.execute_fetchall(
                    f"SELECT COUNT(*) FROM jobs WHERE 1 = 1{clause}", params
                )
            )
            return [_job_from_row(r) for r in rows], int(total[0][0])

    async def update_job_state(self, job_id: str, update: JobUpdate) -> None:
        async with _errors(), self.db.transaction() as conn:
            await self._require_active(conn, job_id)
            await self._apply_update(conn, job_id, update)

    # --- results, skipped checks, events ---

    async def insert_result(self, job_id: str, seq: int, row: ResultRow) -> None:
        await self.insert_results_batch(job_id, [(seq, row)])

    async def insert_results_batch(
        self, job_id: str, rows: Sequence[tuple[int, ResultRow]]
    ) -> None:
        params = [self._result_params(job_id, seq, row) for seq, row in rows]
        async with _errors(), self.db.transaction() as conn:
            await self._require_active(conn, job_id)
            await conn.executemany(_INSERT_RESULT, params)
            await self._refresh_counters(conn, job_id)

    async def insert_skipped_check(self, job_id: str, seq: int, row: SkippedRow) -> None:
        params = [self._skipped_params(job_id, seq, row)]
        async with _errors(), self.db.transaction() as conn:
            await self._require_active(conn, job_id)
            await conn.executemany(_INSERT_SKIPPED, params)
            await self._refresh_counters(conn, job_id)

    async def append_event(self, job_id: str, event: JobEvent) -> None:
        params = [self._event_params(job_id, event)]
        async with _errors(), self.db.transaction() as conn:
            await self._require_active(conn, job_id)
            await self._insert_events(conn, params)
            await self._refresh_counters(conn, job_id)

    async def flush_job(
        self,
        job_id: str,
        *,
        results: Sequence[tuple[int, ResultRow]] = (),
        skipped: Sequence[tuple[int, SkippedRow]] = (),
        events: Sequence[JobEvent] = (),
        update: JobUpdate | None = None,
        max_events: int | None = None,
    ) -> None:
        """Everything a live job produced since the last flush, in ONE transaction: new results,
        skipped checks and events, the state update and recomputed counters. A terminal
        ``update`` is therefore committed together with the job's last results and its
        terminal event, or not at all."""
        result_params = [self._result_params(job_id, seq, row) for seq, row in results]
        skipped_params = [self._skipped_params(job_id, seq, row) for seq, row in skipped]
        event_params = [self._event_params(job_id, e) for e in events]
        async with _errors(), self.db.transaction() as conn:
            await self._require_active(conn, job_id)
            if result_params:
                await conn.executemany(_INSERT_RESULT, result_params)
            if skipped_params:
                await conn.executemany(_INSERT_SKIPPED, skipped_params)
            await self._insert_events(conn, event_params)
            if update is not None:
                await self._apply_update(conn, job_id, update)
            await self._refresh_counters(conn, job_id)
            if max_events is not None:
                await conn.execute(
                    "DELETE FROM job_events WHERE job_id = ? AND event_id <= ("
                    "SELECT MAX(event_id) FROM job_events WHERE job_id = ?) - ?",
                    (job_id, job_id, max_events),
                )

    async def list_results(
        self,
        owner: Owner,
        job_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        verdict: Verdict | None = None,
        username: str | None = None,
        site_id: str | None = None,
        category: Category | None = None,
    ) -> tuple[list[ResultRow], int]:
        """Exact-match filters (combined with AND); all values are bound parameters."""
        clause, params = _owner_sql(owner, "j.owner_id")
        where = "r.job_id = ?" + clause
        args: list[Any] = [job_id, *params]
        for column, value in (
            ("r.verdict", verdict.value if verdict is not None else None),
            ("r.username", username),
            ("r.site_id", site_id),
            ("r.category", category.value if category is not None else None),
        ):
            if value is not None:
                where += f" AND {column} = ?"
                args.append(value)
        async with _errors(), self.db.snapshot() as conn:  # page and total must agree
            rows = await conn.execute_fetchall(
                f"SELECT r.* FROM results r JOIN jobs j ON j.job_id = r.job_id WHERE {where}"
                " ORDER BY r.seq LIMIT ? OFFSET ?",
                (*args, limit, offset),
            )
            total = list(
                await conn.execute_fetchall(
                    f"SELECT COUNT(*) FROM results r JOIN jobs j ON j.job_id = r.job_id"
                    f" WHERE {where}",
                    args,
                )
            )
            return [_result_from_row(r) for r in rows], int(total[0][0])

    async def list_skipped_checks(
        self, owner: Owner, job_id: str, *, offset: int = 0, limit: int = 100
    ) -> tuple[list[SkippedRow], int]:
        clause, params = _owner_sql(owner, "j.owner_id")
        where = "s.job_id = ?" + clause
        async with _errors(), self.db.snapshot() as conn:  # page and total must agree
            rows = await conn.execute_fetchall(
                f"SELECT s.* FROM skipped_checks s JOIN jobs j ON j.job_id = s.job_id"
                f" WHERE {where} ORDER BY s.seq LIMIT ? OFFSET ?",
                (job_id, *params, limit, offset),
            )
            total = list(
                await conn.execute_fetchall(
                    f"SELECT COUNT(*) FROM skipped_checks s JOIN jobs j ON j.job_id = s.job_id"
                    f" WHERE {where}",
                    (job_id, *params),
                )
            )
            return [_skipped_from_row(r) for r in rows], int(total[0][0])

    async def get_events_after(
        self, owner: Owner, job_id: str, after: int, *, limit: int = 1000
    ) -> list[JobEvent]:
        clause, params = _owner_sql(owner, "j.owner_id")
        async with _errors():
            rows = await self.db.fetchall(
                "SELECT e.* FROM job_events e JOIN jobs j ON j.job_id = e.job_id"
                f" WHERE e.job_id = ?{clause} AND e.event_id > ? ORDER BY e.event_id LIMIT ?",
                (job_id, *params, after, limit),
            )
            return [_event_from_row(r) for r in rows]

    async def get_oldest_event_id(self, owner: Owner, job_id: str) -> int | None:
        clause, params = _owner_sql(owner, "j.owner_id")
        async with _errors():
            row = await self.db.fetchone(
                "SELECT MIN(e.event_id) FROM job_events e JOIN jobs j ON j.job_id = e.job_id"
                f" WHERE e.job_id = ?{clause}",
                (job_id, *params),
            )
            return int(row[0]) if row is not None and row[0] is not None else None

    async def get_latest_event_id(self, job_id: str) -> int:
        async with _errors():
            row = await self.db.fetchone(
                "SELECT MAX(event_id) FROM job_events WHERE job_id = ?", (job_id,)
            )
            return int(row[0]) if row is not None and row[0] is not None else 0

    async def load_report(self, owner: Owner, job_id: str) -> ScanReport | None:
        """Rebuild the job's ScanReport from storage (validated by the same model as exports).

        One read snapshot: counters, results and skipped checks come from the same committed
        state even if the job is still being written."""
        clause, params = _owner_sql(owner)
        async with _errors(), self.db.snapshot() as conn:
            rows = list(
                await conn.execute_fetchall(
                    f"SELECT * FROM jobs WHERE job_id = ?{clause}", (job_id, *params)
                )
            )
            if not rows:
                return None
            record = _job_from_row(rows[0])
            results = await conn.execute_fetchall(
                "SELECT * FROM results WHERE job_id = ? ORDER BY seq", (job_id,)
            )
            skipped = await conn.execute_fetchall(
                "SELECT * FROM skipped_checks WHERE job_id = ? ORDER BY seq", (job_id,)
            )
            return ScanReport(
                job_id=record.job_id,
                state=record.state,
                created_at=record.created_at,
                started_at=record.started_at,
                finished_at=record.finished_at,
                exported_at=_now(),
                dataset_version=record.dataset_version,
                dataset_sha256=record.dataset_sha256,
                config=record.config,
                total=record.total,
                completed=record.completed,
                counts=record.counts,
                skipped_count=record.skipped_count,
                results=tuple(_result_from_row(r) for r in results),
                skipped=tuple(_skipped_from_row(r) for r in skipped),
            )

    # --- recovery, retention, statistics ---

    async def recover_interrupted(self, *, now: datetime | None = None) -> list[str]:
        """Mark every job left pending/running by a previous process as ``interrupted`` and add
        a terminal ``job_interrupted`` event. Partial results stay. Nothing is restarted."""
        now = now or _now()
        recovered: list[str] = []
        async with _errors(), self.db.transaction() as conn:
            rows = await conn.execute_fetchall(
                f"SELECT * FROM jobs WHERE state IN ({_marks(len(_ACTIVE))})", _ACTIVE
            )
            for row in rows:
                job = _job_from_row(row)
                event = JobEvent(
                    id=job.last_event_id + EVENT_ID_RESERVE,
                    job_id=job.job_id,
                    type=EventType.JOB_INTERRUPTED,
                    timestamp=now,
                    data={
                        "state": JobState.INTERRUPTED.value,
                        "total": job.total,
                        "completed": job.completed,
                        "skipped": job.skipped_count,
                        "counts": {v.value: n for v, n in job.counts.items()},
                        "cancel_requested": job.cancel_requested,
                        "reason": "the server stopped before this job finished; "
                        "results saved so far are kept and the job was not restarted",
                    },
                )
                await self._apply_update(
                    conn,
                    job.job_id,
                    JobUpdate(
                        state=JobState.INTERRUPTED,
                        started_at=job.started_at,
                        finished_at=now,
                        cancel_requested=job.cancel_requested,
                    ),
                )
                await self._insert_events(conn, [self._event_params(job.job_id, event)])
                await self._refresh_counters(conn, job.job_id)
                recovered.append(job.job_id)
        return recovered

    async def delete_expired_jobs(
        self,
        limits: StorageLimits,
        *,
        now: datetime | None = None,
        exclude: Iterable[str] = (),
    ) -> CleanupResult:
        """Apply the retention policy (see ``storage.retention``) in one transaction."""
        now = now or _now()
        excluded = sorted(set(exclude))
        cutoff = _ts(now - timedelta(seconds=limits.retention_seconds))
        terminal = f"state IN ({_marks(len(_TERMINAL))})"
        not_excluded = f" AND job_id NOT IN ({_marks(len(excluded))})" if excluded else ""
        base = (*_TERMINAL, *excluded)
        async with _errors(), self.db.transaction() as conn:
            victims: set[str] = {
                r[0]
                for r in await conn.execute_fetchall(
                    f"SELECT job_id FROM jobs WHERE {terminal}{not_excluded} AND finished_at < ?",
                    (*base, cutoff),
                )
            }
            victims.update(
                r[0]
                for r in await conn.execute_fetchall(
                    "SELECT job_id FROM (SELECT job_id, ROW_NUMBER() OVER (PARTITION BY owner_id"
                    f" ORDER BY finished_at DESC, job_id) AS rn FROM jobs WHERE {terminal}"
                    f"{not_excluded}) WHERE rn > ?",
                    (*base, limits.max_jobs_per_owner),
                )
            )
            total_row = list(await conn.execute_fetchall("SELECT COUNT(*) FROM results"))
            total = int(total_row[0][0])
            finished = await conn.execute_fetchall(
                f"SELECT job_id, result_count FROM jobs WHERE {terminal}{not_excluded}"
                " ORDER BY finished_at, job_id",
                base,
            )
            total -= sum(int(r[1]) for r in finished if r[0] in victims)
            for job_id, count in ((r[0], int(r[1])) for r in finished):
                if total <= limits.max_total_results:
                    break
                if job_id not in victims:
                    victims.add(job_id)
                    total -= count

            result = {"jobs": 0, "results": 0, "skipped": 0, "events": 0}
            ordered = sorted(victims)
            for i in range(0, len(ordered), _CHUNK):
                chunk = ordered[i : i + _CHUNK]
                marks = _marks(len(chunk))
                for key, table in (
                    ("results", "results"),
                    ("skipped", "skipped_checks"),
                    ("events", "job_events"),
                ):
                    rows = list(
                        await conn.execute_fetchall(
                            f"SELECT COUNT(*) FROM {table} WHERE job_id IN ({marks})", chunk
                        )
                    )
                    result[key] += int(rows[0][0])
                cursor = await conn.execute(f"DELETE FROM jobs WHERE job_id IN ({marks})", chunk)
                result["jobs"] += cursor.rowcount
            cursor = await conn.execute(
                "DELETE FROM job_events WHERE (job_id, event_id) IN (SELECT job_id, event_id FROM"
                " (SELECT job_id, event_id, ROW_NUMBER() OVER (PARTITION BY job_id ORDER BY"
                " event_id DESC) AS rn FROM job_events) WHERE rn > ?)",
                (limits.max_events_per_job,),
            )
            result["events"] += cursor.rowcount
        return CleanupResult(
            jobs_deleted=result["jobs"],
            results_deleted=result["results"],
            skipped_deleted=result["skipped"],
            events_deleted=result["events"],
        )

    async def get_database_statistics(self) -> DatabaseStatistics:
        async with _errors():

            async def scalar(sql: str) -> int:
                row = await self.db.fetchone(sql)
                return int(row[0]) if row is not None and row[0] is not None else 0

            page_size = await scalar("PRAGMA page_size")
            states = {
                r["state"]: int(r["n"])
                for r in await self.db.fetchall(
                    "SELECT state, COUNT(*) AS n FROM jobs GROUP BY state ORDER BY state"
                )
            }
            wal = Path(f"{self.db.path}-wal")
            wal_bytes = await asyncio.to_thread(lambda: wal.stat().st_size if wal.exists() else 0)
            return DatabaseStatistics(
                path=str(self.db.path),
                schema_version=await scalar("PRAGMA user_version"),
                sqlite_version=sqlite3.sqlite_version,
                size_bytes=await scalar("PRAGMA page_count") * page_size,
                free_bytes=await scalar("PRAGMA freelist_count") * page_size,
                wal_bytes=wal_bytes,
                jobs=sum(states.values()),
                jobs_by_state=states,
                results=await scalar("SELECT COUNT(*) FROM results"),
                skipped_checks=await scalar("SELECT COUNT(*) FROM skipped_checks"),
                events=await scalar("SELECT COUNT(*) FROM job_events"),
                dataset_versions=await scalar("SELECT COUNT(*) FROM dataset_versions"),
                site_identities=await scalar("SELECT COUNT(*) FROM site_identities"),
            )

    async def vacuum(self) -> None:
        async with _errors():
            await self.db.vacuum()

    # --- internals ---

    async def _require_active(self, conn: aiosqlite.Connection, job_id: str) -> None:
        rows = list(
            await conn.execute_fetchall("SELECT state FROM jobs WHERE job_id = ?", (job_id,))
        )
        if not rows or rows[0][0] not in _ACTIVE:
            raise JobNotActiveError("job is missing or already finished")

    async def _apply_update(
        self, conn: aiosqlite.Connection, job_id: str, update: JobUpdate
    ) -> None:
        await conn.execute(
            "UPDATE jobs SET state = ?, started_at = COALESCE(?, started_at), finished_at = ?,"
            " cancel_requested = ?, failure = ?, updated_at = ? WHERE job_id = ?",
            (
                update.state.value,
                _ts(update.started_at),
                _ts(update.finished_at),
                int(update.cancel_requested),
                update.failure,
                _ts(_now()),
                job_id,
            ),
        )

    async def _refresh_counters(self, conn: aiosqlite.Connection, job_id: str) -> None:
        """Counters are recomputed from the stored rows, so they can't drift from them."""
        await conn.execute(
            "UPDATE jobs SET"
            " result_count = (SELECT COUNT(*) FROM results WHERE job_id = :id),"
            " skipped_count = (SELECT COUNT(*) FROM skipped_checks WHERE job_id = :id),"
            " error_count = (SELECT COUNT(*) FROM results"
            "   WHERE job_id = :id AND verdict = 'error'),"
            " counts_json = (SELECT COALESCE(json_group_object(verdict, n), '{}') FROM"
            "   (SELECT verdict, COUNT(*) AS n FROM results WHERE job_id = :id GROUP BY verdict)),"
            " last_event_id = MAX(last_event_id,"
            "   COALESCE((SELECT MAX(event_id) FROM job_events WHERE job_id = :id), 0)),"
            " updated_at = :now"
            " WHERE job_id = :id",
            {"id": job_id, "now": _ts(_now())},
        )

    async def _insert_events(
        self, conn: aiosqlite.Connection, params: list[tuple[Any, ...]]
    ) -> None:
        if params:
            await conn.executemany(
                "INSERT INTO job_events (job_id, event_id, event_type, timestamp, payload_json)"
                " VALUES (?, ?, ?, ?, ?)",
                params,
            )

    @staticmethod
    def _event_params(job_id: str, event: JobEvent) -> tuple[Any, ...]:
        if event.job_id != job_id or event.type is EventType.HEARTBEAT:
            raise ValueError("events must belong to the job; heartbeats are never stored")
        return (
            job_id,
            event.id,
            event.type.value,
            _ts(event.timestamp),
            _dumps(event.data, MAX_EVENT_JSON, "event payload"),
        )

    @staticmethod
    def _result_params(job_id: str, seq: int, row: ResultRow) -> tuple[Any, ...]:
        evidence = _dumps(
            [e.model_dump(mode="json") for e in row.evidence], MAX_EVIDENCE_JSON, "evidence"
        )
        return (
            job_id,
            seq,
            row.username,
            row.site_id,
            row.site,
            row.category.value,
            row.verdict.value,
            row.confidence,
            row.confidence_level,
            row.reason,
            evidence,
            row.http_status,
            row.url,
            row.attempts,
            row.error_kind,
            _ts(row.started_at),
            _ts(row.finished_at),
            None
            if row.explanation is None
            else _dumps(row.explanation.model_dump(mode="json"), 4096, "explanation"),
        )

    @staticmethod
    def _skipped_params(job_id: str, seq: int, row: SkippedRow) -> tuple[Any, ...]:
        return (
            job_id,
            seq,
            row.username,
            row.site_id,
            row.site,
            row.category.value,
            row.reason,
            _ts(_now()),
        )


_INSERT_RESULT = (
    "INSERT INTO results (job_id, seq, username, site_id, site_name, category, verdict,"
    " confidence, confidence_level, reason, evidence_json, http_status, url, attempts,"
    " error_kind, started_at, checked_at, explanation_json)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_SKIPPED = (
    "INSERT INTO skipped_checks (job_id, seq, username, site_id, site_name, category, reason,"
    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
