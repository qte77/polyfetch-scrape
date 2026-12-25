import re
import socket
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from patchright import sync_api as pw_sync

from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.render_session import RenderSession, render_session
from tests.conftest import REAL_GETADDRINFO

# The exported render_session name (the RenderSession alias) shadows the submodule
# attribute, so grab the real module object from sys.modules to patch its sync_playwright.
_RS_MOD = sys.modules["polyfetch_scrape.render_session"]

_IPHONE_13_DEVICE: dict[str, Any] = {
    "user_agent": "UA-iphone",
    "viewport": {"width": 390, "height": 844},
    "is_mobile": True,
    "has_touch": True,
    "device_scale_factor": 3,
    "default_browser_type": "chromium",
}


def _make_session_chain(
    monkeypatch: pytest.MonkeyPatch,
    *,
    goto_side_effect: Any = None,
    screenshot: bytes = b"\x89PNG",
    video_path: str = "captured-videos/session.webm",
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    """Wire a sync_playwright().start() -> page chain. Returns (page, context, browser, pw)."""
    page = MagicMock(spec=pw_sync.Page)
    page.url = "https://example.com/"
    if goto_side_effect is not None:
        page.goto.side_effect = goto_side_effect
    page.screenshot.return_value = screenshot
    page.video = MagicMock()
    page.video.path.return_value = video_path

    context = MagicMock(spec=pw_sync.BrowserContext)
    context.new_page.return_value = page

    browser = MagicMock(spec=pw_sync.Browser)
    browser.new_context.return_value = context

    pw_instance = MagicMock(spec=pw_sync.Playwright)
    pw_instance.chromium.launch.return_value = browser
    pw_instance.devices = {"iPhone 13": dict(_IPHONE_13_DEVICE)}

    sp = MagicMock()
    sp.start.return_value = pw_instance
    monkeypatch.setattr(_RS_MOD, "sync_playwright", MagicMock(return_value=sp))
    return page, context, browser, pw_instance


def _handlers(page: MagicMock) -> dict[str, Any]:
    return {c.args[0]: c.args[1] for c in page.on.call_args_list}


def _fake_console(msg_type: str, text: str) -> MagicMock:
    msg = MagicMock()
    msg.type = msg_type
    msg.text = text
    return msg


def test_enter_navigates_and_exposes_page(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch)

    with render_session("https://example.com", wait_until="networkidle") as s:
        assert s.page is page

    # #453: navigate to "commit" first, then wait for the requested load state
    page.goto.assert_called_once_with("https://example.com", wait_until="commit", timeout=30000)
    page.wait_for_load_state.assert_called_once_with("networkidle", timeout=30000)


def _response(status: int) -> MagicMock:
    response = MagicMock(spec=pw_sync.Response)
    response.status = status
    return response


def test_load_state_timeout_after_an_error_status_names_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#453: a polling challenge page answers 403 and never goes idle; the timeout says so."""
    page, context, browser, pw = _make_session_chain(monkeypatch)
    page.goto.return_value = _response(403)
    page.wait_for_load_state.side_effect = pw_sync.TimeoutError("load state timeout")

    with (
        pytest.raises(FetchError, match="HTTP 403") as excinfo,
        render_session("https://example.com", wait_until="networkidle"),
    ):
        pass

    assert excinfo.value.status == 403
    assert isinstance(excinfo.value.__cause__, pw_sync.TimeoutError)
    context.close.assert_called_once()
    browser.close.assert_called_once()
    pw.stop.assert_called_once()


@pytest.mark.parametrize("status", [400, 500])
def test_load_state_timeout_names_any_error_status(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    page, *_ = _make_session_chain(monkeypatch)
    page.goto.return_value = _response(status)
    page.wait_for_load_state.side_effect = pw_sync.TimeoutError("load state timeout")

    with pytest.raises(FetchError, match=f"HTTP {status}"), render_session("https://example.com"):
        pass


def test_load_state_other_pwerror_propagates_raw_and_tears_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-timeout error from the load-state wait (e.g. a closed target) escapes as-is."""
    page, context, browser, pw = _make_session_chain(monkeypatch)
    page.goto.return_value = _response(403)
    page.wait_for_load_state.side_effect = pw_sync.Error("Target page has been closed")

    with pytest.raises(pw_sync.Error, match="closed"), render_session("https://example.com"):
        pass

    context.close.assert_called_once()
    browser.close.assert_called_once()
    pw.stop.assert_called_once()


@pytest.mark.parametrize("status", [200, 399, None])
def test_load_state_timeout_after_a_success_status_stays_a_plain_timeout(
    monkeypatch: pytest.MonkeyPatch, status: int | None
) -> None:
    page, *_ = _make_session_chain(monkeypatch)
    page.goto.return_value = None if status is None else _response(status)
    page.wait_for_load_state.side_effect = pw_sync.TimeoutError("load state timeout")

    with (
        pytest.raises(FetchError, match="navigation timed out") as excinfo,
        render_session("https://example.com", wait_until="networkidle"),
    ):
        pass

    assert "HTTP" not in str(excinfo.value)
    assert excinfo.value.status is None


def test_an_error_status_that_loads_still_opens_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#453 changes only the timeout message: a 404 page that loads is still scriptable."""
    page, *_ = _make_session_chain(monkeypatch)
    page.goto.return_value = _response(404)

    with render_session("https://example.com") as s:
        assert s.page is page


def test_methods_map_to_page_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch)

    with render_session("https://example.com", timeout=5.0) as s:
        s.click("#a")
        s.click_text("Go")
        s.fill("#b", "hi")
        s.submit()
        s.wait_for_selector("#c")
        s.wait_for_function("() => true")
        s.wait_ms(250)

    page.click.assert_called_once_with("#a", timeout=5000)
    page.get_by_text.assert_called_once_with("Go")
    page.get_by_text.return_value.click.assert_called_once_with(timeout=5000)
    page.fill.assert_called_once_with("#b", "hi", timeout=5000)
    page.keyboard.press.assert_called_once_with("Enter")
    page.wait_for_selector.assert_called_once_with("#c", timeout=5000)
    page.wait_for_function.assert_called_once_with("() => true", timeout=5000)
    page.wait_for_timeout.assert_called_once_with(250)


def test_page_default_timeouts_set_from_session_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """#216: raw `s.page` calls (e.g. `s.page.locator(...).click()`) fell back to Playwright's
    own 30000ms default regardless of the session's `timeout=`, silently burning multiples of
    the intended budget. Set both page-level defaults from the session timeout so `.page` and
    the RenderSession convenience methods agree."""
    page, *_ = _make_session_chain(monkeypatch)

    with render_session("https://example.com", timeout=5.0):
        pass

    page.set_default_timeout.assert_called_once_with(5000)
    page.set_default_navigation_timeout.assert_called_once_with(5000)


def test_render_session_is_the_class(monkeypatch: pytest.MonkeyPatch) -> None:
    """`render_session` is an alias of `RenderSession`, not a second copy of its signature."""
    _make_session_chain(monkeypatch)

    assert render_session is RenderSession
    with render_session("https://example.com") as s:
        assert isinstance(s, RenderSession)


def test_shot_stores_named_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch, screenshot=b"PNGDATA")

    with render_session("https://example.com") as s:
        out = s.shot("after")

    assert out == b"PNGDATA"
    assert s.screenshots["after"] == b"PNGDATA"
    page.screenshot.assert_called_once_with()


