"""Dataset-controlled regular expressions (``Site.charset``): a deliberately small subset.

Python's ``re`` can't be interrupted, so one catastrophic pattern such as ``^(a+)+$`` against a
long username would freeze the API's event loop: matching time doubles with every extra input
character (measured: 2 s at 26 characters; API usernames may have 200).

Instead of trying to prove arbitrary patterns safe (static analysis can't), charset patterns
must use a grammar whose backtracking is polynomially bounded:

- an optional leading ``^`` and trailing ``$``;
- a sequence of single-character atoms: a literal, an escaped character, ``.``, a class escape
  (``\\d \\w \\s \\D \\W \\S``) or a bracket class ``[...]`` (no nested classes);
- each atom optionally followed by one quantifier (``* + ?`` or ``{m}``/``{m,n}``/``{m,}``),
  optionally lazy (``?``);
- no groups, alternation, backreferences, lookarounds or other assertions;
- at most ``MAX_VARIABLE_QUANTIFIERS`` variable-length quantifiers and ``MAX_PATTERN_LENGTH``
  characters.

With single-character atoms and at most k variable quantifiers, a failing match costs at most
about n^k steps; with k = 3 and inputs capped at ``MAX_INPUT_LENGTH`` characters that stays in
the low millions of steps (milliseconds). This bounds the cost; it does not prove a pattern
correct. Patterns outside the subset are rejected when the dataset is loaded.
"""

import re

MAX_PATTERN_LENGTH = 200
MAX_INPUT_LENGTH = 256
MAX_VARIABLE_QUANTIFIERS = 3
_CLASS_ESCAPES = frozenset("dDwWsS")
_FORBIDDEN_ESCAPES = frozenset("bBAZzgkpPN0123456789")
_QUANTIFIER = re.compile(r"\{(\d{1,3})(?:(,)(\d{0,3}))?\}")


def _class_end(pattern: str, start: int, end: int) -> int:
    """Index of the ``]`` closing the class that opens at ``start`` (-1 if none)."""
    i = start + 1
    if i < end and pattern[i] == "^":
        i += 1
    if i < end and pattern[i] == "]":  # a literal ] right after [ or [^
        i += 1
    while i < end:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            return -1  # nested classes / POSIX classes: not in the subset
        if c == "]":
            return i
        i += 1
    return -1


def unsafe_reason(pattern: str) -> str | None:
    """Why ``pattern`` is outside the safe subset, or None if it is inside it (and compiles)."""
    if len(pattern) > MAX_PATTERN_LENGTH:
        return f"longer than {MAX_PATTERN_LENGTH} characters"
    i, end = 0, len(pattern)
    if pattern.startswith("^"):
        i = 1
    if end > i and pattern.endswith("$") and not pattern.endswith("\\$"):
        end -= 1
    variable = 0
    while i < end:
        c = pattern[i]
        if c == "[":
            close = _class_end(pattern, i, end)
            if close < 0:
                return "unterminated or nested character class"
            i = close + 1
        elif c == "\\":
            if i + 1 >= end:
                return "trailing backslash"
            escaped = pattern[i + 1]
            if escaped in _FORBIDDEN_ESCAPES:
                return f"\\{escaped} (backreferences, assertions and named escapes) is not allowed"
            if escaped.isalpha() and escaped not in _CLASS_ESCAPES:
                return f"\\{escaped} is not an allowed escape"
            i += 2
        elif c in "()|":
            return "groups and alternation are not allowed (use a character class)"
        elif c in "*+?{":
            return f"quantifier {c!r} without a preceding character"
        elif c in "^$":
            return "anchors are only allowed at the very start and end"
        else:
            i += 1  # a literal character or "."
        if i < end and pattern[i] in "*+?{":
            if pattern[i] == "{":
                m = _QUANTIFIER.match(pattern, i, end)
                if not m:
                    return "malformed {m,n} quantifier"
                fixed = m[2] is None or (m[3] != "" and m[3] == m[1])
                i = m.end()
            else:
                fixed = False
                i += 1
            if not fixed:
                variable += 1
            if i < end and pattern[i] == "?":
                i += 1  # lazy variant
            if i < end and pattern[i] in "*+?{":
                return "nested or repeated quantifiers are not allowed"
    if variable > MAX_VARIABLE_QUANTIFIERS:
        return f"more than {MAX_VARIABLE_QUANTIFIERS} variable-length quantifiers"
    try:
        re.compile(pattern)
    except re.error as e:
        return f"does not compile: {e}"
    return None


def bounded_fullmatch(pattern: str, text: str) -> bool:
    """``re.fullmatch`` with the input capped: longer inputs never match."""
    return len(text) <= MAX_INPUT_LENGTH and re.fullmatch(pattern, text) is not None
