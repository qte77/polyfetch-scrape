from collections.abc import Callable, Mapping

import httpx
import pytest
import respx

from polyfetch_scrape.errors import GoneError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils.discovery import discover, har_media_urls, json_ld_blocks, media_urls

_HTML_SHELL = b"<!doctype html><html><head></head><body>app</body></html>"
_RESOLVER = "polyfetch_scrape.utils._ssrf._resolve"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.httpx_backend.time.sleep", lambda _s: None)


def _resp(body: bytes | str, *, url: str = "https://ex.com/", ct: str = "text/plain") -> Response:
    raw = body if isinstance(body, bytes) else body.encode()
    return Response(url=url, status=200, headers={}, body=raw, content_type=ct, backend="httpx")


def _mapping_fetch(mapping: Mapping[str, Response]) -> Callable[..., Response]:
    def _fetch(url: str, **_kwargs: object) -> Response:
        if url in mapping:
            return mapping[url]
        raise GoneError(f"terminal HTTP 404: {url}", status=404)

    return _fetch


def _patch(monkeypatch: pytest.MonkeyPatch, mapping: Mapping[str, Response]) -> None:
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))


def test_robots_sitemap_lines_split_by_event(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nSitemap: https://ex.com/sitemap.xml\nSitemap: https://ex.com/event-sitemap.xml\n"
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})

    got = discover("https://ex.com")

    assert got.sitemaps == ("https://ex.com/sitemap.xml",)
    assert got.event_sitemaps == ("https://ex.com/event-sitemap.xml",)


def test_common_sitemap_probe_confirmed_and_deduped(monkeypatch: pytest.MonkeyPatch) -> None:
    xml = b'<?xml version="1.0"?><urlset></urlset>'
    _patch(
        monkeypatch,
        {
            # declared in robots AND present on disk → must not double-count
            "https://ex.com/robots.txt": _resp("Sitemap: https://ex.com/sitemap.xml"),
            "https://ex.com/sitemap.xml": _resp(xml, ct="application/xml"),
            "https://ex.com/event-sitemap.xml": _resp(xml, ct="application/xml"),
        },
    )

    got = discover("https://ex.com")

    assert got.sitemaps == ("https://ex.com/sitemap.xml",)
    assert got.event_sitemaps == ("https://ex.com/event-sitemap.xml",)


def test_soft_404_html_shell_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    # SPA returns a 200 HTML shell for EVERY path — nothing structured really exists.
    shell = _resp(_HTML_SHELL, ct="text/html")

    def _always_shell(url: str, **_kwargs: object) -> Response:
        return _resp(_HTML_SHELL, url=url, ct="text/html")

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _always_shell)
    _ = shell

    got = discover("https://ex.com")

    assert got.sitemaps == ()
    assert got.event_sitemaps == ()
    assert got.llms_txt == ()


def test_llms_txt_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, {"https://ex.com/llms.txt": _resp("# ex.com\n- /docs", ct="text/plain")})

    assert discover("https://ex.com").llms_txt == ("https://ex.com/llms.txt",)


def test_feeds_from_link_alternate_resolved_absolute(monkeypatch: pytest.MonkeyPatch) -> None:
    html = (
        '<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
        '<link rel="alternate" type="application/atom+xml" href="https://ex.com/atom">'
        "<link rel='alternate' type='text/calendar' href='/cal.ics'>"
        '<link rel="stylesheet" href="/style.css">'
    )
    _patch(monkeypatch, {"https://ex.com": _resp(html, ct="text/html")})

    assert discover("https://ex.com").feeds == (
        "https://ex.com/feed.xml",
        "https://ex.com/atom",
        "https://ex.com/cal.ics",
    )


def test_json_ld_types_collected_deduped(monkeypatch: pytest.MonkeyPatch) -> None:
    html = (
        '<script type="application/ld+json">{"@type": "Event"}</script>'
        '<script type="application/ld+json">[{"@type": "Organization"},'
        '{"@type": ["WebSite", "Thing"]}]</script>'
        '<script type="application/ld+json">{"@graph": [{"@type": "BreadcrumbList"},'
        '{"@type": "Event"}]}</script>'
        '<script type="application/ld+json">not-json {{</script>'
    )
    _patch(monkeypatch, {"https://ex.com": _resp(html, ct="text/html")})

    assert discover("https://ex.com").json_ld_types == (
        "Event",
        "Organization",
        "WebSite",
        "Thing",
        "BreadcrumbList",
    )


