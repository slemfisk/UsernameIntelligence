"""Structured logging, audit events and request correlation.

- ``configure_logging``: one handler on the root logger (and uvicorn's loggers), JSON lines or
  plain text. ``USERNAME_INTEL_LOG_LEVEL`` (default INFO) and ``USERNAME_INTEL_LOG_FORMAT``
  (``json`` or ``text``, default ``text``).
- ``audit(event, **fields)``: an operational event on the ``username_intel.audit`` logger.
- Every record carries the current request ID (``request_id_var``) when there is one.

Log injection: JSON output escapes every control character; text output escapes CR/LF and
other control characters in the message and in field values, so untrusted text can never start
a new log line. Callers still never pass secrets (tokens, passwords, cookies), raw headers,
response bodies or searched usernames.
"""

import json
import logging
import os
import re
import sys
import time
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
audit_log = logging.getLogger("username_intel.audit")

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_MAX_FIELD = 200
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
QUIET_LOGGERS = ("aiosqlite", "httpx", "httpcore", "hpack", "multipart")
"""Third-party loggers kept at WARNING whatever the level: at DEBUG, aiosqlite logs every SQL
statement WITH its parameters (searched usernames, results) and httpcore logs hosts."""


def quiet_third_party() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def clean(value: object, limit: int = _MAX_FIELD) -> str:
    """One-line, length-limited text for logs: control characters become escape sequences."""
    text = str(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return _CONTROL.sub(lambda m: m.group().encode("unicode_escape").decode("ascii"), text)


def audit(event: str, **fields: object) -> None:
    audit_log.info(event, extra={"event": event, "fields": fields})


class _Throttle:
    """At most one log line per key per ``interval`` (bounded), for events an attacker can
    trigger at will (rate limiting, failed authentication)."""

    def __init__(self, interval: float = 60.0, max_keys: int = 10_000) -> None:
        self._interval = interval
        self._max_keys = max_keys
        self._last: dict[str, float] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        if now - self._last.get(key, -self._interval) < self._interval:
            return False
        if len(self._last) >= self._max_keys:
            self._last.clear()
        self._last[key] = now
        return True


_throttle = _Throttle()


def audit_throttled(event: str, key: str, **fields: object) -> None:
    if _throttle.allow(f"{event}:{key}"):
        audit(event, **fields)


def _fields(record: logging.LogRecord) -> Mapping[str, Any]:
    fields = getattr(record, "fields", None)
    return fields if isinstance(fields, Mapping) else {}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": clean(record.getMessage(), 2000),
        }
        if event := getattr(record, "event", None):
            entry["event"] = event
        for key, value in _fields(record).items():
            entry[key] = value if isinstance(value, int | float | bool | None) else clean(value)
        if (rid := request_id_var.get()) is not None:
            entry["request_id"] = rid
        if record.exc_info and record.exc_info[0] is not None:
            entry["exc_type"] = record.exc_info[0].__name__  # never the message or traceback
        return json.dumps(entry, ensure_ascii=True)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds")
        parts = [ts, record.levelname, record.name, clean(record.getMessage(), 2000)]
        parts += [f"{k}={clean(v)}" for k, v in _fields(record).items()]
        if (rid := request_id_var.get()) is not None:
            parts.append(f"request_id={rid}")
        if record.exc_info and record.exc_info[0] is not None:
            parts.append(f"exc_type={record.exc_info[0].__name__}")
        return " ".join(parts)


def configure_logging(
    level: str | None = None, fmt: str | None = None, environ: Mapping[str, str] | None = None
) -> None:
    env = os.environ if environ is None else environ
    level = (level or env.get("USERNAME_INTEL_LOG_LEVEL") or "INFO").upper()
    fmt = (fmt or env.get("USERNAME_INTEL_LOG_FORMAT") or "text").lower()
    if level not in LEVELS:
        raise ValueError(f"USERNAME_INTEL_LOG_LEVEL must be one of {', '.join(LEVELS)}")
    if fmt not in ("json", "text"):
        raise ValueError("USERNAME_INTEL_LOG_FORMAT must be json or text")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    quiet_third_party()
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = [handler]
        lg.propagate = False
        lg.setLevel(level)
    # uvicorn's access lines include the query string (searched usernames in ?username=...);
    # RequestContextMiddleware writes its own access lines without it
    access = logging.getLogger("uvicorn.access")
    access.handlers = []
    access.propagate = False
    access.disabled = True
