"""Pydantic models for the site dataset (WhatsMyName-compatible, with extensions).

Two tiers of rules:
- errors: enforced by validation; a dataset violating them is rejected.
- warnings: quality rules from the blueprint (``Site.lint``); reported, not fatal,
  because the upstream WhatsMyName data does not meet all of them.
"""

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from username_intel.regex_safety import bounded_fullmatch, unsafe_reason

ACCOUNT = "{account}"


class Category(StrEnum):
    ARCHIVED = "archived"
    ART = "art"
    BLOG = "blog"
    BUSINESS = "business"
    CODING = "coding"
    DATING = "dating"
    FINANCE = "finance"
    GAMING = "gaming"
    HEALTH = "health"
    HOBBY = "hobby"
    IMAGES = "images"
    MISC = "misc"
    MUSIC = "music"
    NEWS = "news"
    POLITICAL = "political"
    SEARCH = "search"
    SHOPPING = "shopping"
    SOCIAL = "social"
    TECH = "tech"
    VIDEO = "video"
    NSFW = "xx NSFW xx"


class Protection(StrEnum):
    AKAMAI = "akamai"
    ANUBIS = "anubis"
    CAPTCHA = "captcha"
    CLOUDFLARE = "cloudflare"
    CLOUDFRONT = "cloudfront"
    DDOS_GUARD = "ddos-guard"
    MULTIPLE = "multiple"
    OTHER = "other"
    USER_AGENT = "user-agent"
    USER_AUTH = "user-auth"


class SiteStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    BROKEN = "broken"
    BLOCKED = "blocked"


def _unique[T](items: list[T]) -> list[T]:
    dups = [item for item, n in Counter(items).items() if n > 1]
    if dups:
        raise ValueError(f"duplicate items: {dups}")
    return items


_UNIQUE = {"uniqueItems": True}
NonEmptyStr = Annotated[str, StringConstraints(min_length=1)]
UrlTemplate = Annotated[str, StringConstraints(pattern=r"^https?://\S+$")]
SiteId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,126}[a-z0-9])?$")]
StatusCode = Annotated[int, Field(ge=100, le=599)]


class _Model(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, use_attribute_docstrings=True
    )


class Rate(_Model):
    """Site-specific politeness limits."""

    per_host_concurrency: int = Field(default=1, ge=1)
    """Maximum concurrent requests to this site's host."""
    min_gap_ms: int = Field(default=0, ge=0)
    """Minimum gap between requests to this host, in milliseconds."""


LanguageTag = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")]
PathPrefix = Annotated[str, StringConstraints(pattern=r"^/\S{0,200}$")]


class SoftNotFound(_Model):
    """Site-specific signs of a "not found" page that is served with the existence status (a
    soft 404). Every entry is matched literally (never as a regex) and conservatively."""

    titles: Annotated[
        list[Annotated[str, StringConstraints(min_length=3, max_length=200)]], Field(max_length=20)
    ] = Field(default_factory=list)
    """Phrases that mark the not-found page, matched case-insensitively on whole words in the
    page title or first heading, in any language."""
    redirect_paths: Annotated[list[PathPrefix], Field(max_length=20)] = Field(default_factory=list)
    """Path prefixes the site redirects missing profiles to (e.g. "/explore")."""
    canonical_paths: Annotated[list[PathPrefix], Field(max_length=20)] = Field(default_factory=list)
    """Path prefixes of the not-found page's canonical URL (link rel=canonical / og:url)."""
    fingerprints: Annotated[
        list[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]], Field(max_length=20)
    ] = Field(default_factory=list)
    """Response fingerprints (``username-intel`` fingerprint, 16 hex digits) of known
    not-found pages."""


