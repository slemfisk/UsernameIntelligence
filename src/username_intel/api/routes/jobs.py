from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from username_intel.api.dependencies import CurrentPrincipal, Services
from username_intel.api.errors import ApiError, not_found, rate_limited
from username_intel.api.routes.sites import page_limit
from username_intel.api.schemas import (
    ERROR_RESPONSES,
    JobCreate,
    JobOut,
    JobsPage,
    Progress,
    ResultsPage,
)
from username_intel.api.services.event_stream import parse_last_event_id, stream_events
from username_intel.api.services.job_service import (
    JobNotFoundError,
    JobView,
    LimitError,
    ServiceUnavailableError,
    StorageUnavailableError,
)
from username_intel.engine.common import Verdict
from username_intel.logs import audit
from username_intel.models import Category
from username_intel.scan.job import ScanConfigError
from username_intel.scan.results import JobState

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"], responses=ERROR_RESPONSES)


@contextmanager
def _service_errors() -> Iterator[None]:
    """Map service exceptions to API errors without exposing internals."""
    try:
        yield
    except JobNotFoundError:
        raise not_found() from None
    except LimitError as e:
        raise ApiError(e.status, e.code, e.message) from None
    except ServiceUnavailableError:
        raise ApiError(503, "unavailable", "the server is shutting down") from None
    except StorageUnavailableError:
        raise ApiError(503, "storage_unavailable", "storage is temporarily unavailable") from None
    except ScanConfigError as e:
        raise ApiError(422, "no_sites", str(e)) from None
    except ValidationError as e:  # ScanConfig rules; messages never contain the input
        details: list[dict[str, object]] = [
            {"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in e.errors()
        ]
        raise ApiError(
            422, "invalid_request", "invalid scan configuration", details=details
        ) from None


def job_out(view: JobView) -> JobOut:
    return JobOut(
        id=view.id,
        owner=view.owner,
        state=view.state,
        created_at=view.created_at,
        started_at=view.started_at,
        finished_at=view.finished_at,
        cancel_requested=view.cancel_requested,
        failure=view.failure,
        dataset_version=view.dataset_version,
        dataset_sha256=view.dataset_sha256,
        config=view.config,
        progress=Progress(
            total=view.total, completed=view.completed, skipped=view.skipped, counts=view.counts
        ),
    )


@router.post("", status_code=201, response_model=JobOut, summary="Start a scan job")
async def create_job(
    body: JobCreate, principal: CurrentPrincipal, services: Services, response: Response
) -> JobOut:
    with _service_errors():
        view = await services.jobs.create(principal.id, body)
    response.headers["Location"] = f"/api/v1/jobs/{view.id}"
    return job_out(view)


@router.get("", response_model=JobsPage, summary="Your jobs, newest first (durable history)")
async def list_jobs(
    principal: CurrentPrincipal,
    services: Services,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1)] = None,
    state: Annotated[list[JobState] | None, Query(max_length=len(JobState))] = None,
) -> JobsPage:
    """``state`` may be repeated: ``?state=pending&state=running`` counts active jobs in one
    consistent query."""
    with _service_errors():
        size = page_limit(services, limit)
        views, total = await services.jobs.list_jobs(
            principal.id, offset=offset, limit=size, state=state
        )
    return JobsPage(
        offset=offset,
        limit=size,
        total=total,
        next_offset=offset + size if offset + size < total else None,
        items=[job_out(v) for v in views],
    )


@router.get("/{job_id}", response_model=JobOut, summary="Job status")
async def get_job(job_id: str, principal: CurrentPrincipal, services: Services) -> JobOut:
    with _service_errors():
        return job_out(await services.jobs.get(principal.id, job_id))


@router.post(
    "/{job_id}/cancel", status_code=202, response_model=JobOut, summary="Cancel (idempotent)"
)
async def cancel_job(job_id: str, principal: CurrentPrincipal, services: Services) -> JobOut:
    with _service_errors():
        return job_out(await services.jobs.cancel(principal.id, job_id))


@router.get("/{job_id}/results", response_model=ResultsPage, summary="Paginated results")
async def job_results(
    job_id: str,
    principal: CurrentPrincipal,
    services: Services,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1)] = None,
    verdict: Verdict | None = None,
    username: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    site_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    category: Category | None = None,
) -> ResultsPage:
    with _service_errors():
        size = page_limit(services, limit)
        view, items, total = await services.jobs.results(
            principal.id,
            job_id,
            offset=offset,
            limit=size,
            verdict=verdict,
            username=username,
            site_id=site_id,
            category=category,
        )
    return ResultsPage(
        job_id=view.id,
        state=view.state,
        offset=offset,
        limit=size,
        total=total,
        next_offset=offset + size if offset + size < total else None,
        items=items,
    )


@router.get(
    "/{job_id}/export",
    summary="Download the report (JSON or CSV)",
    responses={200: {"content": {"application/json": {}, "text/csv": {}}}},
)
async def export_job(
    job_id: str,
    principal: CurrentPrincipal,
    services: Services,
    fmt: Annotated[Literal["json", "csv"], Query(alias="format")] = "json",
) -> Response:
    with _service_errors():
        view, data = await services.jobs.export(principal.id, job_id, fmt)
    audit("job.exported", job_id=view.id, owner=principal.id, format=fmt, bytes=len(data))
    media = "text/csv; charset=utf-8" if fmt == "csv" else "application/json"
    filename = f"scan-{view.id}.{fmt}"  # job IDs are hex: safe in a header
    return Response(
        data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/{job_id}/events",
    summary="Server-Sent Events stream of job progress (replays stored events)",
    responses={200: {"content": {"text/event-stream": {}}}},
    response_class=StreamingResponse,
)
async def job_events(
    job_id: str,
    principal: CurrentPrincipal,
    services: Services,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    jobs = services.jobs
    cursor = parse_last_event_id(last_event_id)
    with _service_errors():
        log, prelude, snapshot = await jobs.event_source(principal.id, job_id, cursor)
    if not jobs.sse_available(principal.id):
        raise rate_limited(5, "too many open event streams")
    limits = services.settings.limits

    async def body() -> AsyncIterator[str]:
        # acquire inside the generator so the slot is released exactly when the stream ends,
        # including on client disconnect (Starlette cancels the generator)
        if not jobs.sse_acquire(principal.id):
            return
        try:
            async for frame in stream_events(
                log,
                cursor=cursor,
                snapshot=snapshot,
                heartbeat_seconds=limits.sse_heartbeat_seconds,
                max_seconds=limits.max_sse_seconds,
                retry_ms=limits.sse_retry_ms,
                prelude=prelude,
            ):
                yield frame
        finally:
            jobs.sse_release(principal.id)

    return StreamingResponse(
        body(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
