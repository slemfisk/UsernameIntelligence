"""Turn a fetch outcome into a verdict plus the signals that justify it.

Rules (stricter than WhatsMyName's client, blueprint section 4):
- transport/policy failure -> ERROR; definitive access control -> BLOCKED;
- FOUND needs status == e_code AND the e_string signature (status alone only when e_string is
  empty and e_code != m_code, i.e. the status itself discriminates);
- NOT_FOUND needs status == m_code AND (m_string signature, or empty m_string with
  discriminating codes), or soft-404/redirect-away evidence with no e_string match;
- conflicting evidence, a response identical to a random username's, or anything else
  -> UNKNOWN. HTTP status never decides on its own when the codes are ambiguous.

Phase 8 (each change has a benchmark fixture, see evaluation/corpus.py):
- generic not-found phrases come from the site's declared languages and match whole words
  only (a bare "404" only as the whole title), see soft404.py;
- dataset soft_404 metadata (titles, redirect paths, canonical paths, fingerprints) is a
  site-specific not-found signature;
- a redirect away from the profile URL is proof of absence only to the home page or a
  configured path; anywhere else (e.g. a numeric profile URL), or a redirect that wasn't
  followed, is weak evidence and never yields not_found by itself;
- volatile tokens (anything containing digits) are ignored when comparing with the random
  username's response, so nonces and request IDs don't hide a catch-all page;
- title/heading text is capped.

Phase 10 (DET-3): response integrity is checked before any verdict. A body that declares or
looks like JSON but is not one complete document (truncated, malformed, mis-encoded, empty on
a 2xx, or nested deeper than _MAX_JSON_DEPTH) yields UNKNOWN with rule response_truncated /
response_invalid: a marker found in broken bytes is not evidence. Oversized bodies never get
here: the transport refuses them (TOO_LARGE -> ERROR).
Every Detection names the DecisionRule that produced it.
"""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from username_intel.engine.blocking import BlockSignal, detect_block
from username_intel.engine.common import HttpResponse, Signal, SignalKind, Verdict
from username_intel.engine.fingerprint import Fingerprint, fingerprint
from username_intel.engine.soft404 import exact_title, find_phrase, phrases_for
from username_intel.engine.transport import FetchOutcome
from username_intel.models import Site