def test_console_capture_populates(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        handlers = _handlers(page)
        handlers["console"](_fake_console("error", "boom"))
        handlers["pageerror"]("Uncaught Z")

    assert "boom" in s.console_errors
    assert "Uncaught Z" in s.console_errors


def test_teardown_on_normal_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, browser, pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com"):
        pass

    context.close.assert_called_once_with()
    browser.close.assert_called_once_with()
    pw.stop.assert_called_once_with()


def test_screenshot_on_exception_and_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, browser, pw = _make_session_chain(monkeypatch, screenshot=b"ERRSHOT")

    with pytest.raises(RuntimeError, match="boom"), render_session("https://example.com") as s:
        raise RuntimeError("boom")

    assert s.screenshots["exception"] == b"ERRSHOT"
    context.close.assert_called_once_with()
    browser.close.assert_called_once_with()
    pw.stop.assert_called_once_with()


def test_goto_timeout_raises_fetcherror(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, browser, pw = _make_session_chain(
        monkeypatch, goto_side_effect=pw_sync.TimeoutError("nav timeout")
    )

    with (
        pytest.raises(FetchError, match="navigation timed out"),
        render_session("https://example.com"),
    ):
        pass

    context.close.assert_called_once()
    browser.close.assert_called_once()
    pw.stop.assert_called_once()


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.invalid/", "ERR_NAME_NOT_RESOLVED"),
        ("Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at https://x.invalid/", "ERR_HTTP2_PROTOCOL"),
        ("Page.goto: net::ERR_BLOCKED_BY_CLIENT at https://x.invalid/", "ERR_BLOCKED_BY_CLIENT"),
        ("Page.goto: Download is starting", "Download is starting"),
    ],
)
def test_goto_navigation_failure_raises_fetcherror(
    monkeypatch: pytest.MonkeyPatch, message: str, kind: str
) -> None:
    """#392: a navigation error, guard block or download on open is a FetchError naming the
    cause, chained, torn down."""
    _page, context, browser, pw = _make_session_chain(
        monkeypatch, goto_side_effect=pw_sync.Error(message)
    )

    with (
        pytest.raises(FetchError, match=f"navigation failed \\(.*{kind}") as excinfo,
        render_session("https://x.invalid/"),
    ):
        pass

    assert isinstance(excinfo.value.__cause__, pw_sync.Error)
    context.close.assert_called_once()
    browser.close.assert_called_once()
    pw.stop.assert_called_once()


