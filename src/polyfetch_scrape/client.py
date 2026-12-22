import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from polyfetch_scrape._backends import (
    REDIRECT_STATUSES,
    FingerprintBlock,
    curl_backend,
    httpx_backend,
    patchright_backend,
)
from polyfetch_scrape._backends._proxy import ProxyConfig, parse_proxy
from polyfetch_scrape._backends._stream import check_body_size, save_body
from polyfetch_scrape.errors import AuthRequired, BrowserCrashed, FetchError, GoneError, LegalBlock
from polyfetch_scrape.render_options import (
    BROWSER_PROXY_FLAGS,
    WEBRTC_POLICY_FLAG,
    RenderAction,
    RenderOptions,
    Screenshot,
)
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy
from polyfetch_scrape.throttle import Throttle

__all__ = [
    "AuthRequired",
    "BrowserCrashed",
    "FetchError",
    "GoneError",
    "LegalBlock",
    "RenderAction",
    "RenderOptions",
    "Screenshot",
    "fetch",
]

Browser = Literal["chrome", "firefox"]
Tier = Literal["httpx", "curl_cffi", "patchright"]

_log = logging.getLogger(__name__)

# The patchright tier is GET-only and cannot replay a request body, so a body request
# is confined to the httpx/curl_cffi tiers (see #46).
_BODY_ON_PATCHRIGHT_MSG = (
    "request body cannot be sent on the patchright tier (GET-only); "
    "body requests are limited to the httpx/curl_cffi tiers: {url}"
)

# Patchright has no per-hop pinning primitive (#240 scope a is httpx/curl_cffi only;
# see utils/_ssrf.py's module docstring) — a pin passed with tier="patchright" (or a
# tier range that resolves to it) must fail loudly, not silently drop the pin.
_PIN_ON_PATCHRIGHT_MSG = (
    "pinned_ip/pinned_host are not supported on the patchright tier (no per-hop "
    "pinning primitive): {url}"
)

# A caller proxy (#228) never combines with something that routes or pins the
# connection itself: the proxy would resolve the name, or one route would replace the
# other. Fail loudly instead of silently dropping one.
_PROXY_WITH_BLOCK_INTERNAL_MSG = (
    "proxy= cannot be combined with block_internal: the browser already goes through "
    "its own pinning proxy. Pass block_internal=False to use your proxy without the "
    "internal-address guard"
)
_PROXY_WITH_PIN_MSG = "proxy= cannot be combined with pinned_ip/pinned_host"
_PROXY_WITH_BROWSER_FLAG_MSG = (
    "proxy= cannot be combined with a proxy flag in browser_args; pass the proxy once"
)
_PROXY_WITH_WEBRTC_FLAG_MSG = (
    "proxy= sets its own WebRTC IP-handling policy; drop that flag from browser_args"
)

# Cheapest → most capable. The auto chain escalates left-to-right; min_tier/max_tier
# select a contiguous slice of this order (see #80).
_TIER_ORDER: tuple[Tier, ...] = ("httpx", "curl_cffi", "patchright")

# Default cap on a decoded body read into memory (#395); 0 turns it off.
DEFAULT_MAX_BYTES = 100 * 1024 * 1024


_FOLLOW_METHODS = frozenset({"GET", "HEAD"})
# Dropped on a hop that changes scheme, host or port: credentials, and a caller-set Host
# that would name the old server.
_ORIGIN_BOUND_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "host"})


def _tier_index(tier: Tier) -> int:
    return _TIER_ORDER.index(tier)


