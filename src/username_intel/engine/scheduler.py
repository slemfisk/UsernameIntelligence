"""One application-wide request scheduler shared by every job.

Limits (all enforced in one place, so concurrent jobs share them):
- global concurrency: at most ``global_limit`` requests in flight in the whole process;
- per-host concurrency: at most ``HostLimits.concurrency`` in flight per host;
- per-host minimum interval: request *starts* to one host are at least ``min_interval`` apart;
- host pauses: ``pause_host()`` (Retry-After) delays every job's next request to that host.

Fairness: each job has its own FIFO queue; free slots are granted round-robin across jobs, so a
job with 7000 queued requests cannot starve a job that arrives later with 10.

Cancellation: a task cancelled while queued is removed from its queue; a task cancelled while
holding a slot (or in the same tick it was granted one) releases it. Slots are never leaked.
"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import cache

# asyncio timers may fire up to one clock tick early (~15.6 ms on Windows); arm them a tick late.
_CLOCK_TICK = time.get_clock_info("monotonic").resolution


@dataclass(frozen=True)
class HostLimits:
    concurrency: int = 2
    min_interval: float = 0.5
    """Seconds between request starts to one host."""

    def __post_init__(self) -> None:
        if self.concurrency < 1 or self.min_interval < 0:
            raise ValueError("concurrency must be >= 1 and min_interval >= 0")


@dataclass(eq=False)
class _Waiter:
    host: str
    future: "asyncio.Future[None]"


@dataclass
class _Host:
    limits: HostLimits
    active: int = 0
    waiting: int = 0
    next_start: float = 0.0  # loop.time() before which no new request may start


@dataclass
class Scheduler:
    global_limit: int = 20
    default_limits: HostLimits = field(default_factory=HostLimits)
    _active: int = field(default=0, init=False)
    _hosts: dict[str, _Host] = field(default_factory=dict, init=False)
    _queues: dict[Hashable, deque[_Waiter]] = field(default_factory=dict, init=False)  # RR order
    _timer: asyncio.TimerHandle | None = field(default=None, init=False)

    @property
    def active(self) -> int:
        return self._active

    @property
    def queued(self) -> int:
        return sum(len(q) for q in self._queues.values())

    def host_active(self, host: str) -> int:
        state = self._hosts.get(host)
        return state.active if state else 0

    def _host(self, host: str, limits: HostLimits | None) -> _Host:
        state = self._hosts.get(host)
        if state is None:
            state = self._hosts[host] = _Host(limits or self.default_limits)
        elif limits is not None and limits != state.limits:  # sites sharing a host: strictest wins
            state.limits = HostLimits(
                min(limits.concurrency, state.limits.concurrency),
                max(limits.min_interval, state.limits.min_interval),
            )
        return state

    @asynccontextmanager
    async def slot(
        self, job: Hashable, host: str, limits: HostLimits | None = None
    ) -> AsyncIterator[None]:
        """Wait (cancellably) for a slot to ``host`` on behalf of ``job``; release on exit."""
        state = self._host(host, limits)
        waiter = _Waiter(host, asyncio.get_running_loop().create_future())
        self._queues.setdefault(job, deque()).append(waiter)
        state.waiting += 1
        self._dispatch()
        try:
            await waiter.future
        except asyncio.CancelledError:
            if waiter.future.cancelled():
                self._remove(job, waiter)  # still queued
            else:
                self._release(host)  # granted in the same tick we were cancelled
            raise
        try:
            yield
        finally:
            self._release(host)

    def pause_host(self, host: str, seconds: float) -> None:
        """Hold back every job's next request to ``host`` (e.g. for Retry-After)."""
        state = self._host(host, None)
        now = asyncio.get_running_loop().time()
        state.next_start = max(state.next_start, now + max(0.0, seconds))
        self._dispatch()

    def _remove(self, job: Hashable, waiter: _Waiter) -> None:
        queue = self._queues.get(job)
        if queue is not None and waiter in queue:
            queue.remove(waiter)
            self._hosts[waiter.host].waiting -= 1
            if not queue:
                del self._queues[job]
        self._dispatch()

    def _release(self, host: str) -> None:
        self._hosts[host].active -= 1
        self._active -= 1
        self._dispatch()

    def _eligible(self, state: _Host, now: float) -> bool:
        return state.active < state.limits.concurrency and state.next_start <= now

    def _pick(self, now: float) -> _Waiter | None:
        # ponytail: linear scan per job queue; fine for ~10 jobs x ~700 sites, index by host if not
        for _ in range(len(self._queues)):
            job = next(iter(self._queues))
            queue = self._queues.pop(job)  # rotate: this job goes to the back of the RR order
            found = next(
                (
                    w
                    for w in queue
                    if not w.future.done() and self._eligible(self._hosts[w.host], now)
                ),
                None,
            )
            if found is not None:
                queue.remove(found)
                self._hosts[found.host].waiting -= 1
            if queue:
                self._queues[job] = queue
            if found is not None:
                return found
        return None

    def _dispatch(self) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        while self._active < self.global_limit and (waiter := self._pick(now)) is not None:
            state = self._hosts[waiter.host]
            state.active += 1
            self._active += 1
            state.next_start = now + state.limits.min_interval
            waiter.future.set_result(None)

        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._active < self.global_limit:
            pending = [
                s.next_start
                for s in self._hosts.values()
                if s.waiting and s.active < s.limits.concurrency and s.next_start > now
            ]
            if pending:
                self._timer = loop.call_at(min(pending) + _CLOCK_TICK, self._dispatch)


@cache
def default_scheduler() -> Scheduler:
    """The application-wide scheduler. Engine components default to this one instance."""
    return Scheduler()
