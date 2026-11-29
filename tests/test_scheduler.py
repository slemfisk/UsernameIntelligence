import asyncio
import itertools
import time

import pytest

from username_intel.engine.scheduler import HostLimits, Scheduler, default_scheduler

pytestmark = pytest.mark.anyio

FAST = HostLimits(concurrency=100, min_interval=0)


class Probe:
    """Tracks how many tasks are inside a slot, overall and per host."""

    def __init__(self) -> None:
        self.now = 0
        self.peak = 0
        self.per_host: dict[str, int] = {}
        self.peak_host: dict[str, int] = {}
        self.starts: list[tuple[str, float]] = []
        self.order: list[str] = []

    async def run(self, sched: Scheduler, job: str, host: str, hold: float = 0.02) -> None:
        async with sched.slot(job, host):
            self.order.append(job)
            self.starts.append((host, time.monotonic()))
            self.now += 1
            self.per_host[host] = self.per_host.get(host, 0) + 1
            self.peak = max(self.peak, self.now)
            self.peak_host[host] = max(self.peak_host.get(host, 0), self.per_host[host])
            await asyncio.sleep(hold)
            self.now -= 1
            self.per_host[host] -= 1


async def test_global_concurrency_limit() -> None:
    sched, probe = Scheduler(global_limit=3, default_limits=FAST), Probe()
    await asyncio.gather(*(probe.run(sched, "job", f"h{i}") for i in range(12)))
    assert probe.peak == 3
    assert sched.active == 0
    assert sched.queued == 0


async def test_global_limit_is_shared_across_jobs() -> None:
    sched, probe = Scheduler(global_limit=2, default_limits=FAST), Probe()
    await asyncio.gather(*(probe.run(sched, f"job{i % 4}", f"h{i}") for i in range(12)))
    assert probe.peak == 2


async def test_per_host_concurrency_limit() -> None:
    sched = Scheduler(global_limit=50, default_limits=HostLimits(concurrency=2, min_interval=0))
    probe = Probe()
    tasks = [probe.run(sched, f"job{i}", "a.test") for i in range(8)]
    tasks += [probe.run(sched, f"job{i}", "b.test") for i in range(8)]
    await asyncio.gather(*tasks)
    assert probe.peak_host == {"a.test": 2, "b.test": 2}
    assert probe.peak == 4


async def test_site_limits_strictest_wins_for_shared_host() -> None:
    sched, probe = Scheduler(global_limit=50, default_limits=FAST), Probe()

    async def run(limits: HostLimits) -> None:
        async with sched.slot("j", "shared.test", limits):
            probe.now += 1
            probe.peak = max(probe.peak, probe.now)
            await asyncio.sleep(0.02)
            probe.now -= 1

    loose, strict = HostLimits(5, 0), HostLimits(1, 0)
    await asyncio.gather(run(loose), run(strict), run(loose), run(loose))
    assert probe.peak == 1


async def test_minimum_interval_between_starts() -> None:
    sched = Scheduler(global_limit=10, default_limits=HostLimits(concurrency=5, min_interval=0.1))
    probe = Probe()
    await asyncio.gather(*(probe.run(sched, "job", "a.test", hold=0) for _ in range(4)))
    times = [t for _, t in probe.starts]
    gaps = [b - a for a, b in itertools.pairwise(times)]
    assert len(gaps) == 3
    assert all(g >= 0.1 - 0.005 for g in gaps), gaps  # 5 ms slack for measurement jitter


async def test_interval_is_per_host() -> None:
    sched = Scheduler(global_limit=10, default_limits=HostLimits(concurrency=5, min_interval=0.3))
    probe = Probe()
    start = time.monotonic()
    await asyncio.gather(*(probe.run(sched, "job", f"h{i}.test", hold=0) for i in range(5)))
    assert time.monotonic() - start < 0.2  # different hosts are not spaced


async def test_round_robin_fairness_across_jobs() -> None:
    sched, probe = Scheduler(global_limit=1, default_limits=FAST), Probe()
    big = [asyncio.create_task(probe.run(sched, "big", f"h{i}", hold=0.005)) for i in range(10)]
    await asyncio.sleep(0)  # big job queues first
    small = [asyncio.create_task(probe.run(sched, "small", f"s{i}", hold=0.005)) for i in range(2)]
    await asyncio.gather(*big, *small)
    # the small job is interleaved instead of waiting behind all 10 big requests
    assert probe.order.index("small") <= 2
    assert [i for i, j in enumerate(probe.order) if j == "small"][-1] <= 4


