"""Discover the structured entrypoints a site exposes, purely at the fetch layer.

Given a URL/origin, :func:`discover` reports which cheaper-than-HTML entrypoints a
site advertises — sitemaps (incl. event variants), RSS/Atom/iCal feeds, ``llms.txt``,
and embedded JSON-LD ``@type`` values — so a downstream consumer can parse structured
data instead of LLM-scraping HTML.

Scope: this **stays at the transport-layer boundary** — it returns entrypoint
URLs/types only and never parses or extracts the content behind them (that remains a
downstream concern, per the README/architecture invariants). The pure helpers
:func:`json_ld_blocks`, :func:`media_urls` and :func:`har_media_urls` parse a page or
HAR the caller already holds; they never fetch.

Security: the shared SSRF guard is **escalation-only** (:mod:`polyfetch_scrape.utils._ssrf`).
``url`` itself — the seed the caller passed in — is never blocked, including a literal
internal IP or ``localhost``. Only a URL this module *derives* from that seed (a probed
path, a redirect hop) is checked, and only when the seed is external: an internal
seed means the caller trusts everything reachable from it. Every probe goes through
:func:`polyfetch_scrape.utils._ssrf.guarded_fetch`, capped at the ``curl_cffi`` tier
(structured sources never need JS) — each hop is checked, pinned, and connected to the
verified address *before* it is fetched, not after landing (#240). Soft-404s are
rejected — a site that returns a ``200`` HTML shell for every path (SPA) must not read
as "``/llms.txt`` present", so probes sniff the content-type/body before counting an
entrypoint.
"""

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils._ssrf import guarded_fetch, is_seed_internal

# Arbitrary parsed JSON (``json.loads`` output). A recursive alias lets pyright-strict
# narrow ``isinstance`` branches within the union — no ``Any`` and no casts needed.
Json = str | int | float | bool | None | list["Json"] | dict[str, "Json"]

_SITEMAP_PATHS = ("/sitemap.xml", "/sitemap_index.xml", "/event-sitemap.xml", "/events-sitemap.xml")
_LLMS_PATHS = ("/llms.txt", "/llms-full.txt")
_FEED_TYPES = frozenset({"application/rss+xml", "application/atom+xml", "text/calendar"})