def test_nothing_found_returns_empty_but_keeps_url(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, {})

    got = discover("https://ex.com")

    assert got.url == "https://ex.com"
    assert (got.sitemaps, got.event_sitemaps, got.feeds, got.llms_txt, got.json_ld_types) == (
        (),
        (),
        (),
        (),
        (),
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "10.0.0.1"])
def test_ssrf_allows_literal_internal_ip_seed(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    # Escalation-only (#181, relaxed by owner decision 2026-09-30): the seed itself
    # is never blocked — discover() may legitimately point at a local dev server.
    _patch(monkeypatch, {})

    got = discover(f"http://{host}")

    assert got.url == f"http://{host}"


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("localhost", "127.0.0.1"),  # loopback via a DNS alias
        ("metadata.google.internal", "169.254.169.254"),  # cloud IMDS via a DNS name
    ],
)
def test_ssrf_allows_seed_origin_whose_host_resolves_internal(
    monkeypatch: pytest.MonkeyPatch, host: str, address: str
) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: [address])
    _patch(monkeypatch, {})

    got = discover(f"http://{host}")

    assert got.url == f"http://{host}"


def test_ssrf_allows_derived_redirect_when_seed_is_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An internal seed trusts everything reachable from it: a probed path landing
    # on another internal address (which would be blocked for an external seed —
    # see test_ssrf_blocks_probe_redirected_onto_internal_address) must not raise.
    landed = _resp("Sitemap: https://ex.com/sitemap.xml", url="http://169.254.169.254/robots.txt")
    _patch(monkeypatch, {"http://127.0.0.1/robots.txt": landed})

    got = discover("http://127.0.0.1")

    assert got.sitemaps == ("https://ex.com/sitemap.xml",)


def test_ssrf_blocks_probe_redirected_onto_internal_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The probed origin is public, but robots.txt's Location points at an
    # RFC1918 host — guarded_fetch (#240) must block BEFORE that hop is ever
    # fetched, not detect it post-hoc from a landed response.
    monkeypatch.setattr(
        _RESOLVER, lambda h: ["10.0.0.5"] if h == "intranet.test" else ["93.184.216.34"]
    )
    redirect = Response(
        url="https://ex.com/robots.txt",
        status=302,
        headers={},
        body=b"",
        content_type=None,
        backend="httpx",
        redirect_to="http://intranet.test/robots.txt",
    )
    fetched: list[str] = []

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        fetched.append(url)
        if url == "https://ex.com/robots.txt":
            return redirect
        raise AssertionError(f"must not be fetched: {url}")

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _fetch_stub)

    with pytest.raises(ValueError, match="SSRF"):
        discover("https://ex.com")

    assert fetched == ["https://ex.com/robots.txt"]  # the intranet.test hop was never fetched


@respx.mock
def test_respx_integration_reads_robots_sitemap() -> None:
    # guarded_fetch pins the connect to the resolved address (#240) — the suite-wide
    # conftest stub resolves every host to 93.184.216.34, so that's the URL the httpx
    # tier actually connects to; discover()'s results still read the original host.
    respx.get("https://93.184.216.34/robots.txt").mock(
        return_value=httpx.Response(
            200,
            content=b"Sitemap: https://ex.com/sitemap.xml\n",
            headers={"content-type": "text/plain"},
        )
    )
    respx.route().mock(return_value=httpx.Response(404))  # every other probe absent

    assert discover("https://ex.com").sitemaps == ("https://ex.com/sitemap.xml",)


# --- json_ld_blocks: the parsed blocks themselves (#314) -------------------------------


def test_json_ld_blocks_returns_parsed_blocks_in_page_order_skipping_malformed() -> None:
    html = (
        '<script type="application/ld+json">{"@type": "SocialMediaPosting",'
        ' "articleBody": "full text"}</script>'
        '<script type="application/ld+json">not-json {{</script>'
        '<script type=\'application/ld+json\'>[{"@type": "Organization"}]</script>'
    )

    assert json_ld_blocks(html) == [
        {"@type": "SocialMediaPosting", "articleBody": "full text"},
        [{"@type": "Organization"}],
    ]


def test_json_ld_blocks_skips_an_oversized_block() -> None:
    big = '{"@type": "Thing", "x": "' + "a" * (256 * 1024) + '"}'
    html = (
        f'<script type="application/ld+json">{big}</script>'
        '<script type="application/ld+json">{"@type": "Event"}</script>'
    )

    assert json_ld_blocks(html) == [{"@type": "Event"}]