async def test_queued_request_skips_ahead_of_blocked_host() -> None:
    """A job's next request to a free host is not stuck behind its request to a busy host."""
    sched = Scheduler(global_limit=5, default_limits=HostLimits(concurrency=1, min_interval=0))
    probe = Probe()
    hold = asyncio.create_task(probe.run(sched, "other", "busy.test", hold=0.2))
    await asyncio.sleep(0.01)
    blocked = asyncio.create_task(probe.run(sched, "job", "busy.test", hold=0))
    free = asyncio.create_task(probe.run(sched, "job", "free.test", hold=0))
    await asyncio.wait_for(free, 0.1)
    assert not blocked.done()
    await asyncio.gather(hold, blocked)


async def test_pause_host_coordinates_retry_after_across_jobs() -> None:
    sched, probe = Scheduler(global_limit=10, default_limits=FAST), Probe()
    sched.pause_host("limited.test", 0.2)
    start = time.monotonic()
    await asyncio.gather(
        probe.run(sched, "job1", "limited.test", hold=0),
        probe.run(sched, "job2", "limited.test", hold=0),
        probe.run(sched, "job3", "other.test", hold=0),
    )
    started = {host: t - start for host, t in probe.starts}
    assert started["other.test"] < 0.1
    assert min(t - start for h, t in probe.starts if h == "limited.test") >= 0.2 - 0.005


async def test_cancellation_while_queued_removes_waiter() -> None:
    sched, probe = Scheduler(global_limit=1, default_limits=FAST), Probe()
    holder = asyncio.create_task(probe.run(sched, "a", "h1", hold=0.1))
    await asyncio.sleep(0.01)
    waiter = asyncio.create_task(probe.run(sched, "b", "h2"))
    await asyncio.sleep(0.01)
    assert sched.queued == 1
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert sched.queued == 0
    await holder
    assert sched.active == 0
    await asyncio.wait_for(probe.run(sched, "c", "h3"), 0.5)  # nothing leaked


async def test_cancellation_while_active_releases_slot() -> None:
    sched, probe = Scheduler(global_limit=1, default_limits=FAST), Probe()
    task = asyncio.create_task(probe.run(sched, "a", "h1", hold=10))
    await asyncio.sleep(0.01)
    assert sched.active == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sched.active == 0
    assert sched.host_active("h1") == 0
    await asyncio.wait_for(probe.run(sched, "b", "h1"), 0.5)


async def test_cancellation_in_the_tick_a_slot_is_granted() -> None:
    sched = Scheduler(global_limit=1, default_limits=FAST)

    async def waiter() -> None:
        async with sched.slot("b", "h"):
            pytest.fail("cancelled waiter must not run")

    held = sched.slot("a", "h")
    await held.__aenter__()
    w = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    assert sched.queued == 1
    await held.__aexit__(None, None, None)  # grants w's future without yielding to the loop
    assert sched.active == 1
    w.cancel()  # w is cancelled before it ever resumes
    with pytest.raises(asyncio.CancelledError):
        await w
    assert sched.active == 0
    assert sched.queued == 0


async def test_cancelled_waiter_left_in_queue_is_never_granted() -> None:
    sched = Scheduler(global_limit=1, default_limits=FAST)
    ran: list[str] = []

    async def run(job: str) -> None:
        async with sched.slot(job, "h"):
            ran.append(job)
            await asyncio.sleep(0.02)

    first = asyncio.create_task(run("a"))
    await asyncio.sleep(0)
    second, third = asyncio.create_task(run("b")), asyncio.create_task(run("c"))
    await asyncio.sleep(0)
    second.cancel()
    await asyncio.gather(first, third)
    with pytest.raises(asyncio.CancelledError):
        await second
    assert ran == ["a", "c"]
    assert (sched.active, sched.queued) == (0, 0)


def test_default_scheduler_is_a_singleton() -> None:
    assert default_scheduler() is default_scheduler()


def test_invalid_limits() -> None:
    with pytest.raises(ValueError, match="concurrency"):
        HostLimits(concurrency=0)
    with pytest.raises(ValueError, match="min_interval"):
        HostLimits(min_interval=-1)