_ANY = object()
_JSON_PAIR = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*(.*)', re.DOTALL)
_START_TAG = re.compile(
    r"<([a-zA-Z][\w-]*)((?:\s+[\w:.-]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?)*)\s*/?>"
)
_ATTRS = re.compile(r"([\w:.-]+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+)))?")
_LONE_ATTR = re.compile(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_GENERIC_SIMILARITY = 0.97
_SCAN_LIMIT = 512 * 1024
_TEXT_LIMIT = 1000
_MAX_JSON_DEPTH = 64
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_BRACKET = re.compile(r"[\[\]{}]")
_VOLATILE_TOKEN = re.compile(r"\d")
_QUERY = re.compile(r"[?#][^\s:]*")


def redact(text: str) -> str:
    """Evidence never keeps query strings or fragments (they can hold the username or
    tokens, e.g. /login?next=/u/alice)."""
    return _QUERY.sub("", text)


class DecisionRule(StrEnum):
    """Which rule produced a verdict (exposed with every result for explainability)."""

    TRANSPORT_ERROR = "transport_error"
    ACCESS_BLOCKED = "access_blocked"
    CONFLICTING_SIGNALS = "conflicting_signals"
    SAME_AS_RANDOM_USERNAME = "same_as_random_username"
    EXISTENCE_SIGNATURE = "status_and_existence_signature"
    MISSING_SIGNATURE = "status_and_missing_signature"
    SOFT_NOT_FOUND = "soft_not_found_evidence"
    REDIRECT_NOT_FOLLOWED = "redirect_not_followed"
    REDIRECTED_ELSEWHERE = "redirected_elsewhere"
    NO_RULE_MATCHED = "no_rule_matched"
    RESPONSE_TRUNCATED = "response_truncated"
    """The JSON body ends before the document is complete (or is empty on a 2xx)."""
    RESPONSE_INVALID = "response_invalid"
    """The body declares or looks like JSON but is not a valid, parseable document."""
    SITE_DEFINITION_REJECTED = "site_definition_rejected"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class Detection:
    verdict: Verdict
    reason: str
    signals: tuple[Signal, ...] = ()
    block: BlockSignal | None = None
    rule: DecisionRule = DecisionRule.NO_RULE_MATCHED


# --- JSON structural matching ----------------------------------------------------------------


def _json_fragment(signature: str) -> tuple[str, object] | None:
    """Parse '"key":', '"key":"value"', '"key": 1' ... into (key, value or _ANY)."""
    m = _JSON_PAIR.fullmatch(signature.strip().rstrip(",").strip())
    if not m:
        return None
    try:
        key = json.loads(f'"{m[1]}"')
        rest = m[2].strip()
        return key, (_ANY if rest == "" else json.loads(rest))
    except ValueError:
        return None  # e.g. a value prefix like '"name":"Jo' -> fall back to substring


def _same(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b  # json true != 1


def _json_has(doc: Any, key: str, value: object) -> bool:
    stack = [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if key in node and (value is _ANY or _same(node[key], value)):
                return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def json_depth(text: str) -> int:
    """Maximum bracket nesting outside string literals (linear; strings are skipped first)."""
    depth = deepest = 0
    for m in _BRACKET.finditer(_JSON_STRING.sub("", text)):
        depth += 1 if m[0] in "[{" else -1
        deepest = max(deepest, depth)
    return deepest


def _parse_json(response: HttpResponse) -> tuple[Any, tuple[DecisionRule, str] | None]:
    """(document or _ANY, integrity failure or None). Bodies that neither declare JSON nor
    start like it are not JSON: (_ANY, None), and HTML/text matching applies as before."""
    text = response.text.lstrip("﻿").strip()
    if "json" not in response.content_type and not text.startswith(("{", "[")):
        return _ANY, None
    if not text:
        if 200 <= response.status < 300:  # a success with no document; error pages may be empty
            return _ANY, (DecisionRule.RESPONSE_TRUNCATED, "empty JSON body")
        return _ANY, None
    if json_depth(text) > _MAX_JSON_DEPTH:
        return _ANY, (
            DecisionRule.RESPONSE_INVALID,
            f"JSON nested deeper than {_MAX_JSON_DEPTH} levels was not parsed",
        )
    try:
        return json.loads(text), None
    except json.JSONDecodeError as e:
        if e.pos >= len(text) or e.msg.startswith("Unterminated string"):
            return _ANY, (
                DecisionRule.RESPONSE_TRUNCATED,
                "JSON body ends before the document is complete",
            )
        return _ANY, (DecisionRule.RESPONSE_INVALID, f"JSON body is not valid JSON ({e.msg})")
    except (ValueError, RecursionError):
        return _ANY, (DecisionRule.RESPONSE_INVALID, "JSON body could not be parsed")


# --- HTML structural matching ------------------------------------------------------------------


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict[str, str]]] = []
        self.title = ""
        self.h1 = ""
        self._in: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, {k: v or "" for k, v in attrs}))
        if tag in ("title", "h1") and not getattr(self, tag):
            self._in = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._in:
            self._in = None

    def handle_data(self, data: str) -> None:
        if self._in == "title" and len(self.title) < _TEXT_LIMIT:
            self.title += data[:_TEXT_LIMIT]
        elif self._in == "h1" and len(self.h1) < _TEXT_LIMIT:
            self.h1 += data[:_TEXT_LIMIT]


def _parse_html(response: HttpResponse) -> _Page | None:
    if "html" not in response.content_type and "<html" not in response.text[:2048].lower():
        return None
    page = _Page()
    page.feed(response.text[:_SCAN_LIMIT])
    return page


def _attr_matches(have: dict[str, str], name: str, want: str) -> bool:
    if name not in have:
        return False
    if name == "class":
        return set(want.split()) <= set(have[name].split())
    return have[name] == want


