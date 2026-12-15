"""``fetch()`` follows redirects on the httpx and curl_cffi tiers (#354 part c).

Real loopback servers, no mocks: each hop is a real request, so a header that leaks
across origins or a hop the SSRF check should block shows up in what the server saw.
No real DNS or egress.
"""

import http.server
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from polyfetch_scrape.cli import app
from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.retry import RetryPolicy
from polyfetch_scrape.utils import _ssrf
from tests.conftest import REAL_GETADDRINFO

_ONE = RetryPolicy(max_attempts=1)
_TIERS = ["httpx", "curl_cffi"]

# path -> (status, Location). The Location may be "{other}" for the second server.
_REDIRECTS: dict[str, tuple[int, str]] = {
    "/rel": (302, "ok"),
    "/loop-a": (302, "/loop-b"),
    "/loop-b": (302, "/loop-a"),
    "/p1": (301, "/p2"),
    "/p2": (301, "/ok"),
    "/t-then-p": (302, "/p-last"),
    "/p-last": (301, "/ok"),
    "/p-then-t": (301, "/t-last"),
    "/t-last": (302, "/ok"),
    "/same-origin": (302, "/echo"),
    "/cross-origin": (302, "{other}/echo"),
    "/to-other": (302, "{other}/ok"),
    "/to-file": (302, "file:///etc/hostname"),
    "/bad-port": (302, "http://127.0.0.1:99999/x"),
    "/bad-v6": (302, "http://[::1/"),
    "/to-js": (302, "javascript:alert(1)"),
    "/s300": (300, "/ok"),
    "/s304": (304, "/ok"),
}


class _Handler(http.server.BaseHTTPRequestHandler):
    other = ""  # base URL of the second server
    hits: list[str]  # paths served, per server instance (set by the fixture)
    seen_headers: dict[str, str]

    def do_GET(self) -> None:
        self._serve()

    def do_HEAD(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def _serve(self) -> None:
        type(self).hits.append(self.path)
        if self.path.startswith("/hop/"):
            n = int(self.path.rsplit("/", 1)[1])
            self._redirect(302, f"/hop/{n - 1}" if n > 0 else "/ok")
        elif self.path in _REDIRECTS:
            status, location = _REDIRECTS[self.path]
            self._redirect(status, location.replace("{other}", type(self).other))
        elif self.path == "/echo":
            type(self).seen_headers = {k.lower(): v for k, v in self.headers.items()}
            self._body(b"echo")
        else:
            self._body(b"final")

    def _redirect(self, status: int, location: str) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def _serve(handler: type[_Handler]) -> tuple[http.server.ThreadingHTTPServer, threading.Thread]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, type[_Handler]]]:
    """Two loopback servers on different ports; yields the first's base URL and the
    second's handler class (``.hits`` / ``.seen_headers``)."""
    # tests/conftest.py stubs getaddrinfo to a public address; loopback needs the real one.
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    second = type("_Second", (_Handler,), {"hits": [], "seen_headers": {}})
    server2, thread2 = _serve(second)
    other = f"http://127.0.0.1:{server2.server_address[1]}"
    first = type("_First", (_Handler,), {"hits": [], "seen_headers": {}, "other": other})
    server1, thread1 = _serve(first)
    first.other_handler = second  # type: ignore[attr-defined]
    try:
        yield f"http://127.0.0.1:{server1.server_address[1]}", first
    finally:
        for server, thread in ((server1, thread1), (server2, thread2)):
            server.shutdown()
            thread.join()
            server.server_close()


def _second(first: type[_Handler]) -> type[_Handler]:
    return first.other_handler  # type: ignore[attr-defined,no-any-return]


@pytest.mark.parametrize("tier", _TIERS)
def test_relative_location_is_followed(servers: tuple[str, type[_Handler]], tier: str) -> None:
    base, _ = servers

    resp = fetch(f"{base}/rel", tier=tier, retry=_ONE)  # type: ignore[arg-type]

    assert resp.status == 200
    assert resp.body == b"final"
    assert resp.url == f"{base}/ok"
    assert resp.redirect_to is None
    assert resp.permanent_redirect_to is None


