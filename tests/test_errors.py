import time

import pytest

from polyfetch_scrape._backends import (
    bounded_diagnostics,
    has_challenge_header,
    is_streamed_challenge,
    is_suspected_soft_block,
    raise_for_terminal_status,
)
from polyfetch_scrape.errors import AuthRequired, FetchError, GoneError, LegalBlock
from tests._challenge_pages import MARKERS


@pytest.mark.parametrize(
    ("status", "exc_type"),
    [
        (401, AuthRequired),
        (407, AuthRequired),
        (404, GoneError),
        (410, GoneError),
        (451, LegalBlock),
    ],
)
def test_raise_for_terminal_status_raises_mapped_type(
    status: int, exc_type: type[FetchError]
) -> None:
    with pytest.raises(exc_type):
        raise_for_terminal_status(status, "https://example.com")


@pytest.mark.parametrize("status", [200, 204, 301, 304, 403, 429, 500, 503])
def test_raise_for_terminal_status_passes_non_terminal(status: int) -> None:
    # Non-terminal statuses are handled elsewhere (retry / fingerprint / return) — no raise here.
    raise_for_terminal_status(status, "https://example.com")


@pytest.mark.parametrize("exc_type", [AuthRequired, GoneError, LegalBlock])
def test_terminal_errors_are_fetcherror_subclasses(exc_type: type[FetchError]) -> None:
    assert issubclass(exc_type, FetchError)


def test_fetcherror_diagnostics_default_to_none() -> None:
    exc = FetchError("plain failure")
    assert exc.status is None
    assert exc.headers is None
    assert exc.body_excerpt is None


def test_fetcherror_carries_bounded_diagnostics_when_provided() -> None:
    exc = FetchError(
        "blocked",
        status=403,
        headers={"content-type": "text/html"},
        body_excerpt="<html>challenge</html>",
    )
    assert exc.status == 403
    assert exc.headers == {"content-type": "text/html"}
    assert exc.body_excerpt == "<html>challenge</html>"


def test_bounded_diagnostics_redacts_set_cookie_case_insensitively() -> None:
    headers, _ = bounded_diagnostics(
        {"Content-Type": "text/html", "Set-Cookie": "sid=abc123; HttpOnly"}, b"<html></html>"
    )
    assert headers == {"Content-Type": "text/html"}


def test_bounded_diagnostics_truncates_ascii_body_to_2kb() -> None:
    body = ("x" * 3000).encode("ascii")

    _, excerpt = bounded_diagnostics({}, body)

    assert excerpt is not None
    assert len(excerpt) == 2048
    assert excerpt == "x" * 2048


def test_bounded_diagnostics_decodes_invalid_utf8_lossily_without_raising() -> None:
    body = b"\xff\xfeinvalid-utf8-then-text"

    _, excerpt = bounded_diagnostics({}, body)

    assert excerpt is not None
    assert "invalid-utf8-then-text" in excerpt


def test_bounded_diagnostics_none_headers_and_empty_body_stay_none() -> None:
    headers, excerpt = bounded_diagnostics(None, b"")
    assert headers is None
    assert excerpt is None


def test_bounded_diagnostics_preserves_empty_headers_dict() -> None:
    headers, _ = bounded_diagnostics({}, None)
    assert headers == {}


@pytest.mark.parametrize(
    ("method", "status", "body", "content_type"),
    [
        ("GET", 200, b"", None),
        ("GET", 200, b"", "text/html"),
        ("GET", 200, b"", "text/html; charset=utf-8"),
        ("GET", 200, b"", "TEXT/HTML"),
        ("get", 200, b"", None),  # method matched case-insensitively
        ("GET", 299, b"", None),  # top of the 2xx range
    ],
)
def test_is_suspected_soft_block_matches(
    method: str, status: int, body: bytes, content_type: str | None
) -> None:
    assert is_suspected_soft_block(method, status, body, content_type) is True


@pytest.mark.parametrize(
    ("method", "status", "body", "content_type"),
    [
        ("HEAD", 200, b"", None),  # not GET
        ("POST", 200, b"", None),  # not GET
        ("GET", 204, b"", None),  # legitimately empty — exempt
        ("GET", 304, b"", None),  # not 2xx
        ("GET", 301, b"", "text/html"),  # not 2xx
        ("GET", 200, b"non-empty", None),  # body present
        ("GET", 200, b"", "application/json"),  # non-HTML content type
        ("GET", 200, b"", "text/plain"),  # non-HTML content type
    ],
)
def test_is_suspected_soft_block_does_not_match(
    method: str, status: int, body: bytes, content_type: str | None
) -> None:
    assert is_suspected_soft_block(method, status, body, content_type) is False


# --- #354 challenge pages: structural markers on a small 2xx HTML GET --------------------

_HTML = "text/html; charset=utf-8"


@pytest.mark.parametrize("name", sorted(MARKERS))
def test_challenge_marker_is_a_suspected_soft_block(name: str) -> None:
    status, body, headers = MARKERS[name]
    assert is_suspected_soft_block("GET", status, body, _HTML, headers) is True


def test_challenge_header_name_is_case_insensitive_and_value_exact() -> None:
    assert has_challenge_header({"X-Amzn-Waf-Action": "challenge"}) is True
    assert has_challenge_header({"x-amzn-waf-action": "CHALLENGE"}) is True
    assert has_challenge_header({"x-amzn-waf-action": "captcha"}) is False
    assert has_challenge_header({}) is False
    assert has_challenge_header(None) is False


