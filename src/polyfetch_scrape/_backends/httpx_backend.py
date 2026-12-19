import ssl
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit, urlunsplit

import httpx

from polyfetch_scrape._backends import (
    BAD_CONTENT_ENCODING,
    NOT_TLS_ANSWER,
    FingerprintBlock,
    bounded_diagnostics,
    is_not_tls_answer,
    is_streamed_challenge,
    is_success_status,
    is_suspected_soft_block,
    permanent_redirect_target,
    raise_for_terminal_status,
    redirect_target,
    unsuccessful_status_error,
)
from polyfetch_scrape._backends._proxy import ProxyConfig
from polyfetch_scrape._backends._stream import (
    deadline_for,
    end_at_decode_error,
    read_capped,
    read_excerpt,
    save_streamed_body,
    within_deadline,
)
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy, next_delay, parse_retry_after, should_retry
from polyfetch_scrape.utils.http_ua import STABLE_USER_AGENT

_FINGERPRINT_STATUSES: frozenset[int] = frozenset({403})


def _is_cert_verify_error(exc: BaseException) -> bool:
    """True when the client rejected the server's certificate (self-signed, expired, wrong host).

    httpx wraps the ``ssl`` error, so walk the chain (bounded) and fall back to OpenSSL's text.
    """
    cur: BaseException | None = exc
    for _ in range(8):
        if cur is None:
            break
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
        cur = cur.__cause__ or cur.__context__
    msg = str(exc).lower()
    return "certificate_verify_failed" in msg or "certificate verify failed" in msg


def _is_tls_error(exc: Exception) -> bool:
    """A TLS handshake failure that a browser-like fingerprint (curl_cffi) may get past.

    ``_final_transport_failure`` is checked first, in ``attempt``'s retry loop and in
    ``_raise_failure``: a rejected certificate (#393) and a server that doesn't speak TLS (#399)
    give the same answer on a retry and on every tier, so they end as a plain ``FetchError``
    without retry or escalation, as on the curl_cffi tier.
    """
    msg = str(exc).lower()
    return "ssl" in msg or "tls" in msg or "certificate" in msg


@dataclass(frozen=True, slots=True)
class _Attempt:
    response: Response | None
    retry_status: int | None
    transport_error: Exception | None
    retry_after: float | None = None
    headers: dict[str, str] | None = None
    body_excerpt: str | None = None
    soft_block: bool = False


def attempt(
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    policy: RetryPolicy,
    *,
    json: Any | None = None,
    content: bytes | None = None,
    pinned_ip: str | None = None,
    pinned_host: str | None = None,
    stream_to: Path | None = None,
    max_bytes: int = 0,
    proxy: ProxyConfig | None = None,
) -> Response:
    last = _Attempt(None, None, None)
    # httpx's timeout is per operation (connect, each read); the whole attempt is
    # bounded in _attempt_once (#394). 0 means no limit, as on curl_cffi: httpx would
    # make the socket non-blocking and fail the connect at once.
    client_kwargs: dict[str, Any] = {"timeout": timeout or None}
    if pinned_ip is not None:
        # A pin that still honours a configured proxy is no pin at all — the
        # connection would go to the proxy, not the verified address. This also
        # drops the SSL_CERT_FILE/SSL_CERT_DIR overrides for the pinned hop (httpx's
        # trust_env gates those as well as env proxies) — a custom CA bundle won't
        # apply to a pinned HTTPS request; verification itself stays on with the
        # default certifi store. See the equivalent decision for curl in
        # curl_backend._session_kwargs.
        client_kwargs["trust_env"] = False
    if proxy is not None:  # an explicit proxy also ignores HTTP(S)_PROXY / NO_PROXY
        client_kwargs["proxy"] = httpx.Proxy(proxy.server, auth=proxy.auth)

    with httpx.Client(**client_kwargs) as client:
        for attempt_idx in range(policy.max_attempts):
            last = _attempt_once(
                client,
                method,
                url,
                headers,
                policy,
                json,
                content,
                pinned_ip,
                pinned_host,
                stream_to,
                max_bytes,
                timeout,
            )
            if last.response is not None:
                return last.response
            if last.soft_block or _final_transport_failure(last):
                break  # deterministic, not transient — a retry gets the same answer
            if attempt_idx + 1 < policy.max_attempts:
                time.sleep(next_delay(last.retry_after, policy, attempt_idx))

    _raise_failure(last, url, policy)


def _final_transport_failure(last: _Attempt) -> str | None:
    """Why no retry or other tier can help this transport error, or None if one might."""
    exc = last.transport_error
    if exc is None:
        return None
    if _is_cert_verify_error(exc):
        return "server certificate verification failed"  # #393
    if is_not_tls_answer(exc):
        return NOT_TLS_ANSWER  # #399
    if isinstance(exc, httpx.DecodingError):
        return BAD_CONTENT_ENCODING  # #411
    return None