def test_goto_other_pwerror_propagates_raw_and_tears_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """The #392 mapping is narrow: any other goto error (e.g. an invalid URL) escapes as-is,
    and the session still closes everything it opened."""
    _page, context, browser, pw = _make_session_chain(
        monkeypatch,
        goto_side_effect=pw_sync.Error("Page.goto: Protocol error (Page.navigate): invalid URL"),
    )

    with pytest.raises(pw_sync.Error, match="Protocol error") as excinfo, render_session("http://"):
        pass

    assert type(excinfo.value) is pw_sync.Error
    context.close.assert_called_once()
    browser.close.assert_called_once()
    pw.stop.assert_called_once()


def test_render_session_exported_from_package_root() -> None:
    import polyfetch_scrape

    assert hasattr(polyfetch_scrape, "render_session")
    assert "render_session" in polyfetch_scrape.__all__


def test_context_kwargs_reach_new_context(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, _context, browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com", device="iPhone 13", color_scheme="dark"):
        pass

    kwargs = browser.new_context.call_args.kwargs
    assert kwargs["color_scheme"] == "dark"
    assert kwargs["user_agent"] == "UA-iphone"
    assert kwargs["default_browser_type"] == "chromium"


def test_new_context_no_kwargs_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, _context, browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com"):
        pass

    browser.new_context.assert_called_once_with()


def test_video_path_set_after_teardown_when_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch, video_path="captured-videos/session.webm")

    with render_session("https://example.com", record_video_dir="captured-videos") as s:
        assert s.video_path is None  # not finalized until the context closes

    assert s.video_path == Path("captured-videos/session.webm")
    page.video.path.assert_called_once_with()


