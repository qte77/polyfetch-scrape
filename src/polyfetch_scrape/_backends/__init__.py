"""Internal HTTP backends.

Each backend exposes an ``attempt(...)`` callable that returns a Response on
success, raises FingerprintBlock when it suspects TLS / anti-bot is the cause
of failure — a 403, a TLS handshake error (not a rejected certificate, #393, nor a
server that doesn't speak TLS, #399), or a suspected soft block (#237, #354: an
empty 2xx body or a small challenge page, see
``is_suspected_soft_block``) — so the next backend should be tried, raises a typed
terminal error (AuthRequired / GoneError / LegalBlock) on a non-retryable terminal
status, or raises FetchError for any other terminal failure after exhausting retries.
"""

import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urljoin

from polyfetch_scrape.errors import AuthRequired, FetchError, GoneError, LegalBlock


class FingerprintBlock(FetchError):  # noqa: N818 — control-flow sentinel, never surfaced to callers
    """Signal to the orchestrator that the next backend should be tried."""


Browser = Literal["chrome", "firefox"]

# Statuses every tier reads as a fingerprint block; 429 is not one, it retries.
FINGERPRINT_STATUSES: frozenset[int] = frozenset({403})


def header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Case-insensitive lookup — ``headers`` may preserve the caller's own key casing."""
    if headers is None:
        return None
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


# #399: OpenSSL (httpx, "[SSL: WRONG_VERSION_NUMBER]") and BoringSSL (curl_cffi, curl error 35
# "...:WRONG_VERSION_NUMBER") both name it so.
NOT_TLS_ANSWER = (
    "the server did not answer with TLS (WRONG_VERSION_NUMBER: plain HTTP on an https:// URL, "
    "or a cleartext proxy?)"
)


# #411: the server sends the same bytes on every try and to every tier, so a body that
# doesn't decode ends as a plain FetchError at once (httpx DecodingError, curl error 61).
BAD_CONTENT_ENCODING = "the response body does not decode as its Content-Encoding header says"


def is_not_tls_answer(exc: BaseException) -> bool:
    """The TLS handshake read a reply that isn't TLS, usually plain HTTP on the port (#399).

    Every tier gets the same reply, and a retry does too, so it ends as a plain ``FetchError``
    on the tier where it happens, never a ``FingerprintBlock``.
    """
    return "wrong_version_number" in str(exc).lower()


# RFC 9110 §15.4.2 (301) / RFC 7538 (308): permanent moves — callers should adopt the
# new URL. Temporary redirects (302/303/307) are intentionally excluded.
_PERMANENT_REDIRECT_STATUSES: frozenset[int] = frozenset({301, 308})


def permanent_redirect_target(status: int, headers: Mapping[str, str], base_url: str) -> str | None:
    """Return the absolute ``Location`` target for a permanent redirect (301/308), else None."""
    if status not in _PERMANENT_REDIRECT_STATUSES:
        return None
    return redirect_target(status, headers, base_url)


# RFC 9110 §15.4: the statuses whose Location is a redirect. 300 (a choice) and 304 (a cache
# answer) are 3xx too, but their Location is not a redirect.
REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


def redirect_target(status: int, headers: Mapping[str, str], base_url: str) -> str | None:
    """Return the ``Location`` target for a redirect status, else None (#260).

    A relative ``Location`` is resolved against ``base_url``, the URL that answered (#354).
    One that can't be resolved (a broken IPv6 host) comes back as sent, unresolved.
    """
    if status not in REDIRECT_STATUSES:
        return None
    for key, value in headers.items():
        if key.lower() == "location":
            try:
                return urljoin(base_url, value)
            except ValueError:
                return value
    return None


# RFC 9110 / RFC 7725 terminal statuses: never retried, never escalated. Raised
# in every backend so callers get the same typed error regardless of serving tier.
_TERMINAL: dict[int, type[FetchError]] = {
    401: AuthRequired,
    407: AuthRequired,
    404: GoneError,
    410: GoneError,
    451: LegalBlock,
}


