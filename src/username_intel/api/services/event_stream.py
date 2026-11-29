"""Server-Sent Events framing and streaming over an ``EventLog`` (see ``scan.events``).

- Reconnect: the ``Last-Event-ID`` cursor resumes after that event. Older events can be passed
  in as a ``prelude`` (e.g. replayed from the database). If the needed events are gone, a
  ``progress`` snapshot marked ``"resync": true`` is sent first.
- Heartbeats carry no SSE ``id:`` line, so they don't move the browser's Last-Event-ID.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from username_intel.scan.events import TERMINAL_EVENTS, EventLog, EventType, JobEvent
from username_intel.scan.job import utcnow

__all__ = [  # EventType/JobEvent/EventLog lived here in Phase 4; re-exported for compatibility
    "TERMINAL_EVENTS",
    "EventLog",
    "EventType",
    "JobEvent",
    "format_sse",
    "parse_last_event_id",
    "stream_events",
]


def format_sse(event: JobEvent, *, with_id: bool = True) -> str:
    # JSON never contains raw newlines, and the event name comes from an enum: no injection.
    payload = event.model_dump_json()
    lines = [f"id: {event.id}"] if with_id else []
    lines += [f"event: {event.type.value}", f"data: {payload}"]
    return "\n".join(lines) + "\n\n"


def parse_last_event_id(value: str | None) -> int:
    if value is None or not value.isdigit() or len(value) > 18:
        return 0
    return int(value)


async def stream_events(
    log: EventLog,
    *,
    cursor: int,
    snapshot: Callable[[], dict[str, Any]],
    heartbeat_seconds: float,
    max_seconds: float,
    retry_ms: int,
    prelude: Sequence[JobEvent] = (),
) -> AsyncIterator[str]:
    """Yield SSE frames until the log is closed and drained, or ``max_seconds`` passed.

    The log is closed by the job's terminal event, or by service shutdown *after* the
    terminal events were published, so a stream never ends before the final state."""

    def resync() -> str:
        data = {**snapshot(), "resync": True}
        event = JobEvent(
            id=cursor, job_id=log.job_id, type=EventType.PROGRESS, timestamp=utcnow(), data=data
        )
        return format_sse(event, with_id=False)

    yield f"retry: {retry_ms}\n\n"
    if prelude:  # older events from storage that the in-memory log no longer holds
        if prelude[0].id > cursor + 1:
            yield resync()
        for event in prelude:
            yield format_sse(event)
            cursor = event.id
    deadline = time.monotonic() + max_seconds
    while True:
        changed = log.changed()
        events, gap = log.after(cursor)
        if gap:
            yield resync()
            if cursor > log.last_id:
                cursor = log.last_id  # client was ahead of what we know: resume from here
        for event in events:
            yield format_sse(event)
            cursor = event.id
        if log.closed and cursor >= log.last_id:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return  # documented: clients reconnect with Last-Event-ID
        try:
            await asyncio.wait_for(changed.wait(), timeout=min(heartbeat_seconds, remaining))
        except TimeoutError:
            beat = JobEvent(
                id=cursor, job_id=log.job_id, type=EventType.HEARTBEAT, timestamp=utcnow(), data={}
            )
            yield format_sse(beat, with_id=False)
