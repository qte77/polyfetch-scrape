"""Opt-in Wayback archive fallback (#332): the public-page guard and the capture read."""

import json
import socket
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils.archive import (
    ArchiveCapture,
    ArchiveUnavailable,
    archive_refusal,
    fetch_archived,
)

_FETCH = "polyfetch_scrape.utils.archive.fetch"
_PAGE = "https://example.com/post"
_TS = "20261209174611"
_CDX_HEADER = ["timestamp", "original"]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/post",
        "http://example.com/",
        "https://example.com",
        "HTTPS://Example.COM/post",
        "https://example.com./post",
        "http://93.184.216.34/",
    ],
)
def test_public_urls_are_allowed(url: str) -> None:
    assert archive_refusal(url, private_request=False) is None


@pytest.mark.parametrize(
    ("url", "private_request", "reason"),
    [
        (_PAGE, True, "session or credentials"),
        ("https://user:pw@example.com/", False, "username or password"),
        ("https://user@example.com/", False, "username or password"),
        ("https://example.com/doc?token=abc", False, "query string or fragment"),
        ("https://example.com/doc?page=2", False, "query string or fragment"),
        ("https://example.com/cb#access_token=abc", False, "query string or fragment"),
        ("ftp://example.com/file", False, "not http(s)"),
        ("file:///etc/passwd", False, "not http(s)"),
        ("https:///no-host", False, "no host"),
        ("http://127.0.0.1/admin", False, "internal address"),
        ("http://[::1]/", False, "internal address"),
        ("http://10.0.0.5/", False, "internal address"),
        ("http://[::1/", False, "malformed"),
        ("https://example.com/doc?", False, "query string or fragment"),
        ("https://example.com/doc#", False, "query string or fragment"),
        ("http://intranet/", False, "local"),
        ("http://localhost./", False, "local"),
        ("http://db.internal/", False, "local"),
        ("http://printer.local/", False, "local"),
        ("http://nas.home.arpa/", False, "local"),
        ("http://%31%32%37.0.0.1/", False, "local"),
    ],
)
def test_private_or_unsafe_urls_are_refused(url: str, private_request: bool, reason: str) -> None:
    refusal = archive_refusal(url, private_request=private_request)

    assert refusal is not None
    assert reason in refusal


def test_a_host_resolving_to_an_internal_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _loopback(*_a: object, **_kw: object) -> Sequence[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.socket.getaddrinfo", _loopback)

    refusal = archive_refusal("https://intranet.example/", private_request=False)

    assert refusal is not None
    assert "internal address" in refusal


def _resp(url: str, body: bytes, status: int = 200, **kw: Any) -> Response:
    return Response(
        url=url,
        status=status,
        headers={},
        body=body,
        content_type=kw.pop("content_type", "application/json"),
        backend="curl_cffi",
        **kw,
    )


class _FakeFetch:
    """Answers the CDX query and the ``id_`` read; records every call."""

    def __init__(self, rows: list[list[str]] | None = None, read: Response | None = None):
        self.rows = rows if rows is not None else [_CDX_HEADER, [_TS, _PAGE]]
        self.read = read
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, url: str, **kw: Any) -> Response:
        self.calls.append((url, kw))
        if url.startswith("https://web.archive.org/cdx/search/cdx?"):
            return _resp(url, json.dumps(self.rows).encode())
        if self.read is not None:
            return self.read
        return _resp(url, b"<html>original</html>", content_type="text/html")


def test_reads_the_newest_capture_raw(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeFetch()
    monkeypatch.setattr(_FETCH, fake)

    resp, capture = fetch_archived(_PAGE, timeout=7.0)

    assert resp.body == b"<html>original</html>"
    assert capture == ArchiveCapture(
        url=f"https://web.archive.org/web/{_TS}/{_PAGE}",
        archived_at="2026-12-09T17:46:11+00:00",
    )
    (cdx_url, cdx_kw), (read_url, read_kw) = fake.calls
    assert cdx_url == (
        "https://web.archive.org/cdx/search/cdx?url=https%3A%2F%2Fexample.com%2Fpost"
        "&output=json&limit=-1&fl=timestamp%2Coriginal&filter=statuscode%3A200"
    )
    assert read_url == f"https://web.archive.org/web/{_TS}id_/{_PAGE}"
    for kw in (cdx_kw, read_kw):
        assert kw["max_tier"] == "curl_cffi"
        assert kw["timeout"] == 7.0


def test_stream_to_is_passed_to_the_capture_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _FakeFetch()
    monkeypatch.setattr(_FETCH, fake)
    out = tmp_path / "page.html"

    fetch_archived(_PAGE, stream_to=out)

    assert fake.calls[0][1].get("stream_to") is None
    assert fake.calls[1][1]["stream_to"] == out


def test_a_refused_url_never_reaches_the_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeFetch()
    monkeypatch.setattr(_FETCH, fake)

    with pytest.raises(ArchiveUnavailable, match="refused"):
        fetch_archived("https://example.com/doc?token=abc")
    with pytest.raises(ArchiveUnavailable, match="refused"):
        fetch_archived(_PAGE, private_request=True)

    assert fake.calls == []


@pytest.mark.parametrize(
    "body",
    [b"[]", json.dumps([_CDX_HEADER]).encode(), b"", b"not json", b'{"a": 1}'],
)
def test_no_usable_capture_raises(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    def _fetch(url: str, **_kw: Any) -> Response:
        return _resp(url, body)

    monkeypatch.setattr(_FETCH, _fetch)

    with pytest.raises(ArchiveUnavailable, match="no capture"):
        fetch_archived(_PAGE)


@pytest.mark.parametrize(
    "row",
    [
        ["2026", _PAGE],
        ["abcdefghijklmn", _PAGE],
        [_TS],
        ["20261399250000", _PAGE],
        [_TS, "ftp://example.com/post"],
    ],
)
def test_a_malformed_index_row_raises(monkeypatch: pytest.MonkeyPatch, row: list[str]) -> None:
    fake = _FakeFetch(rows=[_CDX_HEADER, row])
    monkeypatch.setattr(_FETCH, fake)

    with pytest.raises(ArchiveUnavailable, match="no capture"):
        fetch_archived(_PAGE)
    assert len(fake.calls) == 1  # the index lookup only: no capture read


def test_an_index_failure_is_an_archive_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fetch(url: str, **_kw: Any) -> Response:
        raise FetchError("HTTP 503 after retries")

    monkeypatch.setattr(_FETCH, _fetch)

    with pytest.raises(ArchiveUnavailable, match="index lookup failed") as info:
        fetch_archived(_PAGE)
    assert isinstance(info.value.__cause__, FetchError)


@pytest.mark.parametrize("status", [302, 304])
def test_a_non_2xx_capture_read_raises(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    read = _resp("https://web.archive.org/web/x", b"", status=status, redirect_to="https://x")
    monkeypatch.setattr(_FETCH, _FakeFetch(read=read))

    with pytest.raises(ArchiveUnavailable, match=f"HTTP {status}"):
        fetch_archived(_PAGE)


def test_a_capture_read_failure_is_an_archive_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fetch(url: str, **_kw: Any) -> Response:
        if url.startswith("https://web.archive.org/cdx/"):
            return _resp(url, json.dumps([_CDX_HEADER, [_TS, _PAGE]]).encode())
        raise FetchError("blocked")

    monkeypatch.setattr(_FETCH, _fetch)

    with pytest.raises(ArchiveUnavailable, match="capture read failed"):
        fetch_archived(_PAGE)


def test_archive_unavailable_is_a_fetch_error() -> None:
    assert issubclass(ArchiveUnavailable, FetchError)
