import gzip
from collections.abc import Callable, Mapping

import httpx
import pytest
import respx

from polyfetch_scrape.errors import GoneError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils.sitemap import fetch_sitemap_urls

_NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
_RESOLVER = "polyfetch_scrape.utils._ssrf._resolve"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    # Guard the respx integration test against any tier-escalation backoff sleeps.
    monkeypatch.setattr("polyfetch_scrape._backends.httpx_backend.time.sleep", lambda _s: None)


def _urlset(*locs: str) -> bytes:
    body = "".join(f"<url><loc>{u}</loc></url>" for u in locs)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset {_NS}>{body}</urlset>'.encode()


def _index(*locs: str) -> bytes:
    body = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in locs)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex {_NS}>{body}</sitemapindex>'.encode()
    )


def _resp(
    body: bytes, *, url: str = "https://ex.com/sitemap.xml", content_type: str = "application/xml"
) -> Response:
    return Response(
        url=url, status=200, headers={}, body=body, content_type=content_type, backend="httpx"
    )


def _mapping_fetch(mapping: Mapping[str, Response]) -> Callable[..., Response]:
    def _fetch(url: str, **_kwargs: object) -> Response:
        if url in mapping:
            return mapping[url]
        raise GoneError(f"terminal HTTP 404: {url}", status=404)

    return _fetch


def test_flat_sitemap_returns_loc_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _mapping_fetch(
        {"https://ex.com/sitemap.xml": _resp(_urlset("https://ex.com/a", "https://ex.com/b"))}
    )
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", fake)

    assert fetch_sitemap_urls("https://ex.com") == ["https://ex.com/a", "https://ex.com/b"]


def test_sitemap_index_follows_children(monkeypatch: pytest.MonkeyPatch) -> None:
    mapping = {
        "https://ex.com/sitemap.xml": _resp(_index("https://ex.com/c1.xml")),
        "https://ex.com/c1.xml": _resp(
            _urlset("https://ex.com/p1", "https://ex.com/p2"), url="https://ex.com/c1.xml"
        ),
    }
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))

    assert fetch_sitemap_urls("https://ex.com") == ["https://ex.com/p1", "https://ex.com/p2"]


def test_gzip_sitemap_is_decompressed(monkeypatch: pytest.MonkeyPatch) -> None:
    gz = gzip.compress(_urlset("https://ex.com/g"))
    fake = _mapping_fetch(
        {"https://ex.com/sitemap.xml": _resp(gz, content_type="application/gzip")}
    )
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", fake)

    assert fetch_sitemap_urls("https://ex.com") == ["https://ex.com/g"]


def test_max_urls_caps_result(monkeypatch: pytest.MonkeyPatch) -> None:
    locs = [f"https://ex.com/{i}" for i in range(5)]
    fake = _mapping_fetch({"https://ex.com/sitemap.xml": _resp(_urlset(*locs))})
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", fake)

    assert fetch_sitemap_urls("https://ex.com", max_urls=3) == locs[:3]


def test_max_urls_caps_across_index_children(monkeypatch: pytest.MonkeyPatch) -> None:
    # The cap bounds total work: c1 fills to the limit, so c2 is never fetched.
    mapping = {
        "https://ex.com/sitemap.xml": _resp(
            _index("https://ex.com/c1.xml", "https://ex.com/c2.xml")
        ),
        "https://ex.com/c1.xml": _resp(
            _urlset("https://ex.com/a", "https://ex.com/b"), url="https://ex.com/c1.xml"
        ),
        "https://ex.com/c2.xml": _resp(_urlset("https://ex.com/c"), url="https://ex.com/c2.xml"),
    }
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))

    assert fetch_sitemap_urls("https://ex.com", max_urls=2) == [
        "https://ex.com/a",
        "https://ex.com/b",
    ]


def test_missing_sitemap_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch({}))

    assert fetch_sitemap_urls("https://ex.com") == []


def test_malformed_xml_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _mapping_fetch({"https://ex.com/sitemap.xml": _resp(b"<not-xml <<< &")})
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", fake)

    assert fetch_sitemap_urls("https://ex.com") == []


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "10.0.0.1"])
def test_ssrf_allows_literal_internal_ip_domain_seed(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    # Escalation-only (#181, relaxed by owner decision 2026-09-30): the domain
    # seed itself is never blocked — fetch_sitemap_urls() may legitimately point
    # at a local dev server.
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch({}))

    assert fetch_sitemap_urls(f"http://{host}") == []  # allowed through; no sitemap found


