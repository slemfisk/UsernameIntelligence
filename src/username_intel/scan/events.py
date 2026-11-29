"""Job events and the bounded per-job event log (framework-neutral; used by API and storage).

- Event IDs are monotonic per job. ``make()`` reserves the next ID without publishing, so a
  terminal event can be committed to the database *before* SSE readers see it.
- One bounded ``EventLog`` per job; every reader keeps its own integer cursor (no per-client
  queues). Readers wait on an ``asyncio.Event`` that is replaced on every append, so a wakeup
  can't be missed between "read" and "wait".
"""

import asyncio
from collections import deque
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from username_intel.scan.job import utcnow


class EventType(StrEnum):
    JOB_STARTED = "job_started"
    PROGRESS = "progress"
    JOB_COMPLETED = "job_completed"
    JOB_FAILED = "job_failed"
    JOB_CANCELLED = "job_cancelled"
    JOB_INTERRUPTED = "job_interrupted"
    """Terminal: the process stopped before the job finished (set by startup recovery)."""
    HEARTBEAT = "heartbeat"


TERMINAL_EVENTS = frozenset(
    {
        EventType.JOB_COMPLETED,
        EventType.JOB_FAILED,
        EventType.JOB_CANCELLED,
        EventType.JOB_INTERRUPTED,
    }
)


class JobEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    """Monotonic per job. Heartbeats and resync snapshots repeat the last delivered ID."""
    job_id: str
    type: EventType
    timestamp: datetime
    data: dict[str, Any]


class EventLog:
    def __init__(self, job_id: str, maxlen: int) -> None:
        self.job_id = job_id
        self._events: deque[JobEvent] = deque(maxlen=maxlen)
        self._last_id = 0
        self._changed = asyncio.Event()
        self.closed = False
        """True once a terminal event was appended (or the service shut down)."""
        self._floor: int | None = None

    @classmethod
    def from_history(
        cls,
        job_id: str,
        events: Iterable[JobEvent],
        *,
        last_id: int,
        maxlen: int,
        oldest_retained: int | None = None,
    ) -> "EventLog":
        """A closed log rebuilt from persisted events (for jobs not running in this process).

        ``events`` may start after a reader's cursor; ``oldest_retained`` is the oldest event
        still stored, so gaps are judged against storage, not against the events passed in
        (IDs may legitimately jump, e.g. before a ``job_interrupted`` event)."""
        log = cls(job_id, maxlen)
        log._events.extend(events)
        log._last_id = max(last_id, log._events[-1].id if log._events else 0)
        log._floor = oldest_retained
        log.closed = True
        return log

    @property
    def last_id(self) -> int:
        return self._last_id

    @property
    def oldest_id(self) -> int | None:
        return self._events[0].id if self._events else None

    def make(self, type: EventType, data: dict[str, Any]) -> JobEvent:
        """The next event, not yet appended (its ID is ``last_id + 1``)."""
        return JobEvent(
            id=self._last_id + 1, job_id=self.job_id, type=type, timestamp=utcnow(), data=data
        )

    def append(self, event: JobEvent) -> JobEvent:
        if self.closed:
            raise RuntimeError("event log is closed")
        if event.id <= self._last_id or event.job_id != self.job_id:
            raise ValueError("event IDs must increase and belong to this job")
        self._last_id = event.id
        self._events.append(event)
        if event.type in TERMINAL_EVENTS:
            self.closed = True
        self._wake()
        return event

    def publish(self, type: EventType, data: dict[str, Any]) -> JobEvent:
        return self.append(self.make(type, data))

    def close(self) -> None:
        self.closed = True
        self._wake()

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def changed(self) -> asyncio.Event:
        """Capture *before* reading; it is set by the next append."""
        return self._changed

    def after(self, cursor: int) -> tuple[list[JobEvent], bool]:
        """Events with id > cursor, and whether the reader missed some (evicted, or a cursor
        beyond anything this log knows, e.g. events lost in a crash before they were saved)."""
        events = [e for e in self._events if e.id > cursor]
        if self._floor is not None:
            oldest = self._floor
        else:
            oldest = self._events[0].id if self._events else self._last_id + 1
        return events, cursor < oldest - 1 or cursor > self._last_id
