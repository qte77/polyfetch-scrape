"""Browser-tier render controls, grouped into one options object for ``fetch()``."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

WaitUntil = Literal["domcontentloaded", "load", "networkidle"]
ActionVerb = Literal["click", "click_text", "fill", "type", "wait_for_selector", "wait_ms"]
ColorScheme = Literal["light", "dark", "no-preference"]
HarMode = Literal["full", "minimal"]
HarContent = Literal["omit", "embed", "attach"]


@dataclass(frozen=True, slots=True)
class RenderAction:
    """One scripted step run on the patchright tier *before* capture.

    - ``click`` (selector) / ``click_text`` (text): click an element.
    - ``fill`` (selector, value): set ``value`` on an input in one shot.
    - ``type`` (selector, value, ms): type ``value`` character-by-character with an
      optional ``ms`` per-key delay. Prefer this over ``fill`` on **framework-controlled
      inputs** (React/Vue/Svelte): ``fill`` sets the DOM value without firing the
      ``keydown``/``input`` events the framework's ``onChange`` listens for, so its state
      stays stale and the submit silently carries empty or old values.
    - ``wait_for_selector`` (selector): block until the selector appears.
    - ``wait_ms`` (ms): fixed pause, for SPAs that settle on a timer.
    """

    verb: ActionVerb
    selector: str | None = None
    text: str | None = None
    value: str | None = None
    ms: int | None = None


@dataclass(frozen=True, slots=True)
class Screenshot:
    """One named screenshot taken **after** the render (waits/actions have run).

    - ``target``: ``"viewport"``, ``"full_page"`` (whole scrollable page), or a CSS
      selector (element shot — must match a single element), same as
      ``RenderOptions.screenshot``.

    Collected into ``Response.screenshots`` keyed by ``name``.
    """

    name: str
    target: str = "viewport"


@dataclass(frozen=True, slots=True)
class RenderOptions:
    """Patchright-tier controls for ``fetch(url, render=...)``.

    Ignored by the httpx / curl_cffi tiers (they don't run a browser).

    - ``wait_until``: page-load milestone before capture (``"networkidle"`` lets XHR settle).
    - ``wait_for_selector``: wait for this selector before capture.
    - ``wait_for_function``: wait until this JS predicate returns truthy (post-hydration values).
    - ``screenshot``: ``"viewport"``, ``"full_page"`` (whole scrollable page), or a CSS
      selector (element shot) → PNG bytes on ``Response.screenshot``.
    - ``actions``: ``RenderAction`` steps (click/fill/…) run **in order, before** the
      waits/capture — drive the page, then settle, then capture.
    - ``screenshots``: ``Screenshot(name, target)`` captures taken after the waits →
      ``Response.screenshots`` (``dict[name, PNG bytes]``); complements the single ``screenshot``.
    - ``capture_console``: collect console + uncaught-JS errors onto ``Response.console_errors``.
    - ``capture_network_failures``: collect failed requests + HTTP ``>= 400`` responses onto
      ``Response.network_failures``. Both off by default (zero overhead unless asked).
    - ``device``: either a Patchright device preset **name** (e.g. ``"iPhone 13"``) or a full
      custom bundle as a mapping (``user_agent``/``viewport``/``is_mobile``/``has_touch``/
      ``device_scale_factor``/...) for a device the registry does not carry. Spread at
      ``new_context()`` time. An unknown preset name raises ``ValueError`` naming the
      available presets.
    - ``viewport`` / ``color_scheme`` / ``user_agent`` / ``locale``: emulation set at
      ``new_context()`` time; explicit values override anything ``device`` set. These are
      also changeable post-hoc on ``.page`` for the scripting substrate (``render_session``) —
      set them here for the uniform, one-shot ``fetch()`` path.
    - ``record_video_dir`` / ``record_video_size``: record a VP8 ``.webm`` of the session into
      this directory; the finished file's path lands on ``Response.video_path``. Patchright only
      finalizes the file on ``context.close()``, so the path is unavailable until the attempt
      completes.
    - ``record_har_path`` (+ ``record_har_mode``, ``record_har_content``): record a HAR 1.2 file
      of every request the session makes to this exact file path; the path lands on
      ``Response.har_path`` once the attempt completes (same context-close finalization timing
      as the video). Defaults to the smaller, safer capture: ``"minimal"`` mode (skips resources
      not needed to replay the page) and ``"omit"`` content (no response bodies).
      **Security:** a HAR records every request/response header, including ``Cookie`` and
      ``Authorization`` — treat a HAR as a credentials-bearing artifact once an authenticated
      session is in play, and never commit or share one uninspected.
    - ``headless``: launch Chromium headless (default) or headed. A headed launch is heavier
      but clears some anti-bot challenges a headless launch never does (#190) — on a
      display-less host (e.g. CI) run it under ``xvfb-run -a`` to stay unattended. Also
      threads through ``render_session``/``RenderSession``.
    - ``browser_args``: extra Chromium command-line flags, passed unchanged to the launch
      (``chromium.launch(args=...)``), e.g. ``("--lang=de",)``. A pass-through only:
      polyfetch neither picks nor validates flags, and a flag Chromium rejects surfaces as
      Chromium's own error. Unlike the other options here it is not silently ignored when
      no browser can run: ``fetch()`` raises ``ValueError`` if the tier range excludes
      patchright (#333).
    - ``storage_state``: a Playwright storage-state path or mapping (cookies + localStorage),
      applied at ``new_context()`` time so the session is authenticated from the **first**
      navigation. Capture one with ``RenderSession.save_storage_state(path)``, then reuse it
      non-interactively. **Security:** a storage-state file holds live session credentials —
      handle it like the HAR/video outputs above, never commit or share one uninspected. A
      path that doesn't exist, can't be read, or isn't valid JSON raises ``FetchError`` naming
      it, checked **before** any browser work (Patchright's own loader raises a raw
      ``FileNotFoundError``/``json.JSONDecodeError`` for this, uncaught, deep inside
      ``new_context()`` — the eager check here replaces that).
    - ``cookies``: cookie dicts (Playwright's ``add_cookies`` shape, e.g.
      ``{"name": ..., "value": ..., "url": ...}``) added to the context **before** the first
      navigation — a targeted alternative to a full ``storage_state`` when all that's on hand
      is a session token. Composes with ``storage_state``: a cookie with a different
      name/domain/path is additive alongside it, one with the same identity overwrites it
      (Playwright's own ``add_cookies`` upsert semantics). Sessions are per-origin: a cookie or
      storage state captured for one origin does not authenticate a different subdomain.
    - ``extra_http_headers``: headers sent with every request on this context (e.g. a bearer
      ``Authorization`` token), mirroring ``fetch(headers=...)`` for the browser tier. When
      ``fetch(headers=...)`` is *also* given, the two are merged — ``fetch(headers=...)`` wins
      per key — rather than one silently replacing the other (Patchright's
      ``set_extra_http_headers`` replaces the whole header set on every call; see
      ``_backends/patchright_backend.py``'s ``_merge_extra_headers``). These headers are sent to
      **every** origin the page contacts, so an ``Authorization`` bearer here can leak to
      third-party CDNs/analytics the page loads — prefer a narrower mechanism when that matters.
    - ``capture_network``: collect a bounded per-request log (url/method/resource_type/status/
      failure reason/timing) onto ``Response.network_log`` / ``RenderSession.network_log``,
      **including SSE** (``EventSource``) message frames nested under their request's
      ``sse_messages`` — the one gap ``capture_network_failures`` doesn't cover (that one is
      failures-only, with a minimal ``{url, error}``/``{url, status}`` shape; keep using it when
      all you need is "did anything fail"). A redirect chain records **one entry per hop**
      (CDP reuses one requestId across the whole chain) — each finished hop gets a
      ``redirected_to`` naming the next hop's URL; a request still open when the context
      closes gets ``error: "unfinished at close"`` instead of staying silently unresolved.
      Uses a *separate* CDP session sending only ``Network.enable`` — never
      ``Runtime.enable``/``Console.enable``/``Page.enable``, the two leaks Patchright's own
      stealth model specifically patches (its README's "Patches" section); **guarded by a unit
      test pinning the exact ``cdp.send`` calls** — a real-browser check additionally confirms
      ``navigator.webdriver``/``window.chrome`` are unaffected by turning this on (a narrower
      sanity check of those two signals specifically, not a general detectability guarantee),
      and that this coexists with HAR recording, ``page.route``, and
      ``capture_network_failures``. Off by default (zero overhead). Bounded: at most 1000
      request entries (each redirect hop counts on its own) and 1000 SSE messages (cumulative)
      per session — ``Response``/``RenderSession``'s ``network_log_truncated`` flips to
      ``True`` once either cap is hit. SSE ``data`` is truncated to 2 KB per message,
      mirroring ``FingerprintBlock.body_excerpt``. **Never records request/response bodies or
      header values** (nothing header-shaped is read, so there's nothing to redact, unlike the
      HAR/diagnostics paths that explicitly redact ``Set-Cookie``). Detectability by
      anti-automation fingerprinting scripts beyond the two signals checked above is
      UNVERIFIED.
    - ``read_only``: survey an untrusted page without changing anything (#311). Every
      http(s) request of the context is routed: a non-GET request (a form post, a beacon, an
      API write) is aborted, and so is a top-level navigation outside the start URL's scope
      (another scheme, host or port, or a path outside the start path's prefix; no start
      path scopes the whole host). GETs for subresources and iframes continue. Service
      workers are blocked, so their requests do not bypass the route. Not covered: a redirect the
      browser follows after an allowed request, and WebSocket traffic. A guard, not a
      sandbox: the page's scripts still run. Off by default.
    - ``block_internal``: abort every http(s) request of the context whose host is an
      internal address (#240 part b), so a page cannot make the browser reach loopback,
      link-local or cloud-metadata (169.254.169.254, 100.100.100.200), private or
      otherwise non-global addresses (IPv4-mapped IPv6 included). Each request URL is
      resolved through the shared SSRF guard; an unresolvable or hostless URL, or a guard
      error, aborts too (fail closed). The verdict is cached per host and effective port for the
      context's lifetime (rebinding is open anyway). Service workers are blocked so their
      requests do not bypass the route. Composes with ``read_only``. No-op on the
      httpx/curl_cffi tiers. Not covered, so it is a guard and not a sandbox: DNS rebinding
      (the guard resolves, then Chromium resolves again); redirect hops after the first URL
      (a route handler sees only that URL, so a public host answering 30x to an internal
      address gets past); WebSocket and WebRTC traffic; shared workers, which are never
      intercepted (the driver detaches non-page, non-service-worker targets; verified in
      patchright 1.64.4 ``coreBundle.js`` ~42070-42105); some paused requests the driver
      continues without any route (no frame or no networkId, ``coreBundle.js`` ~39297 and
      ~39372; trigger, e.g. keepalive or beacon requests from a removed iframe, is
      inferred); ``<link rel=preconnect>`` to an internal host, which may open a TCP
      connection without any routed request (inferred); and requests the guard misses are
      still sent. A pinning CONNECT proxy is the full fix. Off by default.
    """

    wait_until: WaitUntil = "domcontentloaded"
    wait_for_selector: str | None = None
    wait_for_function: str | None = None
    screenshot: str | None = None
    actions: tuple[RenderAction, ...] = ()
    screenshots: tuple[Screenshot, ...] = ()
    capture_console: bool = False
    capture_network_failures: bool = False
    viewport: tuple[int, int] | None = None
    device: str | Mapping[str, Any] | None = None
    color_scheme: ColorScheme | None = None
    user_agent: str | None = None
    locale: str | None = None
    record_video_dir: str | Path | None = None
    record_video_size: tuple[int, int] | None = None
    record_har_path: str | Path | None = None
    record_har_mode: HarMode = "minimal"
    record_har_content: HarContent = "omit"
    headless: bool = True
    browser_args: tuple[str, ...] = ()
    storage_state: str | Path | Mapping[str, Any] | None = None
    cookies: tuple[Mapping[str, Any], ...] = ()
    extra_http_headers: Mapping[str, str] | None = None
    capture_network: bool = False
    read_only: bool = False
    block_internal: bool = False