def _html_signature(signature: str) -> tuple[str | None, dict[str, str]] | None:
    """'<div class="x">' -> ('div', {...}); 'class="x"' -> (None, {...}); else None."""
    sig = signature.strip()
    if m := _START_TAG.fullmatch(sig):
        attrs = {a[0].lower(): a[1] or a[2] or a[3] for a in _ATTRS.findall(m[2])}
        return m[1].lower(), attrs
    if m := _LONE_ATTR.fullmatch(sig):
        return None, {m[1].lower(): m[2] if m[2] is not None else m[3]}
    return None


def _html_has(page: _Page, tag: str | None, attrs: dict[str, str]) -> bool:
    return any(
        (tag is None or t == tag) and all(_attr_matches(have, k, v) for k, v in attrs.items())
        for t, have in page.elements
    )


# --- signatures --------------------------------------------------------------------------------


def match_signature(
    response: HttpResponse, signature: str, doc: Any, page: _Page | None, *, existence: bool
) -> SignalKind | None:
    """Which kind of match ``signature`` has in ``response`` (None = no match)."""
    if not signature:
        return None
    kinds = (
        (SignalKind.E_STRING_JSON, SignalKind.E_STRING_HTML, SignalKind.E_STRING_TEXT)
        if existence
        else (SignalKind.M_STRING_JSON, SignalKind.M_STRING_HTML, SignalKind.M_STRING_TEXT)
    )
    if doc is not _ANY and (fragment := _json_fragment(signature)):
        # structural answer is authoritative: the key (and value, type-strict) must exist in the
        # parsed document; whitespace/ordering differences don't matter
        return kinds[0] if _json_has(doc, *fragment) else None
    html_sig = _html_signature(signature) if page is not None else None
    if page is not None and html_sig is not None and _html_has(page, *html_sig):
        return kinds[1]
    return kinds[2] if signature in response.text else None


def _mentions(text: str, username: str) -> bool:
    low = text.lower()
    return username.lower() in low or quote(username, safe="").lower() in low


def _shown(text: str) -> str:
    return " ".join(text.split())[:120]


def is_soft_404(
    site: Site, response: HttpResponse, page: _Page | None, username: str
) -> str | None:
    """Generic not-found wording in the title or first heading (site's declared languages)."""
    if not 200 <= response.status < 300 or page is None:
        return None
    phrases = phrases_for(site.languages)
    for label, text in (("title", page.title), ("h1", page.h1)):
        if exact_title(text, username):
            return f"{label} {_shown(text)!r} is a not-found title"
        if hit := find_phrase(text, phrases, username):
            return f"{label} {_shown(text)!r} contains {hit!r}"
    return None


def site_soft_404(
    site: Site, response: HttpResponse, page: _Page | None, username: str
) -> str | None:
    """The dataset's site-specific not-found signs (titles, canonical paths, fingerprints)."""
    cfg = site.soft_404
    if cfg is None or not 200 <= response.status < 300:
        return None
    if page is not None and cfg.titles:
        for label, text in (("title", page.title), ("h1", page.h1)):
            if hit := find_phrase(text, cfg.titles, username):
                return f"{label} {_shown(text)!r} matches the site's not-found title {hit!r}"
    if page is not None and cfg.canonical_paths:
        path = urlsplit(_canonical_href(page)).path
        if path and (hit := next((p for p in cfg.canonical_paths if path.startswith(p)), None)):
            return f"canonical URL path {path!r} is the site's not-found page ({hit!r})"
    if cfg.fingerprints:
        digest = response_fingerprint(response, username).digest
        if digest in cfg.fingerprints:
            return f"response fingerprint {digest} is the site's not-found page"
    return None


