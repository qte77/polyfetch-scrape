"""Managed, interactive Patchright session for multi-step SPA flows.

The browser tier's ``fetch(url, render=...)`` is single-shot: one linear
``RenderOptions(actions=...)`` sequence, one capture, teardown. A genuine
interactive flow (act → assert → act, branch on the DOM) needs a live ``Page``.
``render_session`` provides that as a context manager, reusing the browser tier's
console/network capture and screenshot helpers, so consumers stop re-hand-rolling
raw Patchright launch/teardown/capture boilerplate.

Chromium-only; headless by default, consistent with the patchright fetch tier —
``headless=False`` launches headed instead (#190).

NOTE: like the fetch-tier capture, ``console_errors`` / ``network_failures``
reflect only THIS process's network — a cross-origin failure a real user hits
(CORS / extension / proxy) can succeed here and read clean.
"""

import contextlib
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from patchright.sync_api import Error as PwError
from patchright.sync_api import TimeoutError as PwTimeoutError
from patchright.sync_api import sync_playwright

from polyfetch_scrape._backends import is_success_status
from polyfetch_scrape._backends._fingerprint import fingerprint_report
from polyfetch_scrape._backends.patchright_backend import (
    apply_cookies,
    attach_capture,
    attach_internal_guard,
    attach_network_capture,
    attach_read_only_guard,
    capture_screenshot,
    context_kwargs,
    finalize_network_capture,
    launch_chromium,
    launch_persistent_chromium,
    navigation_failure,
    proxy_for,
    validate_storage_state,
)
from polyfetch_scrape._platform import ensure_browser_tier_supported
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.render_options import (
    ColorScheme,
    HarContent,
    HarMode,
    RenderOptions,
    WaitUntil,
)