def _raise_failure(last: _Attempt, url: str, policy: RetryPolicy) -> NoReturn:
    """Raise the error for an attempt loop that ended without a response."""
    diag: dict[str, Any] = {
        "status": last.retry_status,
        "headers": last.headers,
        "body_excerpt": last.body_excerpt,
    }
    if last.soft_block:
        msg = f"httpx fetch: suspected soft block (empty 2xx body or challenge page): {url}"
        raise FingerprintBlock(msg, **diag)

    detail = (
        f"status={last.retry_status}"
        if last.retry_status is not None
        else f"transport={last.transport_error!r}"
    )
    final = _final_transport_failure(last)
    if final is not None:
        msg = f"httpx fetch: {final} ({detail}): {url}"
        raise FetchError(msg, **diag) from last.transport_error

    msg = f"httpx fetch failed after {policy.max_attempts} attempts ({detail}): {url}"
    if last.retry_status in _FINGERPRINT_STATUSES or (
        last.transport_error is not None and _is_tls_error(last.transport_error)
    ):
        raise FingerprintBlock(msg, **diag) from last.transport_error
    raise FetchError(msg, **diag) from last.transport_error


def _attempt_once(
    client: httpx.Client,
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    policy: RetryPolicy,
    json: Any | None = None,
    content: bytes | None = None,
    pinned_ip: str | None = None,
    pinned_host: str | None = None,
    stream_to: Path | None = None,
    max_bytes: int = 0,
    timeout: float = 0,
) -> _Attempt:
    deadline = deadline_for(timeout)
    request_headers = _with_default_headers(headers)
    connect_url, request_headers, extensions = _pinned_connect(
        url, pinned_ip, pinned_host, request_headers
    )
    try:
        # Always streamed: the body is read here, chunk by chunk, so a buffered read
        # can stop at max_bytes (#395) and an error body at the diagnostics cap.
        request = client.build_request(
            method,
            connect_url,
            headers=request_headers,
            json=json,
            content=content,
            extensions=extensions,
        )
        http_resp = client.send(request, stream=True)
    except httpx.TransportError as exc:
        return _Attempt(None, None, exc)
    except httpx.InvalidURL as exc:
        # httpx builds the next request from a 3xx Location even when not following, so a
        # Location it can't parse (``javascript:...``) fails the send itself: the 3xx can't
        # be returned. Every retry would get the same answer, so it ends at once.
        msg = f"httpx could not parse a URL (the request's or a redirect Location): {exc}: {url}"
        raise FetchError(msg) from exc

    try:
        requested_url = url if pinned_ip is not None else None
        return _settle(
            http_resp,
            method,
            url,
            policy,
            request_headers,
            requested_url,
            stream_to,
            max_bytes,
            within_deadline(http_resp.iter_bytes(), deadline, timeout),
        )
    # mid-body, past the deadline, or a body that doesn't decode (#411)
    except (httpx.TransportError, httpx.DecodingError, TimeoutError) as exc:
        return _Attempt(None, None, exc)
    finally:
        http_resp.close()


def _is_decode_error(exc: Exception) -> bool:
    return isinstance(exc, httpx.DecodingError)


def _settle(
    http_resp: httpx.Response,
    method: str,
    url: str,
    policy: RetryPolicy,
    request_headers: Mapping[str, str],
    requested_url: str | None,
    stream_to: Path | None,
    max_bytes: int,
    chunks: Iterator[bytes],
) -> _Attempt:
    """Classify a received response. Only a 2xx body is ever read in full: into
    ``stream_to``, or into memory up to ``max_bytes``; error bodies are read up to the
    diagnostics cap."""
    status = http_resp.status_code
    if not 200 <= status < 300:
        chunks = end_at_decode_error(chunks, _is_decode_error)  # #417
    if should_retry(status, policy) or status in _FINGERPRINT_STATUSES:
        retry_after = parse_retry_after(http_resp.headers.get("retry-after"))
        resp_headers, body_excerpt = bounded_diagnostics(
            dict(http_resp.headers), read_excerpt(chunks)
        )
        return _Attempt(None, status, None, retry_after, resp_headers, body_excerpt)

    raise_for_terminal_status(status, url)
    if not is_success_status(status):
        raise unsuccessful_status_error(status, url, dict(http_resp.headers), read_excerpt(chunks))
    user_agent = _header_value(request_headers, "user-agent")
    if stream_to is not None:
        return _settle_streamed(
            http_resp, method, url, requested_url, user_agent, stream_to, chunks
        )
    body = read_capped(chunks, max_bytes, url)
    resp = _to_response(http_resp, requested_url, user_agent, body)
    if is_suspected_soft_block(method, resp.status, resp.body, resp.content_type, resp.headers):
        resp_headers, excerpt = bounded_diagnostics(resp.headers, resp.body)
        return _Attempt(None, resp.status, None, None, resp_headers, excerpt, soft_block=True)
    return _Attempt(resp, None, None)