def raise_for_terminal_status(status: int, url: str) -> None:
    """Raise the mapped terminal error for a status that must not be retried or escalated."""
    exc_type = _TERMINAL.get(status)
    if exc_type is not None:
        raise exc_type(f"terminal HTTP {status}: {url}", status=status)


def is_success_status(status: int) -> bool:
    """True for a 2xx/3xx final status — the only ones returned as a ``Response`` (#254)."""
    return 200 <= status < 400


def unsuccessful_status_error(
    status: int, url: str, headers: Mapping[str, str] | None, body: bytes | None
) -> FetchError:
    """A terminal ``FetchError`` for a final status outside 2xx/3xx that has no typed error.

    Covers e.g. 400/405/418 and non-standard codes like LinkedIn's ``999`` login wall: the
    page served instead of the content is easy to mistake for content (#254). Carries the
    same bounded diagnostics as a block, so the reason stays inspectable.
    """
    resp_headers, body_excerpt = bounded_diagnostics(headers, body)
    return FetchError(
        f"HTTP {status} is not a success status: {url}",
        status=status,
        headers=resp_headers,
        body_excerpt=body_excerpt,
    )


# Diagnostics attached to the final tier's blocked/exhausted response (#209) so a caller
# can tell a pure TLS/fingerprint block from a session/behavioral one without dropping to
# render_session and hand-rolling event listeners. Bounded: the body excerpt is capped, and
# Set-Cookie (a *response* header that can carry a session token) is always dropped. Never
# includes request headers/cookies — only what the blocked server sent back.
_MAX_BODY_EXCERPT_BYTES = 2048
_REDACTED_RESPONSE_HEADERS = frozenset({"set-cookie"})


def bounded_diagnostics(
    headers: Mapping[str, str] | None, body: bytes | None
) -> tuple[dict[str, str] | None, str | None]:
    """Bound a blocked/exhausted response's headers + body for exception diagnostics.

    ``headers`` is copied with ``Set-Cookie`` dropped (case-insensitively); ``None`` in stays
    ``None`` out (no response was captured, e.g. a transport-level error). ``body`` is
    truncated to ``_MAX_BODY_EXCERPT_BYTES`` and decoded as UTF-8 with a lossy fallback
    (``errors="replace"``) so a binary or non-UTF-8 blocked body never raises here.
    """
    safe_headers = (
        None
        if headers is None
        else {k: v for k, v in headers.items() if k.lower() not in _REDACTED_RESPONSE_HEADERS}
    )
    excerpt = None if not body else body[:_MAX_BODY_EXCERPT_BYTES].decode("utf-8", errors="replace")
    return safe_headers, excerpt


# A GET + 2xx + HTML-or-missing Content-Type is a suspected soft block (#237, #354) when the
# body is empty or is a small challenge page: anti-bot layers answer with an "success" that is
# not the content instead of an explicit 403. A challenge page is recognised by structure only
# (an AWS WAF response header, element ids, a meta-refresh query key, a form action path),
# never by words in the text. Deliberately narrow (YAGNI): 204 (legitimately empty), HEAD/other
# methods, non-2xx, a non-HTML content type (application/json, text/plain, ...) and a body over
# ``_CHALLENGE_MAX_BYTES`` never match. Markers are matched inside a tag only, on the
# attribute itself (``data-id`` / ``data-action`` / ``data-src`` don't count), quoted or not.
# An in-tag scan stops at the next ``<`` (and after 1024 characters), so scans from successive
# tags never overlap and a hostile 32 KiB body (``"<form " * n``) stays linear, not quadratic.
_HTML_MEDIA_TYPE = "text/html"
_CHALLENGE_MAX_BYTES = 32 * 1024
_CHALLENGE_HEADER = "x-amzn-waf-action"  # AWS WAF Challenge action: this header = "challenge"
_CHALLENGE_HEADER_VALUE = "challenge"

