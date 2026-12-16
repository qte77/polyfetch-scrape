"""``fetch(max_bytes=...)`` caps the decoded body held in memory (#395).

Real loopback servers, no mocks: the body really arrives in chunks, so a cap that only
checks after a full download shows up as a timeout on the endless body, not a pass.
No real DNS or egress.
"""

import gzip
import http.server
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from polyfetch_scrape.cli import app
from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy
from tests.conftest import REAL_GETADDRINFO

_ONE = RetryPolicy(max_attempts=1)
_TIERS = ["httpx", "curl_cffi"]
_CAP = 10_000
_CHUNK = b"x" * 4096
_ENDLESS_LIMIT = 64 * 1024 * 1024  # stops a runaway test, far above any cap used here
# 1 MiB of zeros, a few KB on the wire: the decoded size is what the cap must count.
_BOMB = gzip.compress(b"\0" * (1024 * 1024))


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits: list[str]

    def do_GET(self) -> None:
        type(self).hits.append(self.path)
        if self.path == "/endless":
            self._endless()
        elif self.path == "/bomb":
            self._send(_BOMB, {"Content-Encoding": "gzip"})
        elif self.path.startswith("/size/"):
            self._send(b"y" * int(self.path.rsplit("/", 1)[1]), {})
        else:
            self.send_error(404)

    def _send(self, body: bytes, extra: dict[str, str]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _endless(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Connection", "close")  # no length: the body ends when we stop
        self.end_headers()
        sent = 0
        try:
            while sent < _ENDLESS_LIMIT:
                self.wfile.write(_CHUNK)
                sent += len(_CHUNK)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client stopped reading, as it should
        self.close_connection = True

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, type[_Handler]]]:
    # tests/conftest.py stubs getaddrinfo to a public address; loopback needs the real one.
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    handler = type("_H", (_Handler,), {"hits": []})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", handler
    finally:
        srv.shutdown()
        thread.join()
        srv.server_close()


@pytest.mark.parametrize("path", ["/endless", "/bomb"])
@pytest.mark.parametrize("tier", _TIERS)
def test_body_over_the_cap_stops_reading_and_raises(
    server: tuple[str, type[_Handler]], tier: str, path: str
) -> None:
    base, _ = server

    with pytest.raises(FetchError, match=f"max_bytes={_CAP}"):
        fetch(f"{base}{path}", tier=tier, retry=_ONE, timeout=10, max_bytes=_CAP)  # type: ignore[arg-type]


@pytest.mark.parametrize("tier", _TIERS)
def test_body_at_the_cap_is_returned(server: tuple[str, type[_Handler]], tier: str) -> None:
    base, _ = server

    resp = fetch(f"{base}/size/{_CAP}", tier=tier, retry=_ONE, max_bytes=_CAP)  # type: ignore[arg-type]

    assert resp.body == b"y" * _CAP


@pytest.mark.parametrize("tier", _TIERS)
def test_zero_means_no_cap(server: tuple[str, type[_Handler]], tier: str) -> None:
    base, _ = server

    resp = fetch(f"{base}/bomb", tier=tier, retry=_ONE, max_bytes=0)  # type: ignore[arg-type]

    assert len(resp.body) == 1024 * 1024


def test_over_the_cap_is_neither_retried_nor_escalated(
    server: tuple[str, type[_Handler]],
) -> None:
    base, handler = server

    with pytest.raises(FetchError, match="max_bytes"):
        fetch(
            f"{base}/size/{_CAP + 1}",
            max_tier="curl_cffi",
            retry=RetryPolicy(max_attempts=3),
            max_bytes=_CAP,
        )

    assert handler.hits == [f"/size/{_CAP + 1}"]


@pytest.mark.parametrize(("size", "raises"), [(_CAP, False), (_CAP + 1, True)])
def test_patchright_rendered_body_is_checked_against_the_cap(
    monkeypatch: pytest.MonkeyPatch, size: int, raises: bool
) -> None:
    """The browser has already loaded the page, so this caps what fetch() hands back."""
    rendered = Response(
        url="https://example.com",
        status=200,
        headers={},
        body=b"x" * size,
        content_type="text/html",
        backend="patchright",
    )
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.attempt", lambda *_a, **_k: rendered
    )

    if raises:
        with pytest.raises(FetchError, match=f"max_bytes={_CAP}"):
            fetch("https://example.com", tier="patchright", max_bytes=_CAP)
    else:
        assert fetch("https://example.com", tier="patchright", max_bytes=_CAP) is rendered


def test_negative_max_bytes_is_rejected() -> None:
    with pytest.raises(FetchError, match="max_bytes"):
        fetch("http://127.0.0.1:1/", max_bytes=-1)


@pytest.mark.parametrize("tier", _TIERS)
def test_stream_to_is_not_capped(
    server: tuple[str, type[_Handler]], tier: str, tmp_path: Path
) -> None:
    # stream_to is the way to fetch a large body: it goes to disk, not memory.
    base, _ = server
    target = tmp_path / "big.bin"

    resp = fetch(
        f"{base}/size/{_CAP * 3}",
        tier=tier,  # type: ignore[arg-type]
        retry=_ONE,
        max_bytes=_CAP,
        stream_to=target,
    )

    assert resp.saved_size == _CAP * 3
    assert target.stat().st_size == _CAP * 3


def test_cli_max_bytes(server: tuple[str, type[_Handler]]) -> None:
    base, _ = server
    runner = CliRunner()

    over = runner.invoke(app, ["fetch", f"{base}/size/2000", "--max-bytes", "1000"])
    within = runner.invoke(app, ["fetch", f"{base}/size/2000", "--max-bytes", "0", "--json"])

    assert over.exit_code != 0
    assert "max_bytes=1000" in over.output
    assert within.exit_code == 0, within.output


@pytest.mark.parametrize("workers", [1, 2])
def test_cli_bulk_max_bytes(
    server: tuple[str, type[_Handler]], tmp_path: Path, workers: int
) -> None:
    base, _ = server
    urls = tmp_path / "urls.txt"
    urls.write_text(f"{base}/size/2000\n")
    runner = CliRunner()
    args = ["bulk", str(urls), "--workers", str(workers), "--max-attempts", "1"]

    over = runner.invoke(app, [*args, "--max-bytes", "1000"])
    within = runner.invoke(app, [*args, "--max-bytes", "5000"])
    uncapped = runner.invoke(app, [*args, "--max-bytes", "0"])

    assert over.exit_code == 1, over.output
    payload = json.loads(over.output.strip().splitlines()[-1])
    assert payload["error_type"] == "FetchError"
    assert "max_bytes=1000" in payload["message"]
    assert within.exit_code == 0, within.output
    assert uncapped.exit_code == 0, uncapped.output
