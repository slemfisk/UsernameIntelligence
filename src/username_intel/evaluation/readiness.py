"""Per-site release readiness of a dataset (``username-intel dataset readiness``, the API's
``GET /api/v1/datasets/readiness`` and the dashboard's Dataset page).

Deterministic: the status follows from the dataset file and, optionally, one live evaluation
report; nothing in the dataset can raise it (``status``, ``last_verified`` and ``verified_by``
are self-reported and ignored here). Warnings are never promoted to success.

Statuses, worst first:
- ``rejected``: a validation error or security finding; the API will not use it as is.
- ``excluded``: valid, but the URL policy excludes it (or it is disabled).
- ``needs_work``: usable, with quality warnings (weak signatures, thin coverage).
- ``unverified``: no warnings, but at least one verification gap (see ``verification_gaps``).
- ``verified``: no gaps: explicit ID, declared languages, existence AND not-found definitions,
  >= 2 known and >= 2 ``missing_test`` accounts, and a clean authorized live evaluation of
  this exact dataset (same SHA-256) with >= 2 correct decisive answers per class.
"""

import json
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from username_intel.dataset import DatasetError
from username_intel.engine.common import Verdict
from username_intel.engine.url_policy import UrlPolicy
from username_intel.evaluation.dataset_quality import audit_file
from username_intel.evaluation.models import CaseResult, QualityReport, Truth
from username_intel.models import Site, derived_site_id
from username_intel.regex_safety import unsafe_reason
from username_intel.scan.registry import SiteRegistry

