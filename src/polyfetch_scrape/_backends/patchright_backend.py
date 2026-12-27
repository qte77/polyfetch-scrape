import contextlib
import json
import os
import posixpath
import re
import time
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from difflib import get_close_matches
from functools import partial
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urlsplit

from patchright.sync_api import Error as PwError
from patchright.sync_api import TimeoutError as PwTimeoutError
from patchright.sync_api import sync_playwright

from polyfetch_scrape._backends import (
    FingerprintBlock,
    bounded_diagnostics,
    is_success_status,
    is_suspected_soft_block,
    permanent_redirect_target,
    raise_for_terminal_status,
    redirect_target,
    unsuccessful_status_error,
)
from polyfetch_scrape._backends._pinning_proxy import PinningProxy
from polyfetch_scrape._backends._proxy import ProxyConfig
from polyfetch_scrape._platform import ensure_browser_tier_supported
from polyfetch_scrape.errors import BrowserCrashed, FetchError
from polyfetch_scrape.render_options import (
    WEBRTC_POLICY_FLAG,
    RenderAction,
    RenderOptions,
    has_browser_flag,
)
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy, next_delay, parse_retry_after, should_retry

_FINGERPRINT_STATUSES: frozenset[int] = frozenset({403})


@dataclass(frozen=True, slots=True)
class _Attempt:
    response: Response | None
    block_status: int | None
    error: Exception | None
    retry_after: float | None = None
    headers: dict[str, str] | None = None
    body_excerpt: str | None = None
    soft_block: bool = False
    # Recorded at the moment the browser was found disconnected (#183 review) -- NOT
    # re-derived later from browser.is_connected(), because attempt()'s own `finally:
    # browser.close()` flips a real Browser's is_connected() to False unconditionally,
    # which would otherwise misreport every exhausted attempt (a persistent 5xx, a
    # persistent timeout) as a browser crash once the loop exits and the browser is closed.
    browser_disconnected: bool = False


def attempt(
    method: str,
    url: str,
    headers: Mapping[str, str] | None,
    timeout: float,
    policy: RetryPolicy,
    render: RenderOptions | None = None,
    proxy: ProxyConfig | None = None,
) -> Response:
    # Platform gate first: no musllinux patchright wheel, so fail with the named
    # limitation + workaround instead of a cryptic browser-launch error (#197).
    ensure_browser_tier_supported()
    if method.upper() != "GET":
        raise FetchError(f"patchright backend supports GET only, not {method}")

    opts = render if render is not None else RenderOptions()
    validate_storage_state(opts.storage_state)
    last = _Attempt(None, None, None)
    timeout_ms = int(timeout * 1000)

    with sync_playwright() as pw, proxy_for(opts) as proxy_server:
        ctx_kwargs = context_kwargs(pw, opts, proxy_server, proxy=proxy)
        proxied = proxy is not None
        browser = launch_chromium(pw, opts, proxied=proxied)
        try:
            for attempt_idx in range(policy.max_attempts):
                last = _run_attempt_tolerating_disconnect(
                    browser, url, headers, timeout_ms, opts, ctx_kwargs, policy
                )
                if last.response is not None:
                    return last.response
                if last.soft_block:
                    break  # deterministic, not transient — retrying won't un-empty the body
                if attempt_idx + 1 < policy.max_attempts:
                    browser = _relaunch_if_disconnected(pw, browser, opts, proxied=proxied)
                    time.sleep(next_delay(last.retry_after, policy, attempt_idx))
        finally:
            browser.close()

    diag: dict[str, Any] = {
        "status": last.block_status,
        "headers": last.headers,
        "body_excerpt": last.body_excerpt,
    }
    if last.soft_block:
        msg = f"patchright fetch: suspected soft block (empty 2xx body or challenge page): {url}"
        raise FingerprintBlock(msg, **diag)

    detail = (
        f"status={last.block_status}" if last.block_status is not None else f"error={last.error!r}"
    )
    msg = f"patchright fetch failed after {policy.max_attempts} attempts ({detail}): {url}"
    if last.block_status in _FINGERPRINT_STATUSES:
        raise FingerprintBlock(msg, **diag) from last.error
    # A phrase-matched crash (browser usually still alive), OR the last attempt found the
    # browser itself disconnected (TargetClosedError and friends, #183 review) -- either way
    # the typed crash error is more useful than a generic FetchError. `last.browser_disconnected`
    # is a snapshot taken WHILE the browser was still open -- `browser.is_connected()` here
    # would be unconditionally False after the loop's own `finally: browser.close()`.
    if _is_crashed_target_error(last.error) or last.browser_disconnected:
        raise BrowserCrashed(msg, **diag) from last.error
    raise FetchError(msg, **diag) from last.error


def launch_chromium(pw: Any, opts: RenderOptions, *, proxied: bool = False) -> Any:
    """Launch Chromium; a launch failure becomes a ``FetchError`` (#312). Shared with
    ``render_session``.

    The commonest cause is a missing browser (a wiped cache). Patchright's own message
    is a multi-line box suggesting ``patchright install``; keep only its first line (it
    names the missing executable) and point to this package's ``polyfetch doctor --fix``,
    so ``fetch --json`` reports it in the error schema instead of a raw traceback. The
    message also names a memory or address-space limit as the other likely cause (#183).
    """
    try:
        return pw.chromium.launch(**_launch_kwargs(opts, proxied=proxied))
    except PwError as exc:
        raise _launch_error(exc) from exc


def launch_persistent_chromium(
    pw: Any, opts: RenderOptions, user_data_dir: str | Path, ctx_kwargs: Mapping[str, Any]
) -> Any:
    """Launch Chromium on a profile directory kept across runs; returns its context (#292).

    ``launch_persistent_context`` takes the launch and context keywords in one call, but
    not ``default_browser_type`` (a device preset carries it), so that one is dropped. A
    failure maps like ``launch_chromium``'s. Patchright's own "profile is already in use"
    text, for a second run on the same profile, should come through in its first line
    (read from the driver source, not observed).
    """
    kwargs = {k: v for k, v in ctx_kwargs.items() if k != "default_browser_type"}
    try:
        return pw.chromium.launch_persistent_context(
            str(user_data_dir), **_launch_kwargs(opts), **kwargs
        )
    except PwError as exc:
        raise _launch_error(exc) from exc


