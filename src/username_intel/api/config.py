"""API settings from environment variables.

Credentials:
- ``USERNAME_INTEL_API_TOKEN``: one bearer token for the principal ``default``.
- ``USERNAME_INTEL_API_KEYS``: ``name:token,name2:token2``; each key is its own principal (owner).

Only SHA-256 digests of tokens are kept in memory; tokens never appear in reprs, logs or error
messages. Startup fails (fail closed) if no valid key is configured.

Limits: ``USERNAME_INTEL_LIMIT_<FIELD>`` overrides any ``Limits`` field, e.g.
``USERNAME_INTEL_LIMIT_MAX_ACTIVE_JOBS_PER_OWNER=1``.

Operators: ``USERNAME_INTEL_OPERATOR_PRINCIPALS`` (comma-separated principal names) may read
``GET /api/v1/status`` (global operational numbers). Empty by default: nobody can.

Storage: ``USERNAME_INTEL_DATABASE`` (SQLite file, default ``var/username-intel.db``) and
``USERNAME_INTEL_STORAGE_<FIELD>`` for any ``storage.retention.StorageLimits`` field.
"""

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from username_intel.scan.job import MAX_CONCURRENCY, MAX_USERNAMES
from username_intel.storage.database import DEFAULT_DATABASE_PATH
from username_intel.storage.retention import StorageLimits

ENV_PREFIX = "USERNAME_INTEL_"
DEFAULT_DATABASE = DEFAULT_DATABASE_PATH
MIN_TOKEN_LENGTH = 32
MAX_TOKEN_LENGTH = 512
_PRINCIPAL = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")


class ConfigError(ValueError):
    """Invalid API configuration. Messages never include secret values."""


