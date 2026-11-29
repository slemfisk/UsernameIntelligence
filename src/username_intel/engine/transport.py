"""SSRF-safe HTTPX transport and the fetcher that drives it.

- ``PinnedTransport``: an ``httpx.AsyncHTTPTransport`` whose connection pool uses
  ``PinnedBackend``: every connection is made to a policy-validated IP; TLS keeps the hostname.
- ``Fetcher.fetch``: one ``PreparedRequest`` -> ``FetchOutcome``. Separate connect/read/write/pool
  timeouts plus a total deadline per attempt, a response size cap, manual redirects (each hop
  re-validated), explicit retries, Retry-After shared through the scheduler, structured errors.
"""

import asyncio
import random
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum

import httpcore
import httpx

from username_intel.engine.blocking import BlockKind, detect_block
from username_intel.engine.builder import PreparedRequest
from username_intel.engine.common import HttpResponse
from username_intel.engine.scheduler import Scheduler, default_scheduler
from username_intel.engine.url_policy import (
    DnsError,
    PinnedBackend,
    PolicyViolationError,
    Resolver,
    UrlPolicy,
    system_resolver,
)


class ErrorKind(StrEnum):
    POLICY = "policy"
    DNS = "dns"
    TLS = "tls"
    CONNECT = "connect"
    TIMEOUT = "timeout"
    PROTOCOL = "protocol"
    TOO_LARGE = "too_large"
    REDIRECT_LOOP = "redirect_loop"
    TOO_MANY_REDIRECTS = "too_many_redirects"


_RETRYABLE = frozenset({ErrorKind.CONNECT, ErrorKind.TIMEOUT})


@dataclass(frozen=True)
class TransportError:
    kind: ErrorKind
    message: str

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE


@dataclass(frozen=True)
class TransportConfig:
    connect_timeout: float = 5.0
    read_timeout: float = 10.0
    write_timeout: float = 5.0
    pool_timeout: float = 5.0
    deadline: float = 20.0
    """Total time for one attempt (connect + send + headers + body); stops slow-drip bodies."""
    max_body_bytes: int = 2 * 1024 * 1024
    max_redirects: int = 5
    max_attempts: int = 3
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    backoff_base: float = 0.5
    backoff_max: float = 8.0
    max_retry_after: float = 60.0
    """A longer Retry-After is still honoured for the host, but this request gives up."""
    max_connections: int = 100
    user_agent: str = "UsernameIntel/0.1 (self-hosted; checks public profile URLs only)"


@dataclass(frozen=True)
class FetchOutcome:
    request: PreparedRequest
    responses: tuple[HttpResponse, ...] = ()
    """Every response received, in redirect order; the last one is the final response."""
    error: TransportError | None = None
    attempts: int = 0
    redirect_rejected: str | None = None
    """Set when a redirect was not followed because its target failed the URL policy."""

    @property
    def final(self) -> HttpResponse | None:
        return self.responses[-1] if self.responses else None


def default_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class PinnedTransport(httpx.AsyncHTTPTransport):
    def __init__(
        self,
        policy: UrlPolicy,
        *,
        resolver: Resolver = system_resolver,
        ssl_context: ssl.SSLContext | None = None,
        max_connections: int = 100,
    ) -> None:
        ctx = ssl_context or default_ssl_context()
        super().__init__(verify=ctx, trust_env=False, retries=0)
        # ponytail: httpx has no public network-backend hook, so we replace its private pool.
        # Fail closed if that attribute ever disappears (pinned to httpx<0.30 in pyproject).
        if not isinstance(getattr(self, "_pool", None), httpcore.AsyncConnectionPool):
            raise RuntimeError("unsupported httpx version: cannot install the pinned backend")
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ctx,
            max_connections=max_connections,
            max_keepalive_connections=max_connections // 5 or 1,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=PinnedBackend(policy, resolver),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if "sni_hostname" in request.extensions:
            raise PolicyViolationError("overriding the TLS server name is not allowed")
        return await super().handle_async_request(request)


class _FetchFailedError(Exception):
    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.error = TransportError(kind, message)


