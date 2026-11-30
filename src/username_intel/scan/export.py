"""Scan reports: one validated document type, exported as JSON or CSV.

What is exported: job metadata, dataset version + checksum, configuration, counters, and per
check the verdict, confidence, evidence summaries (signal, effect, weight, short detail), HTTP
status, profile URL and timestamps. What never is: response bodies, response/request headers,
cookies. Free-text details are truncated and URL query strings are redacted, because redirect
targets can carry tokens.
"""

import csv
import io
import re
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from username_intel.engine.check import CheckResult
from username_intel.engine.common import SignalKind, Verdict
from username_intel.engine.confidence import DISCLAIMER, Effect
from username_intel.models import Category
from username_intel.scan.job import ScanConfig, ScanJob, utcnow
from username_intel.scan.results import JobState, ScanRecord, SkippedCheck

REPORT_FORMAT: Final = "username-intel-scan/1"
_MAX_DETAIL = 200
_URL_QUERY = re.compile(r"(https?://[^\s'\"?#]+)[?#][^\s'\"]*")


def sanitize(text: str) -> str:
    """Redact URL query strings/fragments and truncate."""
    text = _URL_QUERY.sub(r"\1?[redacted]", text)
    return text if len(text) <= _MAX_DETAIL else text[: _MAX_DETAIL - 1] + "…"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Evidence(_Model):
    signal: str
    effect: str
    weight: float
    detail: str


class Explanation(_Model):
    """Why this verdict (Phase 8). Never contains response bodies or secrets."""

    rule: str
    """The detection rule applied, e.g. "status_and_existence_signature"."""
    decisive: tuple[str, ...]
    """Signals that support the verdict."""
    conflicting: tuple[str, ...]
    """Signals that point the other way (they lower confidence)."""
    uncertainty: str | None
    """Why the result is not a determination (unknown / blocked / error), else None."""
    affected_by_blocking: bool
    """Access control was detected (definitive, or a suggestive marker on the page)."""
    transport_error: str | None


class ResultRow(_Model):
    site_id: str
    site: str
    category: Category
    username: str
    verdict: Verdict
    reason: str
    confidence: float
    confidence_level: str
    evidence: tuple[Evidence, ...]
    http_status: int | None
    url: str | None
    attempts: int
    error_kind: str | None
    started_at: datetime
    finished_at: datetime
    explanation: Explanation | None = None
    """Absent in reports and rows written before Phase 8."""


class SkippedRow(_Model):
    site_id: str
    site: str
    category: Category
    username: str
    reason: str


class ReportConfig(_Model):
    usernames: tuple[str, ...]
    categories: tuple[Category, ...] | None
    include_nsfw: bool
    with_control: bool
    concurrency: int


class ScanReport(_Model):
    format: Literal["username-intel-scan/1"] = REPORT_FORMAT
    job_id: str
    state: JobState
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    exported_at: datetime
    dataset_version: str
    dataset_sha256: str
    config: ReportConfig
    total: int
    completed: int
    counts: dict[Verdict, int]
    skipped_count: int
    results: tuple[ResultRow, ...]
    skipped: tuple[SkippedRow, ...]
    disclaimer: str = (
        "Results are leads to verify, not facts. A username match does not mean the accounts "
        "belong to the same person. " + DISCLAIMER
    )


_UNDECIDED = frozenset({Verdict.UNKNOWN, Verdict.BLOCKED, Verdict.ERROR})


def explain(r: CheckResult) -> Explanation:
    contributions = r.confidence.contributions
    return Explanation(
        rule=r.rule or "unspecified",
        decisive=tuple(c.kind.value for c in contributions if c.effect is Effect.SUPPORTS),
        conflicting=tuple(c.kind.value for c in contributions if c.effect is Effect.CONTRADICTS),
        uncertainty=sanitize(r.reason) if r.verdict in _UNDECIDED else None,
        affected_by_blocking=r.verdict is Verdict.BLOCKED
        or any(s.kind is SignalKind.SUGGESTIVE_BLOCK for s in r.signals),
        transport_error=r.error.kind.value if r.error else None,
    )


