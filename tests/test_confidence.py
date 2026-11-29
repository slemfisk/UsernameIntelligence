import pytest

from username_intel.engine.common import Signal, SignalKind, Verdict
from username_intel.engine.confidence import DISCLAIMER, WEIGHTS, Effect, score

K = SignalKind
POSITIVE_STRONG = [K.E_STRING_JSON, K.E_STRING_HTML, K.E_STRING_TEXT]
NEGATIVE_STRONG = [K.M_STRING_JSON, K.M_STRING_HTML, K.M_STRING_TEXT, K.SOFT_404]


def sig(kind: SignalKind) -> Signal:
    return Signal(kind, f"detail for {kind}")


def test_every_signal_kind_has_a_weight() -> None:
    assert set(WEIGHTS) == set(SignalKind)
    assert all(0 <= w.weight < 1 for w in WEIGHTS.values())


@pytest.mark.parametrize("kind", POSITIVE_STRONG)
def test_strong_positive_signal_alone(kind: SignalKind) -> None:
    result = score(Verdict.FOUND, [sig(kind)])
    assert result.score == WEIGHTS[kind].weight
    assert result.score >= 0.6
    assert result.contributions[0].effect is Effect.SUPPORTS


@pytest.mark.parametrize("kind", NEGATIVE_STRONG)
def test_strong_negative_signal_alone(kind: SignalKind) -> None:
    result = score(Verdict.NOT_FOUND, [sig(kind)])
    assert result.score == WEIGHTS[kind].weight
    assert result.contributions[0].effect is Effect.SUPPORTS


def test_status_plus_structural_signature_is_high() -> None:
    result = score(Verdict.FOUND, [sig(K.STATUS_EXISTS), sig(K.E_STRING_JSON)])
    assert result.score == round(1 - (1 - 0.35) * (1 - 0.85), 3)
    assert result.level == "high"


def test_status_alone_is_low() -> None:
    result = score(Verdict.FOUND, [sig(K.STATUS_EXISTS)])
    assert result.score == 0.35
    assert result.level == "low"


def test_non_discriminating_status_adds_nothing() -> None:
    base = score(Verdict.FOUND, [sig(K.E_STRING_TEXT)]).score
    assert score(Verdict.FOUND, [sig(K.E_STRING_TEXT), sig(K.STATUS_SHARED)]).score == base


@pytest.mark.parametrize(
    "kind", [K.M_STRING_JSON, K.SOFT_404, K.GENERIC_RESPONSE, K.SUGGESTIVE_BLOCK]
)
def test_contradicting_signal_lowers_found_confidence(kind: SignalKind) -> None:
    base = score(Verdict.FOUND, [sig(K.STATUS_EXISTS), sig(K.E_STRING_JSON)])
    lowered = score(Verdict.FOUND, [sig(K.STATUS_EXISTS), sig(K.E_STRING_JSON), sig(kind)])
    assert lowered.score < base.score
    assert lowered.contributions[-1].effect is Effect.CONTRADICTS


def test_generic_response_does_not_undermine_not_found() -> None:
    base = score(Verdict.NOT_FOUND, [sig(K.STATUS_MISSING)])
    with_generic = score(Verdict.NOT_FOUND, [sig(K.STATUS_MISSING), sig(K.GENERIC_RESPONSE)])
    assert with_generic.score == base.score
    assert with_generic.contributions[-1].effect is Effect.NEUTRAL


def test_more_independent_support_increases_score() -> None:
    one = score(Verdict.FOUND, [sig(K.E_STRING_TEXT)]).score
    two = score(Verdict.FOUND, [sig(K.E_STRING_TEXT), sig(K.PROFILE_METADATA)]).score
    assert two > one


@pytest.mark.parametrize("verdict", [Verdict.UNKNOWN, Verdict.BLOCKED, Verdict.ERROR])
def test_no_existence_confidence_without_a_determination(verdict: Verdict) -> None:
    result = score(verdict, [sig(K.E_STRING_JSON)])
    assert result.score == 0.0
    assert result.level == "none"
    assert result.contributions[0].effect is Effect.NEUTRAL


def test_every_signal_is_explained() -> None:
    signals = [sig(k) for k in SignalKind]
    result = score(Verdict.FOUND, signals)
    assert [c.kind for c in result.contributions] == list(SignalKind)
    assert all(c.explanation == f"detail for {c.kind}" for c in result.contributions)


def test_disclaimer_rejects_identity_interpretation() -> None:
    result = score(Verdict.FOUND, [sig(K.E_STRING_JSON)])
    assert result.disclaimer == DISCLAIMER
    assert "not the probability" in DISCLAIMER
    assert "same person" in DISCLAIMER
