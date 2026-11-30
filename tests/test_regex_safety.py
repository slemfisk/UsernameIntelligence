"""Phase 8: dataset-controlled regexes are a backtracking-bounded subset; inputs are capped."""

import re
import time

import pytest

from username_intel.engine.builder import NotApplicableError, UsernameError, site_username
from username_intel.regex_safety import (
    MAX_INPUT_LENGTH,
    MAX_PATTERN_LENGTH,
    bounded_fullmatch,
    unsafe_reason,
)

from factories import site_model


@pytest.mark.parametrize(
    "pattern",
    [
        "^[A-Za-z0-9-]+$",
        "^[a-z][a-z0-9_]{2,15}$",
        r"^[\w.]+$",
        r"^\d{4,10}$",
        "[^/ ]+",
        "^[]a-z]+$",  # a literal ] first in a class
        r"^[a-z]+\.?[a-z]*$",
        "^.{1,30}$",
        "^[a-z]+?$",  # lazy
    ],
)
def test_safe_subset_accepts_ordinary_charsets(pattern: str) -> None:
    assert unsafe_reason(pattern) is None


@pytest.mark.parametrize(
    ("pattern", "why"),
    [
        ("^(a+)+$", "groups"),  # the classic catastrophic pattern
        ("^(a|aa)*$", "groups"),
        ("^(?=a)a+$", "groups"),
        (r"^(a)\1$", "groups"),
        (r"^a\1$", "backreferences"),
        (r"^\bfoo$", "backreferences"),
        ("^a|b$", "alternation"),
        ("^a**$", "nested or repeated"),
        ("^a+*$", "nested or repeated"),
        ("^*a$", "without a preceding"),
        ("^a{1,$", "malformed"),
        ("^[[:alpha:]]+$", "nested"),
        ("^[a-z$", "unterminated"),
        ("^a^b$", "anchors"),
        ("^a*b*c*d*$", "more than 3"),
        ("^" + "a?" * 20 + "a" * 20 + "$", "more than 3"),  # exponential optional chain
        (r"^\pL+$", "named escapes"),
        (r"^\q$", "not an allowed escape"),
        ("^" + "a" * MAX_PATTERN_LENGTH + "$", "longer than"),
    ],
)
def test_dangerous_or_unsupported_constructs_are_rejected(pattern: str, why: str) -> None:
    reason = unsafe_reason(pattern)
    assert reason is not None
    assert why in reason


def test_catastrophic_pattern_never_reaches_the_engine() -> None:
    with pytest.raises(ValueError, match="charset regex is not allowed: groups"):
        site_model(charset="^(a+)+$", known=["aaa"])


@pytest.mark.parametrize(
    "pattern",
    ["^[a-z]*[a-z]*[a-z]*!$", "^.*.*.*!$", "^a?a?a?" + "a" * 50 + "$", r"^\w+\w+\w+$"],
)
def test_worst_allowed_patterns_stay_fast_at_the_input_cap(pattern: str) -> None:
    assert unsafe_reason(pattern) is None
    for text in ("a" * MAX_INPUT_LENGTH, "a" * (MAX_INPUT_LENGTH - 1) + "#"):
        start = time.perf_counter()
        bounded_fullmatch(pattern, text)
        assert time.perf_counter() - start < 0.5, (pattern, len(text))


def test_input_cap() -> None:
    assert bounded_fullmatch("^a+$", "a" * MAX_INPUT_LENGTH)
    assert not bounded_fullmatch("^a+$", "a" * (MAX_INPUT_LENGTH + 1))  # never even tried


def test_builder_applies_the_capped_match() -> None:
    s = site_model(charset="^[a-z]+$", known=["alice"])
    assert site_username(s, "alice") == "alice"
    with pytest.raises(NotApplicableError, match="charset"):
        site_username(s, "alice1")
    # long names are refused before any regex runs (the cap is a second line of defense)
    with pytest.raises(UsernameError, match="longer than"):
        site_username(s, "a" * (MAX_INPUT_LENGTH + 1))


def test_subset_agrees_with_re_on_accepted_patterns() -> None:
    for pattern, text in [("^[a-z]{2,4}$", "abc"), (r"^\d+$", "12a"), ("^.+$", "x")]:
        assert bounded_fullmatch(pattern, text) is (re.fullmatch(pattern, text) is not None)