def result_row(record: ScanRecord) -> ResultRow:
    r = record.result
    return ResultRow(
        site_id=record.site_id,
        site=r.site,
        category=record.category,
        username=r.username,
        verdict=r.verdict,
        reason=sanitize(r.reason),
        confidence=r.confidence.score,
        confidence_level=r.confidence.level,
        evidence=tuple(
            Evidence(
                signal=c.kind.value,
                effect=c.effect.value,
                weight=c.weight,
                detail=sanitize(c.explanation),
            )
            for c in r.confidence.contributions
        ),
        http_status=r.http_status,
        url=r.url,
        attempts=r.attempts,
        error_kind=r.error.kind.value if r.error else None,
        started_at=record.started_at,
        finished_at=record.finished_at,
        explanation=explain(r),
    )


def skipped_row(s: SkippedCheck) -> SkippedRow:
    return SkippedRow(
        site_id=s.site_id, site=s.site, category=s.category, username=s.username, reason=s.reason
    )


def report_config(cfg: ScanConfig) -> ReportConfig:
    return ReportConfig(
        usernames=cfg.usernames,
        categories=tuple(sorted(cfg.categories)) if cfg.categories is not None else None,
        include_nsfw=cfg.include_nsfw,
        with_control=cfg.with_control,
        concurrency=cfg.concurrency,
    )


def build_report(job: ScanJob) -> ScanReport:
    """Snapshot a job (finished or not) as a report."""
    progress = job.progress()
    return ScanReport(
        job_id=job.id,
        state=job.state,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        exported_at=utcnow(),
        dataset_version=job.dataset_version,
        dataset_sha256=job.dataset_sha256,
        config=report_config(job.config),
        total=progress.total,
        completed=progress.completed,
        counts=dict(progress.counts),
        skipped_count=progress.skipped,
        results=tuple(result_row(r) for r in job.results.records),
        skipped=tuple(skipped_row(s) for s in job.results.skipped),
    )


def to_json(report: ScanReport) -> str:
    return report.model_dump_json(indent=2) + "\n"


def load_report(path: str | Path) -> ScanReport:
    """Read and validate a JSON report written by ``write_json``."""
    return ScanReport.model_validate_json(Path(path).read_bytes())


CSV_COLUMNS = (
    "record_type",
    "job_id",
    "dataset_version",
    "dataset_sha256",
    "exported_at",
    "site_id",
    "site",
    "category",
    "username",
    "verdict",
    "confidence",
    "confidence_level",
    "http_status",
    "url",
    "reason",
    "evidence",
    "attempts",
    "error_kind",
    "started_at",
    "finished_at",
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    # spreadsheet formula injection: usernames/titles can start with "=" etc.
    return "'" + text if text.startswith(_FORMULA_START) else text


def to_csv(report: ScanReport) -> str:
    """One row per result (record_type=result) and per skipped check (record_type=skipped)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    common = (
        report.job_id,
        report.dataset_version,
        report.dataset_sha256,
        report.exported_at.isoformat(),
    )
    row: tuple[object, ...]
    for r in report.results:
        evidence = "; ".join(f"{e.signal}({e.effect}): {e.detail}" for e in r.evidence)
        row = (
            "result", *common, r.site_id, r.site, r.category.value, r.username, r.verdict.value,
            r.confidence, r.confidence_level, r.http_status, r.url, r.reason, evidence,
            r.attempts, r.error_kind, r.started_at.isoformat(), r.finished_at.isoformat(),
        )  # fmt: skip
        writer.writerow(_cell(v) for v in row)
    for s in report.skipped:
        row = (
            "skipped", *common, s.site_id, s.site, s.category.value, s.username, "", "", "",
            "", "", s.reason, "", "", "", "", "",
        )  # fmt: skip
        writer.writerow(_cell(v) for v in row)
    return out.getvalue()


def write_json(report: ScanReport, path: str | Path) -> None:
    Path(path).write_text(to_json(report), encoding="utf-8", newline="\n")


def write_csv(report: ScanReport, path: str | Path) -> None:
    # UTF-8 with BOM so Excel on Windows detects the encoding; csv module controls newlines
    Path(path).write_text(to_csv(report), encoding="utf-8-sig", newline="")
