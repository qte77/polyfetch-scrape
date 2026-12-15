"""A body whose ``Content-Encoding`` doesn't decode ends as a ``FetchError`` (#411).

Real loopback server, no mocks. Every attempt gets the same bytes, so the failure ends
at the first one and doesn't escalate. No real DNS or egress.
"""

import http.server
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from polyfetch_scrape._backends import FingerprintBlock
from polyfetch_scrape.cli import app
from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.retry import RetryPolicy
from tests.conftest import REAL_GETADDRINFO

_GOOD = b"<html><body>fine</body></html>"


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits: list[str]

    def do_GET(self) -> None:
        type(self).hits.append(self.path)
        # /bad claims gzip but sends plain text, which no decoder accepts.
        extra = {"Content-Encoding": "gzip"} if self.path == "/bad" else {}
        body = b"this is not gzip data at all" if self.path == "/bad" else _GOOD
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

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


@pytest.mark.parametrize("tier", ["httpx", "curl_cffi", None])
def test_corrupt_encoding_ends_at_the_first_attempt(
    server: tuple[str, type[_Handler]], tier: str | None
) -> None:
    base, handler = server
    with pytest.raises(FetchError) as excinfo:
        # tier=None runs the chain; it stops before patchright so no browser starts here.
        fetch(
            f"{base}/bad",
            tier=tier,
            max_tier=None if tier else "curl_cffi",
            retry=RetryPolicy(max_attempts=3, backoff_initial=0),
        )
    assert not isinstance(excinfo.value, FingerprintBlock)
    assert handler.hits == ["/bad"]  # not retried, and no other tier tried


def test_bulk_reports_a_corrupt_page_and_goes_on(
    server: tuple[str, type[_Handler]], tmp_path: Path
) -> None:
    base, _ = server
    urls = tmp_path / "urls.txt"
    urls.write_text(f"{base}/a\n{base}/bad\n{base}/b\n")

    result = CliRunner().invoke(app, ["bulk", str(urls)])

    lines = [json.loads(line) for line in result.output.splitlines()]
    assert [line["url"] for line in lines] == [f"{base}/a", f"{base}/bad", f"{base}/b"]
    assert "error_type" in lines[1]
    assert "error_type" not in lines[0]
    assert "error_type" not in lines[2]
    assert result.exit_code == 1