def redirect_signal(site: Site, outcome: FetchOutcome, username: str) -> Signal | None:
    """The check URL named the user, but the response points somewhere that doesn't.

    Proof of absence (REDIRECT_AWAY / SOFT_404_SITE) only for the home page or a configured
    not-found path; anything else, including a redirect that was not followed, is
    REDIRECT_ELSEWHERE: weak evidence that only lowers confidence in "found"."""
    first = outcome.responses[0]
    if not _mentions(unquote(urlsplit(outcome.request.url).path), username):
        return None
    if outcome.redirect_rejected:
        target = first.location
        if target and not _mentions(unquote(target), username):
            return Signal(
                SignalKind.REDIRECT_ELSEWHERE, f"redirect to {redact(target)} was not followed"
            )
        return None
    if not (outcome.final and len(outcome.responses) > 1):
        return None
    target = outcome.final.url
    if _mentions(unquote(target), username):
        return None
    path = urlsplit(target).path or "/"
    if path == "/":
        return Signal(SignalKind.REDIRECT_AWAY, f"redirected to the home page {redact(target)}")
    paths = site.soft_404.redirect_paths if site.soft_404 else []
    if hit := next((p for p in paths if path.startswith(p)), None):
        return Signal(SignalKind.SOFT_404_SITE, f"redirected to the site's not-found path {hit!r}")
    return Signal(
        SignalKind.REDIRECT_ELSEWHERE, f"redirected away from the profile URL to {redact(target)}"
    )


def _tokens(response: HttpResponse, username: str) -> set[str]:
    """Word tokens without the username and without volatile tokens (anything containing a
    digit: nonces, request IDs, timestamps, counters), which differ on every request."""
    text = response.text[:_SCAN_LIMIT].lower().replace(username.lower(), " ")
    return {t for t in re.findall(r"\w+", text) if not _VOLATILE_TOKEN.search(t)}


def is_generic(
    final: HttpResponse, control: HttpResponse, username: str, control_name: str
) -> bool:
    """Does the response look the same for a random (surely nonexistent) username?"""
    # ponytail: token-set Jaccard; cheap and order-insensitive. Use DOM diffing if it misfires.
    if final.status != control.status:
        return False
    a, b = _tokens(final, username), _tokens(control, control_name)
    if not a and not b:
        return final.body == control.body
    return len(a & b) / len(a | b) >= _GENERIC_SIMILARITY


def _profile_metadata(page: _Page | None, username: str) -> str | None:
    if page is None:
        return None
    for tag, attrs in page.elements:
        if tag == "link" and "canonical" in attrs.get("rel", "").split():
            ref = attrs.get("href", "")
        elif tag == "meta" and attrs.get("property") == "og:url":
            ref = attrs.get("content", "")
        else:
            continue
        if ref and _mentions(unquote(urlsplit(ref).path), username):
            return f"canonical/og:url {ref!r} names the user"
    return None


def _canonical_href(page: _Page | None) -> str:
    if page is None:
        return ""
    for tag, attrs in page.elements:
        if tag == "link" and "canonical" in attrs.get("rel", "").split():
            return attrs.get("href", "")
        if tag == "meta" and attrs.get("property") == "og:url":
            return attrs.get("content", "")
    return ""


def response_fingerprint(response: HttpResponse, username: str) -> Fingerprint:
    """The response's fingerprint (fingerprint.py), from the same parse detection uses."""
    page = _parse_html(response)
    return fingerprint(
        response,
        username,
        title=page.title if page else "",
        heading=page.h1 if page else "",
        canonical=_canonical_href(page),
    )


# --- verdict -------------------------------------------------------------------------------------