def fetch(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    retry: RetryPolicy | None = None,
    browser: Browser = "chrome",
    wait_for_selector: str | None = None,
    tier: Tier | None = None,
    min_tier: Tier | None = None,
    max_tier: Tier | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    json: Any | None = None,
    content: bytes | None = None,
    throttle: Throttle | None = None,
    render: RenderOptions | None = None,
    pinned_ip: str | None = None,
    pinned_host: str | None = None,
    stream_to: Path | None = None,
    follow_redirects: bool = True,
    max_redirects: int = 10,
    max_bytes: int = DEFAULT_MAX_BYTES,
    proxy: str | None = None,
) -> Response:
    if json is not None and content is not None:
        raise FetchError("provide either json or content, not both")
    # A negative value raised a raw ValueError on httpx (#412); NaN and infinity broke
    # the millisecond conversion (#424).
    if not (math.isfinite(timeout) and timeout >= 0):
        raise FetchError(f"timeout must be finite and 0 or more, got {timeout}")
    if max_redirects < 0:
        raise FetchError(f"max_redirects must be 0 or more, got {max_redirects}")
    if max_bytes < 0:
        raise FetchError(f"max_bytes must be 0 or more, got {max_bytes}")
    if (pinned_ip is None) != (pinned_host is None):
        raise FetchError("pass both pinned_ip and pinned_host, or neither")
    if stream_to is not None:
        _check_stream_target(stream_to)
    lo, hi = _resolve_tier_range(tier, min_tier, max_tier)
    policy = retry if retry is not None else RetryPolicy()
    headers = _with_conditional_headers(headers, etag, last_modified)
    # `render` (RenderOptions) is the patchright-tier surface; `wait_for_selector` is a
    # back-compat convenience that seeds it when no explicit `render` is given.
    render = render if render is not None else RenderOptions(wait_for_selector=wait_for_selector)
    if render.browser_args and hi != "patchright":
        raise ValueError(
            f"browser_args need the patchright tier, but the tier range ends at {hi}: {url}"
        )
    proxy_config = _checked_proxy(proxy, render, pinned_ip)
    active = _TIER_ORDER[_tier_index(lo) : _tier_index(hi) + 1]
    # Proactive per-host spacing before the request (spaces distinct fetch() calls; internal
    # retries/tier-escalation within one call already honor Retry-After / backoff).
    if throttle is not None:
        throttle.acquire(url)
    # Follow only a body-less GET/HEAD: a body is never re-sent to another URL, and a pin
    # covers one host only (guarded_fetch walks its own pinned hops).
    follow = (
        follow_redirects
        and method.upper() in _FOLLOW_METHODS
        and json is None
        and content is None
        and pinned_ip is None
    )
    return _run_chain(
        active,
        method,
        url,
        headers,
        timeout,
        policy,
        browser,
        render,
        json,
        content,
        pinned_ip,
        pinned_host,
        stream_to,
        max_redirects if follow else None,
        max_bytes,
        proxy_config,
    )


def _checked_proxy(
    proxy: str | None, render: RenderOptions, pinned_ip: str | None
) -> ProxyConfig | None:
    """Parse ``proxy`` and refuse the combinations it would silently defeat (#228)."""
    if proxy is None:
        return None
    config = parse_proxy(proxy)
    if pinned_ip is not None:
        raise FetchError(_PROXY_WITH_PIN_MSG)
    if render.block_internal:
        raise FetchError(_PROXY_WITH_BLOCK_INTERNAL_MSG)
    if any(arg.startswith(BROWSER_PROXY_FLAGS) for arg in render.browser_args):
        raise FetchError(_PROXY_WITH_BROWSER_FLAG_MSG)
    if any(arg.startswith(WEBRTC_POLICY_FLAG) for arg in render.browser_args):
        raise FetchError(_PROXY_WITH_WEBRTC_FLAG_MSG)
    return config


def _check_stream_target(stream_to: Path) -> None:
    """Fail before any request when the download could never be moved into place."""
    if not stream_to.parent.is_dir():
        raise FetchError(f"stream_to directory does not exist: {stream_to.parent}")
    if stream_to.is_dir():
        raise FetchError(f"stream_to is a directory, not a file path: {stream_to}")


def _with_conditional_headers(
    headers: Mapping[str, str] | None,
    etag: str | None,
    last_modified: str | None,
) -> Mapping[str, str] | None:
    """Inject If-None-Match / If-Modified-Since validators for conditional GETs.

    A caller-supplied conditional header (any case) always wins over the kwarg.
    Returns ``headers`` unchanged when neither validator is requested.
    """
    if etag is None and last_modified is None:
        return headers
    merged = dict(headers) if headers is not None else {}
    present = {key.lower() for key in merged}
    if etag is not None and "if-none-match" not in present:
        merged["If-None-Match"] = etag
    if last_modified is not None and "if-modified-since" not in present:
        merged["If-Modified-Since"] = last_modified
    return merged


