"""Helpers for API tests: tokens, the test dataset, an ``Api`` handle and an SSE parser."""

import json
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI

from username_intel.api.dependencies import AppServices
from username_intel.api.services.job_service import ManagedJob

from factories import dataset, site

ALICE = "alice-token-" + "a" * 40
BOB = "bob-token-" + "b" * 40
TOKENS = {"alice": ALICE, "bob": BOB}


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def api_dataset(port: int) -> dict[str, Any]:
    def mk(name: str, prefix: str, cat: str, host: str = "mock.test") -> dict[str, Any]:
        return site(
            name=name,
            cat=cat,
            uri_check=f"https://{host}:{port}/{prefix}/{{account}}",
            uri_pretty=None,
            e_string='"login":',
            m_string='"message": "Not Found"',
        )

    return dataset(
        mk("Alpha", "a", "coding"),
        mk("Beta", "b", "social", host="alt.test"),
        mk("Gamma", "c", "gaming"),
        mk("Adult", "n", "xx NSFW xx"),
    )


@dataclass
class Api:
    app: FastAPI
    client: httpx.AsyncClient

    @property
    def services(self) -> AppServices:
        services: AppServices = self.app.state.services
        return services

    async def create(self, token: str = ALICE, **body: Any) -> httpx.Response:
        return await self.client.post(
            "/api/v1/jobs", json={"usernames": ["alice"]} | body, headers=auth(token)
        )

    def managed(self, owner: str, job_id: str) -> ManagedJob:
        return self.services.jobs.live(owner, job_id)

    async def finish(self, owner: str, job_id: str) -> ManagedJob:
        """Wait until the job ended *and* its terminal event was published."""
        managed = self.managed(owner, job_id)
        await managed.job.wait()
        if managed.watcher is not None:
            await managed.watcher
        return managed


def parse_sse(text: str) -> list[dict[str, Any]]:
    """Frames as dicts: {"id": int | None, "event": str, "data": parsed JSON}; ``retry`` skipped."""
    frames = []
    for block in text.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            name, _, value = line.partition(": ")
            fields[name] = value
        if "event" in fields:
            frames.append(
                {
                    "id": int(fields["id"]) if "id" in fields else None,
                    "event": fields["event"],
                    "data": json.loads(fields["data"]),
                }
            )
    return frames
