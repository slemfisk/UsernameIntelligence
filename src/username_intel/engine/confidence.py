"""Evidence-based confidence for a FOUND / NOT_FOUND verdict, with an explanation per signal.

Each signal kind has a fixed weight in ``WEIGHTS``. Signals that support the verdict combine by
noisy-OR (``1 - prod(1 - w)``); signals that contradict or undermine it then scale the result
down by ``prod(1 - w)``. The score is a heuristic strength-of-evidence measure in [0, 1].

It is NOT a calibrated probability, and it says nothing about whether accounts with the same
username on different sites belong to the same person.
"""

from dataclasses import dataclass
from enum import StrEnum

from username_intel.engine.common import Signal, SignalKind, Verdict

DISCLAIMER = (
    "Confidence measures how strongly this site's response indicates that an account with "
    "this username exists (or does not). It is not the probability that accounts with the "
    "same username on different sites belong to the same person."
)

_F, _N = Verdict.FOUND, Verdict.NOT_FOUND


@dataclass(frozen=True)
class Weight:
    weight: float
    supports: Verdict | None
    """The verdict this signal is evidence for (None: it only undermines)."""
    undermines: frozenset[Verdict] = frozenset()


WEIGHTS: dict[SignalKind, Weight] = {
    SignalKind.STATUS_EXISTS: Weight(0.35, _F),
    SignalKind.STATUS_MISSING: Weight(0.35, _N),
    SignalKind.STATUS_SHARED: Weight(0.0, None),
    SignalKind.E_STRING_JSON: Weight(0.85, _F),
    SignalKind.E_STRING_HTML: Weight(0.75, _F),
    SignalKind.E_STRING_TEXT: Weight(0.6, _F),
    SignalKind.M_STRING_JSON: Weight(0.85, _N),
    SignalKind.M_STRING_HTML: Weight(0.75, _N),
    SignalKind.M_STRING_TEXT: Weight(0.6, _N),
    SignalKind.PROFILE_METADATA: Weight(0.4, _F),
    SignalKind.SOFT_404: Weight(0.6, _N),
    SignalKind.SOFT_404_SITE: Weight(0.75, _N),
    SignalKind.REDIRECT_AWAY: Weight(0.5, _N),
    SignalKind.REDIRECT_ELSEWHERE: Weight(0.3, None, frozenset({_F})),
    SignalKind.GENERIC_RESPONSE: Weight(0.8, None, frozenset({_F})),
    SignalKind.SUGGESTIVE_BLOCK: Weight(0.3, None, frozenset({_F, _N})),
}


class Effect(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    NEUTRAL = "neutral"


@dataclass(frozen=True)
class Contribution:
    kind: SignalKind
    effect: Effect
    weight: float
    explanation: str


@dataclass(frozen=True)
class Confidence:
    score: float
    level: str  # "high" | "medium" | "low" | "none"
    contributions: tuple[Contribution, ...]
    disclaimer: str = DISCLAIMER


def _level(score: float) -> str:
    return "high" if score >= 0.8 else "medium" if score >= 0.5 else "low" if score > 0 else "none"


def score(verdict: Verdict, signals: tuple[Signal, ...] | list[Signal]) -> Confidence:
    opposite = {_F: _N, _N: _F}.get(verdict)
    contributions: list[Contribution] = []
    support, against = 1.0, 1.0
    for signal in signals:
        w = WEIGHTS[signal.kind]
        if opposite is None:
            effect = Effect.NEUTRAL
        elif w.supports is verdict:
            effect = Effect.SUPPORTS
            support *= 1 - w.weight
        elif w.supports is opposite or verdict in w.undermines:
            effect = Effect.CONTRADICTS
            against *= 1 - w.weight
        else:
            effect = Effect.NEUTRAL
        contributions.append(Contribution(signal.kind, effect, w.weight, signal.detail))
    value = 0.0 if opposite is None else round((1 - support) * against, 3)
    return Confidence(value, _level(value), tuple(contributions))
