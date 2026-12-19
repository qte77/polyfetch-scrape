import ipaddress
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from curl_cffi import requests as curl_requests
from curl_cffi.const import CurlECode, CurlOpt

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

Browser = Literal["chrome", "firefox"]

_FINGERPRINT_STATUSES: frozenset[int] = frozenset({403})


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
    browser: Browser = "chrome",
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
    session_cls = cast(Any, curl_requests).Session
    session_kwargs = _with_total_timeout(_session_kwargs(url, pinned_ip, pinned_host), timeout)
    if proxy is not None:
        # trust_env=False sets an empty NOPROXY: libcurl reads no_proxy on its own and
        # would otherwise send a matching host around the caller's proxy.
        session_kwargs.update(proxy=proxy.server, proxy_auth=proxy.auth, trust_env=False)

    with session_cls(impersonate=browser, **session_kwargs) as session:
        for attempt_idx in range(policy.max_attempts):
            last = _attempt_once(
                session,
                method,
                url,
                headers,
                timeout,
                policy,
                json,
                content,
                pinned_ip,
                stream_to,
                max_bytes,
            )
            if last.response is not None:
                return last.response
            if last.soft_block or _final_transport_failure(last):
                break  # deterministic, not transient — a retry gets the same answer
            if attempt_idx + 1 < policy.max_attempts:
                time.sleep(next_delay(last.retry_after, policy, attempt_idx))

    diag: dict[str, Any] = {
        "status": last.retry_status,
        "headers": last.headers,
        "body_excerpt": last.body_excerpt,
    }
    if last.soft_block:
        msg = f"curl_cffi fetch: suspected soft block (empty 2xx body or challenge page): {url}"
        raise FingerprintBlock(msg, **diag)

    detail = (
        f"status={last.retry_status}"
        if last.retry_status is not None
        else f"transport={last.transport_error!r}"
    )
    final = _final_transport_failure(last)
    if final is not None:
        msg = f"curl_cffi fetch: {final} ({detail}): {url}"
        raise FetchError(msg, **diag) from last.transport_error
    msg = f"curl_cffi fetch failed after {policy.max_attempts} attempts ({detail}): {url}"
    if last.retry_status in _FINGERPRINT_STATUSES:
        raise FingerprintBlock(msg, **diag) from last.transport_error
    raise FetchError(msg, **diag) from last.transport_error


def _final_transport_failure(last: _Attempt) -> str | None:
    """Why no retry can help this transport error, or None if one might; as on httpx.

    A rejected certificate (curl error 60, #398), a server that doesn't speak TLS (#399) and
    a body that doesn't decode (curl error 61, #411) give the same answer every time, so the
    loop stops and the error is a plain ``FetchError``.
    """
    exc = last.transport_error
    if isinstance(exc, curl_requests.exceptions.CertificateVerifyError):
        return "server certificate verification failed"
    if exc is not None and is_not_tls_answer(exc):
        return NOT_TLS_ANSWER
    if getattr(exc, "code", None) == CurlECode.BAD_CONTENT_ENCODING:
        return BAD_CONTENT_ENCODING
    return None


def _attempt_once(
    session: Any,
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    policy: RetryPolicy,
    json: Any | None = None,
    content: bytes | None = None,
    pinned_ip: str | None = None,
    stream_to: Path | None = None,
    max_bytes: int = 0,
) -> _Attempt:
    # allow_redirects IS a .request() parameter (unlike curl_options, see
    # _session_kwargs). False on every path (#357): the raw 3xx comes back with
    # redirect_to, as on the httpx tier, instead of libcurl auto-following onto an
    # unchecked address (or a sign-in page saved as the requested document).
    # stream=True on every request (#395): the body is read here, chunk by chunk, so a
    # buffered read can stop at max_bytes and an error body at the diagnostics cap.
    request_kwargs: dict[str, Any] = {"allow_redirects": False, "stream": True}
    deadline = deadline_for(timeout)
    try:
        http_resp = session.request(
            method,
            url,
            headers=dict(headers) if headers else None,
            timeout=timeout,
            json=json,
            data=content,
            **request_kwargs,
        )
    except Exception as exc:  # curl_cffi raises a wide error hierarchy
        http_resp = _undecodable_error_response(exc)
        if http_resp is None:
            return _Attempt(None, None, exc)
        chunks: Iterator[bytes] = iter(())  # its body is gone; the status decides
    else:
        # Every body read, an error body's too, is held to the deadline (#302 review).
        chunks = within_deadline(http_resp.iter_content(), deadline, timeout)

    try:
        return _settle(
            http_resp, method, url, headers, policy, pinned_ip, stream_to, chunks, max_bytes
        )
    except FetchError:
        raise
    except Exception as exc:  # mid-body transport error or the deadline: retried as transport
        return _Attempt(None, None, exc)
    finally:
        http_resp.close()


