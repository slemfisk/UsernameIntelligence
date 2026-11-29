"""Local HTTPS mock server + fake DNS for engine tests. Nothing here touches external sites.

The server listens on 127.0.0.1 with a certificate (from a test-only trustme CA) for several
``*.test`` names. ``FakeDns`` maps those names to addresses, so tests can simulate public,
private and rebinding answers while every real connection stays on localhost.
"""

import socket
import ssl
import threading
import time
from collections.abc import Callable
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self

import trustme

from username_intel.engine.builder import PreparedRequest, build_request
from username_intel.engine.url_policy import UrlPolicy

from factories import site_model

Route = Callable[["Handler"], None]


class Handler(BaseHTTPRequestHandler):
    server: "_Server"
    body: bytes
    _end_tracking: Callable[[], None]

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        mock = self.server.mock
        length = int(self.headers.get("content-length") or 0)
        self.body = self.rfile.read(length) if length else b""
        path = self.path.split("?")[0]
        mock.log.append((self.command, self.path, self.headers, self.body))
        # A request is "active" from receipt until its response starts: once the client has the
        # response it may (correctly) send the next one while this thread is still unwinding.
        self._end_tracking = mock.begin(self.headers.get("host", ""))
        try:
            route = (
                mock.routes.get(path)
                or next(  # "prefix*" keys match by prefix
                    (
                        r
                        for k, r in mock.routes.items()
                        if k.endswith("*") and path.startswith(k[:-1])
                    ),
                    None,
                )
            )
            if route is None:
                self.reply(404, b"no route")
            else:
                route(self)
        finally:
            self._end_tracking()

    def reply(
        self,
        status: int,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        *,
        content_length: bool = True,
    ) -> None:
        self._end_tracking()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if content_length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, mock: "MockServer", ctx: ssl.SSLContext) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.mock = mock
        self.ctx = ctx

    def finish_request(self, request: Any, client_address: Any) -> None:
        tls = self.ctx.wrap_socket(request, server_side=True)  # handshake in the worker thread
        try:
            super().finish_request(tls, client_address)
        finally:
            tls.close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # clients hang up on purpose in timeout/size tests


class MockServer:
    def __init__(self, ca: trustme.CA, hostnames: list[str]) -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ca.issue_cert(*hostnames).configure_cert(ctx)
        ctx.sni_callback = self._on_sni
        self.routes: dict[str, Route] = {}
        self.log: list[tuple[str, str, Message, bytes]] = []
        self.sni: list[str | None] = []
        self.starts: list[tuple[str, float]] = []
        self.peak_total = 0
        self.peak_host: dict[str, int] = {}
        self._active: dict[str, int] = {}
        self._lock = threading.Lock()
        self._server = _Server(self, ctx)
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _on_sni(self, sock: Any, name: str | None, ctx: ssl.SSLContext) -> None:
        self.sni.append(name)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()

    def reset(self) -> None:
        with self._lock:
            self.routes.clear()
            self.log.clear()
            self.sni.clear()
            self.starts.clear()
            self.peak_total = 0
            self.peak_host.clear()
            # handlers still sleeping from an earlier test must not count as active in this one
            self._active = {}

    def hits(self, path: str) -> int:
        return sum(1 for _, p, _, _ in self.log if p.split("?")[0] == path)

    def begin(self, host: str) -> Callable[[], None]:
        """Mark a request active; returns an idempotent callback that marks it finished."""
        with self._lock:
            active = self._active  # this test's counter; reset() swaps in a fresh one
            active[host] = active.get(host, 0) + 1
            self.starts.append((host, time.monotonic()))
            self.peak_host[host] = max(self.peak_host.get(host, 0), active[host])
            self.peak_total = max(self.peak_total, sum(active.values()))
        ended = False

        def end() -> None:
            nonlocal ended
            with self._lock:
                if not ended:
                    ended = True
                    active[host] -= 1

        return end


class FakeDns:
    """Resolver stand-in. Unknown names resolve to 127.0.0.1; ``set`` queues answers."""

    def __init__(self) -> None:
        self.answers: dict[str, list[list[str]]] = {}
        self.calls: list[str] = []

    def set(self, host: str, *answers: list[str]) -> None:
        self.answers[host] = list(answers)

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append(host)
        seq = self.answers.get(host)
        if seq is None:
            return ["127.0.0.1"]
        return seq.pop(0) if len(seq) > 1 else seq[0]


_JSON = {"Content-Type": "application/json"}


def users_api(*existing: str, delay: float = 0.0) -> Route:
    """A JSON users API: 200 + {"login"} for ``existing`` names, 404 otherwise."""

    def route(h: Handler) -> None:
        if delay:
            time.sleep(delay)
        name = h.path.rsplit("/", 1)[-1]
        if name in existing:
            h.reply(200, b'{"login": "%s"}' % name.encode(), _JSON)
        else:
            h.reply(404, b'{"message": "Not Found"}', _JSON)

    return route


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
    return port


def prepare(
    policy: UrlPolicy,
    port: int,
    path: str,
    *,
    host: str = "mock.test",
    username: str = "alice",
    **site: Any,
) -> PreparedRequest:
    """A request for a test site whose uri_check is https://<host>:<port><path>."""
    site.setdefault("uri_pretty", None)
    model = site_model(uri_check=f"https://{host}:{port}{path}", **site)
    return build_request(model, username, policy)