class RenderSession:
    """A managed Patchright session for an interactive multi-step flow (``render_session(url)``).

    A live ``Page`` with act→assert→act methods. Console + network-failure capture is
    always on (``console_errors`` / ``network_failures``); ``shot(name)`` collects named PNG
    bytes into ``screenshots``. On an exception inside the ``with`` block a ``"exception"``
    screenshot is captured before teardown.

    ``device``/``viewport``/``color_scheme``/``user_agent``/``locale`` set emulation at
    ``new_context()`` time (mirrors ``RenderOptions``). ``viewport`` is a plain
    ``(width, height)`` pixel tuple, e.g. ``(1280, 720)`` — not a ``RenderOptions``/dict.
    ``record_video_dir`` (+ optional ``record_video_size``, also a ``(width, height)`` tuple)
    records a VP8 ``.webm``; the finished path lands on ``RenderSession.video_path`` once the
    ``with`` block exits (Patchright finalizes the file on context close, not before).

    ``record_har_path`` (+ optional ``record_har_mode``, ``record_har_content``) records a
    HAR 1.2 file of every request the session makes, at that exact path; it lands on
    ``RenderSession.har_path`` once the ``with`` block exits (same context-close timing as the
    video). Defaults to ``"minimal"`` mode and ``"omit"`` content (no response bodies).
    **Security:** a HAR records every request/response header, including ``Cookie`` and
    ``Authorization`` — treat it as a credentials-bearing artifact once an authenticated
    session is in play.

    ``timeout`` (seconds) is applied both to the ``RenderSession`` convenience methods
    (``click``, ``fill``, ``wait_for_selector``, ...) and, via ``page.set_default_timeout`` /
    ``set_default_navigation_timeout``, to raw calls on ``s.page`` — so a direct
    ``s.page.locator(...).click()`` honors the same budget instead of Playwright's own
    30000ms default.

    ``headless`` (default ``True``) launches Chromium headless; ``headless=False`` launches
    headed, which clears some anti-bot challenges a headless launch never does (#190) — on a
    display-less host (e.g. CI) run it under ``xvfb-run -a`` to stay unattended.

    ``storage_state`` / ``cookies`` resume a session **authenticated from the first
    navigation** — capture one out of band with ``RenderSession.save_storage_state(path)``,
    then reuse it non-interactively instead of logging in again every run. Sessions are
    per-origin: a cookie or storage state captured for one origin does not authenticate a
    different subdomain. ``extra_http_headers`` sends headers (e.g. a bearer token) with
    every request on this context; it is sent to **every** origin the page contacts, so an
    ``Authorization`` bearer here can leak to third-party CDNs/analytics the page loads.
    **Security:** a storage-state file holds live session credentials — handle it like the
    HAR/video outputs above, never commit or share one uninspected.

    ``capture_network=True`` additionally records a bounded per-request log onto
    ``s.network_log`` — url/method/resource_type/status/failure reason/timing, with SSE
    (``EventSource``) message frames nested under their request's ``sse_messages`` (the gap
    ``network_failures`` doesn't cover; that one stays failures-only). A redirect chain
    records one entry per hop, each naming the next hop via ``redirected_to``; a request
    still open at teardown gets ``error: "unfinished at close"``. Via a *separate* CDP
    session sending only ``Network.enable`` — guarded by a unit test pinning the exact
    ``cdp.send`` calls, never any domain Patchright's own stealth model avoids. Bounded at
    1000 request entries (each hop counts on its own) and 1000 SSE messages (cumulative) per
    session; ``s.network_log_truncated`` flips to ``True`` once either cap is hit. Never
    records request/response bodies or header values. Off by default (zero overhead).

    ``read_only=True`` surveys an untrusted page without changing anything (#311): a
    non-GET request is aborted, so is a top-level navigation outside the start URL's scope
    (scheme, host, port and path prefix), and service workers are blocked. ``submit()`` of
    a POST form then does nothing on the server. Scope and gaps: ``RenderOptions.read_only``.

    ``block_internal=True`` keeps the page off internal addresses (loopback, link-local,
    private, metadata IPs) through a route guard and a pinning proxy that lives as long as
    the session (#240 b, #355), and keeps WebRTC off UDP outside that proxy (#443); it
    composes with ``read_only``. Scope: ``RenderOptions.block_internal``.

    ``user_data_dir`` keeps a Chromium profile in that directory across runs (#292), so a
    site that rotates its session tokens keeps working where a saved storage state goes
    stale. The profile holds credentials for every site used in it: keep the directory
    private. One run per profile at a time. It refuses ``storage_state`` (the profile is the
    state), and ``read_only`` and ``block_internal``: a service worker kept in the profile
    from an earlier run would get past their guards.

    Use as a context manager::

        with render_session(url) as s:
            s.click_text("Live")
            s.wait_for_selector("input:not([disabled])")
            s.fill("input", "hello"); s.submit()
            s.shot("after")
        # auto: console/network capture on s.console_errors / s.network_failures,
        #       screenshot-on-exception, teardown, s.video_path / s.har_path if recording.
    """

    def __init__(
        self,
        url: str,
        *,
        wait_until: WaitUntil = "domcontentloaded",
        timeout: float = 30.0,
        device: str | Mapping[str, Any] | None = None,
        viewport: tuple[int, int] | None = None,
        color_scheme: ColorScheme | None = None,
        user_agent: str | None = None,
        locale: str | None = None,
        record_video_dir: str | Path | None = None,
        record_video_size: tuple[int, int] | None = None,
        record_har_path: str | Path | None = None,
        record_har_mode: HarMode = "minimal",
        record_har_content: HarContent = "omit",
        headless: bool = True,
        storage_state: str | Path | Mapping[str, Any] | None = None,
        cookies: tuple[Mapping[str, Any], ...] = (),
        extra_http_headers: Mapping[str, str] | None = None,
        capture_network: bool = False,
        read_only: bool = False,
        block_internal: bool = False,
        user_data_dir: str | Path | None = None,
    ) -> None:
        if not (math.isfinite(timeout) and timeout >= 0):  # as fetch() checks it (#424)
            raise FetchError(f"timeout must be finite and 0 or more, got {timeout}")
        if user_data_dir is not None:
            if not str(user_data_dir):  # Patchright would use a throwaway profile
                raise ValueError("user_data_dir cannot be empty")
            for name, value in (
                ("storage_state", storage_state is not None),
                ("read_only", read_only),
                ("block_internal", block_internal),
            ):
                if value:
                    raise ValueError(f"user_data_dir cannot be combined with {name}")
        self._user_data_dir = user_data_dir
        self._url = url
        self._wait_until = wait_until
        self._timeout_ms = int(timeout * 1000)
        self._opts = RenderOptions(
            capture_console=True,
            capture_network_failures=True,
            device=device,
            viewport=viewport,
            color_scheme=color_scheme,
            user_agent=user_agent,
            locale=locale,
            record_video_dir=record_video_dir,
            record_video_size=record_video_size,
            record_har_path=record_har_path,
            record_har_mode=record_har_mode,
            record_har_content=record_har_content,
            headless=headless,
            storage_state=storage_state,
            cookies=cookies,
            extra_http_headers=extra_http_headers,
            capture_network=capture_network,
            read_only=read_only,
            block_internal=block_internal,
        )
        self._pw: Any = None
        self._proxy = contextlib.ExitStack()  # the block_internal pinning proxy, if any
        self._browser: Any = None
        self._context: Any = None
        self._video: Any = None
        self._network_capture: Any = None
        self.page: Any = None
        self.video_path: Path | None = None
        self.har_path: Path | None = None
        self.screenshots: dict[str, bytes] = {}
        self.console_errors: list[str] = []
        self.network_failures: list[dict[str, object]] = []
        self.network_log: list[dict[str, object]] = []

    def __enter__(self) -> "RenderSession":
        # Same platform gate as the fetch tier: no musllinux patchright wheel (#197).
        ensure_browser_tier_supported()
        validate_storage_state(self._opts.storage_state)
        self._pw = sync_playwright().start()
        try:
            self._open()
        except BaseException:
            # __exit__ never runs when __enter__ raises: close what was opened here, so a
            # failed launch or navigation doesn't leak the browser and driver (#312).
            self._teardown()
            raise
        return self

    def _open(self) -> None:
        proxy_server = self._proxy.enter_context(proxy_for(self._opts))
        ctx_kwargs = context_kwargs(self._pw, self._opts, proxy_server)
        if self._user_data_dir is not None:
            # Closing a persistent context closes its browser, so _browser stays None.
            self._context = launch_persistent_chromium(
                self._pw, self._opts, self._user_data_dir, ctx_kwargs
            )
        else:
            self._browser = launch_chromium(self._pw, self._opts)
            self._context = self._browser.new_context(**ctx_kwargs)
        attach_read_only_guard(self._context, self._url, self._opts)
        attach_internal_guard(self._context, self._opts)
        apply_cookies(self._context, self._opts)
        if self._opts.extra_http_headers:
            self._context.set_extra_http_headers(dict(self._opts.extra_http_headers))
        # A persistent context opens on about:blank; reuse it rather than add a second tab.
        pages: list[Any] = self._context.pages if self._user_data_dir is not None else []
        self.page = pages[0] if pages else self._context.new_page()
        # Raw `s.page` calls (e.g. `.locator(...).click()`) otherwise fall back to Playwright's
        # own 30000ms default regardless of this session's `timeout=` (#216) — align both page-
        # level defaults so `.page` and the RenderSession convenience methods agree.
        self.page.set_default_timeout(self._timeout_ms)
        self.page.set_default_navigation_timeout(self._timeout_ms)
        self.console_errors, self.network_failures = attach_capture(self.page, self._opts)
        self._network_capture = attach_network_capture(self._context, self.page, self._opts)
        if self._network_capture is not None:
            self.network_log = self._network_capture.entries
        self._video = self.page.video if self._opts.record_video_dir is not None else None
        status: int | None = None
        try:
            # Navigate to "commit" first, like the fetch path (#446): a challenge page that
            # keeps polling never reaches networkidle, so the timeout names its status (#453).
            response = self.page.goto(self._url, wait_until="commit", timeout=self._timeout_ms)
            status = None if response is None else int(response.status)
            self.page.wait_for_load_state(self._wait_until, timeout=self._timeout_ms)
        except PwTimeoutError as exc:
            if status is not None and not is_success_status(status):
                raise FetchError(
                    f"render_session: HTTP {status}, page did not reach {self._wait_until}: "
                    f"{self._url}",
                    status=status,
                ) from exc
            raise FetchError(f"render_session: navigation timed out: {self._url}") from exc
        except PwError as exc:
            kind = navigation_failure(exc)
            if kind is None:
                raise
            raise FetchError(f"render_session: navigation failed ({kind}): {self._url}") from exc

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if exc_type is not None:
            self._safe_shot("exception")
        self._teardown()
        return False

    @property
    def network_log_truncated(self) -> bool:
        """``True`` once ``network_log``'s 1000-request or 1000-SSE-message cap was hit."""
        return self._network_capture.truncated if self._network_capture is not None else False

    def click(self, selector: str) -> None:
        self.page.click(selector, timeout=self._timeout_ms)

    def click_text(self, text: str) -> None:
        self.page.get_by_text(text).click(timeout=self._timeout_ms)

    def fill(self, selector: str, value: str) -> None:
        self.page.fill(selector, value, timeout=self._timeout_ms)

    def submit(self) -> None:
        """Press Enter on the focused element (submit a composer / form input)."""
        self.page.keyboard.press("Enter")

    def wait_for_selector(self, selector: str) -> None:
        self.page.wait_for_selector(selector, timeout=self._timeout_ms)

    def wait_for_function(self, expression: str) -> None:
        self.page.wait_for_function(expression, timeout=self._timeout_ms)

    def wait_ms(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)

    def shot(self, name: str) -> bytes:
        """Capture a viewport PNG, store it under ``name`` in ``screenshots``, return the bytes."""
        data = capture_screenshot(self.page, "viewport") or b""
        self.screenshots[name] = data
        return data

    def save_storage_state(self, path: str | Path) -> None:
        """Persist the session's cookies + localStorage to ``path`` (parent dirs created).

        Must be called INSIDE the ``with`` block: the context (and its storage) is gone once
        it exits, and ``storage_state()`` raises against an already-closed context rather
        than against a live one (verified: Patchright's own error is ``TargetClosedError``,
        a dead-driver error with no useful detail for a caller) -- this raises a clear
        ``FetchError`` instead, the mirror image of the video-path-after-close bug (#199).
        Unlike ``screenshot``/``pdf``/``video``, Patchright does **not** create the parent
        directory for a storage-state path itself (verified: a missing parent raises
        ``FileNotFoundError``), so this creates it first.
        """
        if self._context is None:
            raise FetchError("render_session: save_storage_state() called after the session closed")
        resolved = Path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._context.storage_state(path=str(resolved))

    def fingerprint_report(self) -> dict[str, object]:
        """Report the automation-fingerprint signals this session shows a page (#179).

        Returns ``{"signals": {...}, "tells": [...]}``: the raw native-getter values (WebGL
        vendor/renderer, ``navigator.webdriver``, user agent, plugin/mime counts, languages,
        outer window size) and stable snake_case tags for the ones that look automated.
        **Diagnostic only** -- it explains a block; it does not change, spoof or forge any
        signal, and spoofing is an explicit non-goal. Legitimate routes when a target flags
        the session: reuse a real authenticated session (``storage_state``, #178), run
        headed, or run on real hardware.

        Opt-in and read-only: one ``page.evaluate`` in Patchright's default isolated world,
        no navigation, no CDP, no network. Must be called INSIDE the ``with`` block; after it
        closes this raises ``FetchError``.
        """
        if self._context is None:
            raise FetchError("render_session: fingerprint_report() called after the session closed")
        return fingerprint_report(self.page)

    def _safe_shot(self, name: str) -> None:
        with contextlib.suppress(Exception):
            self.screenshots[name] = capture_screenshot(self.page, "viewport") or b""

    def _teardown(self) -> None:
        if self._context is not None:
            with contextlib.suppress(Exception):
                self._context.close()
            self._context = None
            finalize_network_capture(self._network_capture)
        # Patchright only finalizes the video/HAR once its context has closed (above). The
        # video path needs a live driver connection to resolve (video.path()), while the HAR
        # path is already known (record_har_path is the exact destination) but the file itself
        # isn't flushed to disk until context.close() completes — so read/set both here, before
        # the browser and driver are torn down (mirrors `_finalize_video` / `_finalize_har` in
        # `_backends/patchright_backend.py`). Reading the video path after `pw.stop()` (the bug
        # in #199) made the call raise against the dead driver, silently swallowed by suppress.
        if self._video is not None:
            with contextlib.suppress(Exception):
                self.video_path = Path(self._video.path())
        if self._opts.record_har_path is not None:
            self.har_path = Path(self._opts.record_har_path)
        for obj, method in ((self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                with contextlib.suppress(Exception):
                    getattr(obj, method)()
        self._proxy.close()


# The public entry point: ``render_session(url, ...)`` is the class itself, so the keyword
# list lives once, on ``RenderSession.__init__``.
render_session = RenderSession
