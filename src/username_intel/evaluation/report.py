"""Assemble, save, load and summarize the versioned quality report."""

import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from username_intel.engine.common import SignalKind
from username_intel.evaluation.calibration import calibrate
from username_intel.evaluation.dataset_quality import summarize
from username_intel.evaluation.metrics import DECISIVE, compute, grouped
from username_intel.evaluation.models import (
    QUALITY_REPORT_FORMAT,
    CaseResult,
    Finding,
    LiveScope,
    Metrics,
    QualityReport,
    SiteDiagnostic,
    Truth,
)
from username_intel.models import Site, derived_site_id

MIN_CASES_PER_CLASS = 2
LIMITATIONS = (
    "The synthetic corpus is hand-written: it checks the detection rules against known "
    "situations. It is not a sample of real sites and says nothing about how often each "
    "situation occurs, so its metrics are not real-world accuracy.",
    "Precision, recall, F1 and accuracy count decisive answers only (found / not_found); "
    "unknown, blocked and error are never counted as negatives. Read them with the "
    "decisive and unknown rates.",
    "Confidence is a heuristic evidence strength, not a calibrated probability (see the "
    "calibration statement).",
    "A site is only as reliable as its definition: a signature that also appears on "
    "not-found pages, or private profiles that look missing, cause errors no detector rule "
    "can fix (the corpus records such cases on purpose).",
    "Sites with fewer than 2 known and 2 missing cases are listed as insufficiently tested; "
    "no reliability is claimed for them.",
)


def _method(site: Site) -> str:
    discriminating = site.e_code != site.m_code
    exist = "signature" if site.e_string else "status only"
    missing = "signature" if site.m_string else ("status only" if discriminating else "none")
    parts = [f"HTTP {site.e_code}/{site.m_code}", f"exists: {exist}", f"missing: {missing}"]
    if site.soft_404:
        parts.append("site soft-404 config")
    return "; ".join(parts)


def _diagnostic(site: Site, cases: list[CaseResult], metrics: Metrics, when: str) -> SiteDiagnostic:
    known = sum(1 for c in cases if c.truth is Truth.EXISTS)
    missing = sum(1 for c in cases if c.truth is Truth.MISSING)
    soft = sum(1 for c in cases if c.rule == "soft_not_found_evidence")
    redirects = [
        c
        for c in cases
        if {SignalKind.REDIRECT_AWAY.value, SignalKind.REDIRECT_ELSEWHERE.value} & set(c.signals)
        or c.rule in ("redirect_not_followed", "redirected_elsewhere")
    ]
    scores = sorted(c.confidence for c in cases if c.outcome in DECISIVE)
    sufficient = known >= MIN_CASES_PER_CLASS and missing >= MIN_CASES_PER_CLASS
    if not sufficient:
        assessment = (
            f"insufficient coverage ({known} known, {missing} missing; need "
            f"{MIN_CASES_PER_CLASS} each): no reliability claim"
        )
    elif metrics.fp or metrics.fn:
        assessment = f"{metrics.fp} false positive(s), {metrics.fn} false negative(s) observed"
    else:
        assessment = f"behaved as labeled on {len(cases)} case(s)"
    return SiteDiagnostic(
        site_id=site.id or derived_site_id(site.name),
        name=site.name,
        category=site.cat.value,
        languages=site.languages or [],
        detection_method=_method(site),
        known_account_cases=known,
        missing_account_cases=missing,
        soft_404_behavior=(
            f"soft-404 recognised in {soft} case(s)" if soft else "no soft-404 case observed"
        ),
        redirect_behavior=(
            f"{len(redirects)} redirecting case(s)" if redirects else "no redirect case observed"
        ),
        confidence=(
            {"min": scores[0], "median": statistics.median(scores), "max": scores[-1]}
            if scores
            else {}
        ),
        false_positives=metrics.fp,
        false_negatives=metrics.fn,
        unknown=metrics.unknown,
        blocked=metrics.blocked,
        errors=metrics.error,
        coverage_sufficient=sufficient,
        assessment=assessment,
        last_evaluated=when,
    )


def build_report(
    cases: Sequence[CaseResult],
    sites: Sequence[Site],
    *,
    kind: str,
    benchmark_version: str,
    corpus_version: str,
    dataset_version: str,
    dataset_sha256: str,
    evaluated_at: str,
    findings: Sequence[Finding] = (),
    **extra: Any,
) -> QualityReport:
    """``extra``: label_digest, evaluation_id, scope, stopped, stop_reason (see QualityReport)."""
    per_site = grouped(cases, lambda c: c.site_id)
    by_site: dict[str, list[CaseResult]] = {}
    for case in cases:
        by_site.setdefault(case.site_id, []).append(case)
    diagnostics = [
        _diagnostic(
            s,
            by_site.get(s.id or derived_site_id(s.name), []),
            per_site.get(s.id or derived_site_id(s.name), compute([])),
            evaluated_at,
        )
        for s in sites
    ]
    return QualityReport(
        kind=kind,
        benchmark_version=benchmark_version,
        corpus_version=corpus_version,
        dataset_version=dataset_version,
        dataset_sha256=dataset_sha256,
        evaluated_at=evaluated_at,
        overall=compute(cases),
        per_site=per_site,
        per_category=grouped(cases, lambda c: c.category),
        per_language=grouped(cases, lambda c: c.language),
        per_signature=grouped(cases, lambda c: c.decisive_signal),
        per_scenario=grouped(cases, lambda c: c.scenario),
        calibration=calibrate(cases, synthetic=kind == "synthetic"),
        sites=diagnostics,
        insufficiently_tested=sorted(d.site_id for d in diagnostics if not d.coverage_sufficient),
        dataset_findings=list(findings),
        cases=list(cases),
        limitations=list(LIMITATIONS),
        **extra,
    )