def _is_tls_error(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def retry_after_seconds(value: str | None) -> float | None:
    """Parse Retry-After (delta-seconds or HTTP-date); None when absent or malformed."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class Fetcher:
    """Executes prepared requests. Share one per process; all jobs share its scheduler."""

    def __init__(
        self,
        policy: UrlPolicy,
        scheduler: Scheduler | None = None,
        config: TransportConfig | None = None,
        *,
        resolver: Resolver = system_resolver,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.policy = policy
        self.scheduler = scheduler or default_scheduler()
        self.config = config or TransportConfig()
        self._transport = PinnedTransport(
            policy,
            resolver=resolver,
            ssl_context=ssl_context,
            max_connections=self.config.max_connections,
        )
        c = self.config
        self._timeouts = httpx.Timeout(
            connect=c.connect_timeout,
            read=c.read_timeout,
            write=c.write_timeout,
            pool=c.pool_timeout,
        ).as_dict()

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> "Fetcher":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def fetch(self, request: PreparedRequest, *, job: object) -> FetchOutcome:
        """Run ``request`` for ``job``; never raises for network/policy problems."""
        method, url, body = request.method, request.url, request.body
        defaults = [("User-Agent", self.config.user_agent), ("Accept-Encoding", "identity")]
        overridden = {k.lower() for k, _ in request.headers}
        headers = [h for h in defaults if h[0].lower() not in overridden] + list(request.headers)
        responses: list[HttpResponse] = []
        visited = {url}
        attempts = 0
        while True:
            response, error, used = await self._send_with_retries(
                method, url, headers, body, request, job
            )
            attempts += used
            if response is None:
                return FetchOutcome(request, tuple(responses), error, attempts)
            responses.append(response)
            location = response.location
            if location is None or response.status in request.stop_statuses:
                return FetchOutcome(request, tuple(responses), None, attempts)

            target = str(httpx.URL(url).join(location))
            try:
                self.policy.check_url(target, request.allowed_hosts)
            except PolicyViolationError as e:
                return FetchOutcome(request, tuple(responses), None, attempts, f"{target}: {e}")
            if target in visited:
                err = TransportError(ErrorKind.REDIRECT_LOOP, f"redirect loop at {target}")
                return FetchOutcome(request, tuple(responses), err, attempts)
            if len(responses) > self.config.max_redirects:
                err = TransportError(
                    ErrorKind.TOO_MANY_REDIRECTS, f"more than {self.config.max_redirects} redirects"
                )
                return FetchOutcome(request, tuple(responses), err, attempts)
            visited.add(target)
            if response.status == 303 or (response.status in (301, 302) and method == "POST"):
                method, body = "GET", None
                headers = [(k, v) for k, v in headers if k.lower() != "content-type"]
            if httpx.URL(target).host != httpx.URL(url).host:
                headers = [
                    (k, v) for k, v in headers if k.lower() not in ("authorization", "cookie")
                ]
            url = target

    async def _send_with_retries(
        self,
        method: str,
        url: str,
        headers: list[tuple[str, str]],
        body: bytes | None,
        request: PreparedRequest,
        job: object,
    ) -> tuple[HttpResponse | None, TransportError | None, int]:
        cfg = self.config
        host = httpx.URL(url).raw_host.decode()
        for attempt in range(1, cfg.max_attempts + 1):
            last = attempt == cfg.max_attempts
            try:
                async with self.scheduler.slot(job, host, request.limits):
                    response = await self._send_once(method, url, headers, body)
            except _FetchFailedError as f:
                if last or not f.error.retryable:
                    return None, f.error, attempt
                await asyncio.sleep(self._backoff(attempt))
                continue

            if response.status not in cfg.retry_statuses or last:
                return response, None, attempt
            block = detect_block(response)
            if block is not None and block.kind is not BlockKind.RATE_LIMITED:
                return response, None, attempt  # access-control challenge: never retried
            delay = retry_after_seconds(response.headers.get("retry-after"))
            if delay is not None:
                self.scheduler.pause_host(host, delay)  # every job waits for this host
                if delay > cfg.max_retry_after:
                    return response, None, attempt
                continue  # the next slot() waits until the pause is over
            await asyncio.sleep(self._backoff(attempt))
        raise AssertionError("unreachable")  # pragma: no cover

    def _backoff(self, attempt: int) -> float:
        cfg = self.config
        return min(cfg.backoff_max, cfg.backoff_base * 2.0 ** (attempt - 1)) * random.uniform(
            0.5, 1
        )

    async def _send_once(
        self, method: str, url: str, headers: list[tuple[str, str]], body: bytes | None
    ) -> HttpResponse:
        limit = self.config.max_body_bytes
        req = httpx.Request(
            method, url, headers=headers, content=body, extensions={"timeout": self._timeouts}
        )
        try:
            async with asyncio.timeout(self.config.deadline):
                resp = await self._transport.handle_async_request(req)
                resp.request = req
                try:
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > limit:
                        raise _FetchFailedError(
                            ErrorKind.TOO_LARGE, f"Content-Length {declared} > {limit}"
                        )
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data += chunk
                        if len(data) > limit:
                            raise _FetchFailedError(
                                ErrorKind.TOO_LARGE, f"body exceeds {limit} bytes"
                            )
                finally:
                    await resp.aclose()
        except PolicyViolationError as e:
            raise _FetchFailedError(ErrorKind.POLICY, str(e)) from e
        except DnsError as e:
            raise _FetchFailedError(ErrorKind.DNS, str(e)) from e
        except TimeoutError as e:
            raise _FetchFailedError(
                ErrorKind.TIMEOUT, f"deadline of {self.config.deadline}s exceeded"
            ) from e
        except httpx.TimeoutException as e:
            raise _FetchFailedError(ErrorKind.TIMEOUT, f"{type(e).__name__}: {e}") from e
        except httpx.ConnectError as e:
            kind = ErrorKind.TLS if _is_tls_error(e) else ErrorKind.CONNECT
            raise _FetchFailedError(kind, f"{type(e).__name__}: {e}") from e
        except httpx.NetworkError as e:  # reset / broken pipe mid-exchange
            raise _FetchFailedError(ErrorKind.CONNECT, f"{type(e).__name__}: {e}") from e
        except (httpx.ProtocolError, httpx.DecodingError) as e:
            raise _FetchFailedError(ErrorKind.PROTOCOL, f"{type(e).__name__}: {e}") from e
        return HttpResponse(url, resp.status_code, resp.headers, bytes(data))
