"""Dataset audit: hard errors, security exclusions, quality warnings, informational findings.

Read-only: it never modifies the dataset. It validates every site on its own (so one broken
site doesn't hide the rest) and then looks for weaknesses that validation can't reject:
duplicate templates, conflicting or weak signatures, thin known-account coverage, unstable
IDs, missing language metadata.

Severities:
- ``error``: the dataset or a site fails validation; the API refuses to load the dataset.
- ``security``: the site would be excluded or is dangerous (URL policy, forbidden headers,
  regex outside the safe subset).
- ``warning``: detection is likely to be unreliable (weak/conflicting signatures, coverage).
- ``info``: missing metadata that would improve detection or traceability.
"""

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from username_intel.dataset import MAX_DATASET_BYTES, DatasetError, checksum, load_dataset
from username_intel.engine.builder import _FORBIDDEN_HEADERS
from username_intel.evaluation.models import Finding
from username_intel.models import Site, derived_site_id
from username_intel.regex_safety import unsafe_reason

_GENERIC_SIGNATURES = {"<html", "<body", "<div", "<title>", "{", '"', "200", "ok", "true"}


def _f(severity: str, code: str, site: str | None, message: str) -> Finding:
    return Finding(severity=severity, code=code, site=site, message=message)


def _site_findings(site: Site) -> list[Finding]:
    name = site.name
    out: list[Finding] = []
    host = urlsplit(site.uri_check.replace("{account}", "x")).hostname or ""
    if not site.uri_check.startswith("https://"):
        out.append(_f("security", "unsupported_scheme", name, "uri_check is not https"))
    if host.replace(".", "").isdigit() or ":" in host:
        out.append(_f("security", "ip_literal_host", name, "uri_check uses an IP-literal host"))
    if forbidden := sorted(k for k in site.headers or {} if k.lower() in _FORBIDDEN_HEADERS):
        out.append(_f("security", "forbidden_headers", name, f"forbidden headers {forbidden}"))
    if site.charset and (why := unsafe_reason(site.charset)):
        out.append(_f("security", "unsafe_regex", name, f"charset regex: {why}"))

    if not site.e_string:
        out.append(
            _f(
                "warning",
                "missing_existence_signature",
                name,
                "no e_string: existence is decided by the status code alone",
            )
        )
    elif site.e_string.strip().lower() in _GENERIC_SIGNATURES or len(site.e_string.strip()) < 4:
        out.append(
            _f(
                "warning",
                "generic_existence_signature",
                name,
                f"e_string {site.e_string!r} is too generic to identify a profile",
            )
        )
    if not site.m_string and site.e_code == site.m_code:
        out.append(
            _f(
                "warning",
                "missing_not_found_signature",
                name,
                "e_code == m_code and no m_string: not-found can't be recognised",
            )
        )
    if (
        site.e_string
        and site.m_string
        and (site.e_string in site.m_string or site.m_string in site.e_string)
    ):
        out.append(
            _f(
                "warning",
                "conflicting_signatures",
                name,
                "one signature contains the other: both can match the same page",
            )
        )
    if len(site.known) < 2:
        out.append(
            _f(
                "warning",
                "weak_known_coverage",
                name,
                f"{len(site.known)} known account(s); at least 2 are needed to self-test",
            )
        )
    if site.soft_404 and any(len(t.split()) < 2 for t in site.soft_404.titles):
        out.append(
            _f(
                "warning",
                "broad_soft_404_title",
                name,
                "a single-word soft_404 title can match real profile pages",
            )
        )

    if site.id is None:
        out.append(
            _f(
                "info",
                "derived_site_id",
                name,
                f"no explicit id: derived {derived_site_id(name)!r} changes if renamed",
            )
        )
    if site.languages is None:
        out.append(
            _f(
                "info",
                "missing_language",
                name,
                "no languages: only English not-found phrases are used",
            )
        )
    if site.last_verified is None:
        out.append(_f("info", "never_verified", name, "no last_verified date"))
    return out


def audit_data(data: Any) -> list[Finding]:
    """Audit an already-parsed dataset document."""
    findings: list[Finding] = []
    raw_sites = data.get("sites") if isinstance(data, dict) else None
    if not isinstance(raw_sites, list):
        return [_f("error", "invalid_dataset", None, "the document has no 'sites' list")]

    sites: list[Site] = []
    for index, raw in enumerate(raw_sites):
        label = raw.get("name") if isinstance(raw, dict) else None
        label = str(label) if label else f"sites[{index}]"
        try:
            sites.append(Site.model_validate_json(json.dumps(raw)))
        except ValidationError as e:
            for err in e.errors()[:5]:
                where = ".".join(str(x) for x in err["loc"]) or "site"
                severity = "security" if "regex is not allowed" in err["msg"] else "error"
                code = "unsafe_regex" if severity == "security" else "invalid_site"
                findings.append(_f(severity, code, label, f"{where}: {err['msg']}"))

    ids = Counter(s.id or derived_site_id(s.name) for s in sites)
    for site_id, n in sorted(ids.items()):
        if n > 1:
            findings.append(
                _f("error", "duplicate_id", None, f"site id {site_id!r} used {n} times")
            )
    names = Counter(s.name.casefold() for s in sites)
    for name, n in sorted(names.items()):
        if n > 1:
            findings.append(_f("error", "duplicate_name", None, f"name {name!r} used {n} times"))
    templates: dict[str, list[str]] = defaultdict(list)
    for s in sites:
        templates[s.uri_check.lower().rstrip("/")].append(s.name)
    for template, owners in sorted(templates.items()):
        if len(owners) > 1:
            findings.append(
                _f(
                    "warning",
                    "duplicate_url_template",
                    None,
                    f"{template} is checked by {sorted(owners)}",
                )
            )
    for s in sites:
        findings.extend(_site_findings(s))
    order = {"error": 0, "security": 1, "warning": 2, "info": 3}
    return sorted(findings, key=lambda f: (order[f.severity], f.site or "", f.code))


def audit_file(path: Path) -> tuple[list[Finding], str | None, str | None]:
    """(findings, dataset version, sha256); version/sha are None if the file can't be read."""
    try:
        if path.stat().st_size > MAX_DATASET_BYTES:
            return (
                [_f("error", "too_large", None, f"larger than {MAX_DATASET_BYTES} bytes")],
                None,
                None,
            )
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as e:
        return (
            [_f("error", "unreadable", None, f"not readable UTF-8 JSON: {type(e).__name__}")],
            None,
            None,
        )
    findings = audit_data(data)
    digest = checksum(data)
    try:
        load_dataset(path)  # the exact loader the API uses (dataset-level rules too)
    except DatasetError as e:
        if any(f.severity in ("error", "security") for f in findings):
            message = f"the API refuses this dataset ({len(e.errors)} problem(s); see above)"
            findings.insert(0, _f("error", "dataset_rejected", None, message))
        else:
            findings[:0] = [_f("error", "invalid_dataset", None, msg) for msg in e.errors[:20]]
    return findings, digest[:12], digest


def summarize(findings: list[Finding]) -> dict[str, int]:
    counts = Counter(f.severity for f in findings)
    return {s: counts.get(s, 0) for s in ("error", "security", "warning", "info")}