def test_json_ld_blocks_caps_the_number_of_blocks() -> None:
    html = '<script type="application/ld+json">{"@type": "Event"}</script>' * 40

    assert len(json_ld_blocks(html)) == 32


def test_json_ld_blocks_skips_a_too_deeply_nested_block() -> None:
    # Under the size cap, but deep enough to make json.loads raise RecursionError.
    deep = "[" * 100_000
    html = (
        f'<script type="application/ld+json">{deep}</script>'
        '<script type="application/ld+json">{"@type": "Event"}</script>'
    )

    assert json_ld_blocks(html) == [{"@type": "Event"}]


# --- media_urls / har_media_urls: a page's embedded video URLs (#282) -----------------

_PAGE = "https://ex.com/watch/1"


def test_media_urls_finds_the_three_static_forms_resolved_in_page_order() -> None:
    html = (
        '<meta property="og:video" content="https://cdn.ex.com/og.mp4">'
        '<video src="/clip.mp4"><source src="clip.webm" type="video/webm"></video>'
        '<script type="application/ld+json">{"@type": "VideoObject",'
        ' "contentUrl": "https://cdn.ex.com/ld.m3u8?sig=abc"}</script>'
    )

    assert media_urls(html, _PAGE) == [
        "https://cdn.ex.com/og.mp4",
        "https://ex.com/clip.mp4",
        "https://ex.com/watch/clip.webm",
        "https://cdn.ex.com/ld.m3u8?sig=abc",
    ]


def test_media_urls_reads_the_og_video_url_variants_and_drops_duplicates() -> None:
    html = (
        '<meta property="og:video:secure_url" content="https://cdn.ex.com/a.mp4">'
        '<meta property="og:video:url" content="https://cdn.ex.com/a.mp4">'
        '<video src="https://cdn.ex.com/a.mp4"></video>'
    )

    assert media_urls(html, _PAGE) == ["https://cdn.ex.com/a.mp4"]


def test_media_urls_ignores_source_tags_outside_a_video() -> None:
    html = (
        '<audio><source src="/song.mp3"></audio>'
        '<picture><source src="/img.avif"></picture>'
        '<video><source src="/v.mp4"></video>'
        '<source src="/stray.mp4">'
    )

    assert media_urls(html, _PAGE) == ["https://ex.com/v.mp4"]


def test_media_urls_skips_non_http_sources() -> None:
    html = (
        '<video src="blob:https://ex.com/0b1c"></video>'
        '<video src="data:video/mp4;base64,AAAA"></video>'
        '<video src="javascript:alert(1)"></video>'
        '<video src="  "></video>'
        '<video src="/ok.mp4"></video>'
    )

    assert media_urls(html, _PAGE) == ["https://ex.com/ok.mp4"]


def test_media_urls_finds_a_video_object_nested_in_graph_or_another_object() -> None:
    html = (
        '<script type="application/ld+json">{"@graph": [{"@type": "WebPage"},'
        ' {"@type": ["VideoObject", "Thing"], "contentUrl": "/g.mp4"}]}</script>'
        '<script type="application/ld+json">{"@type": "NewsArticle",'
        ' "video": {"@type": "VideoObject", "contentUrl": "/n.mp4"}}</script>'
        '<script type="application/ld+json">{"@type": "ImageObject",'
        ' "contentUrl": "/not-a-video.jpg"}</script>'
    )

    assert media_urls(html, _PAGE) == ["https://ex.com/g.mp4", "https://ex.com/n.mp4"]


def test_media_urls_tolerates_odd_json_ld_shapes_and_deep_nesting() -> None:
    deep = '{"a": ' * 200 + '{"@type": "VideoObject", "contentUrl": "/deep.mp4"}' + "}" * 200
    html = (
        '<script type="application/ld+json">{"@type": "VideoObject", "contentUrl": 42}</script>'
        f'<script type="application/ld+json">{deep}</script>'
        '<script type="application/ld+json">"just a string"</script>'
    )

    assert media_urls(html, _PAGE) == []


def test_media_urls_returns_empty_for_a_page_without_video() -> None:
    assert media_urls("<html><body><p>no clip <video", _PAGE) == []


def _har(*entries: tuple[str, str]) -> dict[str, object]:
    return {
        "log": {
            "entries": [
                {"request": {"url": url}, "response": {"content": {"mimeType": mime}}}
                for url, mime in entries
            ]
        }
    }


