"""Recognise access-control responses. Detection only: nothing here tries to get past them.

``definitive`` markers (challenge headers/titles, WAF actions, login redirects, 401/429) mean
the response says nothing about the account -> verdict BLOCKED, and the transport won't retry
(except plain rate limiting, which is retried per Retry-After). ``suggestive`` markers (e.g. a
CAPTCHA widget embedded in an otherwise normal 2xx page) only lower confidence.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from username_intel.engine.common import HttpResponse


class BlockKind(StrEnum):
    CHALLENGE = "challenge"  # JS/bot challenge (Cloudflare, DDoS-Guard, Anubis, ...)
    CAPTCHA = "captcha"
    WAF = "waf"
    LOGIN_REQUIRED = "login_required"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class BlockSignal:
    kind: BlockKind
    evidence: str
    definitive: bool


_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_SCAN_LIMIT = 256 * 1024

_CHALLENGE_TITLES = (
    "just a moment",
    "attention required",
    "checking your browser",
    "verifying you are human",
    "making sure you're not a bot",
    "ddos-guard",
    "are you a robot",
    "pardon our interruption",
    "security check",
    "access denied",
    "request blocked",
)
_CHALLENGE_BODY = (
    "/cdn-cgi/challenge-platform",
    "_cf_chl_opt",
    "cf-chl-",
    "challenges.cloudflare.com",
    "awswaf",
    "aws-waf-token",
    "ddos-guard",
    "anubis_challenge",
)
_CAPTCHA_BODY = (
    "g-recaptcha",
    "recaptcha/api.js",
    "hcaptcha.com",
    "h-captcha",
    "cf-turnstile",
    "captcha-delivery.com",
    "px-captcha",
    "arkoselabs",
    "funcaptcha",
)
_WAF_SERVERS = ("cloudflare", "ddos-guard", "akamaighost", "awselb", "cloudfront")
LOGIN_PATH = re.compile(
    r"/(?:log-?in|sign-?in|sign_in|signin|auth|authenticate|sso|session/new|sessions/new|"
    r"accounts?/login|users/sign_in|servicelogin)(?:[/?#.;]|$)",
    re.IGNORECASE,
)


def _title(text: str) -> str:
    m = _TITLE.search(text)
    return " ".join(m[1].split()).lower() if m else ""


def detect_block(
    response: HttpResponse,
    *,
    redirected: bool = False,
    site_statuses: frozenset[int] = frozenset(),
) -> BlockSignal | None:
    """Classify ``response`` (the final one of a redirect chain).

    ``site_statuses`` are the site's own e_code/m_code: a status the site itself uses as a
    signal (e.g. m_code 401) is not treated as access control on its own.
    """
    headers, status = response.headers, response.status
    if str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return BlockSignal(BlockKind.CHALLENGE, "header cf-mitigated: challenge", True)
    waf_action = str(headers.get("x-amzn-waf-action", "")).lower()
    if waf_action in ("captcha", "challenge", "block"):
        return BlockSignal(BlockKind.WAF, f"header x-amzn-waf-action: {waf_action}", True)
    if "x-datadome" in headers and status in (401, 403, 429):
        return BlockSignal(BlockKind.CAPTCHA, f"DataDome header with HTTP {status}", True)

    if response.location and LOGIN_PATH.search(urlsplit(response.location).path):
        return BlockSignal(BlockKind.LOGIN_REQUIRED, f"redirect to {response.location}", True)
    if redirected and LOGIN_PATH.search(urlsplit(response.url).path):
        return BlockSignal(BlockKind.LOGIN_REQUIRED, f"redirected to {response.url}", True)

    text = response.text[:_SCAN_LIMIT].lower()
    title = _title(text)
    if hit := next((t for t in _CHALLENGE_TITLES if t in title), None):
        return BlockSignal(BlockKind.CHALLENGE, f"challenge page title {title!r}", True)
    if status >= 400 and (hit := next((m for m in _CHALLENGE_BODY if m in text), None)):
        return BlockSignal(
            BlockKind.CHALLENGE, f"challenge marker {hit!r} with HTTP {status}", True
        )
    if hit := next((m for m in _CAPTCHA_BODY if m in text), None):
        # a widget on an error page is a challenge; on a normal page it may just be a form
        return BlockSignal(
            BlockKind.CAPTCHA, f"CAPTCHA marker {hit!r} (HTTP {status})", status >= 400
        )

    if status not in site_statuses:
        if status == 429:
            return BlockSignal(BlockKind.RATE_LIMITED, "HTTP 429 Too Many Requests", True)
        if status in (401, 407):
            return BlockSignal(
                BlockKind.AUTH_REQUIRED, f"HTTP {status} authentication required", True
            )
        server = str(headers.get("server", "")).lower()
        if status in (403, 503) and (hit := next((s for s in _WAF_SERVERS if s in server), None)):
            return BlockSignal(BlockKind.WAF, f"HTTP {status} from {hit} edge", False)
    return None
