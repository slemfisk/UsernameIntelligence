"""Replay the labeled corpus through the real detection and confidence code (no network).

Each fixture's responses become a ``FetchOutcome`` exactly as the transport would produce it,
so the benchmark measures ``detect()`` + ``score()``: the rules this phase is about. The test
suite separately serves the same responses from a local HTTPS server through the real
transport and checks that both paths give the same verdicts.
"""

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit

import httpx

from username_intel.engine.builder import build_request, site_username
from username_intel.engine.common import HttpResponse
from username_intel.engine.confidence import Effect, score
from username_intel.engine.detection import detect
from username_intel.engine.transport import FetchOutcome, TransportError
from username_intel.engine.url_policy import HostAllowlist, UrlPolicy
from username_intel.evaluation.corpus import CONTROL_NAME
from username_intel.evaluation.models import CaseResult, Corpus, Fixture, FixtureResponse
from username_intel.models import Site

BENCHMARK_VERSION = "1"


def label_digest(corpus: Corpus) -> str:
    """SHA-256 over every fixture's (id, truth, expected): the labels, frozen by a test so they
    can't change without a reviewed edit (evidence and site definitions are not included)."""
    labels = sorted((f.id, f.truth.value, f.expected.value) for f in corpus.fixtures)
    return hashlib.sha256(json.dumps(labels).encode()).hexdigest()


def _host(site: Site) -> str:
    return urlsplit(site.uri_check.replace("{account}", "x")).hostname or ""


def policy_for(sites: list[Site]) -> UrlPolicy:
    return UrlPolicy(HostAllowlist(frozenset(_host(s) for s in sites)))


def _responses(chain: list[FixtureResponse], name: str, host: str) -> tuple[HttpResponse, ...]:
    return tuple(
        HttpResponse(
            f"https://{host}{hop.path}",
            hop.status,
            httpx.Headers(hop.headers),
            hop.body.replace("{account}", name).encode(),
        )
        for hop in chain
    )


def language_of(site: Site) -> str:
    return site.languages[0] if site.languages else "unlabeled"


def replay(site: Site, fixture: Fixture, policy: UrlPolicy | None = None) -> CaseResult:
    policy = policy or policy_for([site])
    host = _host(site)
    name = site_username(site, fixture.username)
    request = build_request(site, fixture.username, policy)
    error = (
        TransportError(fixture.transport_error, "simulated by the benchmark")
        if fixture.transport_error
        else None
    )
    outcome = FetchOutcome(
        request,
        () if error else _responses(fixture.responses, name, host),
        error,
        attempts=1,
        redirect_rejected=fixture.redirect_rejected,
    )
    control = (
        FetchOutcome(
            build_request(site, CONTROL_NAME, policy),
            _responses(fixture.control, CONTROL_NAME, host),
            attempts=1,
        )
        if fixture.control
        else None
    )
    common: dict[str, Any] = {
        "fixture_id": fixture.id,
        "site_id": fixture.site_id,
        "category": site.cat.value,
        "language": language_of(site),
        "scenario": fixture.scenario,
        "truth": fixture.truth,
        "expected": fixture.expected,
    }
    try:
        detection = detect(site, name, outcome, control, CONTROL_NAME if control else "")
    except Exception as e:  # a crash is a finding, never a silent pass
        return CaseResult(
            **common,
            verdict=None,
            confidence=0.0,
            confidence_level="none",
            rule="crashed",
            decisive_signal="none",
            signals=[],
            crashed=type(e).__name__,
        )
    confidence = score(detection.verdict, detection.signals)
    supporting = [c for c in confidence.contributions if c.effect is Effect.SUPPORTS]
    decisive = max(supporting, key=lambda c: c.weight).kind.value if supporting else "none"
    return CaseResult(
        **common,
        verdict=detection.verdict,
        confidence=confidence.score,
        confidence_level=confidence.level,
        rule=str(getattr(detection, "rule", "")),
        decisive_signal=decisive,
        signals=[s.kind.value for s in detection.signals],
    )


def run(corpus: Corpus) -> list[CaseResult]:
    sites = {s.id: s for s in corpus.sites}
    policy = policy_for(corpus.sites)
    return [replay(sites[f.site_id], f, policy) for f in corpus.fixtures]
