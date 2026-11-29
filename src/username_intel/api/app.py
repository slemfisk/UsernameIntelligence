"""Application factory and lifespan.

Run: ``uvicorn username_intel.api.app:create_app --factory --timeout-graceful-shutdown 10``

Startup: open the SQLite database (migrations + integrity check), register the dataset
version and site identities, mark jobs left unfinished by a previous process ``interrupted``,
apply storage retention, then build exactly one of each: Fetcher (whose scheduler is the
application-wide ``default_scheduler()``), ScanRunner, JobService and rate limiters.

Shutdown: stop accepting jobs, cancel active ones and persist them as ``cancelled`` (waiting
``shutdown_grace_seconds``), end SSE streams, close HTTP resources, then the database.
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from username_intel.api.auth import Authenticator
from username_intel.api.config import ApiSettings
from username_intel.api.dependencies import AppServices
from username_intel.api.errors import install_error_handlers
from username_intel.api.limits import RateLimiter
from username_intel.api.middleware import HardeningMiddleware, RequestContextMiddleware
from username_intel.api.routes import health, jobs, sites
from username_intel.api.services.job_service import JobService
from username_intel.engine.transport import Fetcher
from username_intel.logs import audit, configure_logging
from username_intel.scan.registry import SiteRegistry
from username_intel.scan.runner import ScanRunner
from username_intel.storage.database import Database
from username_intel.storage.repository import Repository

log = logging.getLogger("username_intel.api")
FetcherFactory = Callable[[SiteRegistry], Fetcher]


def _default_fetcher(registry: SiteRegistry) -> Fetcher:
    return Fetcher(registry.policy)  # application-wide scheduler


def create_app(
    settings: ApiSettings | None = None,
    *,
    registry: SiteRegistry | None = None,
    fetcher_factory: FetcherFactory | None = None,
) -> FastAPI:
    """``registry``/``fetcher_factory`` are injection points (tests point them at a local
    mock server); production uses the dataset from settings and the default fetcher."""
    if settings is None:  # the deployed service (tests pass settings and keep pytest's logging)
        configure_logging()
    cfg = settings or ApiSettings.from_env()  # fail fast on missing/invalid credentials
    limits = cfg.limits

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        reg = registry or SiteRegistry.from_path(
            cfg.dataset_path, expected_sha256=cfg.dataset_sha256
        )
        db = await Database.open(cfg.database_path, busy_timeout_ms=cfg.storage.busy_timeout_ms)
        try:
            repo = Repository(db)
            registration = await repo.register_dataset(reg)
            for warning in registration.warnings:
                log.warning("dataset identity: %s", warning)
            recovered = await repo.recover_interrupted()
            for job_id in recovered:
                audit("job.interrupted", job_id=job_id, reason="unfinished at startup")
            fetcher = (fetcher_factory or _default_fetcher)(reg)
            service = JobService(ScanRunner(reg, fetcher), limits, repo, cfg.storage)
            try:
                await service.run_maintenance()
                service.start_maintenance()
                app.state.services = AppServices(
                    settings=cfg,
                    registry=reg,
                    jobs=service,
                    authenticator=Authenticator(cfg.api_keys),
                    request_limiter=RateLimiter(
                        limits.requests_per_minute,
                        limits.request_burst,
                        max_keys=limits.rate_limit_max_keys,
                    ),
                    auth_failure_limiter=RateLimiter(
                        limits.auth_failures_per_minute,
                        limits.auth_failure_burst,
                        max_keys=limits.rate_limit_max_keys,
                    ),
                    public_limiter=RateLimiter(
                        limits.public_requests_per_minute,
                        limits.public_burst,
                        max_keys=limits.rate_limit_max_keys,
                    ),
                )
                audit(
                    "api.started",
                    sites=len(reg.sites),
                    dataset_version=reg.version,
                    dataset_sha256=reg.sha256,
                    principals=len(cfg.api_keys),
                )
                yield
            finally:
                await service.shutdown()
                await fetcher.aclose()
                app.state.services = None
        finally:
            await db.close()
            audit("api.stopped")

    app = FastAPI(
        title="Username Intelligence API",
        version="1",
        summary="Authenticated, rate-limited username checks against a curated site dataset.",
        lifespan=lifespan,
        redoc_url=None,
    )
    app.add_middleware(HardeningMiddleware, max_body_bytes=limits.max_request_bytes)
    app.add_middleware(RequestContextMiddleware)  # outermost: every response gets an ID
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(sites.router)
    app.include_router(jobs.router)
    return app
