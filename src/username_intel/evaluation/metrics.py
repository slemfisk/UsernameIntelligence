"""Detection metrics. See ``models.Metrics`` for exactly which outcomes each one includes."""

import math
from collections import defaultdict
from collections.abc import Callable, Iterable

from username_intel.engine.common import Verdict
from username_intel.evaluation.models import CaseResult, Metrics, Truth

DECISIVE = (Verdict.FOUND, Verdict.NOT_FOUND)


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval: honest for small samples and for 0% / 100%."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def compute(cases: Iterable[CaseResult]) -> Metrics:
    results = list(cases)
    by = {v: sum(1 for c in results if c.outcome is v) for v in Verdict}
    tp = sum(1 for c in results if c.outcome is Verdict.FOUND and c.truth is Truth.EXISTS)
    fp = sum(1 for c in results if c.outcome is Verdict.FOUND and c.truth is Truth.MISSING)
    tn = sum(1 for c in results if c.outcome is Verdict.NOT_FOUND and c.truth is Truth.MISSING)
    fn = sum(1 for c in results if c.outcome is Verdict.NOT_FOUND and c.truth is Truth.EXISTS)
    labeled = [c for c in results if c.truth is not Truth.INDETERMINATE]
    undecided = sum(1 for c in labeled if c.outcome not in DECISIVE)
    exists = sum(1 for c in results if c.truth is Truth.EXISTS)
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if precision is not None and recall is not None and precision + recall > 0
        else None
    )
    n = len(results)
    decided = by[Verdict.FOUND] + by[Verdict.NOT_FOUND]
    proportions = {
        "precision": (tp, tp + fp),
        "recall": (tp, tp + fn),
        "accuracy": (tp + tn, tp + tn + fp + fn),
        "coverage_recall": (tp, exists),
        "false_positive_rate": (fp, fp + tn),
        "false_negative_rate": (fn, fn + tp),
        "decisive_rate": (decided, n),
        "unknown_rate": (by[Verdict.UNKNOWN], n),
        "blocked_rate": (by[Verdict.BLOCKED], n),
        "error_rate": (by[Verdict.ERROR], n),
        "expected_agreement": (sum(1 for c in results if c.matches_expected), n),
    }
    intervals: dict[str, list[float] | None] = {}
    for name, (num, den) in proportions.items():
        interval = wilson(num, den)
        intervals[name] = list(interval) if interval else None
    return Metrics(
        cases=n,
        found=by[Verdict.FOUND],
        not_found=by[Verdict.NOT_FOUND],
        unknown=by[Verdict.UNKNOWN],
        blocked=by[Verdict.BLOCKED],
        error=by[Verdict.ERROR],
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        undecided_on_labeled=undecided,
        expected_matches=sum(1 for c in results if c.matches_expected),
        precision=precision,
        recall=recall,
        f1=f1,
        accuracy=_ratio(tp + tn, tp + tn + fp + fn),
        coverage_recall=_ratio(tp, exists),
        decisive_rate=_ratio(by[Verdict.FOUND] + by[Verdict.NOT_FOUND], n),
        unknown_rate=_ratio(by[Verdict.UNKNOWN], n),
        blocked_rate=_ratio(by[Verdict.BLOCKED], n),
        error_rate=_ratio(by[Verdict.ERROR], n),
        expected_agreement=_ratio(sum(1 for c in results if c.matches_expected), n),
        false_positive_rate=_ratio(fp, fp + tn),
        false_negative_rate=_ratio(fn, fn + tp),
        intervals=intervals,
    )


def grouped(cases: Iterable[CaseResult], key: Callable[[CaseResult], str]) -> dict[str, Metrics]:
    groups: dict[str, list[CaseResult]] = defaultdict(list)
    for case in cases:
        groups[key(case)].append(case)
    return {name: compute(group) for name, group in sorted(groups.items())}
