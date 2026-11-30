"""Local end-to-end stack for dashboard development and checks (never contacts external sites).

Runs the real FastAPI app (real engine, scheduler, SQLite) on 127.0.0.1, scanning a dataset of
mock sites served by the local HTTPS mock server; fake DNS maps the mock hostnames to 127.0.0.1.

    uv run python tests/dev_stack.py --port 8765 --token <32+ chars> --db <path>

Test support only: it relaxes the URL policy to the local mock server (exactly 127.0.0.1/32 and
the mock port), which production never does.
"""

import argparse
import ipaddress
import json
import tempfile
from pathlib import Path

import trustme
import uvicorn

from username_intel.api.app import create_app
from username_intel.api.config import ApiSettings, Limits
from username_intel.engine.scheduler import HostLimits, Scheduler
from username_intel.engine.transport import Fetcher, TransportConfig, default_ssl_context
from username_intel.engine.url_policy import HostAllowlist, UrlPolicy
from username_intel.scan.registry import SiteRegistry

from factories import dataset, site, write
from mock_server import FakeDns, MockServer, users_api

HOSTS = ["mock.test", "alt.test"]
SITES = [  # (name, category, host, prefix, existing usernames, delay seconds)
    ("CodeHub", "coding", "mock.test", "codehub", ("alice", "octocat"), 0.4),
    ("GitPlace", "coding", "alt.test", "gitplace", ("alice",), 0.5),
    ("DevForum", "tech", "mock.test", "devforum", ("bob",), 0.3),
    ("Chirper", "social", "alt.test", "chirper", ("alice", "bob"), 0.6),
    ("PhotoShare", "images", "mock.test", "photoshare", (), 0.4),
    ("GameLobby", "gaming", "alt.test", "gamelobby", ("octocat",), 0.5),
    ("MusicBox", "music", "mock.test", "musicbox", ("alice",), 0.3),
    ("NewsDesk", "news", "alt.test", "newsdesk", (), 0.4),
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 inside a test container")
    parser.add_argument("--token", required=True)
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()

    ca = trustme.CA()
    server = MockServer(ca, HOSTS)
    server.__enter__()
    for _name, _cat, _host, prefix, existing, delay in SITES:
        server.routes[f"/{prefix}/*"] = users_api(*existing, delay=delay)
    # a site that answers with a bot challenge, to show "blocked"
    server.routes["/guarded/*"] = lambda h: h.reply(
        403, b"<title>Just a moment...</title>", {"cf-mitigated": "challenge"}
    )
    tmp = Path(tempfile.mkdtemp(prefix="ui-dev-stack-"))
    entries = [
        site(
            name=name,
            cat=cat,
            uri_check=f"https://{host}:{server.port}/{prefix}/{{account}}",
            uri_pretty=f"https://{host}:{server.port}/{prefix}/{{account}}",
            e_string='"login":',
            m_string='"message": "Not Found"',
        )
        for name, cat, host, prefix, _e, _d in SITES
    ]
    entries.append(
        site(
            name="GuardedSite",
            cat="social",
            uri_check=f"https://mock.test:{server.port}/guarded/{{account}}",
            uri_pretty=None,
        )
    )
    sites_path = write(tmp / "sites.json", dataset(*entries))
    policy = UrlPolicy(
        HostAllowlist(frozenset(HOSTS)),
        allowed_ports=frozenset({443, server.port}),
        trusted_networks=(ipaddress.ip_network("127.0.0.1/32"),),
    )
    registry = SiteRegistry.from_path(sites_path, policy=policy)
    ssl_context = default_ssl_context()
    ca.configure_trust(ssl_context)
    scheduler = Scheduler(global_limit=10, default_limits=HostLimits(4, 0))
    settings = ApiSettings.from_keys(
        {"dashboard": args.token},
        dataset_path=sites_path,  # readiness describes the mock dataset the API loaded
        limits=Limits(progress_event_interval=0.2),
        database_path=args.db or tmp / "jobs.db",  # throwaway unless --db is given
    )
    app = create_app(
        settings,
        registry=registry,
        fetcher_factory=lambda reg: Fetcher(
            reg.policy, scheduler, TransportConfig(), resolver=FakeDns(), ssl_context=ssl_context
        ),
    )
    db = args.db or tmp / "jobs.db"
    print(json.dumps({"api": f"http://127.0.0.1:{args.port}", "db": str(db)}), flush=True)
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        server.__exit__(None, None, None)


if __name__ == "__main__":
    main()
