"""Turn a fetch outcome into a verdict plus the signals that justify it.

Rules (stricter than WhatsMyName's client, blueprint section 4):
- transport/policy failure -> ERROR; definitive access control -> BLOCKED;
- FOUND needs status == e_code AND the e_string signature (status alone only when e_string is
  empty and e_code != m_code, i.e. the status itself discriminates);
- NOT_FOUND needs status == m_code AND (m_string signature, or empty m_string with
  discriminating codes), or soft-404/redirect-away evidence with no e_string match;
- conflicting evidence, a response identical to a random username's, or anything else
  -> UNKNOWN. HTTP status never decides on its own when the codes are ambiguous.
"""

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from username_intel.engine.blocking import BlockSignal, detect_block
from username_intel.engine.common import HttpResponse, Signal, SignalKind, Verdict
from username_intel.engine.transport import FetchOutcome
from username_intel.models import Site

_ANY = object()
_JSON_PAIR = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*(.*)', re.DOTALL)
_START_TAG = re.compile(
    r"<([a-zA-Z][\w-]*)((?:\s+[\w:.-]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?)*)\s*/?>"
)
_ATTRS = re.compile(r"([\w:.-]+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+)))?")
_LONE_ATTR = re.compile(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_SOFT_404 = (
    "404",
    "not found",
    "page not found",
    "doesn't exist",
    "does not exist",
    "no such user",
    "user not found",
    "couldn't find",
    "could not be found",
    "page unavailable",
)
_GENERIC_SIMILARITY = 0.97
_SCAN_LIMIT = 512 * 1024


@dataclass(frozen=True)
class Detection:
    verdict: Verdict
    reason: str
    signals: tuple[Signal, ...] = ()
    block: BlockSignal | None = None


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


def _parse_json(response: HttpResponse) -> Any:
    text = response.text.lstrip()
    if "json" not in response.content_type and not text.startswith(("{", "[")):
        return _ANY
    try:
        return json.loads(text)
    except ValueError:
        return _ANY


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
        if self._in == "title":
            self.title += data
        elif self._in == "h1":
            self.h1 += data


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


def is_soft_404(response: HttpResponse, page: _Page | None, username: str) -> str | None:
    if not 200 <= response.status < 300 or page is None:
        return None
    for label, text in (("title", page.title), ("h1", page.h1)):
        low = " ".join(text.split()).lower()
        if (hit := next((p for p in _SOFT_404 if p in low), None)) and hit not in username.lower():
            return f"{label} {text.strip()!r} reads like a not-found page"
    return None


def redirect_away(outcome: FetchOutcome, username: str) -> str | None:
    """The check URL named the user, but we were redirected somewhere that doesn't."""
    first = outcome.responses[0]
    if not _mentions(unquote(urlsplit(outcome.request.url).path), username):
        return None
    target = outcome.final.url if outcome.final and len(outcome.responses) > 1 else None
    if outcome.redirect_rejected:
        target = first.location
    if target and not _mentions(unquote(target), username):
        return f"redirected away from the profile URL to {target}"
    return None


def _tokens(response: HttpResponse, username: str) -> set[str]:
    text = response.text[:_SCAN_LIMIT].lower().replace(username.lower(), " ")
    return set(re.findall(r"\w+", text))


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
        return Detection(Verdict.ERROR, reason)

    final = outcome.final
    redirected = len(outcome.responses) > 1
    statuses = frozenset({site.e_code, site.m_code})
    block = detect_block(final, redirected=redirected, site_statuses=statuses)
    if block is not None and block.definitive:
        return Detection(Verdict.BLOCKED, f"{block.kind}: {block.evidence}", (), block)

    signals: list[Signal] = []
    if block is not None:
        signals.append(Signal(SignalKind.SUGGESTIVE_BLOCK, f"{block.kind}: {block.evidence}"))
    discriminating = site.e_code != site.m_code
    status = final.status
    if status == site.e_code:
        if discriminating:
            signals.append(Signal(SignalKind.STATUS_EXISTS, f"HTTP {status} == e_code"))
        else:
            signals.append(Signal(SignalKind.STATUS_SHARED, f"HTTP {status} == e_code == m_code"))
    elif status == site.m_code:
        signals.append(Signal(SignalKind.STATUS_MISSING, f"HTTP {status} == m_code"))

    doc, page = _parse_json(final), _parse_html(final)
    e_kind = match_signature(final, site.e_string, doc, page, existence=True)
    m_kind = match_signature(final, site.m_string, doc, page, existence=False)
    if e_kind:
        signals.append(Signal(e_kind, f"e_string {site.e_string!r} present"))
    if m_kind:
        signals.append(Signal(m_kind, f"m_string {site.m_string!r} present"))
    if detail := is_soft_404(final, page, username):
        signals.append(Signal(SignalKind.SOFT_404, detail))
    if detail := redirect_away(outcome, username):
        signals.append(Signal(SignalKind.REDIRECT_AWAY, detail))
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
    soft_negative = any(s.kind in (SignalKind.SOFT_404, SignalKind.REDIRECT_AWAY) for s in signals)
    result = tuple(signals)

    if exists and (missing or soft_negative):
        return Detection(Verdict.UNKNOWN, "conflicting existence and not-found signals", result)
    if exists and generic:
        return Detection(Verdict.UNKNOWN, "response is the same as for a random username", result)
    if exists:
        return Detection(Verdict.FOUND, "status and existence signature match", result)
    if missing:
        return Detection(Verdict.NOT_FOUND, "status and not-found signature match", result)
    if soft_negative and e_kind is None:
        return Detection(Verdict.NOT_FOUND, "soft-404 / redirect-away evidence", result)
    if outcome.redirect_rejected:
        return Detection(
            Verdict.UNKNOWN, f"redirect not followed: {outcome.redirect_rejected}", result
        )
    return Detection(
        Verdict.UNKNOWN,
        f"HTTP {status} with signatures e={e_kind is not None} m={m_kind is not None} "
        f"does not match the site definition",
        result,
    )