def _launch_error(exc: PwError) -> FetchError:
    if is_no_display_error(exc):
        return FetchError(_NO_DISPLAY_MSG)
    first_line = (str(exc).strip().splitlines() or [repr(exc)])[0]
    return FetchError(
        f"patchright: Chromium failed to start ({first_line}); "
        "if the browser is missing, run `polyfetch doctor --fix`; "
        "otherwise a memory or address-space limit may have stopped it"
    )


_NO_DISPLAY_MSG = (
    "patchright: a headed launch needs a display, and none is available. For an unattended "
    "run, wrap the command in `xvfb-run -a`; for a manual takeover, use a display a person "
    "can see (a desktop, X forwarding, or Xvfb with VNC)"
)


def is_no_display_error(exc: BaseException) -> bool:
    """True when a launch failed because a headed browser found no X server (#59).

    Patchright reports it as a ``TargetClosedError`` whose first line says nothing; the
    cause is in the driver's box ("... without having a XServer running") and Chromium's
    own log line ("Missing X server or $DISPLAY").
    """
    text = str(exc)
    return "XServer" in text or "Missing X server" in text


def chromium_launch_error(  # pragma: no cover - launches a real browser
    headless: bool = True,
) -> Exception | None:
    """``None`` if Chromium launches; otherwise the launch error, for `doctor` to classify.

    A local, network-free probe: launch and immediately close a Patchright Chromium.
    ``headless=False`` probes a headed launch instead (#190) — handy to verify a display
    (e.g. `xvfb-run -a`) is actually usable, not just that the binary is installed.
    The bench contrib runs it before the first URL (#368).
    """
    try:
        with sync_playwright() as pw:
            pw.chromium.launch(headless=headless).close()
    except Exception as exc:
        return exc
    return None


_ENV_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "socks_server")


def _env_proxy_set() -> bool:
    """True when a non-empty proxy variable is set, in either case; Chromium on Linux
    sends the page through it (e2e-tested for ``HTTP_PROXY``; ``SOCKS_SERVER`` drew a
    SOCKS5 handshake on one build, #457). ``NO_PROXY`` is not consulted: a host it sends
    direct still gets the flag, which fails closed."""
    return any(os.environ.get(var) or os.environ.get(var.upper()) for var in _ENV_PROXY_VARS)


def _launch_kwargs(opts: RenderOptions, *, proxied: bool = False) -> dict[str, Any]:
    """``chromium.launch`` keywords; ``args`` only when there are flags (#333).

    ``block_internal``, a caller proxy (``proxied``) and an environment proxy add a WebRTC
    policy that keeps WebRTC off UDP outside the proxy. A proxy carries TCP only, so a page
    could otherwise reach an internal host over UDP, e.g. with a STUN request (#443), or
    send UDP from the real address past the proxy (#451, #457); all e2e-tested. The flag is
    browser-wide; each launch serves one fetch or one session, so it never spills onto
    other contexts. A caller's own policy flag, refused with the other two, wins over an
    environment proxy.
    """
    args = list(opts.browser_args)
    env_proxied = _env_proxy_set() and not has_browser_flag(
        opts.browser_args, (WEBRTC_POLICY_FLAG,)
    )
    if opts.block_internal or proxied or env_proxied:
        args.append(f"{WEBRTC_POLICY_FLAG}=disable_non_proxied_udp")
    if args:
        return {"headless": opts.headless, "args": args}
    return {"headless": opts.headless}


def _run_attempt_tolerating_disconnect(
    browser: Any,
    url: str,
    headers: Mapping[str, str] | None,
    timeout_ms: int,
    opts: RenderOptions,
    ctx_kwargs: dict[str, Any],
    policy: RetryPolicy,
) -> "_Attempt":
    """Run one attempt; a ``PwError`` escaping it is retryable ONLY if it took the browser
    down with it (#183 review).

    ``_run_page`` already converts a crash-phrase ``PwError`` into a retryable ``_Attempt``
    without raising. This covers what slips past that: a whole-browser death without the
    per-target crash phrase (``TargetClosedError``'s default message doesn't say "crashed"),
    or ``_attempt_once``'s own ``context.close()`` raising on a dead connection and masking
    whatever ``_run_page`` returned. Narrow on purpose: a ``PwError`` while the browser is
    still connected is some OTHER failure and must keep propagating unchanged.
    """
    try:
        return _attempt_once(browser, url, headers, timeout_ms, opts, ctx_kwargs, policy)
    except PwError as exc:
        if browser.is_connected():
            raise
        return _Attempt(None, None, exc, browser_disconnected=True)


def _relaunch_if_disconnected(
    pw: Any, browser: Any, opts: RenderOptions, *, proxied: bool = False
) -> Any:
    """Relaunch the browser only when it's no longer connected (#183).

    A crashed render target takes just ONE page/context down; the browser process usually
    survives, and the next attempt already gets a fresh context (``_attempt_once``) — so this
    relaunches only in the rarer case where the whole browser process went down with it.
    Returns the same ``browser`` unchanged otherwise. A relaunch failure itself raises the
    typed error, chained, instead of letting a raw Patchright error escape ``fetch()``.
    """
    if browser.is_connected():
        return browser
    with contextlib.suppress(PwError):  # best-effort; it's already disconnected
        browser.close()
    try:
        return pw.chromium.launch(**_launch_kwargs(opts, proxied=proxied))
    except PwError as exc:
        raise BrowserCrashed(
            f"patchright: failed to relaunch the browser after a crash: {exc}"
        ) from exc


# Patchright's error messages embed Patchright's own call-log text, including the request
# URL -- a bare "crashed" substring check would misfire on an unrelated PwError whose URL
# happens to contain that word (e.g. a path like "/plane-crashed"), retrying it and wrongly
# surfacing BrowserCrashed instead of propagating it unchanged. Scoped to the two exact
# phrases Patchright/Chromium actually use for this.
_CRASH_PHRASES = ("target crashed", "page crashed")


