"""Controlled live evaluation: an explicitly enabled, allowlisted, conservative workflow.

Never runs by default, in CI, or from the API. The operator writes an allowlist and confirms
on the command line that they are authorized to probe those accounts (protocol:
docs/phase-10/live-evaluation-protocol.md):

    {
      "scope": "what is evaluated and why",
      "authorization": {
        "authorized_by": "name or role of whoever signed the written authorization",
        "reference": "where that written authorization is kept (ticket, document ID)",
        "granted_on": "2026-12-01", "expires_on": "2026-12-31",
        "accounts_controlled_by_evaluator": true
      },
      "approved_hosts": ["api.github.com"],
      "sites": [{"site_id": "github", "exists": ["<account you control>", "..."],
                 "missing": ["<name confirmed not to exist>", "..."]}]
    }

Rules (enforced here, not configurable from the allowlist):
- written authorization is mandatory and must be current; every site's request host must be in
  ``approved_hosts``; every site lists both existing and missing usernames (no name in both);
- only sites that are in the loaded dataset and enabled; at most ``MAX_SITES`` sites and
  ``MAX_PER_CLASS`` usernames per class per site; nothing is discovered or added automatically;
- one request at a time, at least ``MIN_GAP_SECONDS`` between requests to a host, no control
  requests, no retries beyond the transport's own bounded policy;
- the whole run STOPS at the first blocked answer (CAPTCHA, challenge, login wall, access
  denial, rate limit) or HTTP 401/403/407/429 of any kind, the first unexpected redirect, or
  the ``MAX_SERVER_ERRORS``-th transport error / HTTP 5xx: nothing tries to get past them;
- the report records an evaluation ID, the scope (never the authorizer's name or a username),
  the dataset version and checksum, and is marked ``live`` so it is never mixed with
  synthetic benchmark results.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from username_intel.engine.check import CheckResult, check_site
from username_intel.engine.common import Verdict
from username_intel.engine.confidence import Effect
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import Fetcher
from username_intel.evaluation.benchmark import language_of
from username_intel.evaluation.models import CaseResult, LiveScope, Truth
from username_intel.scan.registry import RegisteredSite, SiteRegistry

MAX_SITES = 10
MAX_PER_CLASS = 3
MIN_GAP_SECONDS = 2.0
MAX_SERVER_ERRORS = 2
ACCESS_DENIED = frozenset({401, 403, 407, 429})
REDIRECT_RULES = frozenset({"redirect_not_followed", "redirected_elsewhere"})


class AllowlistSite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    site_id: str
    exists: list[str] = Field(default_factory=list, max_length=MAX_PER_CLASS)
    missing: list[str] = Field(default_factory=list, max_length=MAX_PER_CLASS)


class Authorization(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    authorized_by: str = Field(min_length=3, max_length=200)
    reference: str = Field(min_length=3, max_length=200)
    """Where the written authorization is kept (ticket, signed document ID)."""
    granted_on: date
    expires_on: date
    accounts_controlled_by_evaluator: Literal[True]
    """The evaluator controls the existing accounts (or they are the site's own test
    accounts) and confirmed the missing names do not exist."""


class Allowlist(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    scope: str = Field(min_length=10, max_length=1000)
    authorization: Authorization
    approved_hosts: list[str] = Field(min_length=1, max_length=2 * MAX_SITES)
    sites: list[AllowlistSite] = Field(min_length=1, max_length=MAX_SITES)

    def scope_record(self) -> LiveScope:
        return LiveScope(
            statement=self.scope,
            authorization_reference=self.authorization.reference,
            granted_on=self.authorization.granted_on.isoformat(),
            expires_on=self.authorization.expires_on.isoformat(),
            approved_hosts=sorted(self.approved_hosts),
            site_ids=[s.site_id for s in self.sites],
        )


def _host(template: str) -> str:
    return (urlsplit(template.replace("{account}", "x")).hostname or "").lower()


class AllowlistError(ValueError):
    pass


def load_allowlist(path: Path, registry: SiteRegistry) -> Allowlist:
    try:
        allowlist = Allowlist.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, json.JSONDecodeError) as e:
        raise AllowlistError(f"invalid allowlist: {e}") from None
    auth = allowlist.authorization
    today = datetime.now(UTC).date()
    if not auth.granted_on <= today <= auth.expires_on:
        raise AllowlistError(
            f"authorization is not current (valid {auth.granted_on} to {auth.expires_on})"
        )
    approved = {h.lower() for h in allowlist.approved_hosts}
    for entry in allowlist.sites:
        try:
            site = registry.get(entry.site_id).site
        except KeyError:
            raise AllowlistError(f"site {entry.site_id!r} is not an enabled dataset site") from None
        if not entry.exists or not entry.missing:
            raise AllowlistError(
                f"site {entry.site_id!r} must list both existing and missing usernames"
            )
        if set(entry.exists) & set(entry.missing):
            raise AllowlistError(f"site {entry.site_id!r} lists a name as both exists and missing")
        if (host := _host(site.uri_check)) not in approved:
            raise AllowlistError(f"site {entry.site_id!r} requests {host!r}: not in approved_hosts")
    return allowlist


def live_scheduler() -> Scheduler:
    """One request at a time, MIN_GAP_SECONDS apart per host, whatever the dataset says."""
    return Scheduler(global_limit=1, default_limits=HostLimits(1, MIN_GAP_SECONDS))


@dataclass(frozen=True)
class LiveRun:
    cases: list[CaseResult]
    stopped: str | None
    """Why the run stopped early, or None if it completed."""
    evaluation_id: str = ""


def stop_reason(result: CheckResult, server_errors: int) -> str | None:
    """Why the run must stop after this answer (None: carry on)."""
    if result.verdict is Verdict.BLOCKED:
        return f"access control ({result.reason})"
    if result.http_status in ACCESS_DENIED:  # even when detection calls it ambiguous
        return f"access denied (HTTP {result.http_status})"
    if result.rule in REDIRECT_RULES:
        return f"unexpected redirect ({result.rule})"
    if server_errors >= MAX_SERVER_ERRORS:
        return f"{server_errors} transport errors / server errors"
    return None


def _case(entry: RegisteredSite, index: int, truth: Truth, result: CheckResult) -> CaseResult:
    """No username is stored in the report: the allowlist position identifies the case."""
    supporting = [c for c in result.confidence.contributions if c.effect is Effect.SUPPORTS]
    return CaseResult(
        fixture_id=f"live:{entry.id}:{truth.value}:{index}",
        site_id=entry.id,
        category=entry.site.cat.value,
        language=language_of(entry.site),
        scenario=f"live_{truth.value}",
        truth=truth,
        expected=Verdict.FOUND if truth is Truth.EXISTS else Verdict.NOT_FOUND,
        verdict=result.verdict,
        confidence=result.confidence.score,
        confidence_level=result.confidence.level,
        rule=result.rule,
        decisive_signal=max(supporting, key=lambda c: c.weight).kind.value
        if supporting
        else "none",
        signals=[s.kind.value for s in result.signals],
    )


async def run_live(registry: SiteRegistry, allowlist: Allowlist, fetcher: Fetcher) -> LiveRun:
    """``fetcher`` must use ``live_scheduler()`` (the CLI builds it that way)."""
    evaluation_id = uuid.uuid4().hex
    cases: list[CaseResult] = []
    server_errors = 0
    for entry in allowlist.sites:
        site = registry.get(entry.site_id)
        for truth, names in ((Truth.EXISTS, entry.exists), (Truth.MISSING, entry.missing)):
            for index, name in enumerate(names):
                result = await check_site(site.site, name, fetcher, job="live-eval")
                cases.append(_case(site, index, truth, result))
                if result.verdict is Verdict.ERROR or (result.http_status or 0) >= 500:
                    server_errors += 1
                if why := stop_reason(result, server_errors):
                    return LiveRun(
                        cases,
                        f"stopped at {entry.site_id}: {why}; nothing tries to get past it",
                        evaluation_id,
                    )
    return LiveRun(cases, None, evaluation_id)
