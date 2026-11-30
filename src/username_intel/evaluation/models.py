"""Models for labeled fixtures, per-case outcomes, metrics and the versioned quality report."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from username_intel.engine.common import Verdict
from username_intel.engine.transport import ErrorKind
from username_intel.models import Site

QUALITY_REPORT_FORMAT = "username-intel-quality/1"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Truth(StrEnum):
    """What is actually true about the account (the label), independent of any detector."""

    EXISTS = "exists"
    MISSING = "missing"
    INDETERMINATE = "indeterminate"
    """The response can't tell (login wall, challenge, transport failure)."""


class FixtureResponse(_Model):
    path: str
    """Request path that produced this response, e.g. "/jsonapi/alice"."""
    status: int
    headers: dict[str, str] = Field(default_factory=dict)
    body: str = ""
    """``{account}`` is replaced with the username as sent to the site."""


class Fixture(_Model):
    """One labeled case: a username on a synthetic site and the exact responses it gets."""

    id: str
    site_id: str
    username: str
    truth: Truth
    expected: Verdict
    """What a correct, conservative detector answers given ONLY this evidence. It can differ
    from the truth: ambiguous evidence should give unknown, a login wall blocked."""
    scenario: str
    responses: list[FixtureResponse] = Field(min_length=0)
    control: list[FixtureResponse] | None = None
    """Responses for the random control username (sites checked with a control)."""
    redirect_rejected: str | None = None
    transport_error: ErrorKind | None = None
    replay_only: bool = False
    """Can't be served by the local HTTPS mock server (e.g. a transport failure)."""
    note: str = ""


class Corpus(_Model):
    version: str
    sites: list[Site]
    fixtures: list[Fixture]


class CaseResult(_Model):
    fixture_id: str
    site_id: str
    category: str
    language: str
    scenario: str
    truth: Truth
    expected: Verdict
    verdict: Verdict | None
    """None if the detector crashed (counted as an error)."""
    confidence: float
    confidence_level: str
    rule: str
    decisive_signal: str
    """The strongest signal supporting the verdict ("none" for unknown/blocked/error)."""
    signals: list[str]
    crashed: str | None = None

    @property
    def outcome(self) -> Verdict:
        return self.verdict if self.verdict is not None else Verdict.ERROR

    @property
    def matches_expected(self) -> bool:
        return self.outcome is self.expected


class Metrics(_Model):
    """Confusion counts against the TRUTH label, plus coverage rates.

    - The confusion matrix uses only decisive answers (found / not_found) on cases whose
      truth is exists or missing: TP = found & exists, FP = found & missing,
      TN = not_found & missing, FN = not_found & exists.
    - unknown, blocked and error answers are NEVER counted as negatives; they appear only in
      the rates (share of all cases) and in ``undecided_on_labeled``.
    - precision, recall, F1 and accuracy are therefore "among decisive answers"; read them
      together with ``decisive_rate`` (and ``coverage_recall``), never alone.
    """

    cases: int
    found: int
    not_found: int
    unknown: int
    blocked: int
    error: int
    tp: int
    fp: int
    tn: int
    fn: int
    undecided_on_labeled: int
    """unknown/blocked/error answers on cases whose truth is exists or missing."""
    expected_matches: int
    precision: float | None
    recall: float | None
    f1: float | None
    accuracy: float | None
    coverage_recall: float | None
    """TP / all cases whose truth is exists (undecided answers count as misses here)."""
    decisive_rate: float | None
    unknown_rate: float | None
    blocked_rate: float | None
    error_rate: float | None
    expected_agreement: float | None
    """Share of cases answered exactly as the fixture expects (includes unknown/blocked)."""
    false_positive_rate: float | None = None
    """FP / (FP + TN): share of decisive answers on missing accounts that said "found"."""
    false_negative_rate: float | None = None
    """FN / (FN + TP): share of decisive answers on existing accounts that said "not_found"."""
    intervals: dict[str, list[float] | None] = Field(default_factory=dict)
    """95% Wilson intervals [low, high] for every proportion above (None: no data). F1 is not a
    simple proportion and gets no interval."""


class ReliabilityBin(_Model):
    lower: float
    upper: float
    count: int
    mean_confidence: float | None
    observed_correct: float | None
    ci_low: float | None
    """95% Wilson interval of observed_correct: wide intervals mean too little data."""
    ci_high: float | None


class Calibration(_Model):
    """Confidence analysis over decisive answers on labeled (exists/missing) cases."""

    score_meaning: str
    decisive_samples: int
    bins: list[ReliabilityBin]
    brier_score: float | None
    expected_calibration_error: float | None
    false_positive_rate_by_level: dict[str, float | None]
    distribution: dict[str, list[int]]
    """Histogram (10 bins of width 0.1) of confidence per verdict."""
    statistically_justified: bool
    statement: str


class SiteDiagnostic(_Model):
    site_id: str
    name: str
    category: str
    languages: list[str]
    detection_method: str
    known_account_cases: int
    missing_account_cases: int
    soft_404_behavior: str
    redirect_behavior: str
    confidence: dict[str, float]
    """min / median / max of decisive confidence (empty if none)."""
    false_positives: int
    false_negatives: int
    unknown: int
    blocked: int
    errors: int
    coverage_sufficient: bool
    assessment: str
    last_evaluated: str


class Finding(_Model):
    severity: str
    """error | security | warning | info"""
    code: str
    site: str | None
    message: str


class LiveScope(_Model):
    """The approved scope of a live evaluation, as recorded in its report (no names)."""

    statement: str
    authorization_reference: str
    granted_on: str
    expires_on: str
    approved_hosts: list[str]
    site_ids: list[str]


class QualityReport(_Model):
    format: str = QUALITY_REPORT_FORMAT
    kind: str
    """synthetic (local benchmark) or live (authorized, allowlisted evaluation)."""
    benchmark_version: str
    corpus_version: str
    dataset_version: str
    dataset_sha256: str
    evaluated_at: str
    overall: Metrics
    per_site: dict[str, Metrics]
    per_category: dict[str, Metrics]
    per_language: dict[str, Metrics]
    per_signature: dict[str, Metrics]
    per_scenario: dict[str, Metrics]
    calibration: Calibration
    sites: list[SiteDiagnostic]
    insufficiently_tested: list[str]
    dataset_findings: list[Finding]
    cases: list[CaseResult]
    limitations: list[str]
    label_digest: str | None = None
    """SHA-256 of the corpus labels (synthetic reports; see benchmark.label_digest)."""
    evaluation_id: str | None = None
    scope: LiveScope | None = None
    """Live reports: the approved scope the run was validated against."""
    stopped: bool = False
    stop_reason: str | None = None