def test_aws_container_needs_both_the_element_and_the_challenge_script() -> None:
    only_container = b'<div id="challenge-container"></div>'
    only_script = b'<script src="/x/challenge.js"></script>'
    assert is_suspected_soft_block("GET", 202, only_container, _HTML, {}) is False
    assert is_suspected_soft_block("GET", 202, only_script, _HTML, {}) is False


_BIG = b"<!-- " + b"x" * (32 * 1024) + b" -->"


@pytest.mark.parametrize(
    ("method", "status", "body", "content_type", "headers"),
    [
        # a normal page that merely says "captcha": no word list
        ("GET", 200, b"<html><p>Solve the captcha to continue</p></html>", _HTML, {}),
        # an SPA shell
        ("GET", 200, b'<div id="root"></div><script src="/app.js"></script>', _HTML, {}),
        # marker inside a body over 32 KiB
        ("GET", 200, MARKERS["imperva"][1] + _BIG, _HTML, {}),
        ("GET", 202, MARKERS["aws_container"][1] + _BIG, _HTML, {}),
        # JSON 202 (header marker or not)
        ("GET", 202, b'{"a": 1}', "application/json", {}),
        ("GET", 202, b"", "application/json", {"x-amzn-waf-action": "challenge"}),
        # HEAD, 204, 403 with a marker
        ("HEAD", 200, MARKERS["imperva"][1], _HTML, {}),
        ("GET", 204, MARKERS["imperva"][1], _HTML, {}),
        ("GET", 403, MARKERS["imperva"][1], _HTML, {}),
        ("GET", 200, b"<p>fine</p>", _HTML, {"x-amzn-waf-action": "captcha"}),
    ],
)
def test_challenge_guard_and_negatives_do_not_match(
    method: str, status: int, body: bytes, content_type: str, headers: dict[str, str]
) -> None:
    assert is_suspected_soft_block(method, status, body, content_type, headers) is False


def test_challenge_marker_with_missing_content_type_still_matches() -> None:
    assert is_suspected_soft_block("GET", 200, MARKERS["imperva"][1], None, {}) is True


def test_challenge_header_on_a_200_html_get_matches() -> None:
    headers = {"x-amzn-waf-action": "challenge"}
    assert is_suspected_soft_block("GET", 200, b"<html></html>", _HTML, headers) is True


def test_aws_container_rule_needs_a_202() -> None:
    assert is_suspected_soft_block("GET", 200, MARKERS["aws_container"][1], _HTML, {}) is False


@pytest.mark.parametrize(
    "body",
    [
        # unquoted attribute values
        b"<html><form method=get action=/errors/validateCaptcha></form></html>",
        b"<div id=challenge-container></div><script src=/x/challenge.js></script>",
        b"<iframe id=sec-cpt-if src=/x></iframe>",
        # single quotes, attribute order, query on the form action
        b"<form action='/a/validateCaptcha?r=1' method='get'></form>",
    ],
)
def test_challenge_markers_match_unquoted_and_reordered_attributes(body: bytes) -> None:
    assert is_suspected_soft_block("GET", 202, body, _HTML, {}) is True


@pytest.mark.parametrize(
    "body",
    [
        # the marker id is only a prefix of the real id
        b'<div id="interstitial-inprogress-banner"></div>',
        # a data-* attribute, not the id / action / src itself
        b'<iframe data-id="sec-cpt-if"></iframe>',
        b'<form data-action="/x/validateCaptcha"></form>',
        b'<div id="challenge-container"></div><script data-src="/x/challenge.js"></script>',
        # the marker quoted in page text, outside any tag
        b'<p>Embed it with id="sec-cpt-if" in your page.</p>',
        # the action path does not end in /validateCaptcha
        b'<form action="/validateCaptchaHelp"></form>',
    ],
)
def test_challenge_markers_do_not_match_lookalikes(body: bytes) -> None:
    assert is_suspected_soft_block("GET", 202, body, _HTML, {}) is False


@pytest.mark.parametrize(
    "body",
    [
        b"<form " * 5000,
        b"<script " * 4000,
        b"<meta " * 5000,
        b"<a " * 10000,
    ],
)
def test_challenge_markers_stay_fast_on_a_hostile_32k_body(body: bytes) -> None:
    start = time.perf_counter()
    assert is_suspected_soft_block("GET", 202, body[: 32 * 1024], _HTML, {}) is False
    assert time.perf_counter() - start < 0.25


_AWS = {"x-amzn-waf-action": "challenge"}


@pytest.mark.parametrize(
    ("method", "status", "content_type", "headers", "expected"),
    [
        ("GET", 202, _HTML, _AWS, True),
        ("GET", 200, None, _AWS, True),
        # same guard as the buffered check
        ("HEAD", 200, _HTML, _AWS, False),
        ("GET", 204, _HTML, _AWS, False),
        ("GET", 202, "application/json", _AWS, False),
        ("GET", 403, _HTML, _AWS, False),
        ("GET", 202, _HTML, {}, False),
    ],
)
def test_is_streamed_challenge_applies_the_soft_block_guard(
    method: str, status: int, content_type: str | None, headers: dict[str, str], expected: bool
) -> None:
    assert is_streamed_challenge(method, status, content_type, headers) is expected
