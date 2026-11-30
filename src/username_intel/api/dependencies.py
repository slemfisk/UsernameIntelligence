"""FastAPI dependencies. All state lives on ``app.state.services`` (created by the lifespan).

Every dependency and route is ``async def``: they run on the event loop, never in FastAPI's
threadpool, so limiter and job-limit bookkeeping is never touched by two threads at once.
"""

import time
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from username_intel.api.auth import Authenticator, Principal
from username_intel.api.config import ApiSettings
from username_intel.api.errors import ApiError, rate_limited
from username_intel.api.limits import RateLimiter
from username_intel.api.services.job_service import JobService
from username_intel.evaluation.readiness import DatasetReadiness
from username_intel.logs import audit_throttled
from username_intel.scan.registry import SiteRegistry

_bearer = HTTPBearer(auto_error=False, description="Static API key issued by the operator")


@dataclass
class AppServices:
    settings: ApiSettings
    registry: SiteRegistry
    jobs: JobService
    authenticator: Authenticator
    request_limiter: RateLimiter
    """Per principal."""
    auth_failure_limiter: RateLimiter
    """Per client address, charged on failed authentication."""
    public_limiter: RateLimiter
    """Per client address, for unauthenticated endpoints."""
    started_monotonic: float = field(default_factory=time.monotonic)
    readiness: DatasetReadiness | None = None
    """Computed on first request, then cached (the dataset can't change while running)."""


async def get_services(request: Request) -> AppServices:
    services: AppServices | None = getattr(request.app.state, "services", None)
    if services is None:
        raise ApiError(503, "unavailable", "service is not running")
    return services


Services = Annotated[AppServices, Depends(get_services)]


def _client(request: Request) -> str:
    """The direct TCP peer. The API is never browser-facing (the dashboard calls it over a
    private network), so forwarding headers are never trusted here: run uvicorn with
    ``--no-proxy-headers`` so X-Forwarded-For can't replace the peer address either."""
    return request.client.host if request.client else "unknown"


async def public_rate_limit(request: Request, services: Services) -> None:
    client = _client(request)
    if (wait := services.public_limiter.hit(client)) is not None:
        audit_throttled("rate_limited", client, scope="public", client=client)
        raise rate_limited(wait)


async def require_principal(
    request: Request,
    services: Services,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    client = _client(request)
    if (wait := services.auth_failure_limiter.peek(client)) is not None:
        audit_throttled("rate_limited", client, scope="auth_failures", client=client)
        raise rate_limited(wait, "too many failed authentication attempts")
    principal = services.authenticator.authenticate(
        credentials.credentials if credentials else None
    )
    if principal is None:
        services.auth_failure_limiter.hit(client)
        # never the presented token; throttled because an attacker can trigger it at will
        audit_throttled("auth.failure", client, client=client)
        raise ApiError(
            401,
            "unauthorized",
            "missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if (wait := services.request_limiter.hit(principal.id)) is not None:
        audit_throttled("rate_limited", principal.id, scope="principal", owner=principal.id)
        raise rate_limited(wait)
    return principal


CurrentPrincipal = Annotated[Principal, Depends(require_principal)]