_SITEMAP_LINE_RE = re.compile(r"(?im)^\s*Sitemap:\s*(\S+)")
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([\w-]+)\s*=\s*(["'])(.*?)\2""")
_LDJSON_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
# json_ld_blocks caps: a page's structured data is small; anything past these is noise or abuse.
_JSONLD_MAX_BLOCKS = 32
_JSONLD_MAX_BLOCK_CHARS = 256 * 1024
# media_urls: real pages nest a VideoObject a few levels deep; deeper is noise or abuse.
_JSONLD_MAX_DEPTH = 32
_OG_VIDEO_PROPERTIES = frozenset({"og:video", "og:video:url", "og:video:secure_url"})
_MANIFEST_MIME_TYPES = frozenset(
    {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
        "application/dash+xml",
    }
)
_XML_PREFIXES = ("<?xml", "<urlset", "<sitemapindex")
_HTML_MARKERS = ("<!doctype html", "<html")


@dataclass(frozen=True, slots=True)
class DiscoveredSources:
    """Structured entrypoints discovered for ``url`` (empty tuples when none found)."""

    url: str
    sitemaps: tuple[str, ...] = ()
    event_sitemaps: tuple[str, ...] = ()
    feeds: tuple[str, ...] = ()
    llms_txt: tuple[str, ...] = ()
    json_ld_types: tuple[str, ...] = ()


def discover(url: str) -> DiscoveredSources:
    """Report the structured entrypoints ``url``'s site advertises (never raises for absence).

    Returns empty tuples for sources the site does not expose. ``url`` itself (the
    seed) is never blocked — a literal internal IP or ``localhost`` is allowed, for
    pointing this at a local dev server. Raises ``ValueError`` if a URL this function
    *derives* from an external seed (a probed path, a redirect target) is, resolves
    to, or redirects to an internal address (SSRF guard — escalation-only, see
    ``utils/_ssrf.py``).
    """
    target = url if "://" in url else f"https://{url}"
    origin = origin_of(target)
    seed_internal = is_seed_internal(target)

    sitemaps, event_sitemaps = _discover_sitemaps(origin, seed_internal)
    html = _page_html(target, seed_internal)
    return DiscoveredSources(
        url=url,
        sitemaps=tuple(sitemaps),
        event_sitemaps=tuple(event_sitemaps),
        feeds=tuple(_feeds(target, html)),
        llms_txt=tuple(_llms_txt(origin, seed_internal)),
        json_ld_types=tuple(_json_ld_types(html)),
    )


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _fetch(url: str, seed_internal: bool) -> Response | None:
    """Fetch ``url`` (structured sources never need JS); None on 404 / fetch failure.

    ``guarded_fetch`` pins + re-checks every hop before it is fetched (#240).
    """
    try:
        return guarded_fetch(url, seed_is_internal=seed_internal, max_tier="curl_cffi")
    except FetchError:
        return None  # absent source / too many redirects — same swallow-to-None convention


def _head(body: bytes, size: int = 512) -> str:
    return body[:size].decode("utf-8", "replace").lstrip().lower()


def _looks_like_xml(resp: Response) -> bool:
    if "xml" in (resp.content_type or "").lower():
        return True
    return _head(resp.body).startswith(_XML_PREFIXES)


def _looks_like_html(resp: Response) -> bool:
    if "html" in (resp.content_type or "").lower():
        return True
    return _head(resp.body).startswith(_HTML_MARKERS)


def _discover_sitemaps(origin: str, seed_internal: bool) -> tuple[list[str], list[str]]:
    """Sitemap entrypoints from robots.txt ``Sitemap:`` lines + confirmed common paths."""
    found = list(_robots_sitemaps(origin, seed_internal))
    for path in _SITEMAP_PATHS:
        url = f"{origin}{path}"
        resp = _fetch(url, seed_internal)
        if resp is not None and _looks_like_xml(resp):
            found.append(url)
    return _split_events(found)


def fetch_robots_txt(origin: str, seed_internal: bool) -> str | None:
    """``origin``'s ``/robots.txt`` body as text; ``None`` when absent (same soft-404 guard
    as the other probes). No leading underscore: shared with
    :mod:`polyfetch_scrape.utils.robots` (#147) so both modules fetch robots.txt exactly
    once, the same way (same cross-module convention as ``utils._ssrf``'s functions).
    """
    resp = _fetch(f"{origin}/robots.txt", seed_internal)
    if resp is None or _looks_like_html(resp):  # HTML soft-404 → no robots.txt
        return None
    return resp.body.decode("utf-8", "replace")


def _robots_sitemaps(origin: str, seed_internal: bool) -> list[str]:
    text = fetch_robots_txt(origin, seed_internal)
    if text is None:
        return []
    return _SITEMAP_LINE_RE.findall(text)


@dataclass(frozen=True, slots=True)
class RobotsFetch:
    """A ``/robots.txt`` fetch outcome that preserves the HTTP status, for
    :mod:`polyfetch_scrape.utils.robots`'s RFC 9309 status-dependent semantics (section
    2.3.1.3 "Unavailable" Status vs. section 2.3.1.4 "Unreachable" Status — see
    :func:`fetch_robots_txt_status`). ``fetch_robots_txt``/``_robots_sitemaps`` above are
    unaffected by this: they keep the module's existing swallow-every-failure-to-absence
    convention, unchanged.
    """

    # None when the failure carried no HTTP status (a transport/network failure below the
    # HTTP layer, e.g. DNS/connection failure — see fetch_robots_txt_status).
    status: int | None
    text: str | None  # robots.txt body text on a successful, non-soft-404 2xx; None otherwise


def _fetch_status(url: str, seed_internal: bool) -> tuple[int | None, Response | None]:
    """Status-preserving sibling of :func:`_fetch`, for :func:`fetch_robots_txt_status` only.
    ``status`` is ``None`` on a failure that carried no HTTP status at all (a pure
    transport/network failure); every other ``_fetch`` caller keeps swallowing to ``None``
    and does not need this distinction. ``guarded_fetch`` pins + re-checks every hop
    before it is fetched (#240).
    """
    try:
        resp = guarded_fetch(url, seed_is_internal=seed_internal, max_tier="curl_cffi")
    except FetchError as exc:
        return exc.status, None
    return resp.status, resp


def fetch_robots_txt_status(origin: str, seed_internal: bool) -> RobotsFetch:
    """``origin``'s ``/robots.txt`` fetch outcome, status included — for
    :mod:`polyfetch_scrape.utils.robots`'s ``is_allowed()`` only.

    RFC 9309 (https://www.rfc-editor.org/rfc/rfc9309), section 2.3.1.3 "Unavailable" Status
    (HTTP 4xx, including 404): "the crawler MAY access any resources on the server." Section
    2.3.1.4 "Unreachable" Status (HTTP 5xx, **or** "server or network errors" with no HTTP
    response at all): "the robots.txt file is undefined and the crawler MUST assume complete
    disallow." Telling these apart needs the status code on failure, which
    :func:`fetch_robots_txt`'s swallow-to-``None`` does not preserve — hence this sibling,
    used nowhere else. An HTML soft-404 (a ``200`` SPA shell, same guard as the other probes
    in this module) reports its real status with ``text=None``, same as any other
    non-robots.txt body.
    """
    status, resp = _fetch_status(f"{origin}/robots.txt", seed_internal)
    if resp is None or _looks_like_html(resp):
        return RobotsFetch(status=status, text=None)
    return RobotsFetch(status=status, text=resp.body.decode("utf-8", "replace"))


def _split_events(urls: list[str]) -> tuple[list[str], list[str]]:
    plain: list[str] = []
    event: list[str] = []
    seen: set[str] = set()
    for u in urls:
        if u in seen:
            continue
        seen.add(u)
        try:
            path = urlsplit(u).path
        except ValueError:  # a malformed robots.txt Sitemap: line: skip it (#483)
            continue
        (event if "event" in path.lower() else plain).append(u)
    return plain, event


def _page_html(url: str, seed_internal: bool) -> str:
    resp = _fetch(url, seed_internal)
    return (
        resp.body.decode("utf-8", "replace") if resp is not None and _looks_like_html(resp) else ""
    )


def _feeds(base_url: str, html: str) -> list[str]:
    """RSS/Atom/iCal hrefs from ``<link rel="alternate" type=...>`` tags (resolved absolute)."""
    feeds: list[str] = []
    seen: set[str] = set()
    for tag in _LINK_TAG_RE.findall(html):
        attrs = {m.group(1).lower(): m.group(3) for m in _ATTR_RE.finditer(tag)}
        if attrs.get("rel", "").lower() != "alternate":
            continue
        if attrs.get("type", "").lower() not in _FEED_TYPES or "href" not in attrs:
            continue
        try:
            href = urljoin(base_url, attrs["href"])
        except ValueError:  # e.g. "http://[oops": skip this href, keep the rest (#483)
            continue
        if href not in seen:
            seen.add(href)
            feeds.append(href)
    return feeds


def _llms_txt(origin: str, seed_internal: bool) -> list[str]:
    found: list[str] = []
    for path in _LLMS_PATHS:
        url = f"{origin}{path}"
        resp = _fetch(url, seed_internal)
        if resp is not None and not _looks_like_html(resp):  # reject 200 HTML SPA shell
            found.append(url)
    return found


def json_ld_blocks(html: str) -> list[Json]:
    """The parsed ``application/ld+json`` blocks of an HTML page, in page order (#314).

    A page's own machine-readable summary: a 200 page behind an in-page sign-in modal can
    still carry its full content here. Best effort and bounded: a malformed block or one
    over 256 KB is skipped (so is one nested too deeply to parse), and at most 32 blocks
    are returned. ``discover``'s ``json_ld_types`` come from the same bounded parse.
    """
    blocks: list[Json] = []
    for raw in _LDJSON_RE.findall(html):
        if len(raw) > _JSONLD_MAX_BLOCK_CHARS:
            continue
        try:
            blocks.append(json.loads(raw))
        except (ValueError, TypeError, RecursionError):
            continue  # malformed or too deeply nested JSON-LD block → skip
        if len(blocks) == _JSONLD_MAX_BLOCKS:
            break
    return blocks


def media_urls(html: str, base_url: str) -> list[str]:
    """The video URLs a page names in its HTML, resolved against ``base_url`` (#282).

    Reads three static forms, in this order: ``og:video`` meta tags (incl. ``:url`` and
    ``:secure_url``), ``<video src>`` and the ``<source src>`` tags inside a ``<video>``,
    then the ``contentUrl`` of any JSON-LD ``VideoObject`` (via :func:`json_ld_blocks`).
    Relative URLs resolve against the page's first ``<base href>``, else ``base_url``.
    Only ``http``/``https`` results are kept (a ``blob:`` player source names no file),
    a malformed URL is skipped, duplicates are dropped, page order is kept. Pure: no
    fetch. The URLs come from untrusted page content: treat them like any other external
    address.
    """
    parser = _VideoTagParser()
    parser.feed(html)
    parser.close()
    found = parser.og + parser.tags
    for block in json_ld_blocks(html):
        found.extend(_video_object_urls(block, 0))
    base = _resolve(base_url, parser.base_href or "") or base_url
    return _http_urls(found, base)


def har_media_urls(har: Json) -> list[str]:
    """The URLs of a HAR's video and HLS/DASH manifest responses, in request order (#282).

    Matches a response ``content.mimeType`` of ``video/*``, ``application/vnd.apple.mpegurl``,
    ``application/x-mpegurl``, ``audio/mpegurl``, ``audio/x-mpegurl`` or
    ``application/dash+xml`` (case and parameters ignored), for ``http``/``https`` URLs.
    Each URL keeps its query string, since signed media URLs need it, so treat the result
    as a secret. An HLS/DASH player also fetches each segment as ``video/*``; take the
    manifest when one is listed. Malformed entries are skipped. Pure: no fetch.
    """
    log = har.get("log") if isinstance(har, dict) else None
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        return []
    found = [_har_media_url(entry) for entry in entries]
    return list(dict.fromkeys(url for url in found if url is not None))


class _VideoTagParser(HTMLParser):
    """Collect ``og:video`` contents, ``<video>``/inner ``<source>`` src values and the
    first ``<base href>``."""

    def __init__(self) -> None:
        super().__init__()
        self.og: list[str] = []
        self.tags: list[str] = []
        self.base_href: str | None = None
        self._video_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "base" and self.base_href is None and attr_map.get("href"):
            self.base_href = attr_map["href"]
        elif tag == "meta" and attr_map.get("property") in _OG_VIDEO_PROPERTIES:
            self.og.append(attr_map.get("content") or "")
        elif tag == "video":
            self._video_depth += 1
            self.tags.append(attr_map.get("src") or "")
        elif tag == "source" and self._video_depth:
            self.tags.append(attr_map.get("src") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "video" and self._video_depth:
            self._video_depth -= 1


def _video_object_urls(data: Json, depth: int) -> list[str]:
    """``contentUrl`` strings of the ``VideoObject``s in a JSON-LD value, depth-capped."""
    if depth > _JSONLD_MAX_DEPTH:
        return []
    if isinstance(data, list):
        return [u for item in data for u in _video_object_urls(item, depth + 1)]
    if not isinstance(data, dict):
        return []
    urls: list[str] = []
    content_url = data.get("contentUrl")
    if "VideoObject" in _type_values(data.get("@type")) and isinstance(content_url, str):
        urls.append(content_url)
    for key, value in data.items():
        if key != "contentUrl":
            urls.extend(_video_object_urls(value, depth + 1))
    return urls


def _http_urls(candidates: list[str], base_url: str) -> list[str]:
    """Resolve candidates against ``base_url``; keep unique http(s) URLs in order."""
    resolved = (_resolve(base_url, raw) for raw in candidates)
    return list(dict.fromkeys(url for url in resolved if url is not None))


def _resolve(base_url: str, raw: str) -> str | None:
    """``raw`` resolved against ``base_url`` if it is a well-formed http(s) URL, else None."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        url = urljoin(base_url, raw)
        scheme = urlsplit(url).scheme
    except ValueError:  # e.g. "http://[oops": invalid IPv6 host, bad NFKC netloc
        return None
    return url if scheme in ("http", "https") else None


def _har_media_url(entry: Json) -> str | None:
    """A HAR entry's request URL when its response is a video or a manifest, else None."""
    if not isinstance(entry, dict):
        return None
    request, response = entry.get("request"), entry.get("response")
    url = request.get("url") if isinstance(request, dict) else None
    content = response.get("content") if isinstance(response, dict) else None
    mime = content.get("mimeType") if isinstance(content, dict) else None
    if not isinstance(url, str) or not isinstance(mime, str):
        return None
    if not url.lower().startswith(("http://", "https://")):  # a data:/blob: entry names no file
        return None
    mime = mime.split(";", 1)[0].strip().lower()
    return url if mime.startswith("video/") or mime in _MANIFEST_MIME_TYPES else None


def _json_ld_types(html: str) -> list[str]:
    types: list[str] = []
    seen: set[str] = set()
    for data in json_ld_blocks(html):
        for t in _types_in(data):
            if t not in seen:
                seen.add(t)
                types.append(t)
    return types


def _types_in(data: Json) -> list[str]:
    """Collect ``@type`` strings from a JSON-LD value (handles lists and ``@graph`` nesting).

    Unexpected shapes yield no types rather than raising (best-effort extraction).
    """
    if isinstance(data, list):
        return _types_in_list(data)
    if not isinstance(data, dict):
        return []
    out = _type_values(data.get("@type"))
    out.extend(_types_in_list(data.get("@graph")))
    return out


def _types_in_list(value: Json) -> list[str]:
    """Flatten :func:`_types_in` over a JSON-LD list value (non-list → no types)."""
    if not isinstance(value, list):
        return []
    return [t for item in value for t in _types_in(item)]


def _type_values(raw: Json) -> list[str]:
    """The ``@type`` string(s) from a raw ``@type`` value (a str or a list of str)."""
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, str)]
    return []
