"""Liveness and readiness (public, rate-limited, no details) and operator status (bearer token
of a principal listed in USERNAME_INTEL_OPERATOR_PRINCIPALS)."""

import time
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from username_intel.api.dependencies import CurrentPrincipal, Services, public_rate_limit
from username_intel.api.errors import ApiError
from username_intel.api.schemas import (
    ERROR_RESPONSES,
    BackupStatus,
    DatabaseStatus,
    DatasetStatus,
    HealthOut,
    ReadyOut,
    StatusOut,
)
from username_intel.storage.backup import read_last_backup
from username_intel.storage.errors import StorageError
from username_intel.storage.repository import COUNTERS

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthOut,
    responses={429: ERROR_RESPONSES[429], 503: {"model": HealthOut}},
    summary="Liveness (public; exposes no configuration)",
)
async def health(
    services: Services, _: Annotated[None, Depends(public_rate_limit)]
) -> HealthOut | JSONResponse:
    if not services.jobs.accepting:
        return JSONResponse(HealthOut(status="shutting_down").model_dump(), status_code=503)
    return HealthOut(status="ok")


@router.get(
    "/health/ready",
    response_model=ReadyOut,
    responses={429: ERROR_RESPONSES[429], 503: {"model": ReadyOut}},
    summary="Readiness: accepting work and the database answers (public; no details)",
)
async def ready(
    services: Services, _: Annotated[None, Depends(public_rate_limit)]
) -> ReadyOut | JSONResponse:
    ok = services.jobs.accepting
    if ok:
        try:
            await services.jobs.repo.db.fetchone("SELECT 1")
        except StorageError:
            ok = False
    if not ok:
        return JSONResponse(ReadyOut(status="not_ready").model_dump(), status_code=503)
    return ReadyOut(status="ready")


def _version() -> str:
    try:
        return version("username-intel")
    except PackageNotFoundError:
        return "unknown"


@router.get(
    "/api/v1/status",
    response_model=StatusOut,
    responses=ERROR_RESPONSES,
    summary="Operator diagnostics (operator principals only)",
)
async def status(principal: CurrentPrincipal, services: Services) -> StatusOut:
    if principal.id not in services.settings.operator_principals:
        raise ApiError(403, "forbidden", "this API key is not an operator key")
    jobs = services.jobs
    try:
        stats = await jobs.repo.get_database_statistics()
    except StorageError:
        raise ApiError(503, "storage_unavailable", "storage is temporarily unavailable") from None
    backup = read_last_backup(services.settings.database_path)
    reg = services.registry
    return StatusOut(
        version=_version(),
        accepting_jobs=jobs.accepting,
        uptime_seconds=round(time.monotonic() - services.started_monotonic),
        dataset=DatasetStatus(version=reg.version, sha256=reg.sha256, sites=len(reg.sites)),
        database=DatabaseStatus(
            schema_version=stats.schema_version,
            size_bytes=stats.size_bytes,
            wal_bytes=stats.wal_bytes,
            free_bytes=stats.free_bytes,
            max_bytes=jobs.storage.max_database_bytes,
            storage_full=jobs.storage_full,
            storage_errors=COUNTERS.storage_errors,
        ),
        jobs_by_state=stats.jobs_by_state,
        active_jobs=jobs.active_count(),
        sse_streams=jobs.sse_total(),
        last_backup=BackupStatus(
            created_at=backup.created_at, size_bytes=backup.size_bytes, jobs=backup.jobs
        )
        if backup
        else None,
    )
