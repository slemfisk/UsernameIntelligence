"""Build check requests from dataset templates only; users supply a username, never a URL.

Order (blueprint section 4): normalize -> strip_bad_char -> site constraints -> encode ->
plain ``str.replace`` of ``{account}`` (never ``str.format``: POST bodies are JSON with braces).
"""

import json
import re
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlsplit

from username_intel.engine.scheduler import HostLimits
from username_intel.engine.url_policy import (
    DNS_LABEL,
    PolicyViolationError,
    UrlPolicy,
    template_host,
)
from username_intel.models import ACCOUNT, Site
from username_intel.regex_safety import bounded_fullmatch

MAX_USERNAME_LENGTH = 100
_PLAIN = re.compile(r"[A-Za-z0-9._-]+")
_FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "expect",
        "proxy-authorization",
        "proxy-connection",
    }
)


class UsernameError(ValueError):
    """The username is unusable for every site (empty, too long, control characters...)."""


class NotApplicableError(Exception):
    """The site cannot be checked for this username (disabled, or the name can't exist there)."""


@dataclass(frozen=True)
class PreparedRequest:
    site_name: str
    method: Literal["GET", "POST"]
    url: str
    host: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    allowed_hosts: frozenset[str]
    """Hosts this site may redirect to (its uri_check and uri_pretty hosts)."""
    stop_statuses: frozenset[int]
    """3xx statuses that are themselves signals (e_code/m_code): never followed."""
    limits: HostLimits | None


def normalize_username(raw: str) -> str:
    """NFC-normalize and trim; reject names that are unsafe for every site."""
    name = unicodedata.normalize("NFC", raw).strip()
    if not name:
        raise UsernameError("username is empty")
    if len(name) > MAX_USERNAME_LENGTH:
        raise UsernameError(f"username is longer than {MAX_USERNAME_LENGTH} characters")
    bad = sorted(
        {f"U+{ord(c):04X}" for c in name if c.isspace() or unicodedata.category(c)[0] == "C"}
    )
    if bad:
        raise UsernameError(f"username contains whitespace or control characters: {bad}")
    if set(name) == {"."}:
        raise UsernameError("username cannot consist only of dots")
    return name


def site_username(site: Site, username: str) -> str:
    """The username as this site sees it, or NotApplicableError if it cannot exist there."""
    name = normalize_username(username)
    for ch in site.strip_bad_char or "":
        name = name.replace(ch, "")
    if not name or set(name) == {"."}:
        raise NotApplicableError("username is empty after strip_bad_char")
    if site.charset and not bounded_fullmatch(site.charset, name):  # capped input length
        raise NotApplicableError("username does not match the site's charset")
    if (site.min_len and len(name) < site.min_len) or (site.max_len and len(name) > site.max_len):
        raise NotApplicableError("username length is outside the site's limits")
    return name


def fill_template(template: str, name: str) -> str:
    """Replace {account}: as a DNS label in the host, percent-encoded everywhere else."""
    parts = urlsplit(template)
    prefix = f"{parts.scheme}://{parts.netloc}"
    if not template.startswith(prefix):
        raise PolicyViolationError(f"unparseable URL template {template!r}")
    netloc = parts.netloc
    if ACCOUNT in netloc:
        label = name.lower()
        if not DNS_LABEL.fullmatch(label):
            raise NotApplicableError("username is not a valid DNS label for this site's host")
        netloc = netloc.replace(ACCOUNT, label)
    rest = template[len(prefix) :].replace(ACCOUNT, quote(name, safe=""))
    return f"{parts.scheme}://{netloc}{rest}"


def _fill_body(post_body: str, name: str, headers: dict[str, str]) -> bytes:
    content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    media = content_type.split(";")[0].strip().lower()
    if media == "application/json" or media.endswith("+json"):
        value = json.dumps(name)[1:-1]  # JSON string escaping, without the quotes
    elif media == "application/x-www-form-urlencoded":
        value = quote(name, safe="")
    elif _PLAIN.fullmatch(name):
        value = name  # unknown body format: only inject conservative usernames
    else:
        raise NotApplicableError(f"cannot safely encode this username for {media or 'body'!r}")
    return post_body.replace(ACCOUNT, value).encode("utf-8")


def build_request(site: Site, username: str, policy: UrlPolicy) -> PreparedRequest:
    """Raises UsernameError, NotApplicableError, or PolicyViolationError (unsafe site)."""
    if not site.valid:
        raise NotApplicableError("site is disabled (valid: false)")
    name = site_username(site, username)
    url = fill_template(site.uri_check, name)

    allowed: set[str] = set()
    for template in (site.uri_check, site.uri_pretty):
        # an unusable pretty URL simply isn't a redirect target
        with suppress(PolicyViolationError, NotApplicableError):
            if template and template_host(template):
                allowed.add(policy.check_url(fill_template(template, name)).raw_host.decode())
    parsed = policy.check_url(url, frozenset(allowed))

    headers = dict(site.headers or {})
    forbidden = sorted(k for k in headers if k.lower() in _FORBIDDEN_HEADERS)
    if forbidden:
        raise PolicyViolationError(f"site sets forbidden headers: {forbidden}")
    body = _fill_body(site.post_body, name, headers) if site.post_body else None
    rate = site.rate
    return PreparedRequest(
        site_name=site.name,
        method="POST" if body is not None else "GET",
        url=str(parsed),
        host=parsed.raw_host.decode(),
        headers=tuple(headers.items()),
        body=body,
        allowed_hosts=frozenset(allowed),
        stop_statuses=frozenset(c for c in (site.e_code, site.m_code) if 300 <= c < 400),
        limits=HostLimits(rate.per_host_concurrency, rate.min_gap_ms / 1000) if rate else None,
    )
