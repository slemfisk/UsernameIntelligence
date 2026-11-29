"""Live SSE over a real in-process uvicorn server on 127.0.0.1 (ASGITransport buffers whole
responses, so streaming, disconnects and concurrent open streams need a real server). The
server's lifespan is driven by the ``make_api`` fixture; scans still hit the local mock server."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import uvicorn

from username_intel.scan.results import JobState

from api_support import ALICE, BOB, Api, auth
from conftest import ApiFactory
from mock_server import MockServer, users_api

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def serve(api: Api) -> AsyncIterator[str]:
    config = uvicorn.Config(api.app, host="127.0.0.1", port=0, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def frames(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Parse SSE frames incrementally from a live response."""
    fields: dict[str, str] = {}
    async for line in response.aiter_lines():
        if line == "":
            if "event" in fields:
                yield {
                    "id": int(fields["id"]) if "id" in fields else None,
                    "event": fields["event"],
                    "data": json.loads(fields["data"]),
                }
            fields = {}
            continue
        name, _, value = line.partition(": ")
        fields[name] = value


async def until(predicate: Any, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def slow(server: MockServer, delay: float) -> None:
    for prefix in ("/a/*", "/b/*", "/c/*"):
        server.routes[prefix] = users_api("alice", delay=delay)


async def test_progress_streams_live_before_the_job_finishes(api: Api, server: MockServer) -> None:
    slow(server, 0.1)
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        # server first, then a job long enough (6 x 0.1 s, one at a time) to still be running
        # when the stream connects, even when the machine is busy
        body = {"usernames": ["alice", "bob"], "concurrency": 1}
        job_id = (await api.create(ALICE, **body)).json()["id"]
        managed = api.managed("alice", job_id)
        url = f"/api/v1/jobs/{job_id}/events"
        async with client.stream("GET", url, headers=auth(ALICE)) as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            seen = []
            live_progress = 0
            async for frame in frames(r):
                seen.append(frame["event"])
                if frame["event"] == "progress" and not managed.job.done:
                    live_progress += 1  # delivered while the job is still running
            assert live_progress >= 1
            assert seen[0] == "job_started"
            assert seen[-1] == "job_completed"


async def test_client_disconnect_does_not_cancel_the_job(api: Api, server: MockServer) -> None:
    slow(server, 0.1)
    job_id = (await api.create(ALICE, usernames=["alice", "bob"])).json()["id"]
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        url = f"/api/v1/jobs/{job_id}/events"
        async with client.stream("GET", url, headers=auth(ALICE)) as r:
            async for frame in frames(r):
                assert frame["event"] == "job_started"
                break  # hang up after the first event
        await until(lambda: api.services.jobs.sse_count("alice") == 0)  # slot released
        managed = await api.finish("alice", job_id)
    assert managed.job.state is JobState.COMPLETED
    assert not managed.job.cancel_requested


async def test_heartbeats_keep_an_idle_stream_alive(
    make_api: ApiFactory, server: MockServer
) -> None:
    api: Api = await make_api(sse_heartbeat_seconds=0.05)
    slow(server, 0.4)
    job_id = (await api.create(ALICE)).json()["id"]
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        url = f"/api/v1/jobs/{job_id}/events"
        async with client.stream("GET", url, headers=auth(ALICE)) as r:
            async for frame in frames(r):
                if frame["event"] == "heartbeat":
                    assert frame["id"] is None
                    assert frame["data"]["job_id"] == job_id
                    break
        api.managed("alice", job_id).job.cancel()


async def test_max_duration_then_reconnect_with_last_event_id(
    make_api: ApiFactory, server: MockServer
) -> None:
    api: Api = await make_api(max_sse_seconds=0.3, sse_heartbeat_seconds=60)
    slow(server, 0.15)
    # concurrency 1: 6 checks x 0.15 s outlast several 0.3 s streams
    job_id = (await api.create(ALICE, usernames=["alice", "bob"], concurrency=1)).json()["id"]
    url = f"/api/v1/jobs/{job_id}/events"
    received: list[int] = []
    finished = False
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        connections = 0
        while not finished:
            connections += 1
            headers = auth(ALICE) | ({"Last-Event-ID": str(received[-1])} if received else {})
            async with client.stream("GET", url, headers=headers) as r:
                async for frame in frames(r):
                    if frame["id"] is not None:
                        received.append(frame["id"])
                    finished = frame["event"] == "job_completed"
            assert connections < 30
    assert connections > 1  # the server closed at least one stream on max duration
    assert received == list(range(1, received[-1] + 1))  # no gaps, no duplicates


async def test_open_stream_limit_per_owner(make_api: ApiFactory, server: MockServer) -> None:
    api: Api = await make_api(max_sse_per_owner=2)
    slow(server, 1.0)
    job_id = (await api.create(ALICE)).json()["id"]
    bob_job = (await api.create(BOB)).json()["id"]
    url = f"/api/v1/jobs/{job_id}/events"
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        async with (
            client.stream("GET", url, headers=auth(ALICE)) as first,
            client.stream("GET", url, headers=auth(ALICE)) as second,
        ):
            assert (first.status_code, second.status_code) == (200, 200)
            await until(lambda: api.services.jobs.sse_count("alice") == 2)
            third = await client.get(url, headers=auth(ALICE))
            assert third.status_code == 429
            bob = await client.get(
                f"/api/v1/jobs/{bob_job}/events", headers=auth(BOB) | {"Last-Event-ID": "999"}
            )
            assert bob.status_code == 200  # another owner's budget is separate
        await until(lambda: api.services.jobs.sse_count("alice") == 0)
        api.managed("alice", job_id).job.cancel()
        api.managed("bob", bob_job).job.cancel()


async def test_shutdown_ends_open_streams(api: Api, server: MockServer) -> None:
    slow(server, 2.0)
    job_id = (await api.create(ALICE)).json()["id"]
    async with serve(api) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        url = f"/api/v1/jobs/{job_id}/events"
        shutdown: asyncio.Task[None] | None = None
        async with client.stream("GET", url, headers=auth(ALICE)) as r:
            events = []
            async for frame in frames(r):
                events.append(frame["event"])
                if frame["event"] == "job_started" and shutdown is None:
                    shutdown = asyncio.create_task(api.services.jobs.shutdown())
        assert shutdown is not None
        await shutdown
        assert events[-1] == "job_cancelled"  # the stream ended cleanly, with the final state
    assert api.managed("alice", job_id).job.state is JobState.CANCELLED