def _resolve_tier_range(
    tier: Tier | None, min_tier: Tier | None, max_tier: Tier | None
) -> tuple[Tier, Tier]:
    """Resolve the ``(low, high)`` tier range. ``tier=`` is sugar for a single pinned tier."""
    if tier is not None:
        if min_tier is not None or max_tier is not None:
            raise FetchError("pass either tier= or min_tier/max_tier, not both")
        return tier, tier
    lo: Tier = min_tier if min_tier is not None else "httpx"
    hi: Tier = max_tier if max_tier is not None else "patchright"
    if _tier_index(lo) > _tier_index(hi):
        raise FetchError(f"min_tier ({lo}) must not exceed max_tier ({hi})")
    return lo, hi


def _run_chain(
    active: tuple[Tier, ...],
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    policy: RetryPolicy,
    browser: Browser,
    render: RenderOptions,
    json: Any | None,
    content: bytes | None,
    pinned_ip: str | None,
    pinned_host: str | None,
    stream_to: Path | None,
    max_redirects: int | None,
    max_bytes: int,
    proxy: ProxyConfig | None,
) -> Response:
    """Walk the active tier range: escalate on FingerprintBlock; the last tier's error surfaces.

    ``max_redirects`` is ``None`` when redirects are not followed. A FingerprintBlock on any
    hop escalates, and the next tier starts again from ``url``.
    """

    def send(tier: Tier, hop_url: str, hop_headers: Mapping[str, str] | None) -> Response:
        return _dispatch(
            tier,
            method,
            hop_url,
            hop_headers,
            timeout,
            policy,
            browser,
            render,
            json,
            content,
            pinned_ip,
            pinned_host,
            stream_to,
            max_bytes,
            proxy,
        )

    def run(tier: Tier) -> Response:
        # Patchright follows redirects itself, inside the browser.
        if max_redirects is None or tier == "patchright":
            return send(tier, url, headers)
        return _follow(lambda u, h: send(tier, u, h), url, headers, max_redirects)

    *escalating, final = active
    for i, current in enumerate(escalating):
        try:
            return run(current)
        except FingerprintBlock:
            nxt = escalating[i + 1] if i + 1 < len(escalating) else final
            _log.info("tier escalation: %s blocked, trying %s: %s", current, nxt, url)
    return run(final)


def _follow(
    send: Callable[[str, Mapping[str, str] | None], Response],
    url: str,
    headers: Mapping[str, str] | None,
    max_redirects: int,
) -> Response:
    """Follow up to ``max_redirects`` http(s) redirects on one tier (#354).

    Every hop's target goes through the SSRF check (escalation-only: an internal seed may
    reach internal hops) before it is fetched, but it is not pinned, so a name that
    re-resolves between check and connect is not covered (use ``guarded_fetch`` for that).
    The seed's internal verdict is a DNS lookup at the first redirect, inside that same gap.
    ``Authorization``, ``Proxy-Authorization``, ``Cookie`` and a caller-set ``Host`` are
    dropped once a hop changes scheme, host or port; other headers are still sent.
    ``permanent_redirect_to`` becomes the end of the unbroken 301/308 run from the first
    hop. A redirect to any other scheme is returned unfollowed.
    """
    from polyfetch_scrape.utils import _ssrf  # lazy: utils._ssrf imports this module

    resp = send(url, headers)
    seed_is_internal: bool | None = None
    permanent: str | None = None
    in_permanent_run = True
    hops = 0
    while resp.status in REDIRECT_STATUSES and resp.redirect_to is not None:
        target = resp.redirect_to
        origin = _hop_origin(target)
        if origin[0] not in ("http", "https"):
            break
        if hops == max_redirects:
            raise FetchError(
                f"too many redirects ({max_redirects} hops): {url} "
                "(follow_redirects=False / --no-follow returns the 3xx instead)"
            )
        if seed_is_internal is None:
            seed_is_internal = _ssrf.is_seed_internal(url)
        _check_hop(target, seed_is_internal)
        in_permanent_run = in_permanent_run and resp.permanent_redirect_to is not None
        if in_permanent_run:
            permanent = target
        if origin != _origin(resp.url):
            headers = _without_origin_bound(headers)
        hops += 1
        resp = send(target, headers)
    return replace(resp, permanent_redirect_to=permanent) if hops else resp


