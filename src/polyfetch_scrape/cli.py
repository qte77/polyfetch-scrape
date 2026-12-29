import base64
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from enum import StrEnum
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Annotated, Any, NoReturn, cast

import typer
from patchright.sync_api import Error as PwError

from polyfetch_scrape._backends import FingerprintBlock
from polyfetch_scrape._backends.patchright_backend import (
    available_devices,
    chromium_launch_error,
    is_no_display_error,
)
from polyfetch_scrape._platform import MUSL_UNSUPPORTED_MSG, is_musl
from polyfetch_scrape.client import DEFAULT_MAX_BYTES, Browser, Tier, fetch
from polyfetch_scrape.errors import AuthRequired, FetchError, GoneError, LegalBlock
from polyfetch_scrape.render_options import ColorScheme, RenderOptions
from polyfetch_scrape.render_session import RenderSession, render_session
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy
from polyfetch_scrape.search import search
from polyfetch_scrape.throttle import Throttle
from polyfetch_scrape.utils.archive import archive_refusal, fetch_archived
from polyfetch_scrape.utils.discovery import DiscoveredSources, discover, json_ld_blocks


class _TierChoice(StrEnum):
    """CLI choice for the tier flags — typer validates the value and shows it in --help.

    Values mirror ``client.Tier``; ``_as_tier`` bridges the validated choice to that Literal.
    """

    httpx = "httpx"
    curl_cffi = "curl_cffi"
    patchright = "patchright"


def _as_tier(choice: _TierChoice | None) -> Tier | None:
    """Validated choice → the ``Tier`` Literal (sound: values are exactly the Literal members)."""
    return cast("Tier | None", choice.value) if choice is not None else None


class _BrowserChoice(StrEnum):
    """CLI choice for ``--browser`` — typer validates the value and shows it in --help.

    Values mirror ``client.Browser``; ``_as_browser`` bridges the validated choice to that Literal.
    """

    chrome = "chrome"
    firefox = "firefox"


def _as_browser(choice: _BrowserChoice) -> Browser:
    """Validated choice → the ``Browser`` Literal (values are exactly the Literal members)."""
    return choice.value


class _ColorSchemeChoice(StrEnum):
    """CLI choice for ``--color-scheme`` — typer validates the value and shows it in --help.

    Values mirror ``RenderOptions.color_scheme``; ``_as_color_scheme`` bridges to that Literal.
    """

    light = "light"
    dark = "dark"
    no_preference = "no-preference"


def _as_color_scheme(choice: _ColorSchemeChoice | None) -> ColorScheme | None:
    """Validated choice → the ``ColorScheme`` Literal (values are exactly the Literal members)."""
    return cast("ColorScheme | None", choice.value) if choice is not None else None


def _parse_viewport(value: str) -> tuple[int, int]:
    """Parse a ``WxH`` viewport string (e.g. ``1280x720``) into ``(width, height)``."""
    parts = value.lower().split("x")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise typer.BadParameter(f"viewport must be WxH (e.g. 1280x720), got: {value}")
    return int(parts[0]), int(parts[1])


app = typer.Typer(
    add_completion=False,
    help="HTTP scraping CLI: httpx → curl_cffi → patchright fallback chain",
    no_args_is_help=True,
)


def _version_cb(value: bool) -> None:
    if value:
        typer.echo(_pkg_version("polyfetch-scrape"))
        raise typer.Exit()


@app.callback()
def main_callback(  # pyright: ignore[reportUnusedFunction]
    _version: Annotated[
        bool | None,
        typer.Option("--version", callback=_version_cb, is_eager=True, help="Show version"),
    ] = None,
) -> None:
    return None


def _summarize(resp: Response) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "url": resp.url,
        "status": resp.status,
        "backend": resp.backend,
        "bytes": len(resp.body),
        "content_type": resp.content_type,
    }
    if resp.request_user_agent is not None:
        # The UA actually sent, when the backend can determine it cheaply (httpx/curl_cffi:
        # the outgoing headers; patchright: the context's user_agent); absent when not
        # knowable (#198). Lives here (not just fetch) so bulk --json carries it too.
        payload["request_user_agent"] = resp.request_user_agent
    if resp.permanent_redirect_to is not None:
        # Present only on a permanent redirect (301/308), mirroring the conditional
        # screenshot_b64 / video_path keys. Lives here rather than at the fetch call site
        # because bulk needs it too: without it a CLI consumer sees status:301, bytes:0 and
        # cannot learn where to re-fetch (#188).
        payload["permanent_redirect_to"] = resp.permanent_redirect_to
    if resp.redirect_to is not None:
        # Any unfollowed 3xx (temporary ones too), so a CLI consumer can follow it (#260).
        payload["redirect_to"] = resp.redirect_to
    if resp.saved_to is not None:
        # fetch(stream_to=...) / --output: the body is on disk, not in resp.body (#303).
        payload["bytes"] = resp.saved_size
        payload["saved_to"] = str(resp.saved_to)
        payload["saved_size"] = resp.saved_size
        payload["saved_sha256"] = resp.saved_sha256
    return payload


def _format_text(payload: dict[str, Any]) -> str:
    if "error_type" in payload:
        return f"{payload['url']}  →  ERROR  {payload['error_type']}: {payload['message']}"
    saved = f"  saved to {payload['saved_to']}" if "saved_to" in payload else ""
    return (
        f"{payload['url']}  →  {payload['status']} [{payload['backend']}]  "
        f"{payload['bytes']} bytes  {payload['content_type'] or ''}"
    ).rstrip() + saved


def _error_payload(url: str, exc: FetchError) -> dict[str, Any]:
    """Structured error for ``--json``: shared by ``fetch`` and ``bulk`` (see USING.md).

    ``headers``/``body_excerpt`` are present only when the failing backend captured them
    (bounded diagnostics on the final blocked/exhausted response — see #209); absent
    otherwise, so every existing ``--json`` error consumer is unaffected. ``headers`` is
    the blocked response's own headers with ``Set-Cookie`` already redacted (never a
    request header) and is included as-is: it is inherently small (a single HTTP
    response's header block), so no further truncation is applied here.
    """
    payload: dict[str, Any] = {
        "url": url,
        "error_type": type(exc).__name__,
        "status": exc.status,
        "message": str(exc),
    }
    if exc.headers is not None:
        payload["headers"] = exc.headers
    if exc.body_excerpt is not None:
        payload["body_excerpt"] = exc.body_excerpt
    return payload