class Limits(BaseModel):
    """Conservative defaults; every value is a hard server-side limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_active_jobs_per_owner: int = Field(default=2, ge=1)
    max_active_jobs_global: int = Field(default=8, ge=1)
    max_usernames_per_job: int = Field(default=5, ge=1, le=MAX_USERNAMES)
    max_concurrency_per_job: int = Field(default=8, ge=1, le=MAX_CONCURRENCY)
    default_page_size: int = Field(default=50, ge=1)
    max_page_size: int = Field(default=200, ge=1)
    max_export_bytes: int = Field(default=5 * 1024 * 1024, ge=1024)
    max_request_bytes: int = Field(default=16 * 1024, ge=256)
    requests_per_minute: float = Field(default=120, gt=0)
    request_burst: int = Field(default=30, ge=1)
    auth_failures_per_minute: float = Field(default=10, gt=0)
    auth_failure_burst: int = Field(default=5, ge=1)
    public_requests_per_minute: float = Field(default=60, gt=0)
    public_burst: int = Field(default=20, ge=1)
    rate_limit_max_keys: int = Field(default=10_000, ge=1)
    max_sse_per_owner: int = Field(default=4, ge=1)
    max_sse_seconds: float = Field(default=300, gt=0)
    """A stream is closed after this long; clients reconnect with Last-Event-ID."""
    sse_heartbeat_seconds: float = Field(default=15, gt=0)
    sse_retry_ms: int = Field(default=3000, ge=100)
    event_history: int = Field(default=200, ge=10)
    """Events retained per job; older ones are replaced by a resync snapshot on reconnect."""
    progress_event_interval: float = Field(default=0.5, ge=0)
    max_retained_jobs_per_owner: int = Field(default=20, ge=1)
    retained_job_seconds: float = Field(default=3600, gt=0)
    shutdown_grace_seconds: float = Field(default=5, ge=0)


@dataclass(frozen=True)
class ApiKey:
    principal: str
    digest: bytes = field(repr=False)

    @classmethod
    def from_token(cls, principal: str, token: str) -> "ApiKey":
        if not _PRINCIPAL.fullmatch(principal):
            raise ConfigError(f"invalid principal name {principal!r} (a-z, 0-9, _ . -)")
        if not MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH or not token.isprintable():
            raise ConfigError(
                f"token for {principal!r} must be {MIN_TOKEN_LENGTH}-{MAX_TOKEN_LENGTH} printable "
                "characters"
            )
        return cls(principal, hashlib.sha256(token.encode()).digest())


@dataclass(frozen=True)
class ApiSettings:
    api_keys: tuple[ApiKey, ...]
    dataset_path: Path = Path("data/sites.json")
    dataset_sha256: str | None = None
    limits: Limits = field(default_factory=Limits)
    database_path: Path = DEFAULT_DATABASE
    storage: StorageLimits = field(default_factory=StorageLimits)
    operator_principals: frozenset[str] = frozenset()
    live_report_path: Path | None = None
    """An authorized live evaluation report (``quality live --output``): the only evidence that
    can make a site ``verified`` in GET /api/v1/datasets/readiness."""

    def __post_init__(self) -> None:
        if not self.api_keys:
            raise ConfigError(
                f"no API key configured: set {ENV_PREFIX}API_TOKEN or {ENV_PREFIX}API_KEYS"
            )
        principals = [k.principal for k in self.api_keys]
        if len(set(principals)) != len(principals):
            raise ConfigError("duplicate principal names in API keys")
        if len({k.digest for k in self.api_keys}) != len(self.api_keys):
            raise ConfigError("the same token is configured for more than one principal")
        if unknown := self.operator_principals - set(principals):
            raise ConfigError(f"operator principal(s) without an API key: {sorted(unknown)}")

    @classmethod
    def from_keys(
        cls,
        keys: Mapping[str, str],
        *,
        dataset_path: Path = Path("data/sites.json"),
        dataset_sha256: str | None = None,
        limits: Limits | None = None,
        database_path: Path = DEFAULT_DATABASE,
        storage: StorageLimits | None = None,
        operator_principals: frozenset[str] = frozenset(),
        live_report_path: Path | None = None,
    ) -> "ApiSettings":
        return cls(
            tuple(ApiKey.from_token(p, t) for p, t in keys.items()),
            dataset_path=dataset_path,
            dataset_sha256=dataset_sha256,
            limits=limits or Limits(),
            database_path=database_path,
            storage=storage or StorageLimits(),
            operator_principals=operator_principals,
            live_report_path=live_report_path,
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ApiSettings":
        env = os.environ if environ is None else environ
        keys: dict[str, str] = {}
        if token := env.get(f"{ENV_PREFIX}API_TOKEN"):
            keys["default"] = token
        for item in filter(
            None, (s.strip() for s in env.get(f"{ENV_PREFIX}API_KEYS", "").split(","))
        ):
            principal, sep, token = item.partition(":")
            if not sep:
                raise ConfigError(f"{ENV_PREFIX}API_KEYS entries must be name:token")
            if principal in keys:
                raise ConfigError(f"duplicate principal name {principal!r}")
            keys[principal] = token
        limits = _from_env(Limits, env, "LIMIT_", "limit")
        try:
            storage = StorageLimits.from_env(env)
        except ValueError as e:
            raise ConfigError(str(e)) from None
        return cls(
            tuple(ApiKey.from_token(p, t) for p, t in keys.items()),
            dataset_path=Path(env.get(f"{ENV_PREFIX}DATASET", "data/sites.json")),
            dataset_sha256=env.get(f"{ENV_PREFIX}DATASET_SHA256") or None,
            limits=limits,
            database_path=Path(env.get(f"{ENV_PREFIX}DATABASE") or DEFAULT_DATABASE),
            storage=storage,
            operator_principals=frozenset(
                filter(
                    None,
                    (s.strip() for s in env.get(f"{ENV_PREFIX}OPERATOR_PRINCIPALS", "").split(",")),
                )
            ),
            live_report_path=Path(p) if (p := env.get(f"{ENV_PREFIX}LIVE_REPORT")) else None,
        )


def _from_env[M: BaseModel](model: type[M], env: Mapping[str, str], infix: str, what: str) -> M:
    prefix = f"{ENV_PREFIX}{infix}"
    overrides = {
        name.removeprefix(prefix).lower(): value
        for name, value in env.items()
        if name.startswith(prefix)
    }
    try:
        return model.model_validate(overrides)  # str -> number coercion (lax mode)
    except ValidationError as e:
        fields = ", ".join(str(err["loc"][0]) for err in e.errors())
        raise ConfigError(f"invalid {what} setting(s): {fields}") from None