def _check_hop(target: str, seed_is_internal: bool) -> None:
    """Run the SSRF check on a redirect target; a block ends the fetch as a FetchError."""
    from polyfetch_scrape.utils import _ssrf  # lazy: utils._ssrf imports this module

    try:
        _ssrf.check_ssrf(target, seed_is_internal=seed_is_internal)
    except ValueError as exc:
        raise FetchError(f"redirect blocked by the SSRF guard: {exc}") from exc


def _hop_origin(target: str) -> tuple[str, str | None, int | None]:
    """``_origin`` of a server-sent Location; an unparseable one (bad port, broken IPv6
    brackets) ends the fetch as a FetchError, not a bare ValueError."""
    try:
        return _origin(target)
    except ValueError as exc:
        raise FetchError(f"unparseable redirect Location {target!r}: {exc}") from exc


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.hostname, parts.port


def _without_origin_bound(headers: Mapping[str, str] | None) -> dict[str, str] | None:
    if headers is None:
        return None
    return {k: v for k, v in headers.items() if k.lower() not in _ORIGIN_BOUND_HEADERS}


def _dispatch(
    tier: Tier,
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    policy: RetryPolicy,
    browser: Browser,
    render: RenderOptions,
    json: Any | None,
    content: bytes | None,
    pinned_ip: str | None,
    pinned_host: str | None,
    stream_to: Path | None,
    max_bytes: int,
    proxy: ProxyConfig | None,
) -> Response:
    """Call one backend. ``max_bytes`` caps a body held in memory, never ``stream_to``.
    Patchright is GET-only and cannot carry a request body or a pin (no per-hop pinning
    primitive — see utils/_ssrf.py's module docstring)."""
    if tier == "httpx":
        return httpx_backend.attempt(
            method,
            url,
            headers,
            timeout,
            policy,
            json=json,
            content=content,
            pinned_ip=pinned_ip,
            pinned_host=pinned_host,
            stream_to=stream_to,
            max_bytes=max_bytes,
            proxy=proxy,
        )
    if tier == "curl_cffi":
        return curl_backend.attempt(
            method,
            url,
            headers,
            timeout,
            policy,
            browser=browser,
            json=json,
            content=content,
            pinned_ip=pinned_ip,
            pinned_host=pinned_host,
            stream_to=stream_to,
            max_bytes=max_bytes,
            proxy=proxy,
        )
    if json is not None or content is not None:
        raise FetchError(_BODY_ON_PATCHRIGHT_MSG.format(url=url))
    if pinned_ip is not None:
        raise FetchError(_PIN_ON_PATCHRIGHT_MSG.format(url=url))
    resp = patchright_backend.attempt(
        method, url, headers, timeout, policy, render=render, proxy=proxy
    )
    if stream_to is not None:
        return _save_rendered(resp, stream_to, url)
    # The browser has already loaded the page; this caps what fetch() hands back.
    check_body_size(len(resp.body), max_bytes, url)
    return resp


def _save_rendered(resp: Response, stream_to: Path, url: str) -> Response:
    """``stream_to`` on the patchright tier (#313): a browser has no body stream, so the
    rendered document is written once the render is done, with the streaming tiers'
    no-partial-file guarantee. A non-2xx is returned as-is with nothing saved."""
    if not 200 <= resp.status < 300:
        return resp
    size, sha256 = save_body(resp.status, resp.body, stream_to, url)
    return replace(resp, body=b"", saved_to=stream_to, saved_size=size, saved_sha256=sha256)