def _resolve_device(device: str | None, device_json: str | None) -> str | dict[str, Any] | None:
    """A registry preset name, or a custom bundle from --device-json. Never both."""
    if device is not None and device_json is not None:
        raise typer.BadParameter("use --device (a preset name) or --device-json, not both")
    if device_json is None:
        return device
    try:
        parsed = json.loads(device_json)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"--device-json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise typer.BadParameter("--device-json must be a JSON object")
    return cast("dict[str, Any]", parsed)


def _read_body_source(value: str) -> bytes:
    """Resolve a body argument: literal bytes, `@path` to read a file, or `@-` for stdin."""
    if value == "@-":
        return sys.stdin.buffer.read()
    if value.startswith("@"):
        path = Path(value[1:])
        try:
            return path.read_bytes()
        except OSError as exc:
            raise typer.BadParameter(f"Cannot read body file: {exc}") from exc
    return value.encode("utf-8")


def _resolve_body(json_body: str | None, data: str | None) -> tuple[Any | None, bytes | None]:
    """Resolve ``--json-body``/``--data`` into ``fetch()``'s ``json=``/``content=`` kwargs.

    Mutually exclusive (exits 2 if both are given, mirroring ``--device``/``--device-json``).
    """
    if json_body is not None and data is not None:
        raise typer.BadParameter("use --json-body or --data, not both")
    if json_body is not None:
        raw = _read_body_source(json_body)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise typer.BadParameter(f"--json-body is not valid UTF-8: {exc}") from exc
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"--json-body is not valid JSON: {exc}") from exc
        return parsed, None
    if data is not None:
        return None, _read_body_source(data)
    return None, None


def _ensure_output_dirs(
    screenshot_out: Path | None, video_out: Path | None, har_out: Path | None
) -> None:
    """Create the output locations before the fetch, so a missing directory is not a traceback.

    ``--screenshot-out`` and ``--har-out`` are files (create the parent); ``--video-out`` is
    the directory itself. A path that can't be created is a usage error (exit 2), raised
    before any fetch work is spent (#255).
    """
    dirs = [p.parent for p in (screenshot_out, har_out) if p is not None]
    if video_out is not None:
        dirs.append(video_out)
    for d in dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise typer.BadParameter(f"cannot create output directory {d}: {exc}") from exc


def _build_render_options(
    *,
    wait_until: str,
    wait_for_selector: str | None,
    wait_for_function: str | None,
    screenshot: str | None,
    device: str | dict[str, Any] | None,
    viewport: str | None,
    color_scheme: _ColorSchemeChoice | None,
    user_agent: str | None,
    locale: str | None,
    video_out: Path | None,
    har_out: Path | None,
    headless: bool,
    storage_state: Path | None,
    browser_args: list[str] | None,
    read_only: bool,
    block_internal: bool,
) -> RenderOptions:
    viewport_size = _parse_viewport(viewport) if viewport is not None else None
    try:
        return RenderOptions(
            wait_until=wait_until,  # type: ignore[arg-type]
            wait_for_selector=wait_for_selector,
            wait_for_function=wait_for_function,
            screenshot=screenshot,
            device=device,
            viewport=viewport_size,
            color_scheme=_as_color_scheme(color_scheme),
            user_agent=user_agent,
            locale=locale,
            record_video_dir=video_out,
            record_har_path=har_out,
            headless=headless,
            storage_state=storage_state,
            browser_args=tuple(browser_args or ()),
            read_only=read_only,
            block_internal=block_internal,
        )
    except ValueError as exc:  # e.g. block_internal with a proxy --browser-arg
        raise typer.BadParameter(str(exc)) from exc


def _check_safety_flags(
    *,
    read_only: bool,
    block_internal: bool,
    method: str,
    has_body: bool,
    proxied: bool,
    top_tier: Tier,
) -> None:
    """Refuse a safety flag the request itself contradicts, before any fetch (#311)."""
    if (read_only or block_internal) and top_tier != "patchright":
        # Like --browser-arg: a guard that can never run is refused, not silently ignored.
        raise typer.BadParameter(
            f"--read-only and --block-internal need the patchright tier, but the tier "
            f"range ends at {top_tier}"
        )
    if read_only and (method.upper() not in ("GET", "HEAD") or has_body):
        raise typer.BadParameter(
            "--read-only allows only a GET or HEAD without a request body: the httpx and "
            "curl_cffi tiers would send the write themselves"
        )
    if block_internal and proxied:
        raise typer.BadParameter(
            "--block-internal sends the browser through its own guard proxy, so it cannot "
            "also use --proxy (or POLYFETCH_PROXY); use one or the other"
        )


def _check_manual(
    *,
    archive_fallback: bool,
    read_only: bool,
    method: str,
    has_body: bool,
    proxied: bool,
    browser_args: bool,
    top_tier: Tier,
) -> None:
    """Refuse a ``--manual`` the request contradicts, before any fetch (#59)."""
    if top_tier != "patchright":
        raise typer.BadParameter(
            f"--manual retries on the patchright tier, but the tier range ends at {top_tier}"
        )
    if method.upper() != "GET" or has_body:
        raise typer.BadParameter(
            "--manual works only for a GET without a request body: the browser tier sends "
            "nothing else"
        )
    if archive_fallback:
        raise typer.BadParameter("--manual and --archive-fallback are both last resorts; pick one")
    if read_only:
        raise typer.BadParameter(
            "--read-only cannot guard the --manual window, where a person may need to submit "
            "the check; use one or the other"
        )
    if proxied or browser_args:
        raise typer.BadParameter(
            "the --manual window cannot take --proxy (or POLYFETCH_PROXY) or --browser-arg, "
            "so it would reach the site around them; use one or the other"
        )