def save_report(report: QualityReport, path: Path) -> None:
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")


def load_report(path: Path) -> QualityReport:
    """Load a saved report; refuses formats this version doesn't understand."""
    text = path.read_text(encoding="utf-8")
    report = QualityReport.model_validate_json(text)
    if report.format != QUALITY_REPORT_FORMAT:
        raise ValueError(f"unsupported quality report format {report.format!r}")
    return report


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _ci(m: Metrics, name: str) -> str:
    interval = m.intervals.get(name)
    return f"[{interval[0] * 100:.1f}-{interval[1] * 100:.1f}%]" if interval else "[n/a]"


def _scope(scope: LiveScope) -> str:
    return (
        f"Scope: {scope.statement} (authorization {scope.authorization_reference}, "
        f"{scope.granted_on} to {scope.expires_on}; hosts {', '.join(scope.approved_hosts)})"
    )


def summary(report: QualityReport) -> str:
    m = report.overall
    lines = [
        f"Detection quality ({report.kind}) - benchmark v{report.benchmark_version}, "
        f"corpus v{report.corpus_version}, dataset {report.dataset_version}, {report.evaluated_at}",
        *([f"Label digest: {report.label_digest}"] if report.label_digest else []),
        *([f"Evaluation ID: {report.evaluation_id}"] if report.evaluation_id else []),
        *([_scope(report.scope)] if report.scope else []),
        *([f"STOPPED EARLY: {report.stop_reason}"] if report.stopped else []),
        "",
        f"Cases: {m.cases}  found {m.found}  not_found {m.not_found}  unknown {m.unknown}  "
        f"blocked {m.blocked}  error {m.error}",
        f"Against the labels: TP {m.tp}  FP {m.fp}  TN {m.tn}  FN {m.fn}  "
        f"(undecided on labeled cases: {m.undecided_on_labeled}; never counted as negatives)",
        f"Among decisive answers: precision {_pct(m.precision)}  recall {_pct(m.recall)}  "
        f"F1 {_pct(m.f1)}  accuracy {_pct(m.accuracy)}",
        f"Coverage: decisive {_pct(m.decisive_rate)}  unknown {_pct(m.unknown_rate)}  "
        f"blocked {_pct(m.blocked_rate)}  error {_pct(m.error_rate)}  "
        f"recall over all existing accounts {_pct(m.coverage_recall)}",
        f"Answered as each case expects: {m.expected_matches}/{m.cases} "
        f"({_pct(m.expected_agreement)})",
        f"False-positive rate {_pct(m.false_positive_rate)} {_ci(m, 'false_positive_rate')}  "
        f"false-negative rate {_pct(m.false_negative_rate)} {_ci(m, 'false_negative_rate')}",
        f"95% intervals: precision {_ci(m, 'precision')}  recall {_ci(m, 'recall')}  "
        f"unknown rate {_ci(m, 'unknown_rate')}",
        "",
        "Per site:",
    ]
    for d in report.sites:
        lines.append(
            f"  {d.site_id:14} {d.known_account_cases}k/{d.missing_account_cases}m  "
            f"FP {d.false_positives} FN {d.false_negatives} unknown {d.unknown} "
            f"blocked {d.blocked}  - {d.assessment}"
        )
    mismatches = [c for c in report.cases if not c.matches_expected]
    lines += ["", f"Cases not answered as expected: {len(mismatches)}"]
    lines += [
        f"  {c.fixture_id}: expected {c.expected.value}, got {c.outcome.value} ({c.rule})"
        for c in mismatches
    ]
    cal = report.calibration
    lines += [
        "",
        f"Confidence: {cal.score_meaning}",
        f"Calibration over {cal.decisive_samples} decisive answers: Brier "
        f"{cal.brier_score}, ECE {cal.expected_calibration_error}",
        f"  {cal.statement}",
    ]
    if report.dataset_findings:
        counts = summarize(report.dataset_findings)
        lines += ["", "Dataset audit: " + ", ".join(f"{k} {v}" for k, v in counts.items())]
    if report.insufficiently_tested:
        lines += ["", "Insufficiently tested: " + ", ".join(report.insufficiently_tested)]
    lines += ["", "Limitations:"] + [f"  - {x}" for x in report.limitations]
    return "\n".join(lines)
