import time
from collections.abc import Callable, Mapping

import pytest

from polyfetch_scrape.errors import FetchError, GoneError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils.robots import is_allowed

_RESOLVER = "polyfetch_scrape.utils._ssrf._resolve"


def _resp(
    body: bytes | str, *, url: str = "https://ex.com/robots.txt", ct: str = "text/plain"
) -> Response:
    raw = body if isinstance(body, bytes) else body.encode()
    return Response(url=url, status=200, headers={}, body=raw, content_type=ct, backend="httpx")


def _mapping_fetch(mapping: Mapping[str, Response]) -> Callable[..., Response]:
    def _fetch(url: str, **_kwargs: object) -> Response:
        if url in mapping:
            return mapping[url]
        raise GoneError(f"terminal HTTP 404: {url}", status=404)

    return _fetch


def _raising_fetch(exc: Exception) -> Callable[..., Response]:
    def _fetch(_url: str, **_kwargs: object) -> Response:
        raise exc

    return _fetch


def _patch(monkeypatch: pytest.MonkeyPatch, mapping: Mapping[str, Response]) -> None:
    # is_allowed() fetches robots.txt via utils.discovery.fetch_robots_txt_status, which
    # goes through guarded_fetch (#240) — reusing discovery's fetch+SSRF-guard pattern
    # (#147) — so the seam to patch is guarded_fetch's own `fetch` call in utils._ssrf.
    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _mapping_fetch(mapping))


def test_wildcard_disallow_blocks_matching_path(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /private\n"
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})

    assert is_allowed("https://ex.com/private/page") is False
    assert is_allowed("https://ex.com/public/page") is True


def test_specific_user_agent_rule_overrides_wildcard(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})

    assert is_allowed("https://ex.com/anything", user_agent="BadBot") is False
    assert is_allowed("https://ex.com/anything", user_agent="GoodBot") is True
    assert is_allowed("https://ex.com/anything") is True  # default user_agent="*"


def test_missing_robots_txt_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, {})  # robots.txt 404s — no mapping entry

    assert is_allowed("https://ex.com/anything") is True


def test_html_soft_404_robots_txt_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = _resp("<!doctype html><html><body>not robots.txt</body></html>", ct="text/html")
    _patch(monkeypatch, {"https://ex.com/robots.txt": shell})

    assert is_allowed("https://ex.com/anything") is True


def test_bare_domain_seed_is_normalized_to_https(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /private\n"
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})

    assert is_allowed("ex.com/private") is False


def test_robots_txt_itself_is_always_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    # RFC 9309 §2.2.2: "The /robots.txt URI is implicitly allowed." is_allowed() checks the
    # path explicitly before any fetch/parse — assert fetch() is never even called, so this
    # is deterministic on every supported Python (3.11-3.14), unlike relying on whichever
    # urllib.robotparser version happens to special-case it (it doesn't, before 3.13/3.14).
    def _boom(*_a: object, **_kw: object) -> Response:
        raise AssertionError("fetch() must not be called for the /robots.txt path itself")

    monkeypatch.setattr("polyfetch_scrape.utils._ssrf.fetch", _boom)

    assert is_allowed("https://ex.com/robots.txt") is True


