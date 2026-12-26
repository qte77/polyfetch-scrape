"""``guarded_fetch`` — check + fetch + check_redirect done once per hop, with the
address PINNED: :func:`polyfetch_scrape.utils._ssrf.resolve_pinned`'s verified
address is threaded straight into that same hop's ``fetch()`` call, never
re-resolved for the connect (closes the DNS-rebinding TOCTOU — #240 gap 1). An
internal middle hop is blocked BEFORE it is ever fetched, not detected post-hoc
from a landed response (#240 gap 2).

Both the fetch seam (``..._ssrf.fetch``) and the resolver seam
(``..._ssrf._resolve``) are monkeypatched here, never the real network — same
convention as ``tests/utils/test_ssrf.py``.
"""

from urllib.parse import urlsplit

import pytest

from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.utils._ssrf import guarded_fetch

_FETCH = "polyfetch_scrape.utils._ssrf.fetch"
_RESOLVER = "polyfetch_scrape.utils._ssrf._resolve"


def _resp(url: str, *, redirect_to: str | None = None) -> Response:
    return Response(
        url=url,
        status=302 if redirect_to else 200,
        headers={},
        body=b"",
        content_type=None,
        backend="httpx",
        redirect_to=redirect_to,
    )


def test_guarded_fetch_pins_the_address_the_check_just_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A rebinding resolver: public on the first call, internal on every call
    # after. The fetch stub must receive the FIRST (public) answer as
    # pinned_ip, and the resolver must be asked only ONCE for this hop — the
    # address resolve_pinned just verified is threaded straight into fetch(),
    # never re-resolved for the connect.
    calls = {"n": 0}

    def _rebinding_resolver(_host: str) -> list[str]:
        calls["n"] += 1
        return ["93.184.216.34"] if calls["n"] == 1 else ["127.0.0.1"]

    monkeypatch.setattr(_RESOLVER, _rebinding_resolver)

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["pinned_ip"] = kwargs.get("pinned_ip")
        captured["pinned_host"] = kwargs.get("pinned_host")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch("https://public.test/", seed_is_internal=False)

    assert captured["pinned_ip"] == "93.184.216.34"
    assert captured["pinned_host"] == "public.test"
    assert calls["n"] == 1  # resolver queried once for this hop, never re-resolved


def test_guarded_fetch_blocks_before_fetching_a_redirect_into_an_internal_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {"public.test": ["93.184.216.34"], "evil.test": ["127.0.0.1"]}
    monkeypatch.setattr(_RESOLVER, lambda h: list(answers.get(h, ())))

    fetched: list[str] = []

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        fetched.append(url)
        if url == "https://public.test/a":
            return _resp(url, redirect_to="https://evil.test/b")
        raise AssertionError(f"must not be fetched: {url}")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(ValueError, match="SSRF"):
        guarded_fetch("https://public.test/a", seed_is_internal=False)

    assert fetched == ["https://public.test/a"]  # evil.test/b was never fetched


def test_guarded_fetch_follows_a_public_redirect_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: ["93.184.216.34"])

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        if url == "https://public.test/a":
            return _resp(url, redirect_to="https://public.test/b")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    resp = guarded_fetch("https://public.test/a", seed_is_internal=False)

    assert resp.url == "https://public.test/b"


def test_guarded_fetch_raises_fetcherror_past_max_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: ["93.184.216.34"])

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        # Every hop points at the next one — an 11-hop chain never terminates
        # on its own under max_redirects=10.
        n = int(url.rsplit("/", 1)[-1])
        return _resp(url, redirect_to=f"https://public.test/{n + 1}")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(FetchError, match="too many redirects"):
        guarded_fetch("https://public.test/0", seed_is_internal=False, max_redirects=10)


def test_guarded_fetch_internal_seed_skips_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    def _never(_host: str) -> list[str]:
        raise AssertionError("the resolver must not be reached")

    monkeypatch.setattr(_RESOLVER, _never)

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        assert kwargs.get("pinned_ip") is None
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch("http://169.254.169.254/", seed_is_internal=True)  # must not raise


# --------------------------------------------------------------------------- #
# Fail closed: an external seed with nothing to pin must never fetch unpinned
# --------------------------------------------------------------------------- #


def test_guarded_fetch_fails_closed_when_the_derived_host_is_unresolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Unpinned, the client would resolve the name again at connect time, with
    # nothing checking the address it got (the DNS-rebinding gap pinning closes).
    monkeypatch.setattr(_RESOLVER, lambda _h: [])  # unresolvable

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        raise AssertionError(f"must not fetch unpinned: {url}")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(FetchError, match=r"nope\.invalid"):
        guarded_fetch("https://nope.invalid/", seed_is_internal=False)


def test_guarded_fetch_fails_closed_for_a_hostless_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        raise AssertionError(f"must not fetch unpinned: {url}")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(FetchError):
        guarded_fetch("/relative/path", seed_is_internal=False)


