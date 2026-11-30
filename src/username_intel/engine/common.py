"""Types shared by transport, blocking, detection and confidence (kept here to avoid cycles)."""

import codecs
import re
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property

import httpx

_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.IGNORECASE)


@dataclass(frozen=True)
class HttpResponse:
    """A fully read, size-capped HTTP response."""

    url: str
    status: int
    headers: httpx.Headers
    body: bytes = b""

    @cached_property
    def text(self) -> str:
        charset = "utf-8"
        if m := _CHARSET.search(str(self.headers.get("content-type", ""))):
            with suppress(LookupError):  # unknown charset label: keep utf-8
                charset = codecs.lookup(m[1]).name
        return self.body.decode(charset, errors="replace")

    @property
    def content_type(self) -> str:
        return str(self.headers.get("content-type", "")).split(";")[0].strip().lower()

    @property
    def location(self) -> str | None:
        """The Location header of a 3xx response, else None."""
        location = self.headers.get("location")
        return str(location) if location is not None and 300 <= self.status < 400 else None


class Verdict(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"  # no reliable determination (changed page, ambiguous, unexpected)
    BLOCKED = "blocked"  # access control / challenge / rate limit refused the check
    ERROR = "error"  # transport or policy failure; no response to judge


class SignalKind(StrEnum):
    STATUS_EXISTS = "status_matches_e_code"
    STATUS_MISSING = "status_matches_m_code"
    STATUS_SHARED = "status_not_discriminating"
    E_STRING_JSON = "e_string_json_structural"
    E_STRING_HTML = "e_string_html_structural"
    E_STRING_TEXT = "e_string_substring"
    M_STRING_JSON = "m_string_json_structural"
    M_STRING_HTML = "m_string_html_structural"
    M_STRING_TEXT = "m_string_substring"
    PROFILE_METADATA = "profile_metadata"
    SOFT_404 = "soft_404"
    SOFT_404_SITE = "soft_404_site_signature"
    """A site-specific not-found sign from the dataset's soft_404 metadata (Phase 8)."""
    REDIRECT_AWAY = "redirect_away"
    """Redirected from the profile URL to the site's home page."""
    REDIRECT_ELSEWHERE = "redirect_elsewhere"
    """Redirected (or told to redirect) somewhere that doesn't name the user, other than the
    home page: weak, never proof of absence (it may be a numeric profile URL) (Phase 8)."""
    GENERIC_RESPONSE = "generic_response"
    SUGGESTIVE_BLOCK = "suggestive_block_marker"


@dataclass(frozen=True)
class Signal:
    kind: SignalKind
    detail: str
