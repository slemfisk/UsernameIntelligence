"""Phase 7: readiness, operator status, request correlation, audit logging, log injection and
forwarded-header handling (local ASGI app and mock sites only)."""

import asyncio
import dataclasses
import json
import logging
from pathlib import Path

import httpx
import pytest

from username_intel.api.config import ApiSettings, ConfigError
from username_intel.logs import (
    JsonFormatter,
    TextFormatter,
    clean,
    configure_logging,
    quiet_third_party,
)
from username_intel.storage.backup import backup_database

from api_support import ALICE, BOB, TOKENS, Api, auth
from conftest import ApiFactory

pytestmark = pytest.mark.anyio
V1 = "/api/v1"
NL, CR, ESC, LS, BACKSLASH = chr(10), chr(13), chr(27), chr(0x2028), chr(92)


def operators(api: Api, *names: str) -> None:
    api.services.settings = dataclasses.replace(
        api.services.settings, operator_principals=frozenset(names)
    )


# --- liveness / readiness ----------------------------------------------------------------


async def test_readiness_reports_database_and_shutdown(api: Api) -> None:
    r = await api.client.get("/health/ready")
    assert (r.status_code, r.json()) == (200, {"status": "ready"})
    api.services.jobs.accepting = False
    r = await api.client.get("/health/ready")
    assert (r.status_code, r.json()) == (503, {"status": "not_ready"})
    api.services.jobs.accepting = True
    await api.services.jobs.repo.db.close()
    r = await api.client.get("/health/ready")
    assert (r.status_code, r.json()) == (503, {"status": "not_ready"})  # no detail leaks


# --- operator status ---------------------------------------------------------------------


async def test_status_is_for_operator_keys_only(api: Api) -> None:
    assert (await api.client.get(f"{V1}/status")).status_code == 401
    r = await api.client.get(f"{V1}/status", headers=auth(ALICE))
    assert (r.status_code, r.json()["error"]["code"]) == (403, "forbidden")
    operators(api, "bob")
    assert (await api.client.get(f"{V1}/status", headers=auth(ALICE))).status_code == 403
    assert (await api.client.get(f"{V1}/status", headers=auth(BOB))).status_code == 200


async def test_status_numbers_and_backup(api: Api, tmp_path: Path) -> None:
    operators(api, "alice")
    created = await api.create(ALICE, usernames=["secretname"])
    await api.finish("alice", created.json()["id"])
    db_path = api.services.settings.database_path
    await asyncio.to_thread(backup_database, db_path, tmp_path / "status.bak")
    r = await api.client.get(f"{V1}/status", headers=auth(ALICE))
    body = r.json()
    assert body["accepting_jobs"] is True
    assert body["dataset"]["sha256"] == api.services.registry.sha256
    assert body["jobs_by_state"] == {"completed": 1}
    assert body["active_jobs"] == 0
    assert body["sse_streams"] == 0
    assert body["database"]["schema_version"] >= 1
    assert body["database"]["max_bytes"] == api.services.jobs.storage.max_database_bytes
    assert body["last_backup"]["jobs"] == 1
    assert "secretname" not in r.text  # global numbers only
    assert db_path.name not in r.text


def test_operator_principals_must_have_keys() -> None:
    with pytest.raises(ConfigError, match="without an API key"):
        ApiSettings.from_keys(TOKENS, operator_principals=frozenset({"carol"}))
    env = {
        "USERNAME_INTEL_API_KEYS": f"alice:{ALICE}",
        "USERNAME_INTEL_OPERATOR_PRINCIPALS": "alice",
    }
    assert ApiSettings.from_env(env).operator_principals == {"alice"}
    assert ApiSettings.from_env({"USERNAME_INTEL_API_TOKEN": ALICE}).operator_principals == set()


# --- correlation and access logs ---------------------------------------------------------


async def test_request_ids(api: Api) -> None:
    r = await api.client.get("/health")
    assert len(r.headers["x-request-id"]) == 32
    r = await api.client.get("/health", headers={"X-Request-ID": "dash-1234abcd"})
    assert r.headers["x-request-id"] == "dash-1234abcd"
    for bad in ("short", "x" * 65, "has space 123", "a,b;c=d-123456"):
        r = await api.client.get("/health", headers={"X-Request-ID": bad})
        assert r.headers["x-request-id"] != bad