class Site(_Model):
    """How to check whether an account exists on one site."""

    id: SiteId | None = None
    """Explicit stable identifier (lowercase slug). When absent, the ID is derived from the name,
    so renaming the site would change its identity: set ``id`` to keep history attached."""
    name: NonEmptyStr
    """Display name; unique (case-insensitive) within a dataset."""
    uri_check: UrlTemplate
    """URL requested for the check. Must contain {account} unless post_body is used."""
    uri_pretty: UrlTemplate | None = None
    """User-facing profile URL when uri_check is an API."""
    post_body: NonEmptyStr | None = None
    """POST body containing {account}. Requires headers."""
    headers: Annotated[dict[NonEmptyStr, str], Field(min_length=1)] | None = None
    """Extra HTTP request headers."""
    strip_bad_char: NonEmptyStr | None = None
    """Characters removed from the username before building the request."""
    e_code: StatusCode
    """HTTP status when the account exists."""
    e_string: str
    """Response text that is present when the account exists."""
    m_code: StatusCode
    """HTTP status when the account is missing."""
    m_string: str
    """Response text that is present when the account is missing (may be empty)."""
    known: Annotated[
        list[NonEmptyStr], Field(min_length=1, json_schema_extra=_UNIQUE), AfterValidator(_unique)
    ]
    """Verified existing accounts used for self-tests."""
    missing_test: (
        Annotated[
            list[NonEmptyStr],
            Field(min_length=1, max_length=10, json_schema_extra=_UNIQUE),
            AfterValidator(_unique),
        ]
        | None
    ) = None
    """Usernames confirmed NOT to exist on the site, for live evaluation and dataset readiness
    (Phase 10). Optional; a site needs at least 2 to be eligible for ``verified``."""
    cat: Category
    """Site category."""
    valid: bool = True
    """false disables the site."""
    protection: Annotated[
        list[Protection], Field(json_schema_extra=_UNIQUE), AfterValidator(_unique)
    ] = Field(default_factory=list)
    """Anti-automation measures observed on the site."""
    min_len: int | None = Field(default=None, ge=1)
    """Shortest valid username on this site."""
    max_len: int | None = Field(default=None, ge=1)
    """Longest valid username on this site."""
    charset: NonEmptyStr | None = None
    """Python regex a valid username must fully match."""
    rate: Rate | None = None
    """Site-specific rate limits."""
    last_verified: date | None = None
    """Date the definition was last confirmed working (YYYY-MM-DD)."""
    verified_by: NonEmptyStr | None = None
    """Who or what verified the definition (e.g. 'ci')."""
    status: SiteStatus | None = None
    """Health status assigned by the self-test."""
    languages: (
        Annotated[
            list[LanguageTag],
            Field(min_length=1, max_length=10, json_schema_extra=_UNIQUE),
            AfterValidator(_unique),
        ]
        | None
    ) = None
    """Languages the site answers in (BCP 47, e.g. ["de", "en"]); selects the generic
    not-found phrase collections. Without it, only English phrases are used."""
    soft_404: SoftNotFound | None = None
    """Site-specific soft-404 signs (see SoftNotFound)."""

    @field_validator("charset")
    @classmethod
    def _charset_is_safe(cls, v: str | None) -> str | None:
        # dataset-controlled regex: only the backtracking-bounded subset (regex_safety.py)
        if v is not None and (reason := unsafe_reason(v)):
            raise ValueError(f"charset regex is not allowed: {reason}")
        return v

    @model_validator(mode="after")
    def _cross_field_rules(self) -> Self:
        problems: list[str] = []
        if self.post_body is not None:
            if ACCOUNT not in self.post_body:
                problems.append(f"post_body must contain {ACCOUNT}")
            if not self.headers:
                problems.append("post_body requires headers (e.g. Content-Type)")
        elif ACCOUNT not in self.uri_check:
            problems.append(f"uri_check must contain {ACCOUNT} (or use post_body)")

        if self.e_code == self.m_code:
            if not self.e_string:
                problems.append("e_string must be non-empty when e_code == m_code")
            elif self.e_string == self.m_string:
                problems.append("e_string and m_string must differ when e_code == m_code")

        if self.min_len and self.max_len and self.min_len > self.max_len:
            problems.append(f"min_len ({self.min_len}) > max_len ({self.max_len})")
        for account in self.known:
            if self.charset and not bounded_fullmatch(self.charset, account):
                problems.append(f"known account {account!r} does not match charset")
            if (self.min_len and len(account) < self.min_len) or (
                self.max_len and len(account) > self.max_len
            ):
                problems.append(f"known account {account!r} violates min_len/max_len")
        if overlap := set(self.known) & set(self.missing_test or []):
            problems.append(f"accounts listed as both known and missing_test: {sorted(overlap)}")

        if problems:
            raise ValueError("; ".join(problems))
        return self

    def lint(self) -> list[str]:
        """Non-fatal quality warnings (blueprint section 3 rules)."""
        warnings = []
        if len(self.known) < 2:
            warnings.append("fewer than 2 known accounts")
        if not self.e_string:
            warnings.append("empty e_string: existence decided by status code alone")
        if self.e_code == self.m_code and not self.m_string:
            warnings.append("e_code == m_code with empty m_string: weak not-found detection")
        return warnings


