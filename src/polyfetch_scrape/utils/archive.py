"""Opt-in Wayback Machine fallback for public pages (#332).

When every fetch tier fails on a URL, :func:`fetch_archived` reads the newest existing
Wayback Machine capture of it instead: one lookup in the archive's CDX index, then one
read of the capture's original bytes (the ``id_`` form, not the viewer page). Both go
through :func:`polyfetch_scrape.fetch`, capped at the curl_cffi tier, so retries and
``stream_to`` work as they do for any fetch.

**Opt-in and outward-facing.** The lookup sends the URL to the Internet Archive.
:func:`polyfetch_scrape.fetch` never calls this module; a caller (or ``polyfetch fetch
--archive-fallback``) calls it explicitly. For now it does not ask the archive to make
a new capture (``/save/``): that publishes the URL and is rate-capped.

**Public pages only.** :func:`archive_refusal` refuses a request that carried a
session or credentials, a URL with a username/password, a query string or a fragment
(either may carry a token), a non-http(s) scheme, and a host that is or resolves to an
internal address (the shared SSRF guard's :func:`is_seed_internal`). An opaque
share-by-link path is not detectable; passing only public URLs stays the caller's job.

Date anything read from a capture to ``ArchiveCapture.archived_at``, not the fetch
date: an old capture says nothing about the page today.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils._ssrf import is_seed_internal

_WAYBACK = "https://web.archive.org"
_TIMESTAMP_RE = re.compile(r"\d{14}")


@dataclass(frozen=True, slots=True)
class ArchiveCapture:
    """The capture a fallback read came from."""

    url: str  # the dated capture URL, as a person would open it
    archived_at: str  # ISO 8601, UTC: when the archive captured the page


class ArchiveUnavailable(FetchError):  # noqa: N818 — reads as a state, like GoneError
    """The archive fallback was refused, or found or served no usable capture."""


def archive_refusal(url: str, *, private_request: bool) -> str | None:
    """Why ``url`` must not be sent to a public archive, or ``None`` when it may be.

    ``private_request`` is the caller's own knowledge that the original request carried
    a session, cookies or an auth header.
    """
    if private_request:
        return "the request carries a session or credentials"
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return "the URL is malformed"
    if parts.scheme.lower() not in ("http", "https"):
        return f"scheme {parts.scheme!r} is not http(s)"
    if parts.username is not None or parts.password is not None:
        return "the URL carries a username or password"
    if parts.query or parts.fragment:
        return "the URL has a query string or fragment, which may carry a token"
    if not host:
        return "the URL has no host"
    if is_seed_internal(url):
        return "the host is or resolves to an internal address"
    return None


def fetch_archived(
    url: str,
    *,
    private_request: bool = False,
    timeout: float = 30.0,
    stream_to: Path | None = None,
) -> tuple[Response, ArchiveCapture]:
    """Read the newest Wayback capture of a public ``url``.

    Raises :class:`ArchiveUnavailable` when :func:`archive_refusal` refuses the URL
    (before any request), when the index has no ``200`` capture, or when the lookup or
    the read fails or the read is not a 2xx. ``stream_to`` saves the capture's bytes
    like :func:`polyfetch_scrape.fetch` does.
    """
    reason = archive_refusal(url, private_request=private_request)
    if reason is not None:
        raise ArchiveUnavailable(f"archive fallback refused: {reason}")
    timestamp, original = _newest_capture(url, timeout)
    try:
        resp = fetch(
            f"{_WAYBACK}/web/{timestamp}id_/{original}",
            timeout=timeout,
            max_tier="curl_cffi",
            stream_to=stream_to,
        )
    except FetchError as exc:
        raise ArchiveUnavailable(f"Wayback capture read failed: {exc}") from exc
    if not 200 <= resp.status < 300:
        raise ArchiveUnavailable(f"Wayback capture read answered HTTP {resp.status}")
    archived_at = datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    capture = ArchiveCapture(
        url=f"{_WAYBACK}/web/{timestamp}/{original}", archived_at=archived_at.isoformat()
    )
    return resp, capture


def _newest_capture(url: str, timeout: float) -> tuple[str, str]:
    """The (timestamp, original URL) of the newest ``200`` capture in the CDX index."""
    query = urlencode(
        {
            "url": url,
            "output": "json",
            "limit": "-1",
            "fl": "timestamp,original",
            "filter": "statuscode:200",
        }
    )
    try:
        index = fetch(f"{_WAYBACK}/cdx/search/cdx?{query}", timeout=timeout, max_tier="curl_cffi")
    except FetchError as exc:
        raise ArchiveUnavailable(f"Wayback index lookup failed: {exc}") from exc
    try:
        rows = json.loads(index.body or b"[]")
    except ValueError:
        rows = None
    # output=json: a header row, then one row per capture (limit=-1 keeps the newest).
    match rows:
        case [_, *_, [str() as timestamp, str() as original]] if _TIMESTAMP_RE.fullmatch(timestamp):
            return timestamp, original
        case _:
            raise ArchiveUnavailable(f"no capture of {url} in the Wayback index")
