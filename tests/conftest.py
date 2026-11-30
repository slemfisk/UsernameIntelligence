import ipaddress
import ssl
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import trustme

from username_intel import logs
from username_intel.api.app import create_app
from username_intel.api.config import ApiSettings, Limits
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import Fetcher, TransportConfig, default_ssl_context
from username_intel.engine.url_policy import HostAllowlist, UrlPolicy
from username_intel.scan.registry import SiteRegistry
from username_intel.storage.retention import StorageLimits

from api_support import TOKENS, Api, api_dataset
from factories import write
from mock_server import FakeDns, MockServer, users_api

CERT_HOSTS = ["mock.test", "alt.test", "private.test", "rebind.test"]
ALLOWED_HOSTS = frozenset([*CERT_HOSTS, "wrong.test"])  # wrong.test: not on the certificate

FAST = TransportConfig(
    connect_timeout=1,
    read_timeout=1,
    write_timeout=1,
    pool_timeout=1,
    deadline=3,
    max_attempts=3,
    backoff_base=0.01,
    backoff_max=0.02,
    max_retry_after=5,
)

FetcherFactory = Callable[..., Any]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def ca() -> trustme.CA:
    return trustme.CA()


@pytest.fixture(scope="session")
def _server(ca: trustme.CA) -> Iterator[MockServer]:
    with MockServer(ca, CERT_HOSTS) as server:
        yield server


@pytest.fixture
def server(_server: MockServer) -> Iterator[MockServer]:
    _server.reset()
    yield _server
    _server.reset()


@pytest.fixture
def dns() -> FakeDns:
    return FakeDns()


@pytest.fixture
def policy(server: MockServer) -> UrlPolicy:
    # The only relaxation vs. production: the mock server's port and 127.0.0.1/32 exactly.
    return UrlPolicy(
        HostAllowlist(ALLOWED_HOSTS),
        allowed_ports=frozenset({443, server.port}),
        trusted_networks=(ipaddress.ip_network("127.0.0.1/32"),),
    )


@pytest.fixture
def client_ssl(ca: trustme.CA) -> ssl.SSLContext:
    ctx = default_ssl_context()
    ca.configure_trust(ctx)
    return ctx


@pytest.fixture
async def make_fetcher(
    policy: UrlPolicy, dns: FakeDns, client_ssl: ssl.SSLContext
) -> AsyncIterator[FetcherFactory]:
    async with AsyncExitStack() as stack:

        async def make(
            scheduler: Scheduler | None = None,
            *,
            ssl_context: ssl.SSLContext | None = None,
            url_policy: UrlPolicy | None = None,
            **config: Any,
        ) -> Fetcher:
            fetcher = Fetcher(
                url_policy or policy,
                scheduler or Scheduler(global_limit=20, default_limits=HostLimits(10, 0)),
                replace(FAST, **config),
                resolver=dns,
                ssl_context=ssl_context or client_ssl,
            )
            return await stack.enter_async_context(fetcher)

        yield make


@pytest.fixture
async def fetcher(make_fetcher: FetcherFactory) -> Fetcher:
    result: Fetcher = await make_fetcher()
    return result


# --- API fixtures ------------------------------------------------------------------------------

ApiFactory = Callable[..., Any]


@pytest.fixture
async def make_api(
    server: MockServer,
    policy: UrlPolicy,
    dns: FakeDns,
    client_ssl: ssl.SSLContext,
    tmp_path: Any,
) -> AsyncIterator[ApiFactory]:
    """Build an app wired to the local mock server, with its lifespan running."""
    for prefix, existing in (("/a/*", ("alice",)), ("/b/*", ("alice", "bob")), ("/c/*", ())):
        server.routes.setdefault(prefix, users_api(*existing))
    count = 0

    async with AsyncExitStack() as stack:

        async def make(
            scheduler: Scheduler | None = None,
            *,
            raise_app_exceptions: bool = True,
            storage: StorageLimits | None = None,
            **limits: Any,
        ) -> Api:
            nonlocal count
            count += 1
            path = write(tmp_path / f"api-sites-{count}.json", api_dataset(server.port))
            registry = SiteRegistry.from_path(path, policy=policy)
            settings = ApiSettings.from_keys(
                TOKENS,
                dataset_path=path,
                limits=Limits(**({"progress_event_interval": 0} | limits)),
                database_path=tmp_path / f"api-{count}.db",
                storage=storage,
            )
            shared = scheduler or Scheduler(global_limit=20, default_limits=HostLimits(10, 0))

            def fetcher_factory(reg: SiteRegistry) -> Fetcher:
                return Fetcher(reg.policy, shared, FAST, resolver=dns, ssl_context=client_ssl)

            app = create_app(settings, registry=registry, fetcher_factory=fetcher_factory)
            await stack.enter_async_context(app.router.lifespan_context(app))
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
            client = httpx.AsyncClient(transport=transport, base_url="http://api.test")
            await stack.enter_async_context(client)
            return Api(app, client)

        yield make


@pytest.fixture
async def api(make_api: ApiFactory) -> Api:
    result: Api = await make_api()
    return result


@pytest.fixture(autouse=True)
def _fresh_log_throttle() -> None:
    """Throttled audit events (auth failures, rate limits) must not leak between tests."""
    logs._throttle = logs._Throttle()


@pytest.fixture(scope="session", autouse=True)
def _no_database_files_in_the_repository() -> Iterator[None]:
    """Tests must use tmp_path databases; fail loudly if one lands in the source tree."""
    root = Path(__file__).resolve().parents[1]
    yield
    stray = [p for p in (root / "var").glob("*.db*")] if (root / "var").exists() else []
    stray += list(root.glob("*.db")) + list((root / "data").glob("*.db*"))
    assert not stray, f"tests wrote database files into the repository: {stray}"
