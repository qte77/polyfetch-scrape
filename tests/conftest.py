"""Suite-wide fixtures.

The shared SSRF guard (``utils._ssrf.check_ssrf``) resolves hostnames via
``socket.getaddrinfo`` before allowing a guarded fetch — ``discover()``,
``fetch_sitemap_urls()``, and the ``easter_hunt`` contrib's ``hunt()`` all call
it (#181) — so, unstubbed, every test that drives one of those would perform a
real DNS lookup. CONTRIBUTING.md requires ``make test`` to stay network-free.

Pin the resolver seam at the socket boundary to a fixed public answer: every
host the suite exercises resolves to the same address unless a test overrides
this fixture's monkeypatch with its own (applied later in the same test, so it
wins).

NOT an RFC 5737 documentation address (192.0.2.0/24 "TEST-NET-1",
198.51.100.0/24 "TEST-NET-2", 203.0.113.0/24 "TEST-NET-3"): verified empirically
that Python's :mod:`ipaddress` classifies all three ranges as ``is_private ==
True`` (they are reserved for documentation, not for public routing), so a
guard-under-test would reject the "public" stub address, which is backwards.
``93.184.216.34`` is the long-standing public address of example.com/.org —
the same address the rest of this suite (e.g. ``tests/utils/test_ssrf.py``,
``tests/contrib/easter_hunt/test_hunt.py``) already uses as "obviously public".
"""

import http.server
import socket
import threading
from collections.abc import Iterator, Sequence

import pytest

_GETADDRINFO = "polyfetch_scrape.utils._ssrf.socket.getaddrinfo"
_PUBLIC_ADDR = "93.184.216.34"  # long-standing public address of example.com/.org

_AddrInfo = tuple[int, int, int, str, tuple[str, int]]

# Captured at collection time, before the autouse fixture below ever runs, so tests
# that need the REAL resolver (the loopback-pin proofs in test_curl_backend.py /
# test_httpx_backend.py) can restore it for just their own test.
REAL_GETADDRINFO = socket.getaddrinfo


def _stub_getaddrinfo(*_args: object, **_kwargs: object) -> Sequence[_AddrInfo]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC_ADDR, 0))]


@pytest.fixture(autouse=True)
def _no_real_dns(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    # e2e tests hit the real network on purpose, so they need the real resolver. The
    # patch target is the `socket` module itself, so the stub replaces getaddrinfo for
    # the whole process: every client, pinned or not, would dial the stub address
    # instead of the target (the cause of the red weekly probe since 2026-10-05).
    if request.node.get_closest_marker("e2e") is not None:
        return
    monkeypatch.setattr(_GETADDRINFO, _stub_getaddrinfo)


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip real retry sleeps so retry tests run fast.

    Every backend does ``import time``, so this stubs ``time.sleep`` for the whole
    process; a test that records sleeps patches over it in its own body.
    """
    monkeypatch.setattr("time.sleep", lambda _s: None)


class _LoopbackHandler(http.server.BaseHTTPRequestHandler):
    """Always answers 200 'ok-from-loopback' — enough to prove a connection actually
    reached THIS server (not a mock, not some other address)."""

    def do_GET(self) -> None:
        body = b"ok-from-loopback"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:  # quiet: no per-request stderr noise
        pass


class _ForwardProxyHandler(http.server.BaseHTTPRequestHandler):
    """A fake forward proxy: records each request line and ``Proxy-Authorization``,
    then answers 200 'ok-from-proxy' itself, never forwarding anything (#228). A
    ``CONNECT`` (an https target) is recorded and refused with 403, so no tunnel opens.
    With ``challenge``, a request without credentials gets 407 first, the way a real
    proxy asks a browser for them."""

    seen: list[tuple[str, str | None]]
    challenge: bool = False

    def do_CONNECT(self) -> None:
        self.seen.append((self.requestline, self.headers.get("Proxy-Authorization")))
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        auth = self.headers.get("Proxy-Authorization")
        self.seen.append((self.requestline, auth))
        if self.challenge and auth is None:
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="fake"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"ok-from-proxy"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def forward_proxy() -> Iterator[tuple[int, list[tuple[str, str | None]]]]:
    """A loopback fake forward proxy: yields its port and the ``(request line,
    Proxy-Authorization)`` pairs it saw. Nothing leaves the host, and the target host
    is never resolved (the client hands the absolute URL to the proxy)."""
    yield from _serve_forward_proxy(challenge=False)


@pytest.fixture
def challenging_forward_proxy() -> Iterator[tuple[int, list[tuple[str, str | None]]]]:
    """Like ``forward_proxy``, but a request without credentials gets 407 first."""
    yield from _serve_forward_proxy(challenge=True)


def _serve_forward_proxy(challenge: bool) -> Iterator[tuple[int, list[tuple[str, str | None]]]]:
    seen: list[tuple[str, str | None]] = []
    handler = type("_Handler", (_ForwardProxyHandler,), {"seen": seen, "challenge": challenge})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], seen
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def loopback_server() -> Iterator[int]:
    """A real HTTP server bound to 127.0.0.1 on an OS-assigned port.

    Used by the real (no-mock) pin proofs in ``test_curl_backend.py`` and
    ``test_httpx_backend.py`` (#295 round 4): a pin that doesn't genuinely take
    effect would fail to connect here rather than returning this exact body, so a
    passing test is real evidence, not an artifact of a mock's leniency. Loopback
    only — no real network egress or DNS — so these stay plain unit tests, not the
    opt-in ``e2e`` marker (CONTRIBUTING.md's "no network in make test" targets real
    egress/DNS, which this deliberately has neither of).
    """
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