def _is_crashed_target_error(error: Exception | None) -> bool:
    """True for a Patchright ``Error`` naming a crashed render target (#183).

    A real target crash, confirmed locally against a real renderer crash, surfaces to normal
    page calls (``page.goto``, ``page.content``, ...) as a plain ``PwError``, not a distinct
    type — naming the crash only in its message (e.g. ``"Page.screenshot: Target crashed"``).
    Detection here is by message substring, not by type -- a whole-browser death without
    this phrase (e.g. ``TargetClosedError``) is instead caught by
    ``_run_attempt_tolerating_disconnect`` checking ``browser.is_connected()``.
    """
    if not isinstance(error, PwError):
        return False
    message = str(error).lower()
    return any(phrase in message for phrase in _CRASH_PHRASES)


# A failed navigation names its cause at the start of the message: a Chromium net error code
# ("Page.goto: net::ERR_CONNECTION_REFUSED at <url>") or a download (#392). Anchored at the
# start so a URL in the call-log text can't match.
_NAVIGATION_FAILURE = re.compile(r"(?:Page\.goto: )?(net::ERR_[A-Z0-9_]+|Download is starting)")

# Both guards abort with this code, so their block reads as net::ERR_BLOCKED_BY_CLIENT,
# not the default net::ERR_FAILED a real network failure also gives (checked on Chromium).
_GUARD_ABORT_CODE = "blockedbyclient"
_GUARD_BLOCK = "net::ERR_BLOCKED_BY_CLIENT"

# The navigation failures that give the same answer on every try: no retry, no escalation.
_FINAL_NAVIGATION_FAILURES = {
    "Download is starting": (
        "the URL starts a file download, not a page; fetch it on the httpx or curl_cffi tier"
    ),
    # Keyed on the code alone, so the text names the guards as the usual source, not the
    # only one: anything else that blocks a request client-side gives the same code.
    _GUARD_BLOCK: (
        "the client blocked the navigation (net::ERR_BLOCKED_BY_CLIENT, the code the read_only "
        "and block_internal guards abort with)"
    ),
    # #398: Chromium refuses ports it considers unsafe (6000, 6665-6669, ...) before connecting.
    "net::ERR_UNSAFE_PORT": "Chromium refuses to connect to this port (net::ERR_UNSAFE_PORT)",
}
# #398: an ERR_CERT_* code (authority, date, common name, revoked, ...) is a verdict on the
# server's certificate, as on the httpx and curl_cffi tiers, so it isn't retried. The two
# cert-manager codes below (Chromium's net_error_list.h, -714 / -716) only say the local
# certificate setup changed during the request, so a retry can succeed.
_CERT_FAILURE_PREFIX = "net::ERR_CERT_"
_CERT_SETUP_CHANGED = frozenset(
    {"net::ERR_CERT_DATABASE_CHANGED", "net::ERR_CERT_VERIFIER_CHANGED"}
)


def _final_navigation_failure(kind: str) -> str | None:
    """Why retrying a navigation that failed with ``kind`` can't help, or None if it might."""
    if kind.startswith(_CERT_FAILURE_PREFIX) and kind not in _CERT_SETUP_CHANGED:
        return f"the server's certificate was rejected ({kind})"
    return _FINAL_NAVIGATION_FAILURES.get(kind)


def navigation_failure(error: PwError) -> str | None:
    """The cause of a failed ``page.goto`` (a ``net::ERR_*`` code or a download), else None.

    Shared with ``render_session``. None means some other Patchright error (a crashed
    target, a closed page, ...), which callers leave to their own handling.
    """
    match = _NAVIGATION_FAILURE.match(str(error))
    return match.group(1) if match else None


def _failed_navigation(error: PwError, url: str) -> "_Attempt":
    """A failed ``page.goto`` as a retryable attempt, or a ``FetchError`` when retrying can't
    help (#392). Any other Patchright error is re-raised unchanged: ``_run_page`` turns a
    crashed target into a retryable attempt and lets the rest propagate."""
    kind = navigation_failure(error)
    if kind is None:
        raise error
    final = _final_navigation_failure(kind)
    if final is not None:
        raise FetchError(f"patchright: {final}: {url}") from error
    return _Attempt(None, None, error)


def available_devices() -> list[str]:
    """Sorted names of the Patchright device presets (starts the driver; launches no browser)."""
    with sync_playwright() as pw:
        # Same `pw: Any` convention as the rest of this module — patchright types `.devices`
        # as Dict[Unknown, Unknown], and its keys are the preset names.
        registry: Any = pw
        return sorted(cast("dict[str, Any]", registry.devices))


def _device_bundle(pw: Any, device: str | Mapping[str, Any]) -> Mapping[str, Any]:
    """Resolve a device to its ``new_context`` kwargs: a registry name, or a custom bundle.

    A mapping is used verbatim, so callers can drive a device the registry doesn't carry.
    An unknown *name* raises ``ValueError`` naming the alternatives — a bare ``KeyError``
    told the caller nothing about what was available.
    """
    if not isinstance(device, str):
        return device
    try:
        return pw.devices[device]  # spread directly — new_context accepts default_browser_type
    except KeyError:
        # Name the near-misses rather than dumping ~200 presets — the full list is a
        # command away, and a wall of text is no friendlier than the bare KeyError was.
        close = get_close_matches(device, list(pw.devices), n=3)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        raise ValueError(
            f"unknown device preset {device!r} ({len(pw.devices)} available).{hint}"
            " List them all with `polyfetch devices`."
        ) from None


def proxy_for(opts: RenderOptions) -> AbstractContextManager[str | None]:
    """With ``opts.block_internal``, the pinning proxy (#355); else a no-op yielding ``None``.

    Enter it before the context is created and pass what it yields to ``context_kwargs``.
    """
    if opts.block_internal:
        return PinningProxy()
    return contextlib.nullcontext()