MIN_PER_CLASS = 2
STATUSES = ("rejected", "excluded", "needs_work", "unverified", "verified")
WEAK_DEFINITION = {
    "missing_existence_signature",
    "generic_existence_signature",
    "missing_not_found_signature",
    "conflicting_signatures",
    "broad_soft_404_title",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SiteReadiness(_Model):
    site_id: str
    name: str
    explicit_id: bool
    languages: list[str]
    known_accounts: int
    missing_test_accounts: int
    existence_signature: str
    not_found_signature: str
    regex: str
    url_policy: str
    last_verified: str | None
    """The dataset's own claim (self-reported); shown, never used to decide the status."""
    last_evaluation: str
    reliability_evidence: str
    warnings: list[str]
    verification_gaps: list[str]
    """Everything still missing before this site could be ``verified``."""
    status: str


class DatasetReadiness(_Model):
    dataset_version: str | None
    dataset_sha256: str | None
    refused: bool
    """The dataset fails validation: the API refuses it and no site is usable."""
    live_report: str | None
    """evaluated_at of the live report used as evidence (None: no live evidence)."""
    live_report_ignored: str | None
    """Why a supplied live report was not used (wrong kind or another dataset version)."""
    totals: dict[str, int]
    last_verified: str | None
    sites: list[SiteReadiness]


def _signature(text: str, status_only: bool) -> str:
    if text:
        return "structural/text signature"
    return "status code only" if status_only else "none"


def _correct(cases: list[CaseResult], truth: Truth, verdict: Verdict) -> int:
    return sum(1 for c in cases if c.truth is truth and c.verdict is verdict)


def assess_dataset(
    dataset_path: Path, live: QualityReport | None = None, policy: UrlPolicy | None = None
) -> DatasetReadiness:
    """``policy``: the URL policy the caller actually runs with (the API passes its own), so
    "excluded" means the same thing here as in the running service. Default: production's."""
    findings, version, sha256 = audit_file(dataset_path)
    ignored = None
    if live is not None and live.kind != "live":
        ignored = "not a live evaluation report"
    elif live is not None and live.dataset_sha256 != sha256:
        ignored = f"evaluated dataset {live.dataset_version}, not this one"
    if ignored:
        live = None
    by_site: dict[str, list[str]] = {}
    blocking: set[str] = set()
    for f in findings:
        if f.site:
            by_site.setdefault(f.site, []).append(f"{f.severity}: {f.code}")
            if f.severity in ("error", "security"):
                blocking.add(f.site)
    rows: list[SiteReadiness] = []
    refused = False
    try:
        registry = SiteRegistry.from_path(dataset_path, policy=policy)
    except DatasetError:
        refused = True  # the audit says why; nothing is ready
    else:
        excluded = {e.name: e.reason for e in registry.excluded}
        cases: dict[str, list[CaseResult]] = {}
        for case in live.cases if live else []:
            cases.setdefault(case.site_id, []).append(case)
        rows = [
            _one(
                site,
                by_site.get(site.name, []),
                site.name in blocking,
                excluded.get(site.name),
                cases.get(site.id or derived_site_id(site.name), []),
                live,
            )
            for site in registry.loaded.dataset.sites
        ]
    statuses = Counter(r.status for r in rows)
    codes = Counter(f.code for f in findings if f.site)
    totals = {
        "total": len(rows) if not refused else _raw_site_count(dataset_path),
        "enabled": sum(1 for r in rows if r.status not in ("rejected", "excluded")),
        **{s: statuses.get(s, 0) for s in STATUSES},
        "rejected": statuses.get("rejected", 0) if not refused else len(blocking),
        "missing_explicit_id": sum(1 for r in rows if not r.explicit_id),
        "missing_languages": sum(1 for r in rows if not r.languages),
        "missing_not_found_definition": sum(1 for r in rows if r.not_found_signature == "none"),
        "weak_detection_definition": sum(
            1 for r in rows if any(w.split(": ", 1)[-1] in WEAK_DEFINITION for w in r.warnings)
        ),
        "fewer_than_2_missing_test_accounts": sum(
            1 for r in rows if r.missing_test_accounts < MIN_PER_CLASS
        ),
        "url_policy_failures": sum(1 for r in rows if r.status == "excluded"),
        "regex_policy_failures": codes.get("unsafe_regex", 0),
        "missing_live_evidence": sum(1 for r in rows if r.last_evaluation == "never"),
    }
    dates = [r.last_verified for r in rows if r.last_verified]
    return DatasetReadiness(
        dataset_version=version,
        dataset_sha256=sha256,
        refused=refused,
        live_report=live.evaluated_at if live else None,
        live_report_ignored=ignored,
        totals=totals,
        last_verified=max(dates) if dates else None,
        sites=rows,
    )


def _raw_site_count(path: Path) -> int:
    try:
        sites = json.loads(path.read_bytes().decode("utf-8-sig")).get("sites", [])
    except (OSError, ValueError, AttributeError, RecursionError):
        return 0
    return len(sites) if isinstance(sites, list) else 0


def assess(dataset_path: Path, live: QualityReport | None = None) -> list[SiteReadiness]:
    return assess_dataset(dataset_path, live).sites


def _one(
    site: Site,
    warnings: list[str],
    blocked: bool,
    exclusion: str | None,
    cases: list[CaseResult],
    live: QualityReport | None,
) -> SiteReadiness:
    discriminating = site.e_code != site.m_code
    existence = _signature(site.e_string, discriminating)
    not_found = _signature(site.m_string, discriminating)
    missing_tests = len(site.missing_test or [])
    gaps: list[str] = []
    if site.id is None:
        gaps.append("no explicit stable id")
    if not site.languages:
        gaps.append("no declared languages")
    if existence == "none" or not_found == "none":
        gaps.append("no existence or no not-found definition")
    if len(site.known) < MIN_PER_CLASS:
        gaps.append(f"fewer than {MIN_PER_CLASS} known accounts")
    if missing_tests < MIN_PER_CLASS:
        gaps.append(f"fewer than {MIN_PER_CLASS} missing_test accounts")
    evidence, last_eval = "none: no authorized live evaluation of this site", "never"
    if live is not None and cases:
        last_eval = live.evaluated_at
        found = _correct(cases, Truth.EXISTS, Verdict.FOUND)
        absent = _correct(cases, Truth.MISSING, Verdict.NOT_FOUND)
        wrong = sum(1 for c in cases if c.verdict is not c.expected)
        evidence = (
            f"live: {found} existing found, {absent} missing not_found, "
            f"{wrong} case(s) not answered as expected"
        )
        if found < MIN_PER_CLASS or absent < MIN_PER_CLASS or wrong:
            gaps.append("live evaluation not clean (needs 2 correct per class, none wrong)")
    else:
        gaps.append("no authorized live evaluation")
    real_warnings = [w for w in warnings if not w.startswith("info:")]
    if blocked:
        status = "rejected"
    elif exclusion:
        status = "excluded"
    elif real_warnings:
        status = "needs_work"
    elif gaps:
        status = "unverified"
    else:
        status = "verified"
    return SiteReadiness(
        site_id=site.id or derived_site_id(site.name),
        name=site.name,
        explicit_id=site.id is not None,
        languages=site.languages or [],
        known_accounts=len(site.known),
        missing_test_accounts=missing_tests,
        existence_signature=existence,
        not_found_signature=not_found,
        regex="none"
        if not site.charset
        else ("rejected" if unsafe_reason(site.charset) else "safe subset"),
        url_policy=f"excluded: {exclusion}" if exclusion else "compatible",
        last_verified=site.last_verified.isoformat() if site.last_verified else None,
        last_evaluation=last_eval,
        reliability_evidence=evidence,
        warnings=warnings,
        verification_gaps=gaps,
        status=status,
    )


def render(report: DatasetReadiness) -> str:
    t = report.totals
    if report.refused:
        return (
            f"Dataset refused: {t['rejected']} site(s) with errors or security findings; "
            "no site is usable (run dataset audit)"
        )
    lines = [
        f"Dataset readiness ({report.dataset_version}): "
        + ", ".join(f"{s} {t[s]}" for s in STATUSES)
        + f" of {t['total']} site(s), {t['enabled']} enabled",
        "Gaps: "
        + ", ".join(
            f"{k.replace('_', ' ')} {t[k]}"
            for k in (
                "missing_explicit_id",
                "missing_languages",
                "missing_not_found_definition",
                "weak_detection_definition",
                "fewer_than_2_missing_test_accounts",
                "url_policy_failures",
                "regex_policy_failures",
                "missing_live_evidence",
            )
        ),
        f"Live evidence: {report.live_report or 'none'}"
        + (f" (report ignored: {report.live_report_ignored})" if report.live_report_ignored else "")
        + f"; latest self-reported last_verified: {report.last_verified or 'none'}",
    ]
    for row in report.sites:
        lines.append(
            f"  {row.site_id:20} {row.status:11} id={'explicit' if row.explicit_id else 'derived'}"
            f" lang={','.join(row.languages) or '-'} known={row.known_accounts}"
            f" missing-tests={row.missing_test_accounts} regex={row.regex}"
            f" policy={row.url_policy} evidence={row.reliability_evidence}"
        )
        if row.verification_gaps:
            lines.append(f"  {'':20} gaps: {'; '.join(row.verification_gaps)}")
    return "\n".join(lines)