def _settle(
    http_resp: Any,
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    policy: RetryPolicy,
    pinned_ip: str | None,
    stream_to: Path | None,
    chunks: Iterator[bytes],
    max_bytes: int,
) -> _Attempt:
    """Classify a received response. Only a 2xx body is ever read in full: into
    ``stream_to``, or into memory up to ``max_bytes``; error bodies are read up to the
    diagnostics cap."""
    if pinned_ip is not None:
        _verify_connected_to_pin(http_resp, pinned_ip, url)

    status = int(http_resp.status_code)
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
    user_agent = _header_value(headers, "user-agent")
    if stream_to is not None:
        return _settle_streamed(http_resp, method, url, user_agent, chunks, stream_to)
    resp = _to_response(http_resp, url, user_agent, read_capped(chunks, max_bytes, url))
    if is_suspected_soft_block(method, resp.status, resp.body, resp.content_type, resp.headers):
        resp_headers, excerpt = bounded_diagnostics(resp.headers, resp.body)
        return _Attempt(None, status, None, None, resp_headers, excerpt, soft_block=True)
    return _Attempt(resp, None, None)


def _settle_streamed(
    http_resp: Any,
    method: str,
    url: str,
    user_agent: str | None,
    chunks: Iterable[bytes],
    stream_to: Path,
) -> _Attempt:
    resp = _to_response(http_resp, url, user_agent, b"")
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


def _is_decode_error(exc: Exception) -> bool:
    return getattr(exc, "code", None) == CurlECode.BAD_CONTENT_ENCODING


def _undecodable_error_response(exc: Exception) -> Any | None:
    """The non-2xx response whose body libcurl couldn't decode, or None (#417).

    curl_cffi raises error 61 from ``request()`` itself, before the first body chunk, but
    the error carries the response with its status and headers. A 2xx stays an error (#411).
    """
    resp = getattr(exc, "response", None)
    if not _is_decode_error(exc) or resp is None or 200 <= int(resp.status_code) < 300:
        return None
    return resp


def _session_kwargs(url: str, pinned_ip: str | None, pinned_host: str | None) -> dict[str, Any]:
    """``Session(...)`` CONSTRUCTOR kwargs for an optionally-pinned request.

    curl_cffi 0.17.0's ``Session.request()`` has no ``curl_options`` parameter and no
    ``**kwargs`` (confirmed via ``inspect.signature``) — only ``BaseSession.__init__``
    (the constructor) accepts it. An earlier version of this fix spread
    ``curl_options=...`` into ``.request(...)`` instead: every pinned request raised
    ``TypeError``, silently caught by ``_attempt_once``'s broad ``except Exception``
    and surfaced as an ordinary ``FetchError`` — the pin never actually took effect.
    One ``Session`` is already created per ``attempt()`` call (one per hop, since
    ``guarded_fetch`` calls ``attempt`` fresh for each redirect), so building the
    RESOLVE override here (not per-retry) is correct and cheap.

    No pin → ``{}``, so the unpinned path's session construction is byte-for-byte
    unchanged. With a pin:

    - ``CurlOpt.RESOLVE`` (#240 scope a) makes curl's own resolver answer
      ``pinned_host:port`` with ``pinned_ip`` for this session's lifetime. The URL
      itself is unchanged: curl resolves the given host internally via this override,
      so Host/SNI/cert verification are unaffected (they already use the URL's own
      host). ``allow_redirects=False``, which ``_attempt_once`` passes on every path
      (#357), returns the raw 3xx for manual hop-by-hop following instead of libcurl
      auto-following onto an unchecked address.
    - ``trust_env=False`` disables curl's own ``http_proxy``/``https_proxy``
      environment lookup for this session. A pin that still honours a configured
      proxy is no pin at all — the connection would go to the proxy, not the
      verified address — so the pinned path never trusts the environment for
      routing.

    The RESOLVE entry's HOST part is IDNA-encoded (``pinned_host`` arrives as the raw,
    possibly-unicode hostname ``urlsplit`` gave the caller; curl looks the entry up by
    the ASCII/punycode form it resolves internally, so the two must match or the
    override silently misses and curl falls back to its own DNS). The ADDRESS part is
    bracketed for IPv6, per curl.se's ``CURLOPT_RESOLVE`` (``[+]HOST:PORT:ADDRESS``) —
    only the address, never the host, needs brackets.
    """
    if pinned_ip is None or pinned_host is None:
        return {}
    port = urlsplit(url).port or (443 if url.startswith("https") else 80)
    ascii_host = pinned_host.encode("idna").decode("ascii")
    address = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    return {
        "curl_options": {CurlOpt.RESOLVE: [f"{ascii_host}:{port}:{address}"]},
        "trust_env": False,
    }