def context_kwargs(
    pw: Any,
    opts: RenderOptions,
    proxy_server: str | None = None,
    *,
    proxy: ProxyConfig | None = None,
) -> dict[str, Any]:
    """Build browser.new_context(**kwargs) from RenderOptions emulation/video fields.

    Device bundle first (user_agent/viewport/is_mobile/...), then explicit fields override
    it. record_video_* map to Patchright's {width,height} shape. ``proxy_server`` is the
    URL ``proxy_for`` yielded, if any; else ``proxy`` is the caller's proxy (#228), with
    its credentials in their own fields. ``fetch()`` never passes both.
    """
    kwargs: dict[str, Any] = {}
    if opts.device is not None:
        kwargs.update(_device_bundle(pw, opts.device))
    if opts.viewport is not None:
        kwargs["viewport"] = {"width": opts.viewport[0], "height": opts.viewport[1]}
    if opts.user_agent is not None:
        kwargs["user_agent"] = opts.user_agent
    if opts.locale is not None:
        kwargs["locale"] = opts.locale
    if opts.color_scheme is not None:
        kwargs["color_scheme"] = opts.color_scheme
    if opts.record_video_dir is not None:
        kwargs["record_video_dir"] = str(opts.record_video_dir)
        if opts.record_video_size is not None:
            kwargs["record_video_size"] = {
                "width": opts.record_video_size[0],
                "height": opts.record_video_size[1],
            }
    if opts.record_har_path is not None:
        kwargs["record_har_path"] = str(opts.record_har_path)
        kwargs["record_har_mode"] = opts.record_har_mode
        kwargs["record_har_content"] = opts.record_har_content
    if opts.storage_state is not None:
        kwargs["storage_state"] = opts.storage_state
    if opts.read_only or opts.block_internal:
        # Routes don't see requests a service worker intercepts, so block service workers.
        kwargs["service_workers"] = "block"
    if proxy_server is not None:  # last, so a custom device bundle cannot replace it
        kwargs["proxy"] = {"server": proxy_server}
    elif proxy is not None:
        kwargs["proxy"] = _proxy_settings(proxy)
    return kwargs


def _proxy_settings(proxy: ProxyConfig) -> dict[str, str]:
    """Patchright's ``ProxySettings`` for the caller's proxy: credentials in their own fields."""
    settings = {"server": proxy.server}
    if proxy.auth is not None:
        settings["username"], settings["password"] = proxy.auth
    return settings


def attach_read_only_guard(context: Any, url: str, opts: RenderOptions) -> None:
    """With ``opts.read_only``, route every request of ``context`` through the guard (#311).

    Call before the first ``new_page()``: a context route also covers popups. Aborts any
    non-GET request, and a top-level navigation outside the start URL's scope (another
    scheme, host or port, or a path outside ``url``'s path prefix). Both URLs are normalised
    first (host case, default port, userinfo, percent-encoding, dot segments). Everything
    else, including off-site GETs for subresources and iframes, continues. A verdict that
    raises fails closed (abort), so a malformed URL never stalls the request.
    """
    if not opts.read_only:
        return
    start = _scope(url)

    def handle(route: Any, request: Any) -> None:
        try:
            blocked = _read_only_blocks(request, start)
        except (ValueError, PwError):
            blocked = True
        if blocked:
            route.abort(_GUARD_ABORT_CODE)
        else:
            # fallback, not continue_: continue_ ends the handler chain, which would skip
            # the block_internal guard when that one is registered first (#240 b).
            route.fallback()

    context.route("**/*", handle)


def attach_internal_guard(context: Any, opts: RenderOptions) -> None:
    """With ``opts.block_internal``, abort every http(s) request to an internal address (#240 b).

    Call before the first ``new_page()``. Each http(s) request URL goes through
    ``utils._ssrf.resolve_pinned(seed_is_internal=False)``: an internal literal, an
    internal resolved answer (any one of several), a hostless URL, an unresolvable
    name, or a verdict that raises all abort (fail closed, unlike the httpx/curl
    guard, which fails open on an unresolvable name). Public hosts and non-http(s)
    schemes (``data:``, ``blob:``, ``about:``) call ``route.fallback()``, so this
    guard chains with ``read_only``'s whatever the registration order.

    The verdict is cached per (host, effective port) for the context's lifetime. This is
    the early layer that gives the page a clear ``ERR_BLOCKED_BY_CLIENT``; what routes
    miss (rebinding, redirect hops, workers, WebSockets) is left to the pinning proxy from
    ``proxy_for``. Details: ``RenderOptions.block_internal``.
    """
    if not opts.block_internal:
        return

    # Verdict per (host, effective port) for this context's lifetime, allow and deny alike.
    # resolve_pinned blocks on DNS with no timeout and this handler runs inline on the
    # dispatcher, so N subresources would otherwise resolve one after another. Weakens
    # nothing: the pinning proxy checks every connection again.
    verdicts: dict[tuple[str | None, int], bool] = {}

    def handle(route: Any, request: Any) -> None:
        try:
            blocked = _internal_blocks(str(request.url), verdicts)
        except Exception:  # fail closed on any verdict error (incl. a failed import)
            blocked = True
        if blocked:
            route.abort(_GUARD_ABORT_CODE)
        else:
            route.fallback()

    context.route("**/*", handle)


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _internal_blocks(url: str, verdicts: dict[tuple[str | None, int], bool]) -> bool:
    """Whether ``attach_internal_guard`` aborts ``url``; memoised in ``verdicts``."""
    # Lazy: _ssrf imports client, which imports _backends (see curl_backend.py). Called
    # inside the handler's try, so a failed import aborts instead of stalling the request.
    from polyfetch_scrape.utils._ssrf import resolve_pinned

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return False
    key = (parts.hostname, parts.port or _DEFAULT_PORTS[parts.scheme])
    if key not in verdicts:
        try:
            # None = hostless or unresolvable: no verified address, so fail closed.
            verdicts[key] = resolve_pinned(url, seed_is_internal=False) is None
        except ValueError:  # an internal address: a deny verdict, cached too
            verdicts[key] = True
    return verdicts[key]