@pytest.mark.parametrize("status", [400, 403, 404, 429])
def test_4xx_status_allows_everything(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    # RFC 9309 §2.3.1.3 "Unavailable" Status: any 4xx (incl. 404) means "the crawler MAY
    # access any resources on the server."
    monkeypatch.setattr(
        "polyfetch_scrape.utils._ssrf.fetch",
        _raising_fetch(FetchError(f"terminal HTTP {status}", status=status)),
    )

    assert is_allowed("https://ex.com/anything") is True


@pytest.mark.parametrize("status", [500, 502, 503])
def test_5xx_status_disallows_everything(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    # RFC 9309 §2.3.1.4 "Unreachable" Status: a 5xx response means "the robots.txt file is
    # undefined and the crawler MUST assume complete disallow."
    monkeypatch.setattr(
        "polyfetch_scrape.utils._ssrf.fetch",
        _raising_fetch(FetchError(f"server error {status}", status=status)),
    )

    assert is_allowed("https://ex.com/anything") is False


def test_network_failure_with_no_status_disallows_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # RFC 9309 §2.3.1.4 also groups "server or network errors" (no HTTP response at all) with
    # a 5xx — both mean "the robots.txt file is undefined", not the §2.3.1.3 "Unavailable"
    # allow-all case. A FetchError with no status= models a transport-level failure (e.g. a
    # DNS/connection failure — see httpx_backend.py's TransportError handling).
    monkeypatch.setattr(
        "polyfetch_scrape.utils._ssrf.fetch",
        _raising_fetch(FetchError("connection failed")),
    )

    assert is_allowed("https://ex.com/anything") is False


def test_ssrf_blocks_robots_txt_redirected_onto_internal_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The origin is public, but robots.txt's Location points at an RFC1918 host —
    # guarded_fetch (#240) must block BEFORE that hop is ever fetched, not detect
    # it post-hoc from a landed response (same guard as discover()).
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
        is_allowed("https://ex.com/anything")

    assert fetched == ["https://ex.com/robots.txt"]  # the intranet.test hop was never fetched


def test_ssrf_allows_internal_seed_redirected_to_another_internal_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An internal seed (e.g. a local dev server) trusts everything reachable from it — a
    # robots.txt fetch landing on another internal address must not raise (it would for an
    # external seed, see test_ssrf_blocks_robots_txt_redirected_onto_internal_address above).
    landed = _resp("User-agent: *\nDisallow: /private\n", url="http://169.254.169.254/robots.txt")
    _patch(monkeypatch, {"http://127.0.0.1/robots.txt": landed})

    assert is_allowed("http://127.0.0.1/private") is False
    assert is_allowed("http://127.0.0.1/public") is True


def _allowed(
    monkeypatch: pytest.MonkeyPatch, robots: str, path: str, user_agent: str = "*"
) -> bool:
    _patch(monkeypatch, {"https://ex.com/robots.txt": _resp(robots)})
    return is_allowed(f"https://ex.com{path}", user_agent=user_agent)


# #316: the matcher is our own, so these answers must hold on every supported Python
# (3.11-3.14). The stdlib urllib.robotparser got all three wrong on 3.12.
_ISSUE_316_ROBOTS = (
    "User-agent: *\nDisallow: /*.pdf$\nDisallow: /private*/data\n"
    "Allow: /docs/\nDisallow: /docs/secret\n"
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/a/report.pdf", False),  # `*` + `$` (RFC 9309 §2.2.3)
        ("/a/report.pdfx", True),  # `$` anchors the end
        ("/private-x/data", False),  # `*` in the middle
        ("/docs/secret/x", False),  # longest match beats the earlier Allow (§2.2.2)
        ("/docs/public", True),
    ],
)
def test_rfc9309_wildcards_anchor_and_longest_match(
    monkeypatch: pytest.MonkeyPatch, path: str, expected: bool
) -> None:
    assert _allowed(monkeypatch, _ISSUE_316_ROBOTS, path) is expected


def test_longer_allow_beats_shorter_disallow(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /docs\nAllow: /docs/public/\n"

    assert _allowed(monkeypatch, robots, "/docs/public/a") is True
    assert _allowed(monkeypatch, robots, "/docs/other") is False


def test_equal_length_allow_and_disallow_allow_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /page\nAllow: /page\n"

    assert _allowed(monkeypatch, robots, "/page") is True


def test_query_string_is_part_of_the_matched_path(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /search?q=\nDisallow: /*.pdf$\n"

    assert _allowed(monkeypatch, robots, "/search?q=x") is False
    assert _allowed(monkeypatch, robots, "/search") is True
    assert _allowed(monkeypatch, robots, "/a.pdf?dl=1") is True  # `$` is the end of path+query


def test_user_agent_match_is_case_insensitive_on_the_product_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    robots = "User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"

    assert _allowed(monkeypatch, robots, "/x", user_agent="badbot") is False
    assert _allowed(monkeypatch, robots, "/x", user_agent="BadBot/1.0") is False
    assert _allowed(monkeypatch, robots, "/x", user_agent="BadBotPlus") is True


def test_groups_for_the_same_agent_are_combined(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = (
        "User-agent: a\nUser-agent: b\nDisallow: /one\n\n"
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: a\nDisallow: /two\n"
    )

    assert _allowed(monkeypatch, robots, "/one", user_agent="a") is False
    assert _allowed(monkeypatch, robots, "/two", user_agent="a") is False
    assert _allowed(monkeypatch, robots, "/three", user_agent="a") is True
    assert _allowed(monkeypatch, robots, "/two", user_agent="b") is True  # b only has /one


def test_no_matching_group_and_no_star_group_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: other\nDisallow: /\n"

    assert _allowed(monkeypatch, robots, "/x") is True


def test_empty_disallow_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow:\n"

    assert _allowed(monkeypatch, robots, "/x") is True


def test_bom_crlf_comments_and_key_case_are_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = (
        "\ufeffUSER-AGENT: *  # everyone\r\nSitemap: https://ex.com/s.xml\r\ndisallow: /p # x\r\n"
    )

    assert _allowed(monkeypatch, robots, "/p/1") is False
    assert _allowed(monkeypatch, robots, "/q") is True


def test_percent_encoding_is_normalised_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    robots = "User-agent: *\nDisallow: /caf%c3%a9\nDisallow: /naïve\n"

    assert _allowed(monkeypatch, robots, "/café/x") is False
    assert _allowed(monkeypatch, robots, "/caf%C3%A9") is False
    assert _allowed(monkeypatch, robots, "/na%C3%AFve") is False


def test_escaped_unreserved_characters_are_decoded_before_matching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    robots = "User-agent: *\nDisallow: /~user\nDisallow: /a%2A\n"

    assert _allowed(monkeypatch, robots, "/%7Euser/x") is False  # %7E is "~" (unreserved)
    assert _allowed(monkeypatch, robots, "/a%2a") is False  # reserved: stays an escape
    assert _allowed(monkeypatch, robots, "/abc") is True  # an escaped * is not a wildcard


def test_pathological_wildcard_rule_matches_in_linear_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#316 review: robots.txt is untrusted, so a rule like `/*a*a*a*a*ab` must not
    backtrack. As a regex it took ~40 s against a 200-character path."""
    robots = "User-agent: *\nDisallow: /*a*a*a*a*a*ab\nDisallow: /*a*a*a*a*a*a$\n"
    path = "/" + "a" * 5000 + "c"

    started = time.perf_counter()
    allowed = _allowed(monkeypatch, robots, path)

    assert allowed is True  # neither rule matches: no `b`, and the path ends in `c`
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    ("rule", "path", "expected"),
    [
        ("/a*b*c", "/a-b-c-d", False),
        ("/a*b*c$", "/a-b-c-c", False),  # the last `c` must end the path
        ("/a*b*c$", "/a-b-c-d", True),
        ("/a*bc$", "/abcbc", False),  # anchored tail found at the end, not the first hit
        ("/*", "/anything", False),
        ("/a$", "/a", False),
        ("/a$", "/ab", True),
        ("/x*", "/a", True),  # the prefix must match from the start
    ],
)
def test_wildcard_matching_cases(
    monkeypatch: pytest.MonkeyPatch, rule: str, path: str, expected: bool
) -> None:
    assert _allowed(monkeypatch, f"User-agent: *\nDisallow: {rule}\n", path) is expected


def test_only_cr_lf_and_crlf_end_a_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """RFC 9309 §2.2: a form feed or vertical tab inside a line doesn't split it."""
    robots = "User-agent: *\nDisallow: /a\x0cDisallow: /b\n"

    assert _allowed(monkeypatch, robots, "/b") is True


def test_product_token_stops_at_the_first_non_token_character(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RFC 9309 §2.2.1: the product token is `[a-zA-Z_-]+`, so `BadBot 1.0` is `badbot`."""
    robots = "User-agent: BadBot\nDisallow: /\n"

    assert _allowed(monkeypatch, robots, "/x", user_agent="BadBot 1.0") is False
    assert _allowed(monkeypatch, robots, "/x", user_agent="Bad_Bot-2") is True
