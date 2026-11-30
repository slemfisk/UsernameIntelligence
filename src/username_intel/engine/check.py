"""Check one username on one site: build -> fetch -> detect -> score. Not a scanning runner."""

import secrets
import string
from contextlib import suppress
from dataclasses import dataclass

from username_intel.engine.builder import (
    NotApplicableError,
    build_request,
    fill_template,
    site_username,
)
from username_intel.engine.common import Signal, Verdict
from username_intel.engine.confidence import Confidence, score
from username_intel.engine.detection import DecisionRule, detect
from username_intel.engine.transport import Fetcher, TransportError
from username_intel.engine.url_policy import PolicyViolationError
from username_intel.models import Site


@dataclass(frozen=True)
class CheckResult:
    site: str
    username: str
    verdict: Verdict
    reason: str
    confidence: Confidence
    signals: tuple[Signal, ...]
    http_status: int | None
    url: str | None
    """User-facing profile URL (uri_pretty, else uri_check). A lead to verify, not a fact."""
    attempts: int
    error: TransportError | None
    rule: str = ""
    """The DecisionRule that produced the verdict (Phase 8; empty for older callers)."""


def random_username(length: int = 12) -> str:
    """A control username that almost certainly does not exist anywhere."""
    alphabet = string.ascii_lowercase + string.digits
    return "zq" + "".join(secrets.choice(alphabet) for _ in range(length - 2))


def _display_url(site: Site, name: str, fallback: str) -> str:
    if site.uri_pretty:
        with suppress(NotApplicableError):
            return fill_template(site.uri_pretty, name)
    return fallback


async def check_site(
    site: Site, username: str, fetcher: Fetcher, *, job: object, with_control: bool = False
) -> CheckResult:
    """Raises UsernameError / NotApplicableError when the site can't be checked for this name;
    every network or policy problem is reported as an ERROR result instead."""
    name = site_username(site, username)
    try:
        request = build_request(site, username, fetcher.policy)
    except PolicyViolationError as e:
        reason = f"site definition violates the URL policy: {e}"
        return CheckResult(
            site.name,
            name,
            Verdict.ERROR,
            reason,
            score(Verdict.ERROR, []),
            (),
            None,
            None,
            0,
            None,
            DecisionRule.SITE_DEFINITION_REJECTED,
        )

    outcome = await fetcher.fetch(request, job=job)
    control = control_name = None
    if with_control and outcome.error is None:
        control_name = random_username()
        control = await fetcher.fetch(build_request(site, control_name, fetcher.policy), job=job)

    detection = detect(site, name, outcome, control, control_name or "")
    final = outcome.final
    return CheckResult(
        site=site.name,
        username=name,
        verdict=detection.verdict,
        reason=detection.reason,
        confidence=score(detection.verdict, detection.signals),
        signals=detection.signals,
        http_status=final.status if final else None,
        url=_display_url(site, name, request.url),
        attempts=outcome.attempts,
        error=outcome.error,
        rule=detection.rule,
    )