@pytest.mark.parametrize("tier", _TIERS)
def test_redirect_loop_raises_too_many_redirects(
    servers: tuple[str, type[_Handler]], tier: str
) -> None:
    base, _ = servers

    with pytest.raises(FetchError, match="too many redirects"):
        fetch(f"{base}/loop-a", tier=tier, retry=_ONE)  # type: ignore[arg-type]


@pytest.mark.parametrize("tier", _TIERS)
def test_hop_cap_allows_exactly_n_hops(servers: tuple[str, type[_Handler]], tier: str) -> None:
    base, _ = servers

    # /hop/2 -> /hop/1 -> /hop/0 -> /ok is 3 redirects.
    resp = fetch(f"{base}/hop/2", tier=tier, retry=_ONE, max_redirects=3)  # type: ignore[arg-type]
    assert resp.status == 200

    with pytest.raises(FetchError, match="too many redirects"):
        fetch(f"{base}/hop/2", tier=tier, retry=_ONE, max_redirects=2)  # type: ignore[arg-type]


def test_negative_max_redirects_is_rejected(servers: tuple[str, type[_Handler]]) -> None:
    base, first = servers

    with pytest.raises(FetchError, match="max_redirects"):
        fetch(f"{base}/ok", tier="httpx", retry=_ONE, max_redirects=-1)
    assert first.hits == []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/p1", "/ok"),  # 301 -> 301: the end of the unbroken permanent run
        ("/t-then-p", None),  # 302 first: the run is broken at hop 1
        ("/p-then-t", "/t-last"),  # 301 -> 302: the run ends at the 302's URL
    ],
)
@pytest.mark.parametrize("tier", _TIERS)
def test_permanent_redirect_to_is_the_end_of_the_permanent_run(
    servers: tuple[str, type[_Handler]], tier: str, path: str, expected: str | None
) -> None:
    base, _ = servers

    resp = fetch(f"{base}{path}", tier=tier, retry=_ONE)  # type: ignore[arg-type]

    assert resp.status == 200
    assert resp.permanent_redirect_to == (None if expected is None else f"{base}{expected}")


@pytest.mark.parametrize("tier", _TIERS)
def test_cross_origin_hop_drops_credentials(servers: tuple[str, type[_Handler]], tier: str) -> None:
    base, first = servers
    creds = {
        "Authorization": "Bearer s3cret",
        "cookie": "sid=1",
        "Proxy-Authorization": "Basic cHg=",
        "Host": urlsplit(base).netloc,
        "X-Keep": "yes",
    }

    fetch(f"{base}/same-origin", tier=tier, retry=_ONE, headers=creds)  # type: ignore[arg-type]
    fetch(f"{base}/cross-origin", tier=tier, retry=_ONE, headers=creds)  # type: ignore[arg-type]

    kept = first.seen_headers
    assert kept["authorization"] == "Bearer s3cret"
    assert kept["cookie"] == "sid=1"
    assert kept["proxy-authorization"] == "Basic cHg="
    dropped = _second(first).seen_headers
    assert "authorization" not in dropped
    assert "cookie" not in dropped
    assert "proxy-authorization" not in dropped
    assert dropped["host"] == urlsplit(first.other).netloc  # the new host, not the stale one
    assert dropped["x-keep"] == "yes"