def _scope(url: str) -> tuple[tuple[str, str, int | None], str]:
    """``((scheme, host, port), path)`` of ``url``, normalised the way a browser sends it."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""  # lowercased, userinfo dropped
    with contextlib.suppress(UnicodeError):
        host = host.encode("idna").decode("ascii")  # the browser sends IDN hosts as punycode
    path = posixpath.normpath(unquote(parts.path) or "/")
    return (scheme, host, parts.port or _DEFAULT_PORTS.get(scheme)), path


def _read_only_blocks(request: Any, start: tuple[tuple[str, str, int | None], str]) -> bool:
    if request.method != "GET":
        return True  # no form posts, beacons or other writes
    if not request.is_navigation_request() or not _is_top_level(request):
        return False
    origin, path = _scope(str(request.url))
    base = start[1].rstrip("/")
    in_scope = path.rstrip("/") == base or path.startswith(base + "/")
    return origin != start[0] or not in_scope


def _is_top_level(request: Any) -> bool:
    try:
        return request.frame.parent_frame is None
    except PwError:
        return True  # navigation issued before its frame exists: a popup's first request


def validate_storage_state(storage_state: str | Path | Mapping[str, Any] | None) -> None:
    """Fail fast with a named ``FetchError`` before any browser work.

    Patchright's own Python layer reads a ``storage_state`` *path* and ``json.loads()`` s it
    inside ``new_context()``, deep inside the attempt loop: a missing file raises a raw
    ``FileNotFoundError``, bad JSON a raw ``json.JSONDecodeError`` -- neither caught
    anywhere upstream, so either escapes ``fetch()`` / ``render_session()`` as an unhandled
    exception (a Rich traceback from the CLI) instead of the library's own typed error.
    Checking here, before ``sync_playwright()`` even starts, means a bad path costs nothing
    (no driver, no browser). A ``Mapping`` is already in memory, so it needs no file check.
    """
    if storage_state is None or isinstance(storage_state, Mapping):
        return
    path = Path(storage_state)
    try:
        text = path.read_text()
    except OSError as exc:
        raise FetchError(f"storage_state file not found or unreadable: {path}") from exc
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        raise FetchError(f"storage_state file is not valid JSON: {path}: {exc}") from exc


def apply_cookies(context: Any, opts: RenderOptions) -> None:
    """Seed ``opts.cookies`` on ``context`` BEFORE the first navigation.

    A targeted alternative to ``storage_state`` (context_kwargs, above) when all that's on
    hand is a session token rather than a full cookie/localStorage snapshot. No-op when empty.
    """
    if opts.cookies:
        context.add_cookies([dict(cookie) for cookie in opts.cookies])


def _merge_extra_headers(
    render_headers: Mapping[str, str] | None, fetch_headers: Mapping[str, str] | None
) -> dict[str, str] | None:
    """Union ``RenderOptions.extra_http_headers`` with ``fetch(headers=...)``.

    ``context.set_extra_http_headers()`` REPLACES the context's whole extra-header set on
    every call -- confirmed against a real Chromium request: a header set via
    ``new_context(extra_http_headers=...)`` did not reach the wire once a second
    ``set_extra_http_headers()`` call followed it. So this must be called **at most once**
    per context, with the full union computed here, rather than one caller's headers quietly
    replacing another's. ``fetch_headers`` wins on a key collision -- it is the more specific,
    per-call override. Returns ``None`` when neither side has anything to send (zero overhead,
    matching the no-headers default).
    """
    if not render_headers and not fetch_headers:
        return None
    merged = dict(render_headers) if render_headers else {}
    if fetch_headers:
        merged.update(fetch_headers)
    return merged


def _header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Case-insensitive lookup — ``headers`` may preserve the caller's own key casing."""
    if headers is None:
        return None
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _attempt_once(
    browser: Any,
    url: str,
    headers: Mapping[str, str] | None,
    timeout_ms: int,
    opts: RenderOptions,
    context_kwargs: dict[str, Any],
    policy: RetryPolicy,
) -> _Attempt:
    context = browser.new_context(**context_kwargs)
    attach_read_only_guard(context, url, opts)
    attach_internal_guard(context, opts)
    apply_cookies(context, opts)
    merged_headers = _merge_extra_headers(opts.extra_http_headers, headers)
    if merged_headers:
        context.set_extra_http_headers(merged_headers)
    page = context.new_page()
    console_errors, network_failures = attach_capture(page, opts)
    network_capture = attach_network_capture(context, page, opts)
    video = page.video if opts.record_video_dir is not None else None
    # A caller-supplied header override (set_extra_http_headers, above) wins on the wire;
    # otherwise the context's own user_agent (explicit --user-agent or a device preset) is
    # the cheap, already-known value — reading navigator.userAgent back would need a JS
    # round-trip for no gain. Neither set → the browser's own default; not surfaced (#198).
    request_user_agent = _header_value(headers, "user-agent") or cast(
        "str | None", context_kwargs.get("user_agent")
    )
    try:
        try:
            result = _run_page(
                page,
                url,
                timeout_ms,
                opts,
                policy,
                console_errors,
                network_failures,
                network_capture,
                request_user_agent,
            )
        finally:
            context.close()
            finalize_network_capture(network_capture)
    except Exception:
        # A terminal status (raise_for_terminal_status) or any other error escaped _run_page.
        # The context is already closed, so Patchright has finalized the video/HAR on disk —
        # no success Response will reference them, so delete the orphans before propagating.
        _discard_video(video)
        _discard_har(opts.record_har_path)
        raise
    return _finalize_har(_finalize_video(result, video), opts.record_har_path)


