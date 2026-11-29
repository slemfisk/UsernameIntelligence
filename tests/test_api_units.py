"""Unit tests for API building blocks: settings, auth, rate limiting, events, retention."""

import asyncio
import hmac
from pathlib import Path
from typing import Any

import pytest

from username_intel.api.auth import Authenticator
from username_intel.api.config import ApiKey, ApiSettings, ConfigError, Limits
from username_intel.api.limits import RateLimiter
from username_intel.api.services.event_stream import (
    EventLog,
    EventType,
    format_sse,
    parse_last_event_id,
    stream_events,
)
from username_intel.api.services.job_service import JobNotFoundError, JobService

from api_support import ALICE, BOB, TOKENS, Api, parse_sse
from conftest import ApiFactory

# --- settings ---


def test_settings_from_env() -> None:
    settings = ApiSettings.from_env(
        {
            "USERNAME_INTEL_API_KEYS": f"alice:{ALICE}, bob:{BOB}",
            "USERNAME_INTEL_DATASET": "x/sites.json",
            "USERNAME_INTEL_LIMIT_MAX_ACTIVE_JOBS_PER_OWNER": "1",
            "USERNAME_INTEL_LIMIT_MAX_SSE_SECONDS": "30",
        }
    )
    assert [k.principal for k in settings.api_keys] == ["alice", "bob"]
    assert settings.dataset_path == Path("x/sites.json")
    assert settings.limits.max_active_jobs_per_owner == 1
    assert settings.limits.max_sse_seconds == 30


def test_single_token_maps_to_default_principal() -> None:
    settings = ApiSettings.from_env({"USERNAME_INTEL_API_TOKEN": ALICE})
    assert [k.principal for k in settings.api_keys] == ["default"]


@pytest.mark.parametrize(
    ("env", "match"),
    [
        ({}, "no API key configured"),
        ({"USERNAME_INTEL_API_TOKEN": "short-secret"}, "must be 32-512"),
        ({"USERNAME_INTEL_API_KEYS": "nocolon"}, "name:token"),
        ({"USERNAME_INTEL_API_KEYS": f"Bad Name:{ALICE}"}, "invalid principal"),
        ({"USERNAME_INTEL_API_KEYS": f"a:{ALICE},a:{BOB}"}, "duplicate principal"),
        ({"USERNAME_INTEL_API_KEYS": f"a:{ALICE},b:{ALICE}"}, "same token"),
        (
            {"USERNAME_INTEL_API_TOKEN": ALICE, "USERNAME_INTEL_LIMIT_MAX_PAGE_SIZE": "lots"},
            "max_page_size",
        ),
        ({"USERNAME_INTEL_API_TOKEN": ALICE, "USERNAME_INTEL_LIMIT_NOPE": "1"}, "nope"),
    ],
)
def test_invalid_settings_fail_closed_without_leaking_secrets(
    env: dict[str, str], match: str
) -> None:
    with pytest.raises(ConfigError, match=match) as exc:
        ApiSettings.from_env(env)
    assert ALICE not in str(exc.value)
    assert "short-secret" not in str(exc.value)


def test_tokens_are_not_stored_or_shown() -> None:
    settings = ApiSettings.from_keys(TOKENS)
    text = repr(settings) + str(settings)
    assert ALICE not in text
    assert BOB not in text
    assert all(len(k.digest) == 32 for k in settings.api_keys)  # SHA-256 digest only


def test_limits_reject_values_above_scan_maximums() -> None:
    with pytest.raises(ValueError, match="max_usernames_per_job"):
        Limits(max_usernames_per_job=11)
    with pytest.raises(ValueError, match="max_concurrency_per_job"):
        Limits(max_concurrency_per_job=65)


# --- authentication ---


def test_authenticator_maps_tokens_to_principals() -> None:
    auth = Authenticator(ApiSettings.from_keys(TOKENS).api_keys)
    alice, bob = auth.authenticate(ALICE), auth.authenticate(BOB)
    assert alice is not None
    assert bob is not None
    assert (alice.id, bob.id) == ("alice", "bob")
    for bad in (None, "", ALICE + " ", ALICE.upper(), "x" * 10_000):
        assert auth.authenticate(bad) is None


def test_authenticator_compares_every_key_in_constant_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    keys = tuple(ApiKey.from_token(f"p{i}", f"token-{i}-" + "z" * 32) for i in range(5))
    auth = Authenticator(keys)
    assert auth.authenticate("token-0-" + "z" * 32) is not None  # matches the first key ...
    assert len(calls) == 5  # ... but every key is still compared (no early exit)
    calls.clear()
    assert auth.authenticate("wrong-" + "z" * 32) is None
    assert len(calls) == 5
    assert all(len(a) == len(b) == 32 for a, b in calls)  # equal-length digests, not raw tokens


# --- rate limiter ---


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_rate_limiter_burst_and_refill() -> None:
    clock = Clock()
    limiter = RateLimiter(rate_per_minute=60, burst=3, clock=clock)
    assert [limiter.hit("k") for _ in range(3)] == [None, None, None]
    wait = limiter.hit("k")
    assert wait is not None
    assert wait == pytest.approx(1.0)
    clock.now += 1.0
    assert limiter.hit("k") is None
    assert limiter.hit("other") is None  # keys are independent


def test_rate_limiter_peek_does_not_consume() -> None:
    limiter = RateLimiter(rate_per_minute=60, burst=1, clock=Clock())
    assert limiter.peek("k") is None
    assert limiter.peek("k") is None
    assert limiter.hit("k") is None
    assert limiter.peek("k") is not None


