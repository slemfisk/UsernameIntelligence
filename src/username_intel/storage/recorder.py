"""Persist one live job in batches.

- Results and skipped checks are taken from the job's append-only aggregator, so nothing is
  copied per check; events are buffered as they are published.
- A background loop flushes every ``flush_interval_seconds``, or sooner when
  ``flush_batch_size`` results or ``EVENT_FLUSH_THRESHOLD`` events are pending. One flush is
  one transaction (results + skipped + events + counters + non-terminal state).
- ``finish()`` stops the loop and commits the remaining rows *with* the terminal state and the
  terminal event in a single transaction, retrying a few times.
- A periodic flush never writes a terminal state, so the database can't show a job finished
  without its terminal event.
"""

import asyncio
import logging
from contextlib import suppress

from username_intel.scan.events import JobEvent
from username_intel.scan.export import result_row, skipped_row
from username_intel.scan.job import ScanJob
from username_intel.scan.results import JobState
from username_intel.storage.errors import StorageError
from username_intel.storage.models import ACTIVE_STATES, JobUpdate
from username_intel.storage.repository import Repository
from username_intel.storage.retention import StorageLimits

log = logging.getLogger("username_intel.storage")
EVENT_FLUSH_THRESHOLD = 50  # far below repository.EVENT_ID_RESERVE


class JobRecorder:
    def __init__(self, repo: Repository, job: ScanJob, limits: StorageLimits) -> None:
        self._repo = repo
        self._job = job
        self._limits = limits
        self._events: list[JobEvent] = []
        self._results_done = 0
        self._skipped_done = 0
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self.flushes = 0

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name=f"recorder-{self._job.id}")

    def add_event(self, event: JobEvent) -> None:
        self._events.append(event)
        if len(self._events) >= EVENT_FLUSH_THRESHOLD:
            self._wake.set()

    def notify(self) -> None:
        """Called on progress; wakes the loop early when a full batch is waiting."""
        pending = self._job.results.completed - self._results_done - self._skipped_done
        if pending >= self._limits.flush_batch_size:
            self._wake.set()

    @property
    def pending(self) -> int:
        done = self._results_done + self._skipped_done
        return self._job.results.completed - done + len(self._events)

    async def _loop(self) -> None:
        first = True  # flush at once, so the stored state leaves "pending" promptly
        while not self._stopping:
            if not first:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self._limits.flush_interval_seconds)
            first = False
            self._wake.clear()
            if self._stopping:
                break
            try:
                await self.flush()
            except Exception as e:  # keep the job running; the next flush retries everything
                log.warning("flush failed for job %s: %s", self._job.id, type(e).__name__)

    def _progress_update(self) -> JobUpdate:
        job = self._job
        state = job.state if job.state in (JobState.PENDING, JobState.RUNNING) else JobState.RUNNING
        return JobUpdate(
            state=state, started_at=job.started_at, cancel_requested=job.cancel_requested
        )

    async def flush(
        self, terminal: JobUpdate | None = None, terminal_event: JobEvent | None = None
    ) -> None:
        async with self._lock:
            job = self._job
            records = job.results.records[self._results_done :]
            skipped = job.results.skipped[self._skipped_done :]
            buffered = len(self._events)
            events = self._events[:buffered] + ([terminal_event] if terminal_event else [])
            if not (records or skipped or events or terminal) and self.flushes:
                return  # nothing new since the last flush
            await self._repo.flush_job(
                job.id,
                results=[(self._results_done + i, result_row(r)) for i, r in enumerate(records)],
                skipped=[(self._skipped_done + i, skipped_row(s)) for i, s in enumerate(skipped)],
                events=events,
                update=terminal or self._progress_update(),
                max_events=self._limits.max_events_per_job,
            )
            self._results_done += len(records)
            self._skipped_done += len(skipped)
            del self._events[:buffered]  # events published during the await stay queued
            self.flushes += 1

    async def stop(self) -> None:
        """Stop the loop *gracefully*: a flush already in progress is allowed to finish.

        Cancelling it instead could interrupt the coroutine after SQLite had already committed
        (aiosqlite runs the COMMIT on its own thread), leaving our position behind the database
        and making the next write collide with rows that already exist."""
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            # shield: if *our caller* is cancelled, the loop still finishes its flush cleanly
            with suppress(asyncio.CancelledError):
                await asyncio.shield(self._task)
            self._task = None

    async def _reconcile(self, terminal_event: JobEvent) -> bool:
        """Re-align with what is actually stored (results/skips are written in seq order, one
        transaction per flush, so stored counts are exactly the rows already flushed).

        Returns True if the terminal state itself is already durable (a commit that succeeded
        although its caller saw an error)."""
        record = await self._repo.get_job(self._job.id)
        if record is None:
            return False
        if record.state not in ACTIVE_STATES and record.last_event_id >= terminal_event.id:
            return True
        self._results_done = record.result_count
        self._skipped_done = record.skipped_count
        self._events = [e for e in self._events if e.id > record.last_event_id]
        return False

    async def finish(self, update: JobUpdate, event: JobEvent, *, attempts: int = 3) -> bool:
        """Commit the terminal state; True if it is durable."""
        await self.stop()
        for attempt in range(attempts):
            try:
                await self.flush(update, event)
                return True
            except StorageError as e:
                log.error(
                    "could not save the final state of job %s (attempt %d): %s",
                    self._job.id,
                    attempt + 1,
                    type(e).__name__,
                )
                await asyncio.sleep(0.05 * 2**attempt)
                with suppress(StorageError):
                    if await self._reconcile(event):
                        return True
        return False