def _run_page(
    page: Any,
    url: str,
    timeout_ms: int,
    opts: RenderOptions,
    policy: RetryPolicy,
    console_errors: list[str],
    network_failures: list[dict[str, object]],
    network_capture: "_NetworkCapture | None",
    request_user_agent: str | None,
) -> _Attempt:
    """Navigate, check status/retry conditions, run actions/waits, and build the ``_Attempt``.

    Any ``PwError`` naming a crashed render target (goto, content read, actions/waits, or
    screenshot capture — #183) is treated as a retryable failed attempt, the same as a
    navigation timeout, instead of escaping raw; any other ``PwError`` is unaffected and
    keeps propagating exactly as before (see ``_is_crashed_target_error``).
    """
    try:
        try:
            # Navigate to "commit" and check the status before waiting for opts.wait_until:
            # a challenge page that keeps polling never reaches networkidle, and its 403
            # would otherwise surface only as a navigation timeout.
            response = page.goto(url, wait_until="commit", timeout=timeout_ms)
        except PwTimeoutError as exc:
            return _Attempt(None, None, exc)
        except PwError as exc:
            return _failed_navigation(exc, url)

        if response is None:
            return _Attempt(None, None, FetchError("patchright: no response object"))

        status = int(response.status)
        if should_retry(status, policy) or status in _FINGERPRINT_STATUSES:
            headers_map = {str(k).lower(): str(v) for k, v in dict(response.all_headers()).items()}
            # The response exists; let the document parse, then page.content() reads the
            # challenge/error page for the diagnostics.
            _settle_for_read(page, timeout_ms)
            resp_headers, body_excerpt = bounded_diagnostics(
                headers_map, _read_content(page, url, timeout_ms).encode("utf-8")
            )
            return _Attempt(
                None,
                status,
                None,
                parse_retry_after(headers_map.get("retry-after")),
                resp_headers,
                body_excerpt,
            )

        raise_for_terminal_status(status, url)
        if not is_success_status(status):
            _settle_for_read(page, timeout_ms)
            raise unsuccessful_status_error(
                status,
                url,
                dict(response.all_headers()),
                _read_content(page, url, timeout_ms).encode("utf-8"),
            )
        try:
            page.wait_for_load_state(opts.wait_until, timeout=timeout_ms)
        except PwTimeoutError as exc:
            return _Attempt(None, None, exc)
        blocked = _actions_and_waits(page, url, timeout_ms, opts, status, response)
        if blocked is not None:
            return blocked

        body = _read_content(page, url, timeout_ms).encode("utf-8")
        all_headers = _headers_of(response)
        blocked = _soft_block_attempt(status, body, all_headers)
        if blocked is not None:
            return blocked
        screenshots = {s.name: capture_screenshot(page, s.target) or b"" for s in opts.screenshots}
        return _Attempt(
            Response(
                url=str(page.url),
                status=status,
                headers=all_headers,
                body=body,
                content_type=all_headers.get("content-type"),
                backend="patchright",
                permanent_redirect_to=permanent_redirect_target(status, all_headers, str(page.url)),
                screenshot=capture_screenshot(page, opts.screenshot),
                console_errors=console_errors,
                network_failures=network_failures,
                screenshots=screenshots,
                request_user_agent=request_user_agent,
                redirect_to=redirect_target(status, all_headers, str(page.url)),
                network_log=network_capture.entries if network_capture is not None else [],
                network_log_truncated=network_capture.truncated
                if network_capture is not None
                else False,
            ),
            None,
            None,
        )
    except PwError as exc:
        if _is_crashed_target_error(exc):
            return _Attempt(None, None, exc)
        raise


def _actions_and_waits(
    page: Any, url: str, timeout_ms: int, opts: RenderOptions, status: int, response: Any
) -> "_Attempt | None":
    """Run the render actions and waits; None when they finish.

    A 2xx challenge page never satisfies the caller's action or wait (#478): on a timeout the
    page in hand is checked like any other, and a match comes back as the soft block it is.
    Anything else, a failed read included, re-raises the original timeout; only a crashed
    render target escapes as itself, so ``_run_page`` still retries it.
    """
    try:
        _apply_actions(page, opts.actions, timeout_ms)
        _apply_waits(page, opts, timeout_ms)
    except PwTimeoutError as timeout:
        try:
            body = _read_content(page, url, timeout_ms).encode("utf-8")
        except (PwError, FetchError) as read_error:
            if isinstance(read_error, PwError) and _is_crashed_target_error(read_error):
                raise
            raise timeout from None
        blocked = _soft_block_attempt(status, body, _headers_of(response))
        if blocked is None:
            raise
        return blocked
    return None


def _headers_of(response: Any) -> dict[str, str]:
    """The navigation response's headers as a plain ``str`` dict."""
    return {str(k): str(v) for k, v in dict(response.all_headers()).items()}


def _soft_block_attempt(status: int, body: bytes, headers: dict[str, str]) -> "_Attempt | None":
    """A soft-block ``_Attempt`` when the page reads as a challenge or empty 2xx, else None."""
    if not is_suspected_soft_block("GET", status, body, headers.get("content-type"), headers):
        return None
    resp_headers, excerpt = bounded_diagnostics(headers, body)
    return _Attempt(None, status, None, None, resp_headers, excerpt, soft_block=True)


def _settle_for_read(page: Any, timeout_ms: int) -> None:
    """Wait for an error or challenge page to parse before reading it for diagnostics.

    ``goto`` returns at "commit", before the body arrives. A timeout here is ignored: the
    status is already known, and ``_read_content`` reads whatever has loaded.
    """
    with contextlib.suppress(PwTimeoutError):
        page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)


# Patchright's message when page.content() runs while a client-side redirect is replacing the
# document, e.g. a DOMContentLoaded-then-redirect to a login wall (#256).
_NAVIGATING_MARKER = "page is navigating"


def _read_content(page: Any, url: str, timeout_ms: int) -> str:
    """``page.content()``, tolerant of a client-side redirect in flight (#256).

    On Patchright's "page is navigating" error, wait for the new document's load state and
    read once more — the same page ``--wait-until networkidle`` would have settled on. If it
    is still unreadable, raise a ``FetchError`` naming the cause instead of the raw error --
    UNLESS a render target crashed during that wait/re-read (#183 review): that ``PwError``
    is re-raised unwrapped so ``_run_page``'s own crash handling sees it and retries, instead
    of it being buried inside a generic ``FetchError`` that would never be recognized as
    retryable. Any other Patchright error propagates unchanged.
    """
    try:
        return page.content()
    except PwError as exc:
        if _NAVIGATING_MARKER not in str(exc):
            raise
    try:
        page.wait_for_load_state(timeout=timeout_ms)
        return page.content()
    except PwError as exc:
        if _is_crashed_target_error(exc):
            raise
        raise FetchError(
            "patchright: the page kept navigating while being read (client-side redirect);"
            f" try --wait-until networkidle: {url}"
        ) from exc


def _finalize_video(result: _Attempt, video: Any) -> _Attempt:
    """Attach the finished video path to a success response, or delete it on failure.

    Patchright only writes the video file on ``context.close()``, so this must run
    AFTER close (``_attempt_once`` calls it once the context is closed).
    """
    if video is None:
        return result
    if result.response is not None:
        path = Path(video.path())
        return replace(result, response=replace(result.response, video_path=path))
    _discard_video(video)
    return result


def _discard_video(video: Any) -> None:
    """Delete a recorded video that no successful ``Response`` will reference (best-effort)."""
    if video is not None:
        with contextlib.suppress(Exception):
            video.delete()