def test_rate_limiter_key_table_is_bounded() -> None:
    limiter = RateLimiter(rate_per_minute=60, burst=1, max_keys=100, clock=Clock())
    for i in range(1000):
        limiter.hit(f"ip-{i}")
    assert len(limiter) == 100


# --- event log and SSE stream ---


@pytest.mark.anyio
async def test_event_log_ids_bounds_and_gaps() -> None:
    log = EventLog("j" * 32, maxlen=3)
    for i in range(5):
        log.publish(EventType.PROGRESS, {"i": i})
    events, gap = log.after(0)
    assert [e.id for e in events] == [3, 4, 5]  # bounded history
    assert gap
    events, gap = log.after(2)
    assert [e.id for e in events] == [3, 4, 5]
    assert not gap
    assert log.after(5) == ([], False)


@pytest.mark.anyio
async def test_event_log_closes_on_terminal_event() -> None:
    log = EventLog("j" * 32, maxlen=10)
    log.publish(EventType.JOB_COMPLETED, {})
    assert log.closed
    with pytest.raises(RuntimeError):
        log.publish(EventType.PROGRESS, {})


def test_sse_frame_format() -> None:
    log = EventLog("a" * 32, maxlen=10)
    event = log.publish(EventType.PROGRESS, {"note": "line1\nline2", "evil": "\r\nevent: x"})
    frame = format_sse(event)
    lines = frame.split("\n")
    assert lines[0] == "id: 1"
    assert lines[1] == "event: progress"
    assert lines[2].startswith("data: {")
    assert frame.endswith("\n\n")
    assert frame.count("\n") == 4  # newlines in data are JSON-escaped: no frame injection


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 0), ("7", 7), ("abc", 0), ("-1", 0), ("1.5", 0), ("9" * 19, 0), ("", 0)],
)
def test_parse_last_event_id(value: str | None, expected: int) -> None:
    assert parse_last_event_id(value) == expected


async def collect(gen: Any, limit: int = 100) -> list[dict[str, Any]]:
    text = ""
    async for frame in gen:
        text += frame
        if text.count("\n\n") > limit:
            break
    return parse_sse(text)


@pytest.mark.anyio
async def test_stream_sends_heartbeats_without_ids() -> None:
    log = EventLog("b" * 32, maxlen=10)
    log.publish(EventType.JOB_STARTED, {})
    frames = await collect(
        stream_events(
            log,
            cursor=0,
            snapshot=dict,
            heartbeat_seconds=0.02,
            max_seconds=0.15,
            retry_ms=1000,
        )
    )
    assert frames[0]["event"] == "job_started"
    beats = [f for f in frames if f["event"] == "heartbeat"]
    assert beats
    assert all(f["id"] is None and f["data"]["id"] == 1 for f in beats)


@pytest.mark.anyio
async def test_stream_wakes_on_publish_and_ends_on_terminal_event() -> None:
    log = EventLog("c" * 32, maxlen=10)

    async def producer() -> None:
        for i in range(3):
            await asyncio.sleep(0.01)
            log.publish(EventType.PROGRESS, {"i": i})
        log.publish(EventType.JOB_COMPLETED, {})

    task = asyncio.create_task(producer())
    frames = await collect(
        stream_events(
            log,
            cursor=0,
            snapshot=dict,
            heartbeat_seconds=60,
            max_seconds=60,
            retry_ms=1000,
        )
    )
    await task
    assert [f["event"] for f in frames] == ["progress"] * 3 + ["job_completed"]


@pytest.mark.anyio
async def test_stream_ends_when_the_log_is_closed() -> None:
    log = EventLog("d" * 32, maxlen=10)

    async def shut() -> None:
        await asyncio.sleep(0.02)
        log.publish(EventType.JOB_CANCELLED, {})  # what shutdown causes, then closes the log
        log.close()

    task = asyncio.create_task(shut())
    frames = await asyncio.wait_for(
        collect(
            stream_events(
                log, cursor=0, snapshot=dict, heartbeat_seconds=60, max_seconds=60, retry_ms=1000
            )
        ),
        timeout=2,
    )
    await task
    assert [f["event"] for f in frames] == ["job_cancelled"]


# --- retention ---


@pytest.mark.anyio
async def test_finished_jobs_leave_memory_but_stay_queryable(make_api: ApiFactory) -> None:
    api: Api = await make_api(max_retained_jobs_per_owner=2, retained_job_seconds=100)
    clock = Clock()
    service: JobService = api.services.jobs
    service._clock = clock  # deterministic retention clock
    ids = []
    for _ in range(3):
        job_id = (await api.create(ALICE)).json()["id"]
        await api.finish("alice", job_id)
        clock.now += 1
        ids.append(job_id)
    await api.create(ALICE)  # creation triggers eviction: oldest finished job beyond 2 goes
    assert service.retained() == 3  # 2 finished + the new active one (memory is bounded)
    with pytest.raises(JobNotFoundError):
        service.live("alice", ids[0])
    clock.now += 1000  # past retained_job_seconds
    await api.create(BOB)
    assert not [i for i in ids if _in_memory(service, i)]
    for job_id in ids:  # durable history: every evicted job is still served from SQLite
        view = await service.get("alice", job_id)
        assert view.live is None
        assert view.state.value == "completed"
        with pytest.raises(JobNotFoundError):
            await service.get("bob", job_id)


def _in_memory(service: JobService, job_id: str) -> bool:
    try:
        service.live("alice", job_id)
    except JobNotFoundError:
        return False
    return True