_TIMEOUT_HELP = (
    "Seconds per request: the whole transfer on httpx/curl_cffi, each browser step on "
    "patchright. 0 = no limit."
)


@app.command()
def fetch_cmd(
    url: str,
    method: str = "GET",
    timeout: Annotated[float, typer.Option(help=_TIMEOUT_HELP, min=0)] = 30.0,
    max_attempts: int = 3,
    browser: Annotated[
        _BrowserChoice,
        typer.Option("--browser", help="Impersonation profile for the curl_cffi tier."),
    ] = _BrowserChoice.chrome,
    wait_for_selector: str | None = None,
    wait_until: Annotated[
        str,
        typer.Option(
            "--wait-until",
            help="Browser load milestone: domcontentloaded|load|networkidle.",
        ),
    ] = "domcontentloaded",
    wait_for_function: Annotated[
        str | None,
        typer.Option(
            "--wait-for-function", help="Browser tier: wait until this JS predicate is truthy."
        ),
    ] = None,
    screenshot: Annotated[
        str | None,
        typer.Option(
            "--screenshot",
            help="Browser tier: PNG of 'viewport', 'full_page', or a CSS selector.",
        ),
    ] = None,
    screenshot_out: Annotated[
        Path | None,
        typer.Option("--screenshot-out", help="Write the --screenshot PNG to this path."),
    ] = None,
    device: Annotated[
        str | None,
        typer.Option(
            "--device",
            help="Browser tier: emulate a Patchright device preset (e.g. 'iPhone 13'). "
            "List them with `polyfetch devices`.",
        ),
    ] = None,
    device_json: Annotated[
        str | None,
        typer.Option(
            "--device-json",
            help="Browser tier: a custom device bundle as JSON "
            '(e.g. \'{"user_agent": "...", "viewport": {"width": 411, "height": 914}}\'). '
            "Mutually exclusive with --device.",
        ),
    ] = None,
    viewport: Annotated[
        str | None,
        typer.Option("--viewport", help="Browser tier: WxH viewport, e.g. 1280x720."),
    ] = None,
    color_scheme: Annotated[
        _ColorSchemeChoice | None,
        typer.Option("--color-scheme", help="Browser tier: light|dark|no-preference."),
    ] = None,
    user_agent: Annotated[
        str | None,
        typer.Option("--user-agent", help="Browser tier: override the context User-Agent."),
    ] = None,
    locale: Annotated[
        str | None,
        typer.Option("--locale", help="Browser tier: BCP 47 locale, e.g. en-US."),
    ] = None,
    video_out: Annotated[
        Path | None,
        typer.Option(
            "--video-out",
            help="Browser tier: record a VP8 .webm of the session into this directory.",
        ),
    ] = None,
    har_out: Annotated[
        Path | None,
        typer.Option(
            "--har-out",
            help="Browser tier: record a HAR 1.2 file of the session to this path. "
            "Contains every request/response header, including cookies — treat it as "
            "a credentials-bearing artifact once an authenticated session is in play.",
        ),
    ] = None,
    headed: Annotated[
        bool,
        typer.Option(
            "--headed",
            help="Browser tier: launch Chromium headed instead of headless (clears some "
            "anti-bot challenges a headless launch never does). On a display-less host "
            "(e.g. CI) run it under `xvfb-run -a` to stay unattended.",
        ),
    ] = False,
    browser_arg: Annotated[
        list[str] | None,
        typer.Option(
            "--browser-arg",
            help="Browser tier: an extra Chromium command-line flag, passed through unchanged; "
            "repeatable (--browser-arg=--lang=de). A usage error when the tier range "
            "excludes patchright.",
        ),
    ] = None,
    storage_state: Annotated[
        Path | None,
        typer.Option(
            "--storage-state",
            help="Browser tier: resume a session from a Playwright storage_state JSON file "
            "(cookies + localStorage), e.g. one saved via render_session's "
            "save_storage_state(). Contains live session credentials — handle it like the "
            "HAR/video outputs, never commit or share one uninspected.",
        ),
    ] = None,
    read_only: Annotated[
        bool,
        typer.Option(
            "--read-only",
            help="Browser tier: abort the page's non-GET requests and its top-level "
            "navigations outside the start URL's scope. A guard, not a sandbox: page "
            "scripts still run. A usage error when the tier range excludes patchright, "
            "or with a method other than GET/HEAD or a request body.",
        ),
    ] = False,
    block_internal: Annotated[
        bool,
        typer.Option(
            "--block-internal",
            help="Browser tier: stop the page from making the browser reach loopback, "
            "private, link-local or cloud-metadata addresses. A usage error when the tier "
            "range excludes patchright, or with --proxy or a proxy "
            "--browser-arg.",
        ),
    ] = False,
    manual: Annotated[
        bool,
        typer.Option(
            "--manual",
            help="When the last tier ends on a block (a 403) or a suspected challenge page, "
            "open a headed browser window so a person can pass it (Enter, or "
            "--wait-for-function), then retry once on patchright with that session. "
            "Needs a display a person can see. GET only; "
            "not with --archive-fallback, --read-only, --proxy or --browser-arg.",
        ),
    ] = False,
    tier: Annotated[
        _TierChoice | None,
        typer.Option(
            "--tier",
            help="Pin one backend and skip the fallback chain. "
            "Render flags only apply when the patchright tier runs.",
        ),
    ] = None,
    min_tier: Annotated[
        _TierChoice | None,
        typer.Option(
            "--min-tier", help="Start the fallback chain at this tier (skip cheaper ones)."
        ),
    ] = None,
    max_tier: Annotated[
        _TierChoice | None,
        typer.Option(
            "--max-tier",
            help="Cap escalation at this tier (e.g. curl_cffi = never launch a browser).",
        ),
    ] = None,
    etag: Annotated[
        str | None,
        typer.Option("--etag", help="Send If-None-Match with this validator (conditional GET)."),
    ] = None,
    if_modified_since: Annotated[
        str | None,
        typer.Option(
            "--if-modified-since",
            help="Send If-Modified-Since with this HTTP-date (conditional GET).",
        ),
    ] = None,
    json_body: Annotated[
        str | None,
        typer.Option(
            "--json-body",
            help="Request body as JSON: a literal JSON string, `@path` to read a file, "
            "or `@-` for stdin. Sent via fetch()'s json= kwarg. Mutually exclusive with "
            "--data. GET-only patchright tier rejects any body.",
        ),
    ] = None,
    data: Annotated[
        str | None,
        typer.Option(
            "--data",
            help="Raw request body: literal text, `@path` to read a file, or `@-` for "
            "stdin. Sent via fetch()'s content= kwarg. Mutually exclusive with "
            "--json-body. GET-only patchright tier rejects any body.",
        ),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON instead of text")] = False,
    jsonld: Annotated[
        bool,
        typer.Option(
            "--jsonld",
            help="With --json: add the page's parsed JSON-LD blocks as `jsonld` (malformed or "
            "oversized blocks skipped, at most 32). Not with --show-body or --output.",
        ),
    ] = False,
    show_body: Annotated[
        bool,
        typer.Option("--show-body", help="Print the raw response body instead of the summary"),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Save a 2xx body to FILE instead of memory: streamed on the httpx/curl_cffi "
            "tiers, the rendered page once the render is done on patchright. "
            "Exit 1 and no partial file on any failure; an existing FILE stays as it was.",
        ),
    ] = None,
    archive_fallback: Annotated[
        bool,
        typer.Option(
            "--archive-fallback",
            help="When every tier fails (not on 401/404/410/451), read the newest existing "
            "Wayback Machine capture instead. Sends the URL to the Internet Archive; "
            "public GET URLs only (no query string, no --storage-state).",
        ),
    ] = False,
    follow: Annotated[
        bool,
        typer.Option(
            "--follow/--no-follow",
            help="Follow redirects on a GET/HEAD (httpx/curl_cffi tiers; the browser always "
            "follows). --no-follow returns the 3xx with its absolute redirect_to.",
        ),
    ] = True,
    max_redirects: Annotated[
        int,
        typer.Option(
            "--max-redirects", help="Most redirects to follow; one more is an error.", min=0
        ),
    ] = 10,
    max_bytes: Annotated[
        int,
        typer.Option(
            "--max-bytes",
            help="Largest decoded body held in memory; past it the fetch fails. "
            "0 = no cap. --output is not capped.",
            min=0,
        ),
    ] = DEFAULT_MAX_BYTES,
    proxy: Annotated[
        str | None,
        typer.Option(
            "--proxy",
            envvar="POLYFETCH_PROXY",
            show_envvar=True,
            help="Send every tier through this forward proxy: http://[user:password@]host[:port]. "
            "Put credentials in the env var: the command line shows in ps. "
            "Not with --archive-fallback.",
        ),
    ] = None,
) -> None:
    """Fetch a single URL through the fallback chain."""
    if output is not None and show_body:
        raise typer.BadParameter("use --output or --show-body, not both")
    _check_jsonld(jsonld, json_output=json_output, in_memory=output is None and not show_body)
    policy = RetryPolicy(max_attempts=max_attempts)
    body_json, body_content = _resolve_body(json_body, data)
    if manual:
        _check_manual(
            archive_fallback=archive_fallback,
            read_only=read_only,
            method=method,
            has_body=body_json is not None or body_content is not None,
            proxied=proxy is not None,
            browser_args=bool(browser_arg),
            top_tier=_as_tier(tier) or _as_tier(max_tier) or "patchright",
        )
    if archive_fallback:
        _check_archive_fallback(
            url,
            method=method,
            has_body=body_json is not None or body_content is not None,
            private_request=storage_state is not None,
            proxied=proxy is not None,
        )
    _check_safety_flags(
        read_only=read_only,
        block_internal=block_internal,
        method=method,
        has_body=body_json is not None or body_content is not None,
        proxied=proxy is not None,
        top_tier=_as_tier(tier) or _as_tier(max_tier) or "patchright",
    )
    render = _build_render_options(
        wait_until=wait_until,
        wait_for_selector=wait_for_selector,
        wait_for_function=wait_for_function,
        screenshot=screenshot,
        device=_resolve_device(device, device_json),
        viewport=viewport,
        color_scheme=color_scheme,
        user_agent=user_agent,
        locale=locale,
        video_out=video_out,
        har_out=har_out,
        headless=not headed,
        storage_state=storage_state,
        browser_args=browser_arg,
        read_only=read_only,
        block_internal=block_internal,
    )
    _ensure_output_dirs(screenshot_out, video_out, har_out)
    archive_fields: dict[str, str] = {}  # #332: empty unless served from the archive
    fetch_kwargs: dict[str, Any] = {
        "method": method,
        "timeout": timeout,
        "retry": policy,
        "browser": _as_browser(browser),
        "tier": _as_tier(tier),
        "min_tier": _as_tier(min_tier),
        "max_tier": _as_tier(max_tier),
        "etag": etag,
        "last_modified": if_modified_since,
        "json": body_json,
        "content": body_content,
        "render": render,
        "stream_to": output,
        "follow_redirects": follow,
        "max_redirects": max_redirects,
        "max_bytes": max_bytes,
        "proxy": proxy,
    }
    try:
        resp = fetch(url, **fetch_kwargs)
    except ValueError as exc:  # bad argument (e.g. unknown device preset) — not a fetch failure
        raise typer.BadParameter(str(exc)) from exc
    except FetchError as exc:
        resp, archive_fields = _recover_or_exit(
            url,
            exc,
            fetch_kwargs,
            manual=manual,
            archive_fallback=archive_fallback,
            json_output=json_output,
        )

    _emit_fetch_result(
        resp,
        json_output=json_output,
        show_body=show_body,
        output=output,
        screenshot_out=screenshot_out,
        jsonld=jsonld,
        archive_fields=archive_fields,
    )