def test_video_path_read_before_browser_close_and_pw_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression (#199): video.path() must be read after context.close() but before
    browser.close()/pw.stop() -- Patchright only finalizes the video once its context has
    closed, and video.path() needs a live driver connection to resolve it.
    """
    page, context, browser, pw = _make_session_chain(
        monkeypatch, video_path="captured-videos/session.webm"
    )
    order: list[str] = []
    context.close.side_effect = lambda: order.append("context.close")
    browser.close.side_effect = lambda: order.append("browser.close")
    pw.stop.side_effect = lambda: order.append("pw.stop")
    page.video.path.side_effect = lambda: (
        order.append("video.path") or "captured-videos/session.webm"
    )

    with render_session("https://example.com", record_video_dir="captured-videos") as s:
        pass

    assert order == ["context.close", "video.path", "browser.close", "pw.stop"]
    assert s.video_path == Path("captured-videos/session.webm")


def test_video_path_none_when_not_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    page, *_ = _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        pass

    assert s.video_path is None
    page.video.path.assert_not_called()


def test_har_path_set_after_teardown_when_recording(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _make_session_chain(monkeypatch)
    har = tmp_path / "session.har"

    with render_session("https://example.com", record_har_path=str(har)) as s:
        assert s.har_path is None  # not set until the context closes

    assert s.har_path == har


def test_har_path_set_before_browser_close_and_pw_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#229: mirrors the #199 ordering lesson. Patchright writes the HAR on context.close(),
    so har_path must be set right after that -- not deferred until browser.close()/pw.stop()."""
    _page, context, browser, pw = _make_session_chain(monkeypatch)
    har = tmp_path / "session.har"
    order: list[str] = []
    holder: dict[str, Any] = {}

    context.close.side_effect = lambda: order.append("context.close")

    def _browser_close() -> None:
        order.append("browser.close")
        assert holder["session"].har_path == har  # already set before browser closes

    browser.close.side_effect = _browser_close
    pw.stop.side_effect = lambda: order.append("pw.stop")

    with render_session("https://example.com", record_har_path=str(har)) as s:
        holder["session"] = s

    assert order == ["context.close", "browser.close", "pw.stop"]


def test_har_path_none_when_not_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        pass

    assert s.har_path is None


# --------------------------------------------------------------------------- #
# headless launch option (#190): mirrors the fetch-tier patchright_backend fix —
# headless=True was hardcoded at this launch site too.
# --------------------------------------------------------------------------- #


def test_launches_headless_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, _context, _browser, pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com"):
        pass

    pw.chromium.launch.assert_called_once_with(headless=True)


def test_launches_headed_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, _context, _browser, pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com", headless=False):
        pass

    pw.chromium.launch.assert_called_once_with(headless=False)


# --------------------------------------------------------------------------- #
# Setup failures (#312 follow-up): a failed launch is a FetchError with the doctor
# hint, and any setup failure stops the driver instead of leaking it.
# --------------------------------------------------------------------------- #


def test_missing_browser_raises_fetch_error_with_doctor_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _page, _context, _browser, pw = _make_session_chain(monkeypatch)
    pw.chromium.launch.side_effect = pw_sync.Error(
        "BrowserType.launch: Executable doesn't exist at /x/chrome\n╔══ box ══╗"
    )

    with pytest.raises(FetchError, match=r"Executable doesn't exist.*polyfetch doctor --fix"):
        render_session("https://example.com").__enter__()

    pw.stop.assert_called_once()


def test_headed_launch_without_display_raises_display_fetch_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#59: the driver's no-XServer box must not surface as a doctor hint."""
    _page, _context, _browser, pw = _make_session_chain(monkeypatch)
    pw.chromium.launch.side_effect = pw_sync.Error(
        "BrowserType.launch: Target page, context or browser has been closed\n"
        "Browser logs:\n║ Looks like you launched a headed browser without a XServer running."
    )

    with pytest.raises(FetchError, match=r"display") as excinfo:
        render_session("https://example.com", headless=False).__enter__()

    assert "doctor" not in str(excinfo.value)
    assert "xvfb-run" in str(excinfo.value)
    pw.stop.assert_called_once()


def test_setup_failure_after_launch_closes_browser_and_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _page, _context, browser, pw = _make_session_chain(monkeypatch)
    browser.new_context.side_effect = pw_sync.Error("new_context failed")

    with pytest.raises(pw_sync.Error, match="new_context failed"):
        render_session("https://example.com").__enter__()

    browser.close.assert_called_once()
    pw.stop.assert_called_once()


# --------------------------------------------------------------------------- #
# Authenticated sessions (#200): storage_state, cookies, extra_http_headers
# --------------------------------------------------------------------------- #


def test_storage_state_reaches_new_context(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, _context, browser, _pw = _make_session_chain(monkeypatch)
    state = {"cookies": [], "origins": []}

    with render_session("https://example.com", storage_state=state):
        pass

    assert browser.new_context.call_args.kwargs["storage_state"] == state


def test_cookies_applied_before_new_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)
    order: list[str] = []
    context.add_cookies.side_effect = lambda *_a: order.append("add_cookies")
    context.new_page.side_effect = lambda: order.append("new_page") or context.new_page.return_value

    cookie = {"name": "session", "value": "abc", "url": "https://example.com"}
    with render_session("https://example.com", cookies=(cookie,)):
        pass

    context.add_cookies.assert_called_once_with([cookie])
    assert order == ["add_cookies", "new_page"]


def test_extra_http_headers_set_on_context(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com", extra_http_headers={"Authorization": "Bearer t"}):
        pass

    context.set_extra_http_headers.assert_called_once_with({"Authorization": "Bearer t"})


def test_no_extra_http_headers_call_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com"):
        pass

    context.set_extra_http_headers.assert_not_called()


def test_save_storage_state_creates_parent_dir_and_calls_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)
    target = tmp_path / "nested" / "does" / "not" / "exist" / "state.json"

    with render_session("https://example.com") as s:
        s.save_storage_state(target)

    assert target.parent.is_dir()
    context.storage_state.assert_called_once_with(path=str(target))


def test_save_storage_state_after_exit_raises_fetcherror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Mirrors the #199 ordering lesson: a post-teardown call must fail loudly with a typed
    error naming the cause, not with the driver's own dead-context error."""
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        pass

    with pytest.raises(FetchError, match="save_storage_state"):
        s.save_storage_state(tmp_path / "state.json")
    context.storage_state.assert_not_called()


def test_enter_raises_fetcherror_for_missing_storage_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#200 review fix: a bad storage_state path must not escape as a raw FileNotFoundError,
    and must not even start the Patchright driver."""
    sync_playwright_mock = MagicMock()
    monkeypatch.setattr(_RS_MOD, "sync_playwright", sync_playwright_mock)
    missing = tmp_path / "does-not-exist.json"

    with (
        pytest.raises(FetchError, match=re.escape(str(missing))),
        render_session("https://example.com", storage_state=str(missing)),
    ):
        pass

    sync_playwright_mock.assert_not_called()


def test_enter_raises_fetcherror_for_invalid_json_storage_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sync_playwright_mock = MagicMock()
    monkeypatch.setattr(_RS_MOD, "sync_playwright", sync_playwright_mock)
    bad_state = tmp_path / "bad_state.json"
    bad_state.write_text("{not valid json")

    with (
        pytest.raises(FetchError, match="not valid JSON"),
        render_session("https://example.com", storage_state=str(bad_state)),
    ):
        pass

    sync_playwright_mock.assert_not_called()


# --------------------------------------------------------------------------- #
# Opt-in full network capture (#182): CDP Network-domain log, incl. SSE
# --------------------------------------------------------------------------- #


def test_network_log_empty_and_no_cdp_session_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        pass

    assert s.network_log == []
    assert s.network_log_truncated is False
    context.new_cdp_session.assert_not_called()


def test_capture_network_opens_a_cdp_session_sending_only_network_enable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp

    with render_session("https://example.com", capture_network=True) as s:
        assert s.network_log == []  # live list, same object the handlers would fill

    sent_methods = {c.args[0] for c in cdp.send.call_args_list}
    assert sent_methods == {"Network.enable"}


def test_capture_network_populates_network_log_live(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp

    with render_session("https://example.com", capture_network=True) as s:
        handlers = {c.args[0]: c.args[1] for c in cdp.on.call_args_list}
        handlers["Network.requestWillBeSent"](
            {
                "requestId": "r1",
                "request": {"url": "https://x.test/a", "method": "GET"},
                "timestamp": 1.0,
            }
        )
        handlers["Network.eventSourceMessageReceived"](
            {"requestId": "r1", "eventName": "message", "data": "hi", "timestamp": 1.1}
        )
        # s.network_log is the SAME list the handler appends to -- visible mid-session.
        assert s.network_log[0]["url"] == "https://x.test/a"
        assert s.network_log[0]["sse_messages"][0]["data"] == "hi"

    assert s.network_log_truncated is False


def test_capture_network_marks_inflight_request_unfinished_at_teardown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#182 review gap: a request still open when the session tears down must not stay
    silently unresolved forever."""
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp

    with render_session("https://example.com", capture_network=True) as s:
        handlers = {c.args[0]: c.args[1] for c in cdp.on.call_args_list}
        handlers["Network.requestWillBeSent"](
            {
                "requestId": "r1",
                "request": {"url": "https://x.test/open", "method": "GET"},
                "timestamp": 1.0,
            }
        )
        # still open: no responseReceived/loadingFinished/loadingFailed before teardown

    assert s.network_log[0]["status"] is None
    assert s.network_log[0]["error"] == "unfinished at close"


def test_read_only_session_routes_before_the_page_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com/posts/a", read_only=True):
        pass

    assert browser.new_context.call_args.kwargs["service_workers"] == "block"
    names = [c[0] for c in context.mock_calls]
    assert names.index("route") < names.index("new_page")
    assert context.route.call_args.args[0] == "**/*"


def test_session_not_read_only_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, _browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com/posts/a"):
        pass

    context.route.assert_not_called()


def test_block_internal_session_routes_before_the_page_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _page, context, browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com/posts/a", block_internal=True):
        pass

    assert browser.new_context.call_args.kwargs["service_workers"] == "block"
    names = [c[0] for c in context.mock_calls]
    assert names.index("route") < names.index("new_page")
    assert context.route.call_args.args[0] == "**/*"


def test_session_not_block_internal_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _page, context, browser, _pw = _make_session_chain(monkeypatch)

    with render_session("https://example.com/posts/a"):
        pass

    context.route.assert_not_called()
    assert "proxy" not in browser.new_context.call_args.kwargs


def test_block_internal_session_goes_through_the_pinning_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#355: the session's context uses a loopback SOCKS5 proxy that stops with the session."""
    _page, _context, browser, _pw = _make_session_chain(monkeypatch)
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)  # dial the 127.0.0.1 literal

    with render_session("https://example.com/posts/a", block_internal=True):
        server = browser.new_context.call_args.kwargs["proxy"]["server"]
        assert server.startswith("socks5://127.0.0.1:")
        port = int(server.rsplit(":", 1)[1])
        socket.create_connection(("127.0.0.1", port), timeout=2).close()  # listening

    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_fingerprint_report_one_evaluate_in_isolated_world(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#179: diagnostic only -- exactly one evaluate, Patchright's default isolated world
    (never isolated_context=False), no CDP session, no extra navigation."""
    page, context, *_ = _make_session_chain(monkeypatch)
    page.evaluate.return_value = {
        "webgl_vendor": None,
        "webgl_renderer": None,
        "webdriver": False,
        "user_agent": "HeadlessChrome/130",
        "plugins": 0,
        "mime_types": 0,
        "languages": ["en-US"],
        "outer_width": 0,
        "outer_height": 0,
    }

    with render_session("https://example.com") as s:
        report = s.fingerprint_report()

    page.evaluate.assert_called_once()
    assert "isolated_context" not in page.evaluate.call_args.kwargs
    context.new_cdp_session.assert_not_called()
    page.goto.assert_called_once()
    assert set(report) == {"signals", "tells"}
    assert report["signals"] == page.evaluate.return_value
    assert {"webgl_unavailable", "headless_ua", "no_plugins", "zero_outer_size"} <= set(
        report["tells"]
    )


def test_fingerprint_report_after_close_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_session_chain(monkeypatch)

    with render_session("https://example.com") as s:
        pass

    with pytest.raises(FetchError, match="closed"):
        s.fingerprint_report()


# --------------------------------------------------------------------------- #
# #292: user_data_dir keeps a Chromium profile across runs via a persistent context.
# --------------------------------------------------------------------------- #


def _persistent_chain(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Wire launch_persistent_context; it opens on one about:blank page. Returns (page, ctx, pw)."""
    page, context, _browser, pw = _make_session_chain(monkeypatch)
    context.pages = [page]
    pw.chromium.launch_persistent_context.return_value = context
    return page, context, pw


def test_user_data_dir_launches_a_persistent_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    page, context, pw = _persistent_chain(monkeypatch)

    with render_session(
        "https://example.com", user_data_dir=tmp_path / "p", device="iPhone 13"
    ) as s:
        assert s.page is page

    args, kwargs = pw.chromium.launch_persistent_context.call_args
    assert args == (str(tmp_path / "p"),)
    assert kwargs["headless"] is True
    assert kwargs["user_agent"] == "UA-iphone"
    assert "default_browser_type" not in kwargs  # launch_persistent_context has no such kwarg
    pw.chromium.launch.assert_not_called()
    context.new_page.assert_not_called()  # the about:blank page is reused, no extra tab
    context.close.assert_called_once()
    pw.stop.assert_called_once()


def test_user_data_dir_opens_a_page_when_the_context_has_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    page, context, _pw = _persistent_chain(monkeypatch)
    context.pages = []

    with render_session("https://example.com", user_data_dir=tmp_path) as s:
        assert s.page is page

    context.new_page.assert_called_once_with()


@pytest.mark.parametrize(
    ("extra", "word"),
    [
        ({"storage_state": {"cookies": [], "origins": []}}, "storage_state"),
        ({"read_only": True}, "read_only"),
        ({"block_internal": True}, "block_internal"),
    ],
)
def test_user_data_dir_refuses_options_a_profile_cannot_honour(
    tmp_path: Path, extra: dict[str, Any], word: str
) -> None:
    with pytest.raises(ValueError, match=word):
        render_session("https://example.com", user_data_dir=tmp_path, **extra)


def test_user_data_dir_refuses_an_empty_path() -> None:
    # Patchright turns "" into a throwaway profile, so nothing would persist.
    with pytest.raises(ValueError, match="empty"):
        render_session("https://example.com", user_data_dir="")


def test_user_data_dir_launch_failure_keeps_the_start_failure_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Patchright's own "profile is already in use" text passes through the shared mapping."""
    _page, _context, pw = _persistent_chain(monkeypatch)
    pw.chromium.launch_persistent_context.side_effect = pw_sync.Error(
        "BrowserType.launch_persistent_context: Failed to launch: the profile is already in use"
        " by another instance of Chromium.\nBrowser logs: ..."
    )

    with pytest.raises(FetchError, match=r"failed to start \(.*already in use"):
        render_session("https://example.com", user_data_dir=tmp_path).__enter__()

    pw.stop.assert_called_once()
