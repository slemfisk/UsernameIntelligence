"""Typed records exchanged with the repository (framework-neutral, validated on read)."""

from datetime import datetime
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from username_intel.engine.common import Verdict
from username_intel.scan.export import ReportConfig
from username_intel.scan.results import JobState

ACTIVE_STATES: Final = frozenset({JobState.PENDING, JobState.RUNNING})
TERMINAL_STATES: Final = frozenset(JobState) - ACTIVE_STATES

JobId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class OperatorAccess:
    """Explicit marker for owner-agnostic reads (CLI/operator tools). API code always passes
    a principal ID instead, so forgetting the owner can't silently widen access."""

    _instance: "OperatorAccess | None" = None

    def __new__(cls) -> "OperatorAccess":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "OPERATOR"


OPERATOR: Final = OperatorAccess()
Owner = str | OperatorAccess


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class JobRecord(_Model):
    job_id: JobId
    owner_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    state: JobState
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime
    dataset_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    dataset_version: str
    config: ReportConfig
    total: int = Field(ge=0)
    result_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    counts: dict[Verdict, int] = Field(default_factory=lambda: dict.fromkeys(Verdict, 0))
    cancel_requested: bool = False
    failure: str | None = None
    last_event_id: int = Field(default=0, ge=0)
    schema_version: int

    @property
    def completed(self) -> int:
        return self.result_count + self.skipped_count


class JobUpdate(_Model):
    state: JobState
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested: bool = False
    failure: str | None = None


class DatasetRegistration(_Model):
    dataset_sha256: str
    dataset_version: str
    new: bool
    warnings: tuple[str, ...]


class CleanupResult(_Model):
    jobs_deleted: int = 0
    results_deleted: int = 0
    skipped_deleted: int = 0
    events_deleted: int = 0


class DatabaseStatistics(_Model):
    path: str
    schema_version: int
    sqlite_version: str
    size_bytes: int
    free_bytes: int
    wal_bytes: int
    jobs: int
    jobs_by_state: dict[str, int]
    results: int
    skipped_checks: int
    events: int
    dataset_versions: int
    site_identities: int