# Terminal answers the archive can't or mustn't stand in for: nothing there (404/410),
# a private page (401/407), a legal block (451).
_NOT_ARCHIVABLE = (GoneError, AuthRequired, LegalBlock)


def _check_archive_fallback(
    url: str, *, method: str, has_body: bool, private_request: bool, proxied: bool
) -> None:
    """``--archive-fallback`` is for public GET pages only; refuse before any fetch (#332).

    Also refused with ``--proxy`` (#228): the archive read would go direct, around it.
    """
    if proxied:
        raise typer.BadParameter(
            "--archive-fallback reads the archive directly, not through --proxy "
            "(or POLYFETCH_PROXY); use one or the other"
        )
    if method.upper() != "GET" or has_body:
        raise typer.BadParameter("--archive-fallback works only for a GET without a request body")
    reason = archive_refusal(url, private_request=private_request)
    if reason is not None:
        raise typer.BadParameter(f"--archive-fallback refused: {reason}")


def _archived_or_exit(
    url: str, exc: FetchError, *, json_output: bool, timeout: float, output: Path | None
) -> tuple[Response, dict[str, str]]:
    """Every tier failed: read the newest Wayback capture, or exit 1 with both errors.

    Returns the capture read and the ``--json`` fields it adds: ``url`` stays the one
    asked for, the other summary fields describe the capture read.
    """
    try:
        resp, capture = fetch_archived(url, timeout=timeout, stream_to=output)
    except FetchError as archive_exc:
        _exit_fetch_error(url, exc, json_output=json_output, archive_error=archive_exc)
    # Always, on stderr: with --show-body the body on stdout carries no other provenance.
    typer.echo(f"served from the Wayback capture of {capture.archived_at}: {capture.url}", err=True)
    return resp, {"url": url, "archived_at": capture.archived_at, "archive_url": capture.url}


