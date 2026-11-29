"""Per-check records, the result aggregator, and progress snapshots.

Verdicts are stored exactly as the engine produced them: UNKNOWN and BLOCKED are never folded
into NOT_FOUND. Skipped checks (site cannot be checked for that username) are tracked separately
from results and are not verdicts.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from username_intel.engine.check import CheckResult
from username_intel.engine.common import Verdict
from username_intel.models import Category


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"  # every planned check produced a result or a skip
    CANCELLED = "cancelled"  # stopped early; results so far are kept
    FAILED = "failed"  # the runner itself crashed (not individual check errors)
    INTERRUPTED = "interrupted"  # the process stopped mid-scan (set by storage recovery only)


@dataclass(frozen=True)
class ScanRecord:
    site_id: str
    category: Category
    result: CheckResult
    started_at: datetime
    finished_at: datetime


@dataclass(frozen=True)
class SkippedCheck:
    site_id: str
    site: str
    category: Category
    username: str
    reason: str


@dataclass(frozen=True)
class JobProgress:
    job_id: str
    state: JobState
    total: int
    completed: int
    """Results + skipped."""
    skipped: int
    counts: MappingProxyType[Verdict, int]
    cancel_requested: bool

    @property
    def remaining(self) -> int:
        return self.total - self.completed

    @property
    def fraction(self) -> float:
        return self.completed / self.total if self.total else 1.0


class ResultAggregator:
    def __init__(self) -> None:
        self._records: list[ScanRecord] = []
        self._skipped: list[SkippedCheck] = []
        self._counts: dict[Verdict, int] = dict.fromkeys(Verdict, 0)

    def add(self, record: ScanRecord) -> None:
        self._records.append(record)
        self._counts[record.result.verdict] += 1

    def skip(self, skipped: SkippedCheck) -> None:
        self._skipped.append(skipped)

    @property
    def records(self) -> tuple[ScanRecord, ...]:
        return tuple(self._records)

    @property
    def skipped(self) -> tuple[SkippedCheck, ...]:
        return tuple(self._skipped)

    @property
    def completed(self) -> int:
        return len(self._records) + len(self._skipped)

    def counts(self) -> MappingProxyType[Verdict, int]:
        return MappingProxyType(dict(self._counts))

    def with_verdict(self, verdict: Verdict) -> tuple[ScanRecord, ...]:
        return tuple(r for r in self._records if r.result.verdict is verdict)
