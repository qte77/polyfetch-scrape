"""``fetch(timeout=...)`` bounds a whole attempt on httpx and curl_cffi (#394).

A real loopback server drips the body a byte at a time, each byte well inside any
per-read timeout, so only a whole-attempt deadline can end it early. No real DNS or egress.
"""

import http.server
import math
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from polyfetch_scrape import cli
from polyfetch_scrape._backends import FingerprintBlock
from polyfetch_scrape.cli import app
from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.render_session import render_session
from polyfetch_scrape.retry import RetryPolicy
from tests.conftest import REAL_GETADDRINFO

_ONE = RetryPolicy(max_attempts=1)
_TIERS = ["httpx", "curl_cffi"]
_BODY = b"0123456789ab"
_GAP = 0.4  # seconds between bytes: the whole drip takes about 4.8 s


class _Drip(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(_BODY)))
        self.end_headers()
        try:
            for i in range(len(_BODY)):
                self.wfile.write(_BODY[i : i + 1])
                self.wfile.flush()
                time.sleep(_GAP)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up, as it should

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def base_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    # tests/conftest.py stubs getaddrinfo to a public address; loopback needs the real one.
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Drip)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        thread.join()
        srv.server_close()


@pytest.mark.parametrize("tier", _TIERS)
def test_a_slow_drip_ends_at_the_timeout(base_url: str, tier: str) -> None:
    start = time.monotonic()

    # "/ssl" in the URL: httpx reads "ssl" in an error's text as a TLS failure, which
    # would turn the timeout into a FingerprintBlock and escalate to the next tier.
    with pytest.raises(FetchError, match=r"timeout|timed out") as caught:
        fetch(f"{base_url}/ssl", tier=tier, retry=_ONE, timeout=1.5)  # type: ignore[arg-type]

    assert time.monotonic() - start < 3.0  # the drip alone takes about 4.8 s
    assert not isinstance(caught.value, FingerprintBlock)


@pytest.mark.parametrize("tier", _TIERS)
def test_zero_timeout_means_no_limit(base_url: str, tier: str) -> None:
    resp = fetch(f"{base_url}/drip", tier=tier, retry=_ONE, timeout=0)  # type: ignore[arg-type]

    assert resp.body == _BODY


_BAD_TIMEOUTS = [-1.0, math.nan, math.inf, -math.inf]


@pytest.mark.parametrize("timeout", _BAD_TIMEOUTS)
def test_bad_timeout_is_rejected_up_front(timeout: float) -> None:
    # #412: httpx raised a raw ValueError for a negative one; #424: NaN and infinity
    # escaped as a raw ValueError / OverflowError. The check runs before any tier.
    with pytest.raises(FetchError, match="timeout must be finite and 0 or more") as caught:
        fetch("http://127.0.0.1:1/", tier="httpx", retry=_ONE, timeout=timeout)

    assert not isinstance(caught.value, FingerprintBlock)


@pytest.mark.parametrize("timeout", _BAD_TIMEOUTS)
def test_render_session_rejects_a_bad_timeout(timeout: float) -> None:
    # #424: a negative value reached Patchright's set_default_timeout unchecked.
    with pytest.raises(FetchError, match="timeout must be finite and 0 or more"):
        render_session("http://127.0.0.1:1/", timeout=timeout)


@pytest.mark.parametrize("command", ["fetch", "bulk", "takeover"])
def test_cli_rejects_a_negative_timeout(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_browser(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("takeover opened a browser despite a bad --timeout")

    monkeypatch.setattr(cli, "render_session", _no_browser)
    urls = tmp_path / "urls.txt"
    urls.write_text("http://127.0.0.1:1/\n")
    args = {
        "fetch": ["fetch", "http://127.0.0.1:1/"],
        "bulk": ["bulk", str(urls)],
        "takeover": ["takeover", "http://127.0.0.1:1/", "--save-state", str(tmp_path / "s.json")],
    }[command]

    result = CliRunner().invoke(app, [*args, "--timeout", "-1"])

    assert result.exit_code == 2  # a usage error, before any fetch