def _recover_or_exit(
    url: str,
    exc: FetchError,
    fetch_kwargs: dict[str, Any],
    *,
    manual: bool,
    archive_fallback: bool,
    json_output: bool,
) -> tuple[Response, dict[str, str]]:
    """The fetch failed: a manual takeover on a block, the archive, or exit 1 with the error."""
    if manual and isinstance(exc, FingerprintBlock):
        return _manual_retry(url, exc, fetch_kwargs, json_output=json_output), {}
    if archive_fallback and not isinstance(exc, _NOT_ARCHIVABLE):
        return _archived_or_exit(
            url,
            exc,
            json_output=json_output,
            timeout=fetch_kwargs["timeout"],
            output=fetch_kwargs["stream_to"],
        )
    _exit_fetch_error(url, exc, json_output=json_output)


def _manual_retry(
    url: str, exc: FetchError, fetch_kwargs: dict[str, Any], *, json_output: bool
) -> Response:
    """The last tier ended on a block: a person passes it in a headed window, then one
    headed patchright retry with that session (#59).

    The window gets the request's emulation, start state and ``block_internal``, so the
    person earns the session for the identity the retry shows. The saved state is a
    credential: it lives in a private temp dir that is removed once the retry is done.
    """
    render: RenderOptions = fetch_kwargs["render"]
    typer.echo(f"{exc}\nopening a browser window for a manual takeover", err=True)
    with tempfile.TemporaryDirectory(prefix="polyfetch-manual-") as tmp:
        state = Path(tmp) / "storage_state.json"
        try:
            with render_session(
                url,
                headless=False,
                timeout=fetch_kwargs["timeout"],
                device=render.device,
                viewport=render.viewport,
                color_scheme=render.color_scheme,
                user_agent=render.user_agent,
                locale=render.locale,
                storage_state=render.storage_state,
                block_internal=render.block_internal,
            ) as session:
                _wait_for_person(session, render.wait_for_function, err=True)
                session.save_storage_state(state)
        except FetchError as takeover_exc:
            _exit_fetch_error(url, takeover_exc, json_output=json_output)
        except (PwError, OSError) as takeover_exc:
            first_line = (str(takeover_exc).strip().splitlines() or [repr(takeover_exc)])[0]
            failed = FetchError(f"manual takeover failed: {first_line}")
            failed.__cause__ = takeover_exc
            _exit_fetch_error(url, failed, json_output=json_output)
        retry: dict[str, Any] = fetch_kwargs | {
            "tier": "patchright",
            "min_tier": None,
            "max_tier": None,
            "render": replace(render, storage_state=state, headless=False),
        }
        try:
            return fetch(url, **retry)
        except FetchError as retry_exc:
            _exit_fetch_error(url, retry_exc, json_output=json_output)


def _exit_fetch_error(
    url: str, exc: FetchError, *, json_output: bool, archive_error: FetchError | None = None
) -> NoReturn:
    if json_output:
        payload = _error_payload(url, exc)
        if archive_error is not None:
            payload["archive_error"] = str(archive_error)
        typer.echo(json.dumps(payload))
    else:
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        if archive_error is not None:
            typer.echo(f"archive fallback: {archive_error}", err=True)
    raise typer.Exit(1) from exc


def _check_jsonld(jsonld: bool, *, json_output: bool, in_memory: bool) -> None:
    """``--jsonld`` reads the in-memory body into the ``--json`` summary (#314)."""
    if jsonld and not (json_output and in_memory):
        raise typer.BadParameter("--jsonld needs --json, and not --show-body or --output")


def _emit_fetch_result(
    resp: Response,
    *,
    json_output: bool,
    show_body: bool,
    output: Path | None,
    screenshot_out: Path | None,
    jsonld: bool = False,
    archive_fields: dict[str, str],
) -> None:
    """Everything ``fetch`` prints or writes once the fetch has succeeded."""
    if screenshot_out is not None and resp.screenshot is not None:
        screenshot_out.write_bytes(resp.screenshot)

    if show_body:
        _write_body(resp)
        return

    payload = _summarize(resp) | archive_fields  # archive_fields: #332, empty unless archived
    if output is not None and resp.saved_to is None:
        _report_not_saved(resp, output, payload if json_output else None)
    if json_output and resp.screenshot is not None:
        # Surface the patchright-tier PNG inline so env-borrow / agent consumers get it in
        # the JSON without --screenshot-out writing a file (#105). Absent when no screenshot.
        payload["screenshot_b64"] = base64.b64encode(resp.screenshot).decode("ascii")
    if json_output and resp.video_path is not None:
        # Surface the recorded .webm's exact path so --video-out consumers learn the
        # auto-generated filename (Patchright names it). Absent when not recording.
        payload["video_path"] = str(resp.video_path)
    if json_output and resp.har_path is not None:
        # Surface the recorded HAR's path (--har-out is the exact destination, so this is
        # mostly a convenience echo). Absent when not recording.
        payload["har_path"] = str(resp.har_path)
    if jsonld:
        payload["jsonld"] = json_ld_blocks(resp.body.decode("utf-8", errors="replace"))
    typer.echo(json.dumps(payload) if json_output else _format_text(payload))