def test_ssrf_allows_internal_child_sitemap_when_seed_is_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An internal seed trusts everything reachable from it: a child <loc> naming
    # another internal address (which would be blocked for an external seed — see
    # test_ssrf_blocks_internal_child_sitemap) must not raise.
    mapping = {
        "http://127.0.0.1/sitemap.xml": _resp(_index("http://169.254.169.254/child.xml")),
        "http://169.254.169.254/child.xml": _resp(
            _urlset("http://169.254.169.254/a"), url="http://169.254.169.254/child.xml"
        ),
    }
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))

    assert fetch_sitemap_urls("http://127.0.0.1") == ["http://169.254.169.254/a"]


def test_ssrf_blocks_internal_child_sitemap(monkeypatch: pytest.MonkeyPatch) -> None:
    mapping = {"https://ex.com/sitemap.xml": _resp(_index("http://169.254.169.254/child.xml"))}
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))

    with pytest.raises(ValueError, match="SSRF"):
        fetch_sitemap_urls("https://ex.com")


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("localhost", "127.0.0.1"),  # loopback via a DNS alias
        ("metadata.google.internal", "169.254.169.254"),  # cloud IMDS via a DNS name
    ],
)
def test_ssrf_allows_domain_seed_whose_host_resolves_internal(
    monkeypatch: pytest.MonkeyPatch, host: str, address: str
) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: [address])
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch({}))

    assert fetch_sitemap_urls(f"http://{host}") == []  # allowed through; no sitemap found


def test_ssrf_blocks_child_sitemap_whose_host_resolves_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The index is attacker-controlled: a child <loc> can name an innocuous host
    # that answers with the IMDS address.
    monkeypatch.setattr(
        _RESOLVER, lambda h: ["169.254.169.254"] if h == "imds.test" else ["93.184.216.34"]
    )
    mapping = {"https://ex.com/sitemap.xml": _resp(_index("https://imds.test/child.xml"))}
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))

    with pytest.raises(ValueError, match="SSRF"):
        fetch_sitemap_urls("https://ex.com")


def test_ssrf_blocks_sitemap_redirected_onto_internal_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The requested sitemap URL is public, but its Location points at the IMDS
    # address — guarded_fetch (#240) must block BEFORE that hop is ever fetched,
    # not detect it post-hoc from a landed response.
    monkeypatch.setattr(
        _RESOLVER, lambda h: ["169.254.169.254"] if h == "imds.test" else ["93.184.216.34"]
    )
    redirect = Response(
        url="https://ex.com/sitemap.xml",
        status=302,
        headers={},
        body=b"",
        content_type=None,
        backend="httpx",
        redirect_to="http://imds.test/latest/meta-data/",
    )
    fetched: list[str] = []

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        fetched.append(url)
        if url == "https://ex.com/sitemap.xml":
            return redirect
        raise AssertionError(f"must not be fetched: {url}")

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _fetch_stub)

    with pytest.raises(ValueError, match="SSRF"):
        fetch_sitemap_urls("https://ex.com")

    assert fetched == ["https://ex.com/sitemap.xml"]  # the imds.test hop was never fetched


@respx.mock
def test_respx_integration_real_fetch_chain() -> None:
    # guarded_fetch pins the connect to the resolved address (#240) — the suite-wide
    # conftest stub resolves every host to 93.184.216.34, so that's the URL the httpx
    # tier actually connects to; Response.url is still restored to the original host.
    respx.get("https://93.184.216.34/sitemap.xml").mock(
        return_value=httpx.Response(
            200, content=_urlset("https://ex.com/x"), headers={"content-type": "application/xml"}
        )
    )

    assert fetch_sitemap_urls("https://ex.com") == ["https://ex.com/x"]


@pytest.mark.parametrize("bad", ["http://[oops/c.xml", "https://ex.com:99999/c.xml"])
def test_sitemap_index_skips_a_malformed_child_and_keeps_the_rest(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    # #483: a child <loc> that won't parse is refused (never fetched) and skipped.
    fetched: list[str] = []
    mapping = {
        "https://ex.com/sitemap.xml": _resp(_index(bad, "https://ex.com/c1.xml")),
        "https://ex.com/c1.xml": _resp(_urlset("https://ex.com/p1"), url="https://ex.com/c1.xml"),
    }
    inner = _mapping_fetch(mapping)

    def _recording(url: str, **kwargs: object) -> Response:
        fetched.append(url)
        return inner(url, **kwargs)

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _recording)

    assert fetch_sitemap_urls("https://ex.com") == ["https://ex.com/p1"]
    assert fetched == ["https://ex.com/sitemap.xml", "https://ex.com/c1.xml"]