def test_har_media_urls_keeps_video_and_manifest_responses_with_their_query_string() -> None:
    har = _har(
        ("https://ex.com/watch/1", "text/html; charset=utf-8"),
        ("https://cdn.ex.com/master.m3u8?token=t1", "application/vnd.apple.mpegurl"),
        ("https://cdn.ex.com/alt.m3u8", "Application/X-MpegURL"),
        ("https://cdn.ex.com/stream.mpd", "application/dash+xml; charset=utf-8"),
        ("https://cdn.ex.com/clip.mp4?sig=s", "video/mp4"),
        ("https://cdn.ex.com/app.js", "application/javascript"),
        ("https://cdn.ex.com/clip.mp4?sig=s", "video/mp4"),
    )

    assert har_media_urls(har) == [
        "https://cdn.ex.com/master.m3u8?token=t1",
        "https://cdn.ex.com/alt.m3u8",
        "https://cdn.ex.com/stream.mpd",
        "https://cdn.ex.com/clip.mp4?sig=s",
    ]


def test_har_media_urls_skips_malformed_entries() -> None:
    har = {
        "log": {
            "entries": [
                "not an entry",
                {"request": {"url": "https://ex.com/a.mp4"}},
                {"request": {}, "response": {"content": {"mimeType": "video/mp4"}}},
                {"request": {"url": 7}, "response": {"content": {"mimeType": "video/mp4"}}},
                {
                    "request": {"url": "https://ex.com/b.mp4"},
                    "response": {"content": {"mimeType": 3}},
                },
                {
                    "request": {"url": "https://ex.com/ok.webm"},
                    "response": {"content": {"mimeType": "video/webm"}},
                },
            ]
        }
    }

    assert har_media_urls(har) == ["https://ex.com/ok.webm"]


@pytest.mark.parametrize("har", [{}, {"log": []}, {"log": {"entries": {}}}, [], None])
def test_har_media_urls_returns_empty_for_a_har_without_entries(har: object) -> None:
    assert har_media_urls(har) == []  # pyright: ignore[reportArgumentType]


def test_media_urls_skips_a_malformed_url_and_keeps_the_rest() -> None:
    html = (
        '<video src="http://[oops"></video>'
        '<video src="http://a\uff03b/x.mp4"></video>'
        '<script type="application/ld+json">{"@type": "VideoObject", "contentUrl": "//["}</script>'
        '<video src="/ok.mp4"></video>'
    )

    assert media_urls(html, _PAGE) == ["https://ex.com/ok.mp4"]


def test_media_urls_resolves_against_the_first_base_href() -> None:
    html = (
        '<base target="_blank"><base href="https://cdn.ex.com/m/"><base href="/ignored/">'
        '<video src="a.mp4"></video>'
    )

    assert media_urls(html, _PAGE) == ["https://cdn.ex.com/m/a.mp4"]


def test_har_media_urls_keeps_only_http_urls_and_matches_audio_mpegurl() -> None:
    har = _har(
        ("data:video/mp4;base64,AAAA", "video/mp4"),
        ("blob:https://ex.com/0b1c", "video/mp4"),
        ("https://cdn.ex.com/a.m3u8", "audio/mpegurl"),
        ("https://cdn.ex.com/b.m3u8", "audio/x-mpegurl"),
    )

    assert har_media_urls(har) == ["https://cdn.ex.com/a.m3u8", "https://cdn.ex.com/b.m3u8"]


# #483: one malformed URL from the page or robots.txt is skipped; the valid ones survive.


@pytest.mark.parametrize("bad", ["http://[oops/feed", "http://a\uff03b/feed"])
def test_feeds_skip_a_malformed_href_and_keep_the_rest(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    html = (
        f'<link rel="alternate" type="application/rss+xml" href="{bad}">'
        '<link rel="alternate" type="application/rss+xml" href="/ok.xml">'
    )
    _patch(monkeypatch, {"https://ex.com": _resp(html, ct="text/html")})

    assert discover("https://ex.com").feeds == ("https://ex.com/ok.xml",)


def test_robots_sitemap_lines_skip_a_malformed_url_and_keep_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    robots = "Sitemap: http://[oops/sitemap.xml\nSitemap: https://ex.com/sitemap.xml\n"
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})

    assert discover("https://ex.com").sitemaps == ("https://ex.com/sitemap.xml",)