def _write_body(resp: Response) -> None:
    """``--show-body``: the raw body to stdout, or exit 1 on an unfollowed redirect."""
    if resp.redirect_to is not None:
        # An unfollowed redirect has no body to show: an empty file + exit 0 would be
        # indistinguishable from a real empty body (#260).
        typer.echo(f"unfollowed HTTP {resp.status} redirect to {resp.redirect_to}", err=True)
        raise typer.Exit(1)
    # Write the raw bytes verbatim: decoding to str dropped output on non-UTF-8 /
    # non-TTY stdout (redirect/pipe) and mangled binary bodies (#66).
    sys.stdout.buffer.write(resp.body)
    sys.stdout.buffer.flush()


def _report_not_saved(resp: Response, output: Path, payload: dict[str, Any] | None) -> None:
    """``--output``: a non-2xx result (an unfollowed redirect, a 304) saved nothing: exit 1
    rather than exit 0 with no file. ``--show-body`` agrees for an unfollowed redirect but
    still exits 0 on a 304; here there is no body to show either way, so no exception (#260,
    #303). ``--json`` keeps the summary fields and adds ``error_type`` and ``message``."""
    if resp.redirect_to is not None:
        reason = f"unfollowed HTTP {resp.status} redirect to {resp.redirect_to}"
    else:
        reason = f"HTTP {resp.status}"
    message = f"{reason}: nothing saved to {output}"
    if payload is not None:
        typer.echo(json.dumps({**payload, "error_type": "NotSaved", "message": message}))
    typer.echo(message, err=True)
    raise typer.Exit(1)


# Bind 'fetch' as the command name (function name kept distinct from the import)
app.registered_commands[-1].name = "fetch"


def _run_one(
    url: str, *, timeout: float, max_attempts: int, throttle: Throttle | None, max_bytes: int
) -> dict[str, Any]:
    try:
        resp = fetch(
            url,
            timeout=timeout,
            retry=RetryPolicy(max_attempts=max_attempts),
            throttle=throttle,
            max_bytes=max_bytes,
        )
    except FetchError as exc:
        return _error_payload(url, exc)
    return _summarize(resp)


def _run_pool(
    urls: list[str],
    *,
    workers: int,
    timeout: float,
    max_attempts: int,
    throttle: Throttle | None,
    max_bytes: int,
    emit: Callable[[dict[str, Any]], None],
) -> None:
    """Fetch ``urls`` concurrently, emitting each result in submit order as it completes."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                _run_one,
                url,
                timeout=timeout,
                max_attempts=max_attempts,
                throttle=throttle,
                max_bytes=max_bytes,
            )
            for url in urls
        ]
        for fut in futures:
            emit(fut.result())


@app.command()
def bulk(
    file: Path,
    workers: int = 1,
    timeout: Annotated[float, typer.Option(help=_TIMEOUT_HELP, min=0)] = 30.0,
    max_attempts: int = 3,
    delay: Annotated[
        float,
        typer.Option(
            "--delay",
            help="Per-host polite spacing in seconds (min interval between same-host requests).",
        ),
    ] = 0.0,
    max_bytes: Annotated[
        int,
        typer.Option(
            "--max-bytes",
            help="Largest decoded body held in memory per fetch; past it the fetch fails. "
            "0 = no cap.",
            min=0,
        ),
    ] = DEFAULT_MAX_BYTES,
    json_output: Annotated[
        bool, typer.Option("--json/--text", help="JSON-lines (default) or human text")
    ] = True,
) -> None:
    """Fetch URLs from FILE (one per line; blank lines and ``#`` comments skipped)."""
    stripped = (line.strip() for line in file.read_text().splitlines())
    urls = [line for line in stripped if line and not line.startswith("#")]
    # One shared throttle across the worker pool → per-host spacing holds under concurrency.
    throttle = Throttle(delay) if delay > 0 else None
    any_failed = False

    def _emit(payload: dict[str, Any]) -> None:
        nonlocal any_failed
        if "error_type" in payload:
            any_failed = True
        line = json.dumps(payload) if json_output else _format_text(payload)
        typer.echo(line)

    if workers <= 1:
        for url in urls:
            _emit(
                _run_one(
                    url,
                    timeout=timeout,
                    max_attempts=max_attempts,
                    throttle=throttle,
                    max_bytes=max_bytes,
                )
            )
    else:
        _run_pool(
            urls,
            workers=workers,
            timeout=timeout,
            max_attempts=max_attempts,
            throttle=throttle,
            max_bytes=max_bytes,
            emit=_emit,
        )

    if any_failed:
        sys.exit(1)


def _format_discovery(d: DiscoveredSources) -> str:
    fields = (
        ("sitemaps", d.sitemaps),
        ("event_sitemaps", d.event_sitemaps),
        ("feeds", d.feeds),
        ("llms_txt", d.llms_txt),
        ("json_ld_types", d.json_ld_types),
    )
    lines = [d.url]
    lines += [
        f"  {name} ({len(vals)}): {', '.join(vals) if vals else '—'}" for name, vals in fields
    ]
    return "\n".join(lines)


@app.command()
def discover_cmd(
    url: str,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON instead of text")] = False,
) -> None:
    """Discover structured entrypoints (sitemaps / feeds / llms.txt / JSON-LD types) for a URL."""
    try:
        found = discover(url)
    except ValueError as exc:  # SSRF guard: internal address (see utils/_ssrf.py)
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(asdict(found)) if json_output else _format_discovery(found))


