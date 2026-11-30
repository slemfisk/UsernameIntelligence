"""How the confidence score relates to correctness, measured on labeled cases.

What the score is: a heuristic *strength of evidence* in [0, 1], a noisy-OR of fixed signal
weights (engine/confidence.py). Nobody fitted those weights to outcomes, so it is a ranking
signal, not a probability, and this module never turns it into one silently.

What this module does (transparently, with the data it has):
- a reliability table: 10 equal-width confidence bins, each with its mean confidence, the
  observed share of correct decisive answers and a 95% Wilson interval;
- Brier score and expected calibration error (ECE), reported as "if the score were read as a
  probability" diagnostics;
- the false-positive rate among "found" answers per confidence level;
- the confidence distribution per verdict.

Calibration is called statistically justified only for real (live, labeled) data with at least
``MIN_SAMPLES`` decisive answers and ``MIN_PER_BIN`` in every populated bin. The synthetic
corpus never qualifies: its cases are hand-written situations, not a sample of reality.
"""

from collections.abc import Iterable

from username_intel.engine.common import Verdict
from username_intel.evaluation.metrics import DECISIVE, wilson
from username_intel.evaluation.models import Calibration, CaseResult, ReliabilityBin, Truth

BINS = 10
MIN_SAMPLES = 200
MIN_PER_BIN = 30
SCORE_MEANING = (
    "Heuristic strength of evidence in [0, 1] (noisy-OR of fixed signal weights). It ranks how "
    "strongly a response supports its verdict; it is not a calibrated probability of being "
    "correct, and it says nothing about who owns an account."
)


def _correct(case: CaseResult) -> bool:
    return (case.outcome is Verdict.FOUND and case.truth is Truth.EXISTS) or (
        case.outcome is Verdict.NOT_FOUND and case.truth is Truth.MISSING
    )


def _bin(score: float) -> int:
    return min(BINS - 1, int(score * BINS))


def calibrate(cases: Iterable[CaseResult], *, synthetic: bool) -> Calibration:
    all_cases = list(cases)
    decisive = [
        c for c in all_cases if c.outcome in DECISIVE and c.truth is not Truth.INDETERMINATE
    ]
    bins: list[ReliabilityBin] = []
    ece = 0.0
    for i in range(BINS):
        members = [c for c in decisive if _bin(c.confidence) == i]
        n = len(members)
        right = sum(1 for c in members if _correct(c))
        mean_conf = sum(c.confidence for c in members) / n if n else None
        observed = right / n if n else None
        interval = wilson(right, n)
        if n and mean_conf is not None and observed is not None:
            ece += n / len(decisive) * abs(observed - mean_conf)
        bins.append(
            ReliabilityBin(
                lower=i / BINS,
                upper=(i + 1) / BINS,
                count=n,
                mean_confidence=round(mean_conf, 4) if mean_conf is not None else None,
                observed_correct=round(observed, 4) if observed is not None else None,
                ci_low=interval[0] if interval else None,
                ci_high=interval[1] if interval else None,
            )
        )
    brier = (
        round(sum((c.confidence - _correct(c)) ** 2 for c in decisive) / len(decisive), 4)
        if decisive
        else None
    )
    fp_by_level: dict[str, float | None] = {}
    for level in ("high", "medium", "low"):
        found = [c for c in decisive if c.outcome is Verdict.FOUND and c.confidence_level == level]
        wrong = sum(1 for c in found if c.truth is Truth.MISSING)
        fp_by_level[level] = round(wrong / len(found), 4) if found else None
    distribution = {
        v.value: [
            sum(1 for c in all_cases if c.outcome is v and _bin(c.confidence) == i)
            for i in range(BINS)
        ]
        for v in Verdict
    }
    populated = [b for b in bins if b.count]
    justified = (
        not synthetic
        and len(decisive) >= MIN_SAMPLES
        and all(b.count >= MIN_PER_BIN for b in populated)
    )
    if synthetic:
        statement = (
            "Not statistically justified: these are hand-written synthetic cases, not a sample "
            "of real responses. The table checks that higher scores go with correct answers on "
            "known situations; it does not estimate real-world probabilities. Confidence stays "
            "a heuristic evidence strength."
        )
    elif not justified:
        statement = (
            f"Not statistically justified: {len(decisive)} decisive labeled answers (need "
            f"{MIN_SAMPLES}, and {MIN_PER_BIN} in every populated bin). Read the intervals, "
            "not the point estimates."
        )
    else:
        statement = (
            "Enough labeled live answers for a histogram calibration: each bin's observed rate "
            "(with its interval) estimates P(correct | score in bin) for the evaluated sites "
            "only. The stored confidence is unchanged."
        )
    return Calibration(
        score_meaning=SCORE_MEANING,
        decisive_samples=len(decisive),
        bins=bins,
        brier_score=brier,
        expected_calibration_error=round(ece, 4) if decisive else None,
        false_positive_rate_by_level=fp_by_level,
        distribution=distribution,
        statistically_justified=justified,
        statement=statement,
    )