_IN_TAG = r"[^<>]{0,1024}"  # the rest of the tag before the attribute, bounded
_VALUE_END = r"""(?=["'\s>?#])"""  # the attribute value (or its path) ends here

_CHALLENGE_BODY_MARKERS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # Akamai Bot Manager: meta refresh whose target carries a ``bm-verify`` query key
        rf"""<meta\b(?={_IN_TAG}\shttp-equiv\s*=\s*["']?refresh){_IN_TAG}[?&;]bm-verify=""",
        # Akamai sec-cpt, Imperva: a known element id
        rf"""<\w{_IN_TAG}\sid\s*=\s*["']?(?:sec-cpt-if|interstitial-inprogress){_VALUE_END}""",
        # captcha form: the form action path ends in /validateCaptcha
        rf"""<form\b{_IN_TAG}\saction\s*=\s*["']?[^"'\s>?#]*/validateCaptcha{_VALUE_END}""",
    )
)
# AWS WAF challenge served without its response header: 202 + container id + challenge.js
_AWS_CONTAINER = re.compile(
    rf"""<\w{_IN_TAG}\sid\s*=\s*["']?challenge-container{_VALUE_END}""", re.IGNORECASE
)
_AWS_SCRIPT = re.compile(
    rf"""<script\b{_IN_TAG}\ssrc\s*=\s*["']?[^"'\s>?#]*/challenge\.js{_VALUE_END}""",
    re.IGNORECASE,
)


def has_challenge_header(headers: Mapping[str, str] | None) -> bool:
    """True when the response carries the AWS WAF Challenge action header (case-insensitive)."""
    if not headers:
        return False
    return any(
        name.lower() == _CHALLENGE_HEADER and value.strip().lower() == _CHALLENGE_HEADER_VALUE
        for name, value in headers.items()
    )


def has_challenge_body(status: int, body: bytes) -> bool:
    text = body.decode("utf-8", errors="replace")
    if any(marker.search(text) for marker in _CHALLENGE_BODY_MARKERS):
        return True
    return status == 202 and bool(_AWS_CONTAINER.search(text) and _AWS_SCRIPT.search(text))


def _passes_soft_block_guard(method: str, status: int, content_type: str | None) -> bool:
    """GET + 2xx (not 204) + HTML-or-absent Content-Type: the only responses ever checked."""
    if method.upper() != "GET":
        return False
    if status == 204 or not (200 <= status < 300):
        return False
    if content_type is None:
        return True
    return content_type.split(";", 1)[0].strip().lower() == _HTML_MEDIA_TYPE


def is_streamed_challenge(
    method: str, status: int, content_type: str | None, headers: Mapping[str, str] | None
) -> bool:
    """The ``stream_to`` form of the challenge check, run before the body is saved.

    A streamed body is never inspected, so only the AWS WAF challenge header can match, under
    the same guard as :func:`is_suspected_soft_block`; the 32 KiB cap can't apply (the size
    is unknown until saved).
    """
    return _passes_soft_block_guard(method, status, content_type) and has_challenge_header(headers)


def is_suspected_soft_block(
    method: str,
    status: int,
    body: bytes,
    content_type: str | None,
    headers: Mapping[str, str] | None = None,
) -> bool:
    """True for a GET + 2xx (not 204) + HTML-or-absent Content-Type that is empty or a challenge.

    A challenge page is a body of at most 32 KiB holding a structural marker, or a response
    carrying the AWS WAF challenge header (#354). Over 32 KiB nothing matches, header included.
    """
    if not _passes_soft_block_guard(method, status, content_type):
        return False
    if not body:
        return True
    if len(body) > _CHALLENGE_MAX_BYTES:
        return False
    return has_challenge_header(headers) or has_challenge_body(status, body)