# Bind 'discover' as the command name (function name kept distinct from the import)
app.registered_commands[-1].name = "discover"


@app.command(name="search")
def search_cmd(
    query: str,
    max_results: Annotated[int, typer.Option("--max", help="Most results to return")] = 10,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON instead of text")] = False,
) -> None:
    """Search the web (needs the optional 'search' extra); result URLs are not fetched."""
    try:
        results = search(query, max_results=max_results)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except FetchError as exc:
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    if json_output:
        typer.echo(json.dumps([asdict(result) for result in results]))
        return
    for result in results:
        typer.echo(f"{result.title}\n  {result.url}\n  {result.snippet}")


@app.command()
def devices() -> None:
    """List the Patchright device presets usable with `fetch --device`."""
    for name in available_devices():
        typer.echo(name)


def _install_chromium() -> int:  # pragma: no cover - shells out to the patchright installer
    """Install Patchright's Chromium (``patchright install chromium``); return its exit code."""
    return subprocess.run(
        [sys.executable, "-m", "patchright", "install", "chromium"], check=False
    ).returncode


def _browsers_path() -> Path | None:
    """Where Patchright keeps its browsers, by the same lookup it uses itself.

    ``PLAYWRIGHT_BROWSERS_PATH`` wins (``"0"`` means inside the installed package:
    ``None``, nothing to check); otherwise the per-OS cache directory plus
    ``ms-playwright``.
    """
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env == "0":
        return None
    if env:
        return Path(env).absolute()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "ms-playwright"


def _dangling_symlink(path: Path | None) -> Path | None:
    """The first symlink on ``path`` (itself or a parent) whose target is missing (#315).

    Patchright's installer ``mkdir``s the path and fails with ENOENT through such a link —
    the usual state of a devcontainer cache symlinked into a wiped ``/tmp``.
    """
    if path is None:
        return None
    for part in (*reversed(path.parents), path):
        if part.is_symlink() and not part.exists():
            return part
    return None


_MEMINFO = Path("/proc/meminfo")
# One shared machine's observation (#183): Chromium launches got unreliable below this.
_LOW_MEMORY_GIB = 2.0


def _available_memory_gib() -> float | None:
    """``MemAvailable`` from ``/proc/meminfo`` in GiB, or ``None`` off Linux or when the
    line is missing or malformed. Host-wide: a cgroup limit below it is not seen."""
    try:
        lines = _MEMINFO.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        key, _, rest = line.partition(":")
        if key == "MemAvailable":
            value = rest.split()
            if value and value[0].isascii() and value[0].isdigit():
                return int(value[0]) / 1024**2  # the kernel's "kB" is KiB
    return None


def _report_memory() -> None:
    """Advisory memory line for ``doctor`` (#183); never changes its exit code."""
    available = _available_memory_gib()
    if available is None:
        return
    gib = int(available * 10) / 10  # cut, not rounded: 1.99 must not print as 2.0
    if gib < _LOW_MEMORY_GIB:
        typer.echo(
            f"memory: {gib:.1f} GiB available — below {_LOW_MEMORY_GIB:.0f} GiB, "
            "Chromium may fail to start or crash mid-page",
            err=True,
        )
    else:
        typer.echo(f"memory: {gib:.1f} GiB available")


def _create_link_target(path: Path, link: Path) -> None:
    """``mkdir -p`` the resolved target of a dangling symlink on ``path`` (#315); exit 1
    with the reason when it can't be created (a symlink loop, no permission)."""
    target = Path(os.path.realpath(path))
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        typer.echo(
            f"chromium: cannot create {target} ({link} is a dangling symlink): {exc}", err=True
        )
        raise typer.Exit(1) from exc
    typer.echo(f"chromium: {link} was a dangling symlink — created {target}")


@app.command()
def doctor(
    fix: Annotated[bool, typer.Option("--fix", help="Install Chromium if it is missing.")] = False,
    headed: Annotated[
        bool,
        typer.Option(
            "--headed",
            help="Probe a headed launch instead of headless — verifies a display "
            "(e.g. `xvfb-run -a`) actually works, not just that the binary is installed.",
        ),
    ] = False,
) -> None:
    """Check the Patchright Chromium the browser tier needs; ``--fix`` installs it if missing.

    Exits non-zero when Chromium is unavailable (and ``--fix`` was not given, or the install
    failed) so borrowed-venv consumers can gate their e2e on ``polyfetch doctor``. On musl
    (Alpine) the browser tier is unsupported outright — reported before probing, since no
    ``--fix`` can install a wheel that does not exist (#197). Available memory is printed
    first, with a warning below 2 GiB; it never changes the exit code (#183).
    """
    if is_musl():
        typer.echo(f"chromium: unsupported platform — {MUSL_UNSUPPORTED_MSG}", err=True)
        raise typer.Exit(1)
    _report_memory()
    error = chromium_launch_error(headless=not headed)
    if error is None:
        typer.echo("chromium: ok")
        return
    if is_no_display_error(error):
        # The browser got far enough to look for an X server, so it is installed (#353).
        typer.echo(
            "chromium: installed, but a headed launch needs a display — "
            "run under `xvfb-run -a` or set DISPLAY",
            err=True,
        )
        raise typer.Exit(1)
    path = _browsers_path()
    link = _dangling_symlink(path)
    if not fix:
        if link is not None:
            typer.echo(
                f"chromium: browser cache {link} is a dangling symlink to {os.path.realpath(link)}",
                err=True,
            )
        typer.echo(
            "chromium: missing — run `polyfetch doctor --fix` (or `make setup_browsers`)", err=True
        )
        raise typer.Exit(1)
    if path is not None and link is not None:
        _create_link_target(path, link)
    typer.echo("chromium: missing — installing via patchright …")
    if _install_chromium() != 0:
        typer.echo("chromium: install failed", err=True)
        raise typer.Exit(1)
    typer.echo("chromium: ok (installed)")


