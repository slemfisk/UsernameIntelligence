"""Reproducible, privacy-preserving response fingerprints (Phase 8).

A fingerprint summarizes what kind of page a response is, never its content:

- the status, the media type and a coarse body-length band (powers of two);
- the page title and first heading, normalized: case-folded, whitespace collapsed, the
  username replaced by ``{account}``, digit runs and long hex tokens replaced by ``#`` (so
  timestamps, request IDs and counters don't change it), capped at 120 characters;
- the canonical URL path and the final URL path, normalized the same way; query strings and
  fragments are always dropped.

The 16-hex-digit digest of those features is stable across requests for the same kind of page
(e.g. a site's generic not-found page), so a dataset can list it in ``soft_404.fingerprints``.
Only features and digests are ever kept; raw bodies never leave the transport layer.
"""

import hashlib
import math
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from username_intel.engine.common import HttpResponse

MAX_FEATURE = 120
_VOLATILE = re.compile(r"\b[0-9a-f]{8,}\b|\d+")


def normalize_text(text: str, username: str) -> str:
    text = " ".join(text.split()).casefold()
    if username:
        text = text.replace(username.casefold(), "{account}")
    return _VOLATILE.sub("#", text)[:MAX_FEATURE]


def normalize_path(url: str, username: str) -> str:
    """Path only (no scheme, host, query or fragment), normalized like text."""
    if not url:
        return ""
    return normalize_text(unquote(urlsplit(url).path), username) or "/"


def length_band(size: int) -> int:
    """0 for empty bodies, else ceil(log2(size)): 1 KiB and 1.9 KiB share a band."""
    return 0 if size <= 0 else math.ceil(math.log2(size + 1))


@dataclass(frozen=True)
class Fingerprint:
    status: int
    media_type: str
    length_band: int
    title: str
    heading: str
    canonical_path: str
    final_path: str

    @property
    def digest(self) -> str:
        fields = (
            str(self.status),
            self.media_type,
            str(self.length_band),
            self.title,
            self.heading,
            self.canonical_path,
            self.final_path,
        )
        return hashlib.sha256("\x1f".join(fields).encode()).hexdigest()[:16]


def fingerprint(
    response: HttpResponse,
    username: str,
    *,
    title: str = "",
    heading: str = "",
    canonical: str = "",
) -> Fingerprint:
    """``title``/``heading``/``canonical`` come from the already-parsed page (detection.py)."""
    return Fingerprint(
        status=response.status,
        media_type=response.content_type[:60],
        # measured without the username, so names of different lengths share a band
        length_band=length_band(
            len(response.body.replace(username.encode(), b"") if username else response.body)
        ),
        title=normalize_text(title, username),
        heading=normalize_text(heading, username),
        canonical_path=normalize_path(canonical, username),
        final_path=normalize_path(response.url, username),
    )