def _settle_streamed(
    http_resp: httpx.Response,
    method: str,
    url: str,
    requested_url: str | None,
    user_agent: str | None,
    stream_to: Path,
    chunks: Iterator[bytes],
) -> _Attempt:
    resp = _to_response(http_resp, requested_url, user_agent, b"")
    if not 200 <= resp.status < 300:  # an unfollowed 3xx: returned as-is, nothing saved (#260)
        return _Attempt(resp, None, None)
    if is_streamed_challenge(method, resp.status, resp.content_type, resp.headers):
        resp_headers, _ = bounded_diagnostics(resp.headers, b"")
        return _Attempt(None, resp.status, None, None, resp_headers, None, soft_block=True)
    saved = save_streamed_body(method, resp.status, resp.content_type, chunks, stream_to, url)
    if saved is None:
        resp_headers, _ = bounded_diagnostics(resp.headers, b"")
        return _Attempt(None, resp.status, None, None, resp_headers, None, soft_block=True)
    size, sha256 = saved
    return _Attempt(
        replace(resp, saved_to=stream_to, saved_size=size, saved_sha256=sha256), None, None
    )


_DEFAULT_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
)
_DEFAULT_ACCEPT_LANGUAGE = "en-US,en;q=0.9"


def _with_default_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Inject browser-default ``User-Agent``/``Accept``/``Accept-Language`` when omitted.

    httpx's defaults (``python-httpx/X.Y.Z`` UA, ``Accept: */*``, no ``Accept-Language``)
    are immediate bot tells that defeat the cheap httpx tier before TLS-fingerprint
    fallback would even matter. Caller-supplied values (any case) win.
    """
    merged: dict[str, str] = dict(headers) if headers else {}
    if not any(k.lower() == "user-agent" for k in merged):
        merged["User-Agent"] = STABLE_USER_AGENT
    if not any(k.lower() == "accept" for k in merged):
        merged["Accept"] = _DEFAULT_ACCEPT
    if not any(k.lower() == "accept-language" for k in merged):
        merged["Accept-Language"] = _DEFAULT_ACCEPT_LANGUAGE
    return merged


def _pinned_connect(
    url: str,
    pinned_ip: str | None,
    pinned_host: str | None,
    request_headers: dict[str, str],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build the (connect_url, headers, extensions) for an optionally-pinned request.

    No pin → ``url``/``request_headers`` unchanged, no ``extensions`` — byte-for-byte
    the unpinned path (#240 scope a). With a pin: the connect URL's host becomes the
    pinned IP (bracketed for IPv6) so the TCP connect dials that exact
    externally-verified address; ``extensions={"sni_hostname": ascii_host}`` keeps
    SNI + certificate-hostname verification on the original name (httpcore forwards
    ``server_hostname`` from it, not from the connect host); a ``Host`` header is
    added only when the caller didn't already set one (case-insensitive), so the
    origin server still sees the original name. ``pinned_host`` arrives as the raw,
    possibly-unicode hostname ``urlsplit`` gave the caller; both the ``Host`` header
    and ``sni_hostname`` use its IDNA/ASCII form instead — the form a real client
    (and an HTTP header, which must be ASCII) actually sends on the wire.
    """
    if pinned_ip is None or pinned_host is None:
        return url, request_headers, {}
    parts = urlsplit(url)
    host_literal = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    netloc = host_literal if parts.port is None else f"{host_literal}:{parts.port}"
    connect_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    ascii_host = pinned_host.encode("idna").decode("ascii")
    if not any(k.lower() == "host" for k in request_headers):
        request_headers = {**request_headers, "Host": ascii_host}
    return connect_url, request_headers, {"sni_hostname": ascii_host}


def _header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Case-insensitive lookup — ``headers`` may preserve the caller's own key casing."""
    if headers is None:
        return None
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _to_response(
    http_resp: httpx.Response,
    requested_url: str | None,
    request_user_agent: str | None,
    body: bytes,
) -> Response:
    """``requested_url`` overrides ``http_resp.url`` only for a pinned connect — the
    connect URL's host was rewritten to the pinned IP, so ``http_resp.url`` would
    otherwise report that IP instead of the originally requested host (#240)."""
    url = requested_url if requested_url is not None else str(http_resp.url)
    status = http_resp.status_code
    return Response(
        url=url,
        status=status,
        headers=dict(http_resp.headers),
        body=body,
        content_type=http_resp.headers.get("content-type"),
        backend="httpx",
        permanent_redirect_to=permanent_redirect_target(status, http_resp.headers, url),
        request_user_agent=request_user_agent,
        redirect_to=redirect_target(status, http_resp.headers, url),
    )