async def test_logs_hold_no_usernames_queries_or_tokens(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    quiet_third_party()  # what configure_logging does in production, even at DEBUG
    with caplog.at_level(logging.DEBUG):
        created = await api.create(ALICE, usernames=["findme"])
        job_id = created.json()["id"]
        await api.finish("alice", job_id)
        await api.client.get(f"{V1}/jobs/{job_id}/results?username=findme", headers=auth(ALICE))
        await api.client.get(f"{V1}/jobs/{job_id}/export?format=csv", headers=auth(ALICE))
    text = caplog.text
    assert "findme" not in text  # neither in audit events nor in access lines (no query)
    assert ALICE not in text
    events = [getattr(r, "event", None) for r in caplog.records]
    for name in ("job.created", "job.finished", "job.exported"):
        assert name in events
    access = [r.getMessage() for r in caplog.records if r.name == "username_intel.access"]
    assert f"GET {V1}/jobs/{job_id}/results 200" in access
    exported = next(r for r in caplog.records if getattr(r, "event", None) == "job.exported")
    assert exported.fields["format"] == "csv"  # type: ignore[attr-defined]
    assert exported.fields["owner"] == "alice"  # type: ignore[attr-defined]


async def test_rate_limit_and_auth_failure_events_are_throttled(
    make_api: ApiFactory, caplog: pytest.LogCaptureFixture
) -> None:
    api: Api = await make_api(auth_failure_burst=2, auth_failures_per_minute=1)
    with caplog.at_level(logging.INFO):
        for _ in range(20):
            await api.client.get(f"{V1}/sites", headers=auth("x" * 40))
    events = [getattr(r, "event", None) for r in caplog.records]
    assert events.count("auth.failure") == 1  # an attacker can't flood the log
    assert events.count("rate_limited") == 1


# --- forwarded headers -------------------------------------------------------------------


async def test_forwarded_headers_never_change_the_client_address(make_api: ApiFactory) -> None:
    """The API trusts only the TCP peer: spoofed X-Forwarded-For/Forwarded values can't escape
    the per-address authentication lockout."""
    api: Api = await make_api(auth_failure_burst=3, auth_failures_per_minute=1)
    for i in range(3):
        spoof = {"X-Forwarded-For": f"203.0.113.{i}", "Forwarded": f"for=198.51.100.{i}"}
        r = await api.client.get(f"{V1}/sites", headers=auth("x" * 40) | spoof)
        assert r.status_code == 401
    fresh = {"X-Forwarded-For": "192.0.2.77", "X-Real-IP": "192.0.2.77"}
    r = await api.client.get(f"{V1}/sites", headers=auth(ALICE) | fresh)
    assert r.status_code == 429


async def test_other_peers_keep_their_own_budget(make_api: ApiFactory) -> None:
    api: Api = await make_api(auth_failure_burst=2, auth_failures_per_minute=1)
    for _ in range(2):
        await api.client.get(f"{V1}/sites", headers=auth("x" * 40))
    assert (await api.client.get(f"{V1}/sites", headers=auth(ALICE))).status_code == 429
    other = httpx.ASGITransport(app=api.app, client=("10.9.8.7", 4000))
    async with httpx.AsyncClient(transport=other, base_url="http://api.test") as client:
        assert (await client.get(f"{V1}/sites", headers=auth(ALICE))).status_code == 200


# --- log formatting ----------------------------------------------------------------------


def record(msg: str, **fields: object) -> logging.LogRecord:
    rec = logging.LogRecord("t", logging.WARNING, __file__, 1, msg, None, None)
    rec.fields = fields
    return rec


@pytest.mark.parametrize("formatter", [JsonFormatter(), TextFormatter()])
def test_untrusted_text_cannot_forge_log_lines(formatter: logging.Formatter) -> None:
    evil = f"x{NL}2026-01-01 CRITICAL forged{CR}{ESC}[2J{LS}y"
    line = formatter.format(record(evil, path=evil))
    for char in (NL, CR, ESC, LS):
        assert char not in line
    assert "forged" in line  # kept, but on the same line, escaped
    if isinstance(formatter, JsonFormatter):
        assert json.loads(line)["path"].startswith(f"x{BACKSLASH}n2026")


def test_clean_truncates() -> None:
    assert clean("a" * 500).endswith("...")
    assert len(clean("a" * 500)) == 203


def test_configured_logging_silences_query_string_access_logs() -> None:
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        configure_logging(environ={"USERNAME_INTEL_LOG_FORMAT": "json"})
        assert logging.getLogger("uvicorn.access").disabled  # it logs ?username=...
        assert logging.getLogger("aiosqlite").level == logging.WARNING  # logs SQL parameters
    finally:
        root.handlers, _ = saved
        root.setLevel(saved[1])
        logging.getLogger("uvicorn.access").disabled = False


def test_configure_logging_validates() -> None:
    with pytest.raises(ValueError, match="LOG_LEVEL"):
        configure_logging(environ={"USERNAME_INTEL_LOG_LEVEL": "LOUD"})
    with pytest.raises(ValueError, match="LOG_FORMAT"):
        configure_logging(environ={"USERNAME_INTEL_LOG_FORMAT": "xml"})