def _finalize_har(result: _Attempt, har_path: str | Path | None) -> _Attempt:
    """Attach the finished HAR path to a success response, or delete it on failure.

    Patchright only writes the HAR file on ``context.close()`` — the same lifecycle trap as
    the video path (#199) — so this must run AFTER close (``_attempt_once`` calls it once the
    context is closed). Unlike the video, ``record_har_path`` is the exact destination the
    caller chose, so there's no live-driver lookup to make; this just decides whether to keep
    or discard the file Patchright already wrote there.
    """
    if har_path is None:
        return result
    if result.response is not None:
        return replace(result, response=replace(result.response, har_path=Path(har_path)))
    _discard_har(har_path)
    return result


def _discard_har(har_path: str | Path | None) -> None:
    """Delete a recorded HAR that no successful ``Response`` will reference (best-effort)."""
    if har_path is not None:
        with contextlib.suppress(Exception):
            Path(har_path).unlink(missing_ok=True)


def _record_console(msg: Any, sink: list[str]) -> None:
    if msg.type == "error":
        sink.append(str(msg.text))


def _record_pageerror(err: Any, sink: list[str]) -> None:
    sink.append(str(err))


def _record_request_failure(req: Any, sink: list[dict[str, object]]) -> None:
    sink.append({"url": str(req.url), "error": str(req.failure)})


def _record_bad_response(resp: Any, sink: list[dict[str, object]]) -> None:
    if int(resp.status) >= 400:
        sink.append({"url": str(resp.url), "status": int(resp.status)})


def attach_capture(page: Any, opts: RenderOptions) -> tuple[list[str], list[dict[str, object]]]:
    """Register opt-in console/network listeners; return the (still-filling) capture lists.

    A headless capture reflects only THIS process's network — a cross-origin failure a real user
    hits (CORS / extension / proxy) can succeed here and read clean. Force a known failure to
    trust it (AGENT_LEARNINGS: "Headless console/network capture only reflects the runner's own
    network").
    """
    console_errors: list[str] = []
    network_failures: list[dict[str, object]] = []
    if opts.capture_console:
        page.on("console", partial(_record_console, sink=console_errors))
        page.on("pageerror", partial(_record_pageerror, sink=console_errors))
    if opts.capture_network_failures:
        page.on("requestfailed", partial(_record_request_failure, sink=network_failures))
        page.on("response", partial(_record_bad_response, sink=network_failures))
    return console_errors, network_failures


# Bounds for RenderOptions.capture_network (#182): an untrusted page must not be able to grow
# the capture without limit. 1000/1000 is generous for a single render/session while staying
# far below anything that would matter for memory; 2 KB mirrors FingerprintBlock.body_excerpt.
_MAX_NETWORK_ENTRIES = 1000
_MAX_SSE_MESSAGES = 1000
_SSE_DATA_MAX_BYTES = 2048


@dataclass
class _NetworkCapture:
    """Mutable state shared by the CDP Network-domain handlers below.

    ``entries`` is the SAME list object exposed as ``Response.network_log`` /
    ``RenderSession.network_log`` — handlers append into it directly, so it fills live.
    ``truncated`` flips to ``True`` once the request-count or SSE-message-count cap is hit;
    callers still get everything captured up to that point, just not silently-incomplete data
    with no indication a cap was hit.
    """

    entries: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    truncated: bool = False
    by_request_id: dict[str, dict[str, object]] = field(
        default_factory=dict[str, dict[str, object]], repr=False
    )
    sse_count: int = field(default=0, repr=False)


def _cdp_on_request_will_be_sent(params: dict[str, Any], capture: _NetworkCapture) -> None:
    """One entry per HOP, not per requestId: CDP reuses the SAME requestId across an entire
    redirect chain, and a later call carries ``redirectResponse`` describing the hop that
    just finished (verified against real Chromium: ``responseReceived`` fires only once, for
    the FINAL hop). A naive "skip repeats for this requestId" dedup therefore keeps only the
    first hop's URL and later has the final hop's status written onto it -- a 302->302->200
    chain would misreport as one entry, ``{url: "/start", status: 200}``, with "/hop2" and
    "/final" never appearing (#182 review).

    So: a repeat carrying ``redirectResponse`` finalizes the hop currently tracked for this
    requestId (status + duration from the redirect response, plus ``redirected_to`` naming
    the next hop) before starting a fresh entry for the new URL -- each hop counts against
    the entry cap on its own.
    """
    request_id = str(params["requestId"])
    redirect_response = params.get("redirectResponse")
    current = capture.by_request_id.get(request_id)
    if redirect_response is not None and current is not None:
        current["status"] = int(redirect_response["status"])
        if current["duration_ms"] is None:
            current["duration_ms"] = _network_duration_ms(current, float(params["timestamp"]))
        current["redirected_to"] = str(params["request"]["url"])
        del capture.by_request_id[request_id]  # this hop is done; a new one is tracked below
    elif current is not None:
        return  # a repeat without redirectResponse for an in-flight hop -- not expected; ignore
    if len(capture.entries) >= _MAX_NETWORK_ENTRIES:
        capture.truncated = True
        return
    entry: dict[str, object] = {
        "url": str(params["request"]["url"]),
        "method": str(params["request"]["method"]),
        "resource_type": str(params.get("type", "Other")),
        "status": None,
        "error": None,
        "start_ms": float(params["timestamp"]) * 1000,
        "duration_ms": None,
        "sse_messages": [],
    }
    capture.by_request_id[request_id] = entry
    capture.entries.append(entry)


def _cdp_on_response_received(params: dict[str, Any], capture: _NetworkCapture) -> None:
    entry = capture.by_request_id.get(str(params["requestId"]))
    if entry is not None:
        entry["status"] = int(params["response"]["status"])


def _network_duration_ms(entry: dict[str, object], end_timestamp: float) -> float:
    return (end_timestamp * 1000) - cast(float, entry["start_ms"])


def _cdp_on_loading_finished(params: dict[str, Any], capture: _NetworkCapture) -> None:
    entry = capture.by_request_id.get(str(params["requestId"]))
    if entry is not None and entry["duration_ms"] is None:
        entry["duration_ms"] = _network_duration_ms(entry, float(params["timestamp"]))