def test_guarded_fetch_internal_seed_with_unresolvable_host_still_fetches_unpinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Fail-closed applies only to an external seed — an internal seed keeps
    # today's unpinned behaviour unchanged, even when the host can't resolve.
    def _never(_host: str) -> list[str]:
        raise AssertionError("the resolver must not be reached for an internal seed")

    monkeypatch.setattr(_RESOLVER, _never)

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["pinned_ip"] = kwargs.get("pinned_ip")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    resp = guarded_fetch("http://nope.invalid/", seed_is_internal=True)

    assert captured["pinned_ip"] is None
    assert resp.status == 200


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pass@public.test/",  # userinfo
        "http://public.test\\evil.test/",  # backslash
        "http://%70ublic.test/",  # percent-encoding
        "http://pub lic.test/",  # whitespace
        "http://public.test\x01/",  # control character
    ],
)
def test_guarded_fetch_rejects_unsafe_netloc_forms_before_any_fetch_or_resolve(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    # A userinfo, backslash, percent-encoding, whitespace, or control character in the
    # netloc is exactly the kind of form urlsplit and curl could parse differently —
    # refuse outright, before ever resolving or fetching, rather than relying on
    # urlsplit's own (possibly curl-incompatible) idea of what the host is (#240
    # follow-up).
    def _never_resolve(_h: str) -> list[str]:
        raise AssertionError("the resolver must not be reached for a rejected netloc")

    monkeypatch.setattr(_RESOLVER, _never_resolve)

    def _never_fetch(fetched_url: str, **_kwargs: object) -> Response:
        raise AssertionError(f"must not fetch a rejected netloc: {fetched_url!r}")

    monkeypatch.setattr(_FETCH, _never_fetch)

    with pytest.raises(FetchError):
        guarded_fetch(url, seed_is_internal=False)


def test_guarded_fetch_rejects_a_host_too_long_to_idna_encode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A label over 63 chars raises UnicodeError from the idna codec itself — must
    # refuse, not propagate the raw encoding error or fetch unpinned.
    def _never_resolve(_h: str) -> list[str]:
        raise AssertionError("the resolver must not be reached for an unencodable host")

    monkeypatch.setattr(_RESOLVER, _never_resolve)

    def _never_fetch(fetched_url: str, **_kwargs: object) -> Response:
        raise AssertionError(f"must not fetch an unencodable host: {fetched_url!r}")

    monkeypatch.setattr(_FETCH, _never_fetch)

    with pytest.raises(FetchError):
        guarded_fetch(f"https://{'a' * 64}.test/", seed_is_internal=False)


def test_guarded_fetch_rejects_an_ascii_host_that_is_not_hostname_shaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "exa_mple.test" IDNA-encodes to itself unchanged (already ASCII) but an
    # underscore is not a valid hostname character — must still be refused.
    def _never_resolve(_h: str) -> list[str]:
        raise AssertionError("the resolver must not be reached for a non-hostname host")

    monkeypatch.setattr(_RESOLVER, _never_resolve)

    def _never_fetch(fetched_url: str, **_kwargs: object) -> Response:
        raise AssertionError(f"must not fetch a non-hostname host: {fetched_url!r}")

    monkeypatch.setattr(_FETCH, _never_fetch)

    with pytest.raises(FetchError):
        guarded_fetch("https://exa_mple.test/", seed_is_internal=False)


def test_guarded_fetch_rewrites_a_unicode_host_to_ascii_and_pins_that_exact_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Python's stdlib "idna" codec (IDNA2003) is the SAME conversion socket.getaddrinfo
    # uses internally — rewriting the URL's host to that exact ASCII/punycode form,
    # once, before resolving AND before fetching, means the host resolve_pinned
    # resolves, the host in the URL fetch() receives, and the host used for the
    # curl_cffi RESOLVE key are all the identical string. (#240 follow-up: relying on
    # two independent IDNA conversions — Python's IDNA2003 here, libcurl's own
    # IDNA2008 — to agree let a mismatch fall through to curl's own unchecked DNS.)
    unicode_host = "тест.test"
    ascii_host = unicode_host.encode("idna").decode("ascii")
    monkeypatch.setattr(_RESOLVER, lambda h: ["93.184.216.34"] if h == ascii_host else [])

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["url_host"] = urlsplit(url).hostname
        captured["pinned_host"] = kwargs.get("pinned_host")
        captured["pinned_ip"] = kwargs.get("pinned_ip")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch(f"https://{unicode_host}/x", seed_is_internal=False)

    assert captured["url_host"] == ascii_host
    assert captured["pinned_host"] == ascii_host
    assert captured["pinned_ip"] == "93.184.216.34"


def test_guarded_fetch_lowercases_a_mixed_case_ascii_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Regression guard, not a reproduction of a live bug: urlsplit().hostname already
    # lowercases (verified empirically against this Python's urllib.parse), so this
    # passes even without _ascii_pin_url's explicit `.lower()`. But str.encode("idna")
    # preserves the case of ASCII input — if a caller or a future urlsplit change ever
    # let a mixed-case host through unlowered, the RESOLVE key built from it would
    # silently diverge from the host used for the URL and pinned_host. The explicit
    # `.lower()` in _ascii_pin_url (#295 round 4) is defensive hardening against that,
    # not a fix for a reachable mismatch in the current code.
    monkeypatch.setattr(_RESOLVER, lambda _h: ["93.184.216.34"])

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["url_host"] = urlsplit(url).hostname
        captured["pinned_host"] = kwargs.get("pinned_host")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch("https://PuBLiC.TesT/x", seed_is_internal=False)

    assert captured["url_host"] == "public.test"
    assert captured["pinned_host"] == "public.test"


def test_guarded_fetch_pins_a_host_with_an_explicit_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: ["93.184.216.34"])

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["url"] = url
        captured["pinned_host"] = kwargs.get("pinned_host")
        captured["pinned_ip"] = kwargs.get("pinned_ip")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch("https://public.test:8443/x", seed_is_internal=False)

    assert captured["url"] == "https://public.test:8443/x"
    assert captured["pinned_host"] == "public.test"
    assert captured["pinned_ip"] == "93.184.216.34"