def _wait_for_person(
    session: RenderSession, wait_for_function: str | None, *, err: bool = False
) -> None:
    """Block until the person has passed the check: a JS predicate, or Enter (#59).

    ``err=True`` prompts on stderr, so ``fetch --manual`` keeps stdout for its result.
    """
    if wait_for_function is not None:
        session.wait_for_function(wait_for_function)
        return
    typer.prompt(
        f"Pass the check in the browser window (DISPLAY={os.environ.get('DISPLAY', '')!r}), "
        "then press Enter",
        default="",
        show_default=False,
        err=err,
    )


@app.command()
def takeover(
    url: Annotated[str, typer.Argument(help="Page to open in a headed browser window.")],
    save_state: Annotated[
        Path | None,
        typer.Option(
            "--save-state",
            help="Where to write the storage state (cookies + localStorage) once you are "
            "through. It is a credential: keep it private. Reuse it with `fetch --storage-state`.",
        ),
    ] = None,
    profile: Annotated[
        str | None,  # not Path: Path("") is ".", which would hide an empty value
        typer.Option(
            "--profile",
            help="Instead of --save-state: keep the whole browser profile in this directory, "
            "for sites that rotate their session tokens. It holds credentials: keep it private "
            "(chmod 700). Reuse it with `render_session(user_data_dir=...)`.",
        ),
    ] = None,
    wait_for_function: Annotated[
        str | None,
        typer.Option(
            "--wait-for-function",
            help="JS expression that turns truthy once the check is passed; waits for it "
            "instead of prompting for Enter.",
        ),
    ] = None,
    timeout: Annotated[
        float,
        typer.Option(
            "--timeout",
            help="Seconds for navigation and for --wait-for-function; the Enter prompt never "
            "times out.",
            min=0,
        ),
    ] = 300.0,
) -> None:
    """Let a person pass a bot check in a headed window, then save the session or keep the profile.

    Needs a display the person can see (a desktop, X forwarding, or Xvfb with VNC); under a
    bare ``xvfb-run`` nobody can see the window. A state file is not written on failure.
    """
    if (save_state is None) == (profile is None):
        raise typer.BadParameter("use one of --save-state or --profile")
    if profile == "":
        raise typer.BadParameter("the profile directory cannot be empty")
    user_data_dir = Path(profile) if profile is not None else None
    try:
        with render_session(
            url, headless=False, timeout=timeout, user_data_dir=user_data_dir
        ) as session:
            _wait_for_person(session, wait_for_function)
            if save_state is not None:
                session.save_storage_state(save_state)
    except FetchError as exc:
        _exit_fetch_error(url, exc, json_output=False)
    except (PwError, OSError) as exc:
        first_line = (str(exc).strip().splitlines() or [repr(exc)])[0]
        saved = "" if profile is not None else ", nothing saved"  # a profile keeps what it got
        typer.echo(f"takeover failed{saved}: {first_line}", err=True)
        raise typer.Exit(1) from exc
    if save_state is not None:
        typer.echo(f"saved storage state to {save_state}")
    else:
        typer.echo(f"session kept in profile {profile}")


# --------------------------------------------------------------------------- #
# Contrib: easter-hunt. The single point where core references contrib — wrapped
# in try/except so removing src/polyfetch_scrape/contrib/ leaves the core CLI
# fully functional. Core never imports contrib anywhere else.
# --------------------------------------------------------------------------- #
try:
    from polyfetch_scrape.contrib.easter_hunt import Finding, hunt
    from polyfetch_scrape.contrib.easter_hunt.seeds import WELL_KNOWN_PATHS

    easter_hunt_app = typer.Typer(
        no_args_is_help=True, help="Scan fetched pages for notable artifacts."
    )

    def _read_seeds_file(seeds_file: Path) -> list[str]:
        try:
            text = seeds_file.read_text()
        except OSError as exc:
            raise typer.BadParameter(f"Cannot read seeds file: {exc}") from exc
        stripped = (line.strip() for line in text.splitlines())
        return [line for line in stripped if line and not line.startswith("#")]

    def _resolve_seeds(url: str | None, seeds_file: Path | None) -> list[str]:
        if url is not None and seeds_file is not None:
            raise typer.BadParameter("Provide a URL or --seeds-file, not both")
        if seeds_file is not None:
            seeds = _read_seeds_file(seeds_file)
        elif url is not None:
            seeds = [url]
        else:
            raise typer.BadParameter("Provide a URL or --seeds-file")
        if not seeds:
            raise typer.BadParameter("No seeds to scan")
        for seed in seeds:
            if not seed.startswith(("http://", "https://")):
                raise typer.BadParameter(f"URL must be http(s): {seed}")
        return seeds

    def _format_finding(f: "Finding") -> str:
        # URL first (mirrors the fetch/bulk text format) so each line names its source.
        return (
            f"{f.url}  [{f.severity}] {f.category} @ {f.location}  "
            f"({f.confidence:.0%})  {f.snippet}"
        )

    @easter_hunt_app.command()
    def scan(
        url: Annotated[str | None, typer.Argument(help="Single URL to scan")] = None,
        seeds_file: Annotated[
            Path | None, typer.Option("--seeds-file", help="File of URLs, one per line")
        ] = None,
        include_wellknown: Annotated[
            bool,
            typer.Option(
                "--include-wellknown", help='Also sweep well-known paths (on top of the "/" probe)'
            ),
        ] = False,
        json_output: Annotated[
            bool, typer.Option("--json", help="Emit JSON instead of text")
        ] = False,
    ) -> None:
        """Scan one or more URLs for notable page artifacts."""
        seeds = _resolve_seeds(url, seeds_file)
        paths = ("/", *WELL_KNOWN_PATHS) if include_wellknown else ("/",)
        try:
            findings = hunt(seeds, paths=paths)
        except ValueError as exc:  # SSRF guard: internal address (see utils/_ssrf.py)
            raise typer.BadParameter(str(exc)) from exc

        if json_output:
            typer.echo(json.dumps([asdict(f) for f in findings]))
        else:
            for finding in findings:
                typer.echo(_format_finding(finding))

    app.add_typer(easter_hunt_app, name="easter-hunt")
except ModuleNotFoundError:  # pragma: no cover - contrib is an optional extra
    pass