def _cdp_on_loading_failed(params: dict[str, Any], capture: _NetworkCapture) -> None:
    entry = capture.by_request_id.get(str(params["requestId"]))
    if entry is None:
        return
    entry["error"] = str(params.get("errorText") or "unknown error")
    if entry["duration_ms"] is None:
        entry["duration_ms"] = _network_duration_ms(entry, float(params["timestamp"]))


def _cdp_on_event_source_message(params: dict[str, Any], capture: _NetworkCapture) -> None:
    """SSE frames nest under their request's ``sse_messages`` — correlated by requestId."""
    entry = capture.by_request_id.get(str(params["requestId"]))
    if entry is None:
        return
    if capture.sse_count >= _MAX_SSE_MESSAGES:
        capture.truncated = True
        return
    data = str(params.get("data", ""))
    encoded = data.encode("utf-8")
    if len(encoded) > _SSE_DATA_MAX_BYTES:
        data = encoded[:_SSE_DATA_MAX_BYTES].decode("utf-8", errors="ignore") + "…(truncated)"
    cast("list[dict[str, object]]", entry["sse_messages"]).append(
        {
            "event": str(params.get("eventName", "message")),
            "data": data,
            "timestamp_ms": float(params["timestamp"]) * 1000,
        }
    )
    capture.sse_count += 1


def attach_network_capture(context: Any, page: Any, opts: RenderOptions) -> _NetworkCapture | None:
    """Opt-in CDP Network-domain capture (#182): a bounded per-request log, including SSE.

    Returns ``None`` (no CDP session opened at all) when ``opts.capture_network`` is unset —
    zero overhead, matching the other opt-in captures above.

    Uses a SEPARATE CDP session (``context.new_cdp_session(page)``) that sends only
    ``Network.enable`` — never ``Runtime.enable``, ``Console.enable``, or ``Page.enable``, the
    specific leaks Patchright's own stealth model patches around (see the installed
    ``patchright`` package's own README, "Patches" section). Three independent checks, each
    guarding a different claim:

    - the exact ``cdp.send`` calls are pinned by a unit test — this is what actually guards
      against ``Runtime.enable``/``Console.enable``/``Page.enable`` ever being sent;
    - a real-browser e2e confirms ``navigator.webdriver`` / ``window.chrome`` (read via a DOM
      attribute a fixture page writes itself — ``page.evaluate`` runs in an isolated world
      under Patchright and can't read page-script globals back) are unaffected by turning
      capture on — a narrower, real-browser sanity check of those two specific signals, not a
      substitute for the unit test above, and not a general detectability guarantee (see the
      UNVERIFIED note below);
    - a real-browser e2e confirms this coexists with HAR recording, ``page.route``, and
      ``attach_capture``'s own ``page.on(...)`` listeners on the same page — both of those
      already drive Playwright's own internal CDP session's Network domain, so this is a
      second, independent attachment to the same domain, not a new category of signal.

    Detectability by anti-automation fingerprinting scripts beyond the two signals checked
    above is UNVERIFIED — no broader detection-suite probe (e.g. a full Brotector run) has
    been done.
    """
    if not opts.capture_network:
        return None
    capture = _NetworkCapture()
    cdp = context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.on("Network.requestWillBeSent", partial(_cdp_on_request_will_be_sent, capture=capture))
    cdp.on("Network.responseReceived", partial(_cdp_on_response_received, capture=capture))
    cdp.on("Network.loadingFinished", partial(_cdp_on_loading_finished, capture=capture))
    cdp.on("Network.loadingFailed", partial(_cdp_on_loading_failed, capture=capture))
    cdp.on(
        "Network.eventSourceMessageReceived",
        partial(_cdp_on_event_source_message, capture=capture),
    )
    return capture


def finalize_network_capture(capture: "_NetworkCapture | None") -> None:
    """Mark any entry still open when the context closed (#182 review): no ``responseReceived``
    or ``loadingFailed`` ever arrived for it, because the context closed mid-request. Call
    once, right after ``context.close()`` — no further CDP events can fire after that, so this
    is the correct, final point to resolve what's left rather than leaving it silently
    ``{status: None, error: None, duration_ms: None}`` forever. No-op for ``None`` (capture
    off) and for any entry that already finished normally.
    """
    if capture is None:
        return
    for entry in capture.entries:
        if entry["status"] is None and entry["error"] is None:
            entry["error"] = "unfinished at close"


def _apply_actions(page: Any, actions: tuple[RenderAction, ...], timeout_ms: int) -> None:
    """Run scripted actions in order before waiting/capture (drive → settle → capture)."""
    for action in actions:
        if action.verb == "click":
            page.click(action.selector, timeout=timeout_ms)
        elif action.verb == "click_text":
            page.get_by_text(action.text).click(timeout=timeout_ms)
        elif action.verb == "fill":
            page.fill(action.selector, action.value, timeout=timeout_ms)
        elif action.verb == "type":
            # Char-by-char so a framework-controlled input's onChange actually fires (#177).
            page.locator(action.selector).press_sequentially(action.value, delay=action.ms)
        elif action.verb == "wait_for_selector":
            page.wait_for_selector(action.selector, timeout=timeout_ms)
        elif action.verb == "wait_ms":
            page.wait_for_timeout(action.ms)


def _apply_waits(page: Any, opts: RenderOptions, timeout_ms: int) -> None:
    """Wait for a selector and/or a JS predicate before capture (both optional)."""
    if opts.wait_for_selector is not None:
        page.wait_for_selector(opts.wait_for_selector, timeout=timeout_ms)
    if opts.wait_for_function is not None:
        page.wait_for_function(opts.wait_for_function, timeout=timeout_ms)


def capture_screenshot(page: Any, target: str | None) -> bytes | None:
    """Capture a PNG: ``"viewport"``, ``"full_page"``, or an element shot for a CSS selector.

    ``"full_page"`` captures the whole scrollable page (patchright >= 1.61.2 writes the
    full image; older builds wrote 0 bytes on very tall pages). On an ``is_mobile``
    emulated device it clips to the viewport rather than scrolling.
    """
    if target is None:
        return None
    if target == "viewport":
        return page.screenshot()
    if target == "full_page":
        return page.screenshot(full_page=True)
    return page.locator(target).screenshot()