def test_guarded_fetch_pins_an_ipv6_literal_host(monkeypatch: pytest.MonkeyPatch) -> None:
    ipv6 = "2606:2800:220:1:248:1893:25c8:1946"

    def _never_resolve(_h: str) -> list[str]:
        raise AssertionError("a literal IP must not reach the resolver")

    monkeypatch.setattr(_RESOLVER, _never_resolve)

    captured: dict[str, object] = {}

    def _fetch_stub(url: str, **kwargs: object) -> Response:
        captured["url"] = url
        captured["pinned_host"] = kwargs.get("pinned_host")
        captured["pinned_ip"] = kwargs.get("pinned_ip")
        return _resp(url)

    monkeypatch.setattr(_FETCH, _fetch_stub)

    guarded_fetch(f"https://[{ipv6}]/x", seed_is_internal=False)

    assert captured["url"] == f"https://[{ipv6}]/x"
    assert captured["pinned_host"] == ipv6
    assert captured["pinned_ip"] == ipv6


# --------------------------------------------------------------------------- #
# Defence in depth: check_redirect still re-checks the landed response
# --------------------------------------------------------------------------- #


def test_guarded_fetch_defense_in_depth_catches_a_landed_url_without_redirect_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A backend quirk: Response.url differs from the requested URL and points
    # internal, but redirect_to is unset, so the hop loop itself would not
    # follow/re-check it — check_redirect (kept as defence in depth) must.
    answers = {"public.test": ["93.184.216.34"], "evil.test": ["127.0.0.1"]}
    monkeypatch.setattr(_RESOLVER, lambda h: list(answers.get(h, ())))

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        return _resp("http://evil.test/landed")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(ValueError, match="SSRF"):
        guarded_fetch("https://public.test/a", seed_is_internal=False)


# #483: a URL that won't parse is refused as a FetchError before any fetch (fail closed),
# so callers that treat a FetchError as "absent" skip it instead of aborting the run.


@pytest.mark.parametrize("seed_is_internal", [False, True])
def test_guarded_fetch_refuses_an_unparseable_redirect_location(
    monkeypatch: pytest.MonkeyPatch, seed_is_internal: bool
) -> None:
    fetched: list[str] = []

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        fetched.append(url)
        return _resp(url, redirect_to="http://[oops/next")

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(FetchError, match="unparseable redirect"):
        guarded_fetch("https://public.test/a", seed_is_internal=seed_is_internal)
    assert fetched == ["https://public.test/a"]


@pytest.mark.parametrize("url", ["http://[oops/", "https://public.test:99999/"])
def test_guarded_fetch_refuses_an_unparseable_url_before_any_fetch(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    def _never(*_a: object, **_k: object) -> Response:
        raise AssertionError("must not fetch")

    monkeypatch.setattr(_FETCH, _never)

    with pytest.raises(FetchError, match="unparseable URL"):
        guarded_fetch(url, seed_is_internal=False)


@pytest.mark.parametrize("status", [301, 308])
@pytest.mark.parametrize("seed_is_internal", [False, True])
def test_guarded_fetch_refuses_an_unparseable_permanent_redirect(
    monkeypatch: pytest.MonkeyPatch, status: int, seed_is_internal: bool
) -> None:
    # A 301/308 carries the same raw Location in permanent_redirect_to, which
    # check_redirect resolves first: it must refuse it as a FetchError too (#483).
    fetched: list[str] = []
    bad = "http://[oops/next"

    def _fetch_stub(url: str, **_kwargs: object) -> Response:
        fetched.append(url)
        return Response(
            url=url,
            status=status,
            headers={},
            body=b"",
            content_type=None,
            backend="httpx",
            redirect_to=bad,
            permanent_redirect_to=bad,
        )

    monkeypatch.setattr(_FETCH, _fetch_stub)

    with pytest.raises(FetchError, match="unparseable redirect"):
        guarded_fetch("https://public.test/a", seed_is_internal=seed_is_internal)
    assert fetched == ["https://public.test/a"]