def detect(
    site: Site,
    username: str,
    outcome: FetchOutcome,
    control: FetchOutcome | None = None,
    control_name: str = "",
) -> Detection:
    """``username`` is the name as sent to the site (after strip_bad_char)."""
    if outcome.error is not None or outcome.final is None:
        error = outcome.error
        reason = f"{error.kind}: {error.message}" if error else "no response"
        return Detection(Verdict.ERROR, reason, rule=DecisionRule.TRANSPORT_ERROR)

    final = outcome.final
    redirected = len(outcome.responses) > 1
    statuses = frozenset({site.e_code, site.m_code})
    block = detect_block(final, redirected=redirected, site_statuses=statuses)
    if block is not None and block.definitive:
        return Detection(
            Verdict.BLOCKED,
            f"{block.kind}: {redact(block.evidence)}",
            (),
            block,
            DecisionRule.ACCESS_BLOCKED,
        )

    signals: list[Signal] = []
    if block is not None:
        signals.append(
            Signal(SignalKind.SUGGESTIVE_BLOCK, f"{block.kind}: {redact(block.evidence)}")
        )
    discriminating = site.e_code != site.m_code
    status = final.status
    if status == site.e_code:
        if discriminating:
            signals.append(Signal(SignalKind.STATUS_EXISTS, f"HTTP {status} == e_code"))
        else:
            signals.append(Signal(SignalKind.STATUS_SHARED, f"HTTP {status} == e_code == m_code"))
    elif status == site.m_code:
        signals.append(Signal(SignalKind.STATUS_MISSING, f"HTTP {status} == m_code"))

    doc, integrity = _parse_json(final)
    page = _parse_html(final)
    e_kind = match_signature(final, site.e_string, doc, page, existence=True)
    m_kind = match_signature(final, site.m_string, doc, page, existence=False)
    if e_kind:
        signals.append(Signal(e_kind, f"e_string {site.e_string!r} present"))
    if m_kind:
        signals.append(Signal(m_kind, f"m_string {site.m_string!r} present"))
    if detail := site_soft_404(site, final, page, username):
        signals.append(Signal(SignalKind.SOFT_404_SITE, detail))
    elif detail := is_soft_404(site, final, page, username):
        signals.append(Signal(SignalKind.SOFT_404, detail))
    if redirect := redirect_signal(site, outcome, username):
        signals.append(redirect)
    if detail := _profile_metadata(page, username):
        signals.append(Signal(SignalKind.PROFILE_METADATA, detail))
    generic = (
        control is not None
        and control.final is not None
        and is_generic(final, control.final, username, control_name)
    )
    if generic:
        signals.append(
            Signal(SignalKind.GENERIC_RESPONSE, "response matches a random username's response")
        )

    exists = status == site.e_code and (
        e_kind is not None or (not site.e_string and discriminating)
    )
    missing = status == site.m_code and (
        m_kind is not None or (not site.m_string and discriminating and e_kind is None)
    )
    kinds = {s.kind for s in signals}
    soft_negative = bool(
        kinds & {SignalKind.SOFT_404, SignalKind.SOFT_404_SITE, SignalKind.REDIRECT_AWAY}
    )
    result = tuple(signals)
    rule = DecisionRule

    if integrity is not None:  # DET-3: nothing read from a broken document is evidence
        return Detection(Verdict.UNKNOWN, integrity[1], result, rule=integrity[0])
    if exists and (missing or soft_negative):
        return Detection(
            Verdict.UNKNOWN,
            "conflicting existence and not-found signals",
            result,
            rule=rule.CONFLICTING_SIGNALS,
        )
    if exists and generic:
        return Detection(
            Verdict.UNKNOWN,
            "response is the same as for a random username",
            result,
            rule=rule.SAME_AS_RANDOM_USERNAME,
        )
    if exists:
        return Detection(
            Verdict.FOUND,
            "status and existence signature match",
            result,
            rule=rule.EXISTENCE_SIGNATURE,
        )
    if missing:
        return Detection(
            Verdict.NOT_FOUND,
            "status and not-found signature match",
            result,
            rule=rule.MISSING_SIGNATURE,
        )
    if soft_negative and e_kind is None:
        return Detection(
            Verdict.NOT_FOUND,
            "soft-404 / redirect-to-home evidence",
            result,
            rule=rule.SOFT_NOT_FOUND,
        )
    if outcome.redirect_rejected:
        return Detection(
            Verdict.UNKNOWN,
            f"redirect not followed: {redact(outcome.redirect_rejected)}",
            result,
            rule=rule.REDIRECT_NOT_FOLLOWED,
        )
    if SignalKind.REDIRECT_ELSEWHERE in kinds:
        return Detection(
            Verdict.UNKNOWN,
            "redirected away from the profile URL; that alone does not show the account is missing",
            result,
            rule=rule.REDIRECTED_ELSEWHERE,
        )
    return Detection(
        Verdict.UNKNOWN,
        f"HTTP {status} with signatures e={e_kind is not None} m={m_kind is not None} "
        f"does not match the site definition",
        result,
        rule=rule.NO_RULE_MATCHED,
    )