class Dataset(_Model):
    """A complete site dataset file."""

    model_config = ConfigDict(title="Username Intelligence site dataset")

    license: Annotated[list[NonEmptyStr], Field(min_length=1)]
    """License text, one line per item."""
    authors: Annotated[
        list[NonEmptyStr], Field(min_length=1, json_schema_extra=_UNIQUE), AfterValidator(_unique)
    ]
    """Contributors."""
    categories: Annotated[
        list[Category], Field(min_length=1, json_schema_extra=_UNIQUE), AfterValidator(_unique)
    ]
    """Every valid category value; must list all of them."""
    sites: list[Site]
    """Site definitions."""

    @model_validator(mode="after")
    def _dataset_rules(self) -> Self:
        problems: list[str] = []
        missing = sorted(c.value for c in set(Category) - set(self.categories))
        if missing:
            problems.append(f"categories is missing: {missing}")
        try:
            effective_site_ids(self.sites)
        except ValueError as e:
            problems.append(str(e))
        names = Counter(site.name.casefold() for site in self.sites)
        dups = sorted(name for name, n in names.items() if n > 1)
        if dups:
            problems.append(f"duplicate site names (case-insensitive): {dups}")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def derived_site_id(name: str) -> str:
    """ID derived from a site name (used when the dataset gives no explicit ``id``).

    ASCII slug; if transliteration drops letters (e.g. Cyrillic) a short name hash is appended
    so the ID stays distinctive ("Чатовка.net" ->
    "net-1a2b3c4d", not "net")."""
    decomposed = unicodedata.normalize("NFKD", name)  # "é" -> "e" + combining accent
    slug = re.sub(r"[^a-z0-9]+", "-", decomposed.encode("ascii", "ignore").decode().lower())
    slug = slug.strip("-")
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    if not slug:
        return f"site-{digest}"
    lost_letters = any(c.isalnum() and not c.isascii() for c in decomposed)
    return f"{slug}-{digest}" if lost_letters else slug


def effective_site_ids(sites: Sequence[Site]) -> list[str]:
    """The ID of every site, in order: explicit ``id`` if set, else derived from the name.

    Derived IDs that collide with each other get a name hash (unchanged since Phase 3). An
    explicit ID that duplicates another explicit or derived ID is an error, never silently
    remapped: that would move one site's history onto another."""
    derived = [derived_site_id(s.name) for s in sites]
    implicit = Counter(d for s, d in zip(sites, derived, strict=True) if s.id is None)
    ids = [
        s.id
        if s.id is not None
        else d
        if implicit[d] == 1
        else f"{d}-{hashlib.sha256(s.name.encode()).hexdigest()[:8]}"
        for s, d in zip(sites, derived, strict=True)
    ]
    dups = sorted(i for i, n in Counter(ids).items() if n > 1)
    if dups:
        raise ValueError(f"duplicate site ids: {dups}")
    return ids
