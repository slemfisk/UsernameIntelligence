"""API-facing job lifecycle on top of ``ScanRunner`` (which still does all scan execution),
persisted through ``storage.Repository``.

Lifecycle of a job:
1. Limits are checked and a slot is *reserved* synchronously (no ``await`` in between), so
   concurrent requests can't race past a limit while the job is being persisted.
2. The job row and its ``job_started`` event are committed; only then is the scan launched.
3. While it runs, a ``JobRecorder`` flushes new results, skipped checks, events and counters in
   batches (one transaction per flush, never per check or per progress update).
4. When it ends, the remaining rows, the terminal state and the terminal event are committed in
   one transaction; only *after* that commit is the terminal event shown to SSE readers. If the
   commit keeps failing, the event says ``"persisted": false`` and the job stays in memory.

Reads: jobs running in (or recently finished in) this process are served from memory; all
others come from the database. Unknown, malformed and other owners' IDs raise the same
``JobNotFoundError``; the repository applies the owner filter in SQL.
"""

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from username_intel.api.config import Limits
from username_intel.api.schemas import JobCreate
from username_intel.engine.common import Verdict
from username_intel.logs import audit
from username_intel.models import Category
from username_intel.scan.events import EventLog, EventType, JobEvent
from username_intel.scan.export import (
    ReportConfig,
    ResultRow,
    build_report,
    report_config,
    result_row,
    to_csv,
    to_json,
)
from username_intel.scan.job import ScanConfig, ScanJob, utcnow
from username_intel.scan.results import JobProgress, JobState
from username_intel.scan.runner import ScanRunner
from username_intel.storage.errors import DiskFullError, StorageError
from username_intel.storage.migrations import LATEST_VERSION
from username_intel.storage.models import CleanupResult, JobRecord, JobUpdate
from username_intel.storage.recorder import JobRecorder
from username_intel.storage.repository import Repository
from username_intel.storage.retention import StorageLimits, run_periodically

log = logging.getLogger("username_intel.api")
_JOB_ID = re.compile(r"[0-9a-f]{32}")
_TERMINAL = {
    JobState.COMPLETED: EventType.JOB_COMPLETED,
    JobState.CANCELLED: EventType.JOB_CANCELLED,
    JobState.FAILED: EventType.JOB_FAILED,
    JobState.INTERRUPTED: EventType.JOB_INTERRUPTED,
}


class JobNotFoundError(Exception):
    """Unknown, malformed, evicted, or owned by someone else (deliberately indistinguishable)."""


class LimitError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class ServiceUnavailableError(Exception):
    pass


class StorageUnavailableError(Exception):
    """A storage operation failed; callers get a generic error, details are logged by type."""


@dataclass
class ManagedJob:
    job: ScanJob
    owner: str
    events: EventLog
    recorder: JobRecorder
    finished_monotonic: float | None = None
    last_progress: float | None = None
    persisted: bool | None = None
    """None while running; then whether the terminal state was committed."""
    watcher: "asyncio.Task[None] | None" = field(default=None, repr=False)


@dataclass(frozen=True)
class JobView:
    """A job's API-visible state, from memory (live) or from the database."""

    id: str
    owner: str
    state: JobState
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool
    failure: str | None
    dataset_version: str
    dataset_sha256: str
    config: ReportConfig
    total: int
    completed: int
    skipped: int
    counts: dict[Verdict, int]
    live: ManagedJob | None = None


def progress_payload(p: JobProgress) -> dict[str, Any]:
    return {
        "state": p.state.value,
        "total": p.total,
        "completed": p.completed,
        "skipped": p.skipped,
        "counts": {v.value: n for v, n in p.counts.items()},
        "cancel_requested": p.cancel_requested,
    }


def _record_payload(r: JobRecord) -> dict[str, Any]:
    return {
        "state": r.state.value,
        "total": r.total,
        "completed": r.completed,
        "skipped": r.skipped_count,
        "counts": {v.value: n for v, n in r.counts.items()},
        "cancel_requested": r.cancel_requested,
    }