@pytest.mark.parametrize("tier", _TIERS)
def test_hop_to_an_internal_address_is_blocked_before_connecting(
    servers: tuple[str, type[_Handler]], tier: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, first = servers
    # Pretend the seed is external, so the loopback hop counts as an internal target.
    monkeypatch.setattr(_ssrf, "is_seed_internal", lambda _seed: False)

    with pytest.raises(FetchError, match="SSRF"):
        fetch(f"{base}/to-other", tier=tier, retry=_ONE)  # type: ignore[arg-type]
    assert _second(first).hits == []


@pytest.mark.parametrize("tier", _TIERS)
def test_unparseable_location_raises_fetch_error(
    servers: tuple[str, type[_Handler]], tier: str
) -> None:
    base, _ = servers

    with pytest.raises(FetchError, match="redirect"):
        fetch(f"{base}/bad-port", tier=tier, retry=_ONE)  # type: ignore[arg-type]


@pytest.mark.parametrize("follow", [True, False])
@pytest.mark.parametrize("path", ["/bad-port", "/bad-v6", "/to-js"])
@pytest.mark.parametrize("tier", _TIERS)
def test_odd_location_is_a_3xx_or_a_fetch_error(
    servers: tuple[str, type[_Handler]], tier: str, path: str, follow: bool
) -> None:
    # Whatever a server puts in Location, the caller sees the 3xx or a FetchError,
    # never a parser's own exception (ValueError, httpx.InvalidURL).
    base, _ = servers

    try:
        resp = fetch(f"{base}{path}", tier=tier, retry=_ONE, follow_redirects=follow)  # type: ignore[arg-type]
    except FetchError:
        return
    assert resp.status == 302


@pytest.mark.parametrize("path", ["/s300", "/s304"])
@pytest.mark.parametrize("tier", _TIERS)
def test_location_on_300_or_304_is_not_a_redirect(
    servers: tuple[str, type[_Handler]], tier: str, path: str
) -> None:
    base, _ = servers

    resp = fetch(f"{base}{path}", tier=tier, retry=_ONE)  # type: ignore[arg-type]

    assert resp.redirect_to is None
    assert resp.permanent_redirect_to is None


@pytest.mark.parametrize("tier", _TIERS)
def test_non_http_location_is_returned_unfollowed(
    servers: tuple[str, type[_Handler]], tier: str
) -> None:
    base, _ = servers

    resp = fetch(f"{base}/to-file", tier=tier, retry=_ONE)  # type: ignore[arg-type]

    assert resp.status == 302
    assert resp.redirect_to == "file:///etc/hostname"


@pytest.mark.parametrize("tier", _TIERS)
def test_post_redirect_is_returned_unfollowed(
    servers: tuple[str, type[_Handler]], tier: str
) -> None:
    base, first = servers

    resp = fetch(f"{base}/rel", tier=tier, retry=_ONE, method="POST", content=b"x")  # type: ignore[arg-type]

    assert resp.status == 302
    assert resp.redirect_to == f"{base}/ok"  # absolute, resolved against the request URL
    assert first.hits == ["/rel"]


@pytest.mark.parametrize("tier", _TIERS)
def test_follow_off_returns_the_redirect(servers: tuple[str, type[_Handler]], tier: str) -> None:
    base, first = servers

    resp = fetch(f"{base}/rel", tier=tier, retry=_ONE, follow_redirects=False)  # type: ignore[arg-type]

    assert resp.status == 302
    assert resp.redirect_to == f"{base}/ok"
    assert first.hits == ["/rel"]


@pytest.mark.parametrize("tier", _TIERS)
def test_stream_to_saves_the_final_body(
    servers: tuple[str, type[_Handler]], tier: str, tmp_path: Path
) -> None:
    base, _ = servers
    target = tmp_path / "out.txt"

    resp = fetch(f"{base}/rel", tier=tier, retry=_ONE, stream_to=target)  # type: ignore[arg-type]

    assert resp.status == 200
    assert resp.saved_to == target
    assert target.read_bytes() == b"final"


def test_cli_no_follow_and_max_redirects(servers: tuple[str, type[_Handler]]) -> None:
    base, _ = servers
    runner = CliRunner()

    followed = runner.invoke(app, ["fetch", f"{base}/rel", "--tier", "httpx", "--json"])
    unfollowed = runner.invoke(
        app, ["fetch", f"{base}/rel", "--tier", "httpx", "--json", "--no-follow"]
    )
    capped = runner.invoke(
        app, ["fetch", f"{base}/hop/2", "--tier", "httpx", "--max-redirects", "2"]
    )

    assert followed.exit_code == 0, followed.output
    assert json.loads(followed.stdout)["status"] == 200
    assert unfollowed.exit_code == 0, unfollowed.output
    assert json.loads(unfollowed.stdout)["redirect_to"] == f"{base}/ok"
    assert capped.exit_code != 0
    assert "too many redirects" in capped.stderr
