"""Scan configuration (validated before any network work) and the job context."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from username_intel.engine.builder import normalize_username
from username_intel.models import Category
from username_intel.scan.results import JobProgress, JobState, ResultAggregator

MAX_USERNAMES = 10  # same cap as whatsmyname.app (blueprint section 8)
MAX_CONCURRENCY = 64


def _normalize_all(names: tuple[str, ...]) -> tuple[str, ...]:
    # UsernameError is a ValueError, so pydantic reports it as a validation error
    return tuple(dict.fromkeys(normalize_username(n) for n in names))


class ScanConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    usernames: Annotated[
        tuple[str, ...],
        Field(min_length=1, max_length=MAX_USERNAMES),
        AfterValidator(_normalize_all),
    ]
    """1-10 usernames; normalized (NFC, trimmed) and de-duplicated, order kept."""
    categories: frozenset[Category] | None = None
    """None = every category except NSFW (unless include_nsfw)."""
    include_nsfw: bool = False
    with_control: bool = False
    """Also fetch a random username per site to catch catch-all responses (2x requests)."""
    concurrency: int = Field(default=16, ge=1, le=MAX_CONCURRENCY)
    """Checks this job runs at once. Network limits are still enforced by the shared scheduler."""


class ScanConfigError(ValueError):
    """The scan can't start (e.g. no site matches the selection). No task was created."""


def utcnow() -> datetime:
    return datetime.now(UTC)


class ScanJob:
    """One scan: identity, timestamps, state, dataset version, config, results, cancellation."""

    def __init__(
        self, config: ScanConfig, *, total: int, dataset_sha256: str, dataset_version: str
    ) -> None:
        self.id = uuid.uuid4().hex
        self.config = config
        self.total = total
        self.dataset_sha256 = dataset_sha256
        self.dataset_version = dataset_version
        self.created_at = utcnow()
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.state = JobState.PENDING
        self.error: str | None = None
        self.results = ResultAggregator()
        self.cancel_requested = False
        self._task: asyncio.Task[None] | None = None

    def progress(self) -> JobProgress:
        return JobProgress(
            job_id=self.id,
            state=self.state,
            total=self.total,
            completed=self.results.completed,
            skipped=len(self.results.skipped),
            counts=self.results.counts(),
            cancel_requested=self.cancel_requested,
        )

    @property
    def done(self) -> bool:
        return self.state in (JobState.COMPLETED, JobState.CANCELLED, JobState.FAILED)

    def attach(self, task: "asyncio.Task[None]") -> None:
        self._task = task
        task.add_done_callback(self._on_done)

    def _on_done(self, task: "asyncio.Task[None]") -> None:
        if task.cancelled() and not self.done:  # cancelled before it ever started running
            self.state = JobState.CANCELLED
            self.finished_at = utcnow()

    def cancel(self) -> None:
        """Request cancellation; in-flight checks are cancelled, results so far are kept."""
        self.cancel_requested = True
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def wait(self) -> None:
        """Wait for the job to finish (normally or by ``cancel()``).

        Cancelling the *waiter* cancels the job too, and re-raises CancelledError."""
        if self._task is None:
            return
        try:
            await self._task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # the waiter itself is being cancelled