def _live_view(m: ManagedJob) -> JobView:
    job, p = m.job, m.job.progress()
    return JobView(
        id=job.id,
        owner=m.owner,
        state=job.state,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        cancel_requested=job.cancel_requested,
        failure="internal error" if job.state is JobState.FAILED else None,
        dataset_version=job.dataset_version,
        dataset_sha256=job.dataset_sha256,
        config=report_config(job.config),
        total=p.total,
        completed=p.completed,
        skipped=p.skipped,
        counts=dict(p.counts),
        live=m,
    )


def _stored_view(r: JobRecord) -> JobView:
    return JobView(
        id=r.job_id,
        owner=r.owner_id,
        state=r.state,
        created_at=r.created_at,
        started_at=r.started_at,
        finished_at=r.finished_at,
        cancel_requested=r.cancel_requested,
        failure="internal error" if r.state is JobState.FAILED else None,
        dataset_version=r.dataset_version,
        dataset_sha256=r.dataset_sha256,
        config=r.config,
        total=r.total,
        completed=r.completed,
        skipped=r.skipped_count,
        counts=dict(r.counts),
    )


class JobService:
    def __init__(
        self,
        runner: ScanRunner,
        limits: Limits,
        repo: Repository,
        storage: StorageLimits,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.runner = runner
        self.limits = limits
        self.repo = repo
        self.storage = storage
        self._clock = clock
        self._jobs: dict[str, ManagedJob] = {}
        self._reserved: Counter[str] = Counter()
        self._sse: Counter[str] = Counter()
        self._maintenance: asyncio.Task[None] | None = None
        self.storage_full = False
        self.accepting = True

    # --- creation ------------------------------------------------------------------------

    def active_count(self, owner: str | None = None) -> int:
        running = sum(
            1 for m in self._jobs.values() if not m.job.done and (owner is None or m.owner == owner)
        )
        reserved = self._reserved[owner] if owner is not None else self._reserved.total()
        return running + reserved

    async def create(self, owner: str, request: JobCreate) -> JobView:
        """Raises ServiceUnavailableError, LimitError, ValidationError, ScanConfigError or
        StorageUnavailableError, all before the scan task exists."""
        if not self.accepting:
            raise ServiceUnavailableError
        lim = self.limits
        if len(request.usernames) > lim.max_usernames_per_job:
            raise LimitError(
                422, "too_many_usernames", f"at most {lim.max_usernames_per_job} usernames per job"
            )
        concurrency = request.concurrency or lim.max_concurrency_per_job
        if concurrency > lim.max_concurrency_per_job:
            raise LimitError(
                422,
                "concurrency_too_high",
                f"concurrency is limited to {lim.max_concurrency_per_job}",
            )
        if self.storage_full:
            raise LimitError(507, "storage_full", "storage limit reached; try again later")
        self._evict()
        if self.active_count(owner) >= lim.max_active_jobs_per_owner:
            raise LimitError(429, "too_many_active_jobs", "too many active jobs for this caller")
        if self.active_count() >= lim.max_active_jobs_global:
            raise LimitError(429, "server_busy", "too many active jobs on this server")

        config = ScanConfig(  # all scan business rules live here
            usernames=tuple(request.usernames),
            categories=frozenset(request.categories) if request.categories else None,
            include_nsfw=request.include_nsfw,
            with_control=request.with_control,
            concurrency=concurrency,
        )
        prepared = self.runner.prepare(config)  # ScanConfigError; no task yet
        job = prepared.job
        events = EventLog(job.id, lim.event_history)
        started = events.make(EventType.JOB_STARTED, progress_payload(job.progress()))
        self._reserved[owner] += 1  # counted as active from here on
        try:
            await self.repo.create_job(self._record(job, owner), [started])
        except DiskFullError:
            self._unreserve(owner)
            self.storage_full = True  # until maintenance sees space again
            log.error("could not save new job: the database or disk is full")
            raise LimitError(
                507, "storage_full", "storage limit reached; try again later"
            ) from None
        except StorageError as e:
            self._unreserve(owner)
            log.error("could not save new job: %s", type(e).__name__)
            raise StorageUnavailableError from None
        except BaseException:
            self._unreserve(owner)
            raise
        if not self.accepting:  # shutdown began while the row was being written
            self._unreserve(owner)
            await self._abandon(job, started)
            raise ServiceUnavailableError

        events.append(started)
        managed = ManagedJob(job, owner, events, JobRecorder(self.repo, job, self.storage))
        self._jobs[job.id] = managed
        self._unreserve(owner)  # no await since the job became visible: still race-free
        self.runner.launch(prepared, on_progress=lambda p: self._on_progress(managed, p))
        managed.recorder.start()
        managed.watcher = asyncio.create_task(self._watch(managed), name=f"api-watch-{job.id}")
        audit("job.created", job_id=job.id, owner=owner, checks=job.total)  # never usernames
        return _live_view(managed)

    def _record(self, job: ScanJob, owner: str) -> JobRecord:
        return JobRecord(
            job_id=job.id,
            owner_id=owner,
            state=JobState.PENDING,
            created_at=job.created_at,
            started_at=None,
            finished_at=None,
            updated_at=job.created_at,
            dataset_sha256=job.dataset_sha256,
            dataset_version=job.dataset_version,
            config=report_config(job.config),
            total=job.total,
            schema_version=LATEST_VERSION,
        )

    def _unreserve(self, owner: str) -> None:
        self._reserved[owner] -= 1
        if self._reserved[owner] <= 0:
            del self._reserved[owner]

    async def _abandon(self, job: ScanJob, started: JobEvent) -> None:
        """A persisted job that will never run: record it as cancelled."""
        data = progress_payload(job.progress()) | {"state": JobState.CANCELLED.value}
        event = JobEvent(
            id=started.id + 1,
            job_id=job.id,
            type=EventType.JOB_CANCELLED,
            timestamp=utcnow(),
            data=data,
        )
        try:
            await self.repo.flush_job(
                job.id,
                events=[event],
                update=JobUpdate(state=JobState.CANCELLED, finished_at=utcnow()),
            )
        except StorageError as e:  # recovery will mark it interrupted on the next start
            log.error("could not cancel unstarted job %s: %s", job.id, type(e).__name__)

    def _on_progress(self, managed: ManagedJob, progress: JobProgress) -> None:
        managed.recorder.notify()
        now = self._clock()
        last = managed.last_progress
        final = progress.state in _TERMINAL or progress.completed == progress.total
        if final or last is None or now - last >= self.limits.progress_event_interval:
            managed.last_progress = now
            if not managed.events.closed:
                managed.recorder.add_event(
                    managed.events.publish(EventType.PROGRESS, progress_payload(progress))
                )

    async def _watch(self, managed: ManagedJob) -> None:
        job = managed.job
        try:
            await job.wait()
        finally:
            managed.finished_monotonic = self._clock()
            state = job.state
            data = progress_payload(job.progress())
            if state is JobState.FAILED:
                data["failure"] = "internal error"
            event = managed.events.make(_TERMINAL.get(state, EventType.JOB_CANCELLED), data)
            update = JobUpdate(
                state=state if state in _TERMINAL else JobState.CANCELLED,
                started_at=job.started_at,
                finished_at=job.finished_at or utcnow(),
                cancel_requested=job.cancel_requested,
                failure=data.get("failure"),
            )
            managed.persisted = await managed.recorder.finish(update, event)
            if not managed.persisted:  # never silent: readers and logs both see it
                event = event.model_copy(update={"data": {**data, "persisted": False}})
                log.error("job %s ended %s but its final state is not saved", job.id, state)
            if not managed.events.closed:
                managed.events.append(event)
            audit(
                "job.finished",
                job_id=job.id,
                owner=managed.owner,
                state=state.value,
                persisted=managed.persisted,
            )

    # --- lookup and control ---------------------------------------------------------------------

    def live(self, owner: str, job_id: str) -> ManagedJob:
        """The in-memory job (running or recently finished in this process)."""
        managed = self._jobs.get(job_id) if _JOB_ID.fullmatch(job_id) else None
        if managed is None or managed.owner != owner:
            raise JobNotFoundError
        return managed

    async def _stored(self, owner: str, job_id: str) -> JobRecord:
        if not _JOB_ID.fullmatch(job_id):
            raise JobNotFoundError
        try:
            record = await self.repo.get_job_for_owner(owner, job_id)
        except StorageError as e:
            log.error("job lookup failed: %s", type(e).__name__)
            raise StorageUnavailableError from None
        if record is None:
            raise JobNotFoundError
        return record

    async def get(self, owner: str, job_id: str) -> JobView:
        try:
            return _live_view(self.live(owner, job_id))
        except JobNotFoundError:
            return _stored_view(await self._stored(owner, job_id))

    async def list_jobs(
        self, owner: str, *, offset: int, limit: int, state: Sequence[JobState] | None = None
    ) -> tuple[list[JobView], int]:
        try:
            records, total = await self.repo.list_jobs_for_owner(
                owner, limit=limit, offset=offset, state=state
            )
        except StorageError as e:
            log.error("job listing failed: %s", type(e).__name__)
            raise StorageUnavailableError from None
        views = []
        for r in records:
            live = self._jobs.get(r.job_id)
            views.append(
                _live_view(live) if live is not None and live.owner == owner else _stored_view(r)
            )
        return views, total

    async def cancel(self, owner: str, job_id: str) -> JobView:
        """Idempotent: cancelling a finished or already-cancelled job changes nothing."""
        view = await self.get(owner, job_id)
        if view.live is not None and not view.live.job.done:
            view.live.job.cancel()
            audit("job.cancel_requested", job_id=job_id, owner=owner)
            return _live_view(view.live)
        return view

    async def results(
        self,
        owner: str,
        job_id: str,
        *,
        offset: int,
        limit: int,
        verdict: Verdict | None,
        username: str | None = None,
        site_id: str | None = None,
        category: Category | None = None,
    ) -> tuple[JobView, list[ResultRow], int]:
        """Exact-match filters, combined with AND (same semantics for live and stored jobs)."""
        view = await self.get(owner, job_id)
        if view.live is not None:
            records = tuple(
                r
                for r in view.live.job.results.records
                if (verdict is None or r.result.verdict is verdict)
                and (username is None or r.result.username == username)
                and (site_id is None or r.site_id == site_id)
                and (category is None or r.category is category)
            )
            return view, [result_row(r) for r in records[offset : offset + limit]], len(records)
        try:
            items, total = await self.repo.list_results(
                owner,
                job_id,
                offset=offset,
                limit=limit,
                verdict=verdict,
                username=username,
                site_id=site_id,
                category=category,
            )
        except StorageError as e:
            log.error("result listing failed: %s", type(e).__name__)
            raise StorageUnavailableError from None
        return view, items, total

    async def export(self, owner: str, job_id: str, fmt: str) -> tuple[JobView, bytes]:
        view = await self.get(owner, job_id)
        if view.live is not None:
            report = build_report(view.live.job)
        else:
            try:
                stored = await self.repo.load_report(owner, job_id)
            except StorageError as e:
                log.error("report load failed: %s", type(e).__name__)
                raise StorageUnavailableError from None
            if stored is None:
                raise JobNotFoundError
            report = stored
        # CSV gets a BOM so Excel on Windows detects UTF-8 (formula injection is handled in to_csv)
        data = to_csv(report).encode("utf-8-sig") if fmt == "csv" else to_json(report).encode()
        if len(data) > self.limits.max_export_bytes:
            raise LimitError(413, "export_too_large", "export exceeds the configured size limit")
        return view, data

    async def event_source(
        self, owner: str, job_id: str, cursor: int
    ) -> tuple[EventLog, list[JobEvent], Callable[[], dict[str, Any]]]:
        """The log to stream, older events to replay first (from storage), and a snapshot."""
        view = await self.get(owner, job_id)
        live = view.live
        try:
            if live is not None:
                log_, prelude = live.events, []
                oldest = live.events.oldest_id
                if oldest is not None and cursor < oldest - 1:  # memory history is too short
                    stored = await self.repo.get_events_after(
                        owner, job_id, cursor, limit=self.storage.max_events_per_job
                    )
                    prelude = [e for e in stored if e.id < oldest]
                return log_, prelude, lambda: progress_payload(live.job.progress())
            record = await self._stored(owner, job_id)
            events = await self.repo.get_events_after(
                owner, job_id, cursor, limit=self.storage.max_events_per_job
            )
            floor = await self.repo.get_oldest_event_id(owner, job_id)
        except StorageError as e:
            log.error("event replay failed: %s", type(e).__name__)
            raise StorageUnavailableError from None
        stored_log = EventLog.from_history(
            job_id,
            events,
            last_id=record.last_event_id,
            oldest_retained=floor,
            maxlen=max(len(events), 1),
        )
        payload = _record_payload(record)
        return stored_log, [], lambda: payload

    # --- SSE connection accounting -------------------------------------------------------------

    def sse_available(self, owner: str) -> bool:
        return self._sse[owner] < self.limits.max_sse_per_owner

    def sse_acquire(self, owner: str) -> bool:
        if not self.sse_available(owner):
            return False
        self._sse[owner] += 1
        return True

    def sse_release(self, owner: str) -> None:
        self._sse[owner] -= 1
        if self._sse[owner] <= 0:
            del self._sse[owner]

    def sse_count(self, owner: str) -> int:
        return self._sse[owner]

    def sse_total(self) -> int:
        return self._sse.total()

    # --- retention, maintenance, shutdown --------------------------------------------------------

    def _evict(self) -> None:
        """Bound memory; evicted jobs stay available from the database."""
        now = self._clock()
        finished = [
            m for m in self._jobs.values() if m.finished_monotonic is not None and m.persisted
        ]
        expired = {
            m.job.id
            for m in finished
            if now - (m.finished_monotonic or now) >= self.limits.retained_job_seconds
        }
        per_owner: dict[str, list[ManagedJob]] = {}
        for m in finished:
            if m.job.id not in expired:
                per_owner.setdefault(m.owner, []).append(m)
        for jobs in per_owner.values():
            jobs.sort(key=lambda m: m.finished_monotonic or 0.0)
            overflow = len(jobs) - self.limits.max_retained_jobs_per_owner
            expired.update(m.job.id for m in jobs[: max(0, overflow)])
        for job_id in expired:
            del self._jobs[job_id]

    def retained(self) -> int:
        return len(self._jobs)

    async def run_maintenance(self) -> CleanupResult:
        """Apply storage retention (never to jobs live in this process) and refresh limits."""
        busy = {job_id for job_id, m in self._jobs.items() if m.persisted is None}
        result = await self.repo.delete_expired_jobs(self.storage, exclude=busy)
        stats = await self.repo.get_database_statistics()
        self.storage_full = stats.size_bytes + stats.wal_bytes > self.storage.max_database_bytes
        if self.storage_full:
            log.warning("database is above max_database_bytes: new jobs are refused")
        return result

    def start_maintenance(self) -> None:
        self._maintenance = asyncio.create_task(
            run_periodically(
                self.storage.cleanup_interval_seconds, self.run_maintenance, name="storage cleanup"
            ),
            name="api-storage-maintenance",
        )

    async def shutdown(self) -> None:
        self.accepting = False
        if self._maintenance is not None:
            self._maintenance.cancel()
            await asyncio.gather(self._maintenance, return_exceptions=True)
            self._maintenance = None
        managed = list(self._jobs.values())
        for m in managed:
            if not m.job.done:
                m.job.cancel()
        watchers = [m.watcher for m in managed if m.watcher is not None and not m.watcher.done()]
        if watchers:
            _, pending = await asyncio.wait(watchers, timeout=self.limits.shutdown_grace_seconds)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        for m in managed:
            await m.recorder.stop()
            m.events.close()  # wake every SSE reader so its stream ends