def _total_timeout_ms(timeout: float) -> int:
    """The whole-transfer limit in ms, computed as curl_cffi does for a buffered request:
    0 (``timeout`` under 1 ms included) means no whole-transfer limit, not an instant one;
    libcurl rejects a negative value, as it does for a buffered request."""
    return int(timeout * 1000)


def _with_total_timeout(session_kwargs: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Add libcurl's whole-transfer ``CURLOPT_TIMEOUT_MS``; every request streams (#395).

    Measured on curl_cffi 0.17.0: a non-streamed request is capped at ``timeout`` overall,
    but a ``stream=True`` one is not; a stall after the first bytes then ends only through
    curl's low-speed abort, about ``timeout`` + 6 s later. As a ``Session`` constructor
    ``curl_options`` entry it does apply to streamed transfers (stall-after-data ended at
    ``timeout``). Merged with any pin options from :func:`_session_kwargs`.
    """
    options = dict(session_kwargs.get("curl_options", {}))
    if _total_timeout_ms(timeout) > 0:  # 0 is libcurl's "no limit", as for a buffered request
        options[CurlOpt.TIMEOUT_MS] = _total_timeout_ms(timeout)
    return {**session_kwargs, "curl_options": options}


def _unmap(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> Any:
    """The embedded IPv4 address of an IPv4-mapped IPv6 literal, else ``addr`` unchanged.

    Local to this module (not imported from ``utils._ssrf``, which imports
    ``client`` → this module — importing back would cycle).
    """
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _verify_connected_to_pin(http_resp: Any, pinned_ip: str, url: str) -> None:
    """Refuse the response if curl did not actually connect to the pinned address.

    ``CurlOpt.RESOLVE`` can silently miss (a parser differential between ``urlsplit``
    — what the SSRF guard checked — and curl's own URL/host parsing: a backslash,
    userinfo, or percent-encoding quirk), in which case curl falls back to its own
    DNS for the real request. Comparing curl's own ``primary_ip`` (the address it
    actually connected to, ``curl_cffi.requests.Response.primary_ip``) against the
    pin — both normalised through :mod:`ipaddress` so an IPv4-mapped IPv6 form still
    matches its plain-IPv4 pin — means the pin can never be silently bypassed (#240).
    """
    reported = str(getattr(http_resp, "primary_ip", "") or "").strip("[]")
    try:
        actual = _unmap(ipaddress.ip_address(reported))
        expected = _unmap(ipaddress.ip_address(pinned_ip))
    except ValueError:
        raise FetchError(
            f"SSRF guard: could not verify the connected address for {url!r} "
            f"(pinned {pinned_ip!r}, curl reported {reported!r})"
        ) from None
    if actual != expected:
        raise FetchError(
            f"SSRF guard: curl connected to {reported!r} but {pinned_ip!r} was pinned "
            f"for {url!r} — refusing the response"
        )


def _header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Case-insensitive lookup over the headers *we* sent.

    curl_cffi's ``impersonate=`` profile injects its own browser-matching User-Agent
    natively (inside libcurl-impersonate) when the caller doesn't supply one — that value
    is never reflected back into Python, so this only ever resolves a caller-supplied
    override (see #198 / USING.md for the documented limitation).
    """
    if headers is None:
        return None
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _to_response(
    http_resp: Any, fallback_url: str, request_user_agent: str | None, body: bytes
) -> Response:
    url = str(getattr(http_resp, "url", fallback_url))
    status = int(http_resp.status_code)
    headers = {str(k): str(v) for k, v in dict(http_resp.headers).items()}
    return Response(
        url=url,
        status=status,
        headers=headers,
        body=body,
        content_type=headers.get("content-type"),
        backend="curl_cffi",
        permanent_redirect_to=permanent_redirect_target(status, headers, url),
        request_user_agent=request_user_agent,
        redirect_to=redirect_target(status, headers, url),
    )
