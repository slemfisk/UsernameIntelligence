"""Storage limits, retention policy and periodic maintenance.

Cleanup (``Repository.delete_expired_jobs``) runs in one write transaction, so it is serialized
with every job write, and it only ever deletes jobs whose *stored* state is terminal; jobs
running in this process are also excluded explicitly. Child rows go via ``ON DELETE CASCADE``.

Order: (1) finished jobs older than ``retention_seconds``; (2) per owner, finished jobs beyond
``max_jobs_per_owner`` (oldest first); (3) oldest finished jobs until the total number of stored
results is at most ``max_total_results``; (4) per job, events beyond ``max_events_per_job``.

``max_database_bytes`` is an operational threshold: above it the API refuses new jobs until
cleanup (or an operator) frees space. SQLite does not shrink the file by itself; run
``username-intel db cleanup --vacuum`` to return free pages to the OS.
"""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger("username_intel.storage")


class StorageLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    flush_interval_seconds: float = Field(default=1.0, gt=0)
    """Live jobs write buffered results/events at most this often (plus on batch size)."""
    flush_batch_size: int = Field(default=200, ge=1)
    retention_seconds: float = Field(default=30 * 24 * 3600, gt=0)
    max_jobs_per_owner: int = Field(default=500, ge=1)
    max_total_results: int = Field(default=1_000_000, ge=1)
    max_events_per_job: int = Field(default=500, ge=10)
    max_database_bytes: int = Field(default=2 * 1024**3, ge=1024 * 1024)
    cleanup_interval_seconds: float = Field(default=600, gt=0)
    busy_timeout_ms: int = Field(default=5000, ge=0)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "StorageLimits":
        """``USERNAME_INTEL_STORAGE_<FIELD>`` overrides, e.g. ``..._RETENTION_SECONDS=86400``."""
        env = os.environ if environ is None else environ
        prefix = "USERNAME_INTEL_STORAGE_"
        overrides = {
            k.removeprefix(prefix).lower(): v for k, v in env.items() if k.startswith(prefix)
        }
        try:
            return cls.model_validate(overrides)  # str -> number coercion (lax mode)
        except ValidationError as e:
            fields = ", ".join(str(err["loc"][0]) for err in e.errors())
            raise ValueError(f"invalid storage setting(s): {fields}") from None


async def run_periodically(
    interval: float, job: Callable[[], Awaitable[object]], *, name: str
) -> None:
    """Run ``job`` every ``interval`` seconds until cancelled; failures are logged, not fatal."""
    while True:
        await asyncio.sleep(interval)
        try:
            await job()
        except Exception as e:  # keep running; never log row contents
            log.warning("%s failed: %s", name, type(e).__name__)
