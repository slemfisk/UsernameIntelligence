"""Request/response models. Requests reject extra fields and type coercion."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from username_intel.engine.common import Verdict
from username_intel.models import Category
from username_intel.scan.export import ReportConfig, ResultRow
from username_intel.scan.job import MAX_CONCURRENCY, MAX_USERNAMES
from username_intel.scan.results import JobState


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True)


class JobCreate(BaseModel):
    """Scan request. Business rules (normalization, de-duplication, site selection) are those
    of ``ScanConfig``; the server's configured limits may be stricter than the bounds here.

    Strict per field: no str->bool/int coercion and no str->list. (Model-wide strict mode
    would also refuse JSON strings for the ``categories`` enum, because FastAPI validates the
    parsed body as Python objects.)"""

    model_config = ConfigDict(extra="forbid")

    usernames: list[Annotated[StrictStr, StringConstraints(max_length=200)]] = Field(
        min_length=1, max_length=MAX_USERNAMES
    )
    categories: list[Category] | None = Field(default=None, max_length=len(Category))
    include_nsfw: StrictBool = False
    with_control: StrictBool = False
    concurrency: StrictInt | None = Field(default=None, ge=1, le=MAX_CONCURRENCY)


class Progress(_Out):
    total: int
    completed: int
    skipped: int
    counts: dict[Verdict, int]


class JobOut(_Out):
    id: str
    owner: str
    """The API principal that owns the job (the caller: other owners' jobs are never visible)."""
    state: JobState
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool
    failure: str | None
    """Generic reason when state is ``failed``; internal details are never exposed."""
    dataset_version: str
    dataset_sha256: str
    config: ReportConfig
    progress: Progress


class JobsPage(_Out):
    offset: int
    limit: int
    total: int
    next_offset: int | None
    items: list[JobOut]


class ResultsPage(_Out):
    job_id: str
    state: JobState
    offset: int
    limit: int
    total: int
    """Matching results so far (grows while the job runs)."""
    next_offset: int | None
    items: list[ResultRow]


class SiteOut(_Out):
    id: str
    name: str
    category: Category


class SitesPage(_Out):
    dataset_version: str
    dataset_sha256: str
    offset: int
    limit: int
    total: int
    next_offset: int | None
    items: list[SiteOut]


class CategoryOut(_Out):
    category: Category
    sites: int


class CategoriesOut(_Out):
    dataset_version: str
    items: list[CategoryOut]


class HealthOut(_Out):
    status: Literal["ok", "shutting_down"]


class ReadyOut(_Out):
    status: Literal["ready", "not_ready"]


class DatasetStatus(_Out):
    version: str
    sha256: str
    sites: int


class DatabaseStatus(_Out):
    schema_version: int
    size_bytes: int
    wal_bytes: int
    free_bytes: int
    max_bytes: int
    storage_full: bool
    storage_errors: int
    """Database errors since the API started."""


class BackupStatus(_Out):
    created_at: str
    size_bytes: int
    jobs: int


class StatusOut(_Out):
    """Operator diagnostics: global numbers only, never usernames, results or secrets."""

    version: str
    accepting_jobs: bool
    uptime_seconds: int
    dataset: DatasetStatus
    database: DatabaseStatus
    jobs_by_state: dict[str, int]
    active_jobs: int
    sse_streams: int
    last_backup: BackupStatus | None


class ErrorDetail(_Out):
    code: str
    message: str
    details: list[dict[str, object]] | None = None


class ErrorOut(_Out):
    error: ErrorDetail


ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorOut, "description": text}
    for status, text in {
        401: "Missing or invalid bearer token",
        404: "Not found (also for jobs owned by someone else)",
        413: "Request or export too large",
        422: "Invalid request",
        429: "Rate or resource limit exceeded",
        503: "Shutting down, or storage temporarily unavailable",
        507: "Storage limit reached",
    }.items()
}
