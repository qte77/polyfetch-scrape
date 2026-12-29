import re
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import MagicMock, PropertyMock

import pytest
from patchright import sync_api as pw_sync
from patchright._impl._errors import TargetClosedError

from polyfetch_scrape._backends import FingerprintBlock, patchright_backend
from polyfetch_scrape._backends._proxy import parse_proxy
from polyfetch_scrape.errors import AuthRequired, BrowserCrashed, FetchError, GoneError, LegalBlock
from polyfetch_scrape.render_options import RenderAction, RenderOptions, Screenshot
from polyfetch_scrape.retry import RETRY_AFTER_CAP_S, RetryPolicy
from tests._challenge_pages import MARKERS

_IPHONE_13_DEVICE: dict[str, Any] = {
    "user_agent": "UA-iphone",
    "viewport": {"width": 390, "height": 844},
    "is_mobile": True,
    "has_touch": True,
    "device_scale_factor": 3,
    "default_browser_type": "chromium",
}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.patchright_backend.time.sleep", lambda _s: None)


_ENV_PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "SOCKS_SERVER",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "socks_server",
)


@pytest.fixture(autouse=True)
def _no_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """An environment proxy adds the WebRTC flag (#457); keep launch args independent of
    the runner's environment."""
    for var in _ENV_PROXY_VARS:
        monkeypatch.delenv(var, raising=False)


def _make_pw_chain(
    monkeypatch: pytest.MonkeyPatch,
    *,
    goto_side_effect: Any = None,
    response_status: int = 200,
    response_headers: dict[str, str] | None = None,
    page_content: str = "<html><body>ok</body></html>",
    final_url: str = "https://example.com/",
    video_path: str = "captured-videos/abc123.webm",
) -> tuple[MagicMock, MagicMock]:
    """Wire a complete sync_playwright() -> page chain. Returns (page, response_mock).

    ``page._test_browser`` exposes the ``browser`` mock so tests can assert on the
    kwargs passed to ``browser.new_context(...)`` without widening the return tuple.
    """
    response = MagicMock(spec=pw_sync.Response)
    response.status = response_status
    response.all_headers.return_value = response_headers or {"content-type": "text/html"}

    page = MagicMock(spec=pw_sync.Page)
    page.url = final_url
    page.content.return_value = page_content
    if goto_side_effect is not None:
        page.goto.side_effect = goto_side_effect
    else:
        page.goto.return_value = response
    page.video = MagicMock()
    page.video.path.return_value = video_path

    context = MagicMock(spec=pw_sync.BrowserContext)
    context.new_page.return_value = page

    browser = MagicMock(spec=pw_sync.Browser)
    browser.new_context.return_value = context
    page._test_browser = browser

    chromium = MagicMock()
    chromium.launch.return_value = browser
    page._test_chromium = chromium

    pw_instance = MagicMock(spec=pw_sync.Playwright)
    pw_instance.chromium = chromium
    pw_instance.devices = {"iPhone 13": dict(_IPHONE_13_DEVICE)}

    pw_cm = MagicMock()
    pw_cm.__enter__ = MagicMock(return_value=pw_instance)
    pw_cm.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.sync_playwright",
        MagicMock(return_value=pw_cm),
    )
    return page, response


def test_patchright_backend_returns_response_on_200(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    _make_pw_chain(monkeypatch)

    # Act
    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    # Assert
    assert resp.status == 200
    assert resp.backend == "patchright"
    assert b"ok" in resp.body
    assert resp.content_type == "text/html"
    assert resp.request_user_agent is None


def test_patchright_backend_response_user_agent_from_explicit_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(user_agent="UA-explicit"),
    )

    assert resp.request_user_agent == "UA-explicit"


def test_patchright_backend_response_user_agent_from_device_preset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(device="iPhone 13"),
    )

    assert resp.request_user_agent == "UA-iphone"


def test_patchright_backend_response_user_agent_header_override_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller-supplied header reaches the wire via set_extra_http_headers and wins."""
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers={"User-Agent": "UA-header-override"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(device="iPhone 13"),
    )

    assert resp.request_user_agent == "UA-header-override"


def test_patchright_backend_fails_loudly_on_musl(monkeypatch: pytest.MonkeyPatch) -> None:
    """No musllinux patchright wheel → name the limitation instead of launching (#197)."""
    page, _ = _make_pw_chain(monkeypatch)
    monkeypatch.setattr("polyfetch_scrape._platform.is_musl", lambda: True)

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    message = str(excinfo.value)
    assert "musllinux" in message  # names the limitation
    assert "--max-tier curl_cffi" in message  # names the workaround
    page.goto.assert_not_called()  # the gate runs before any browser work


def test_patchright_backend_raises_fingerprintblock_on_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch, response_status=403)

    with pytest.raises(FingerprintBlock):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )


def test_patchright_backend_fingerprintblock_carries_bounded_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(
        monkeypatch,
        response_status=403,
        response_headers={"content-type": "text/html", "set-cookie": "sid=abc123"},
        page_content="<html>blocked</html>",
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    exc = excinfo.value
    assert exc.status == 403
    assert exc.headers == {"content-type": "text/html"}  # set-cookie redacted
    assert exc.body_excerpt == "<html>blocked</html>"


def test_patchright_backend_body_excerpt_capped_at_2kb(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_pw_chain(monkeypatch, response_status=403, page_content="y" * 3000)

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    assert excinfo.value.body_excerpt is not None
    assert len(excinfo.value.body_excerpt) == 2048


def test_patchright_backend_empty_2xx_html_body_raises_fingerprintblock_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(
        monkeypatch,
        response_status=200,
        response_headers={"content-type": "text/html"},
        page_content="",
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert excinfo.value.status == 200
    assert page.goto.call_count == 1  # deterministic soft block — no point retrying


def test_patchright_backend_empty_2xx_missing_content_type_raises_fingerprintblock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch, response_status=200, response_headers={}, page_content="")

    with pytest.raises(FingerprintBlock):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )


@pytest.mark.parametrize(
    ("status", "headers", "page_content"),
    [
        (204, {}, ""),
        (200, {"content-type": "application/json"}, ""),
        (200, {"content-type": "text/html"}, "<html>real content</html>"),
    ],
)
def test_patchright_backend_does_not_soft_block_exempt_cases(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    headers: dict[str, str],
    page_content: str,
) -> None:
    _make_pw_chain(
        monkeypatch, response_status=status, response_headers=headers, page_content=page_content
    )

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.status == status


@pytest.mark.parametrize(
    ("status", "exc_type"),
    [(401, AuthRequired), (404, GoneError), (451, LegalBlock)],
)
def test_patchright_backend_raises_terminal_status(
    monkeypatch: pytest.MonkeyPatch, status: int, exc_type: type[Exception]
) -> None:
    _make_pw_chain(monkeypatch, response_status=status)

    with pytest.raises(exc_type):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )


def test_patchright_backend_raises_on_non_success_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login wall served as LinkedIn's non-standard 999 is an error, not content (#254)."""
    page, _ = _make_pw_chain(
        monkeypatch,
        response_status=999,
        page_content="<html>Join LinkedIn</html>",
        final_url="https://www.linkedin.com/authwall",
    )

    with pytest.raises(FetchError) as info:
        patchright_backend.attempt(
            method="GET",
            url="https://www.linkedin.com/in/someone/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert type(info.value) is FetchError
    assert info.value.status == 999
    assert info.value.body_excerpt == "<html>Join LinkedIn</html>"
    assert page.goto.call_count == 1  # terminal: not retried


_NAVIGATING = (
    "Page.content: Unable to retrieve content because the page is navigating "
    "and changing the content."
)
# _read_content's re-read after "page is navigating": a bare wait, unlike the render waits.
_RECOVERY_WAIT = mock.call(timeout=5000)


def test_patchright_backend_rereads_content_after_client_side_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read mid-redirect waits for the load state and reads the settled page (#256)."""
    page, _ = _make_pw_chain(monkeypatch, final_url="https://example.com/landed")
    page.content.side_effect = [pw_sync.Error(_NAVIGATING), "<html>landed</html>"]

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com/",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.body == b"<html>landed</html>"
    assert resp.url == "https://example.com/landed"
    assert page.wait_for_load_state.call_args_list.count(_RECOVERY_WAIT) == 1


def test_patchright_backend_raises_clean_error_when_page_keeps_navigating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Still navigating after the wait → a FetchError naming the cause, not a raw traceback."""
    page, _ = _make_pw_chain(monkeypatch)
    page.content.side_effect = pw_sync.Error(_NAVIGATING)

    with pytest.raises(FetchError, match="navigat") as info:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    assert type(info.value) is FetchError
    assert "networkidle" in str(info.value)


def test_patchright_backend_does_not_swallow_other_content_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the navigating error is handled; any other Patchright error propagates as-is."""
    page, _ = _make_pw_chain(monkeypatch)
    page.content.side_effect = pw_sync.Error("Target page, context or browser has been closed")

    with pytest.raises(pw_sync.Error, match="has been closed"):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )
    assert _RECOVERY_WAIT not in page.wait_for_load_state.call_args_list


def test_patchright_backend_crash_during_navigating_recovery_retries_instead_of_wrapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review: a crash surfacing inside the "still navigating" recovery branch (the
    second page.content() call, after wait_for_load_state) must be re-raised unwrapped so
    _run_page's own crash handling sees and retries it -- not buried inside the generic
    FetchError that branch otherwise raises, which would escape unretried on attempt 1."""
    page, _ = _make_pw_chain(monkeypatch)
    page.content.side_effect = [
        pw_sync.Error(_NAVIGATING),
        pw_sync.Error("Page.content: Target crashed"),
        "<html>ok</html>",
    ]

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com/",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.body == b"<html>ok</html>"
    assert page.goto.call_count == 2  # attempt 1 crashed mid-recovery; attempt 2 succeeded


def test_patchright_backend_non_success_status_reads_body_after_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-success page read mid-redirect still yields its FetchError with the settled body."""
    page, _ = _make_pw_chain(
        monkeypatch, response_status=999, final_url="https://www.linkedin.com/authwall"
    )
    page.content.side_effect = [pw_sync.Error(_NAVIGATING), "<html>Join LinkedIn</html>"]

    with pytest.raises(FetchError) as info:
        patchright_backend.attempt(
            method="GET",
            url="https://www.linkedin.com/in/someone/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    assert info.value.status == 999
    assert info.value.body_excerpt == "<html>Join LinkedIn</html>"
    assert page.wait_for_load_state.call_args_list.count(_RECOVERY_WAIT) == 1


def test_patchright_backend_deletes_video_on_terminal_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A terminal status (404) raised out of _run_page must still delete a recorded video —
    # the context closed and finalized the .webm, but no success Response will reference it.
    page, _ = _make_pw_chain(monkeypatch, response_status=404)

    with pytest.raises(GoneError):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=RenderOptions(record_video_dir="vids"),
        )

    page.video.delete.assert_called_once_with()


def test_patchright_backend_surfaces_permanent_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_pw_chain(
        monkeypatch,
        response_status=301,
        response_headers={"location": "https://example.com/new", "content-type": "text/html"},
    )

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com/old",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.status == 301
    assert resp.permanent_redirect_to == "https://example.com/new"


def test_patchright_backend_captures_viewport_screenshot(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    page.screenshot.return_value = b"\x89PNG-viewport"

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(screenshot="viewport"),
    )

    page.screenshot.assert_called_once_with()
    assert resp.screenshot == b"\x89PNG-viewport"


def test_patchright_backend_captures_full_page_screenshot(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    page.screenshot.return_value = b"\x89PNG-full"

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(screenshot="full_page"),
    )

    page.screenshot.assert_called_once_with(full_page=True)
    assert resp.screenshot == b"\x89PNG-full"


def test_patchright_backend_captures_element_screenshot(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    page.locator.return_value.screenshot.return_value = b"\x89PNG-el"

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(screenshot="#chart"),
    )

    page.locator.assert_called_once_with("#chart")
    page.locator.return_value.screenshot.assert_called_once_with()
    assert resp.screenshot == b"\x89PNG-el"


def test_patchright_backend_no_screenshot_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    page.screenshot.assert_not_called()
    page.locator.assert_not_called()
    assert resp.screenshot is None


def test_patchright_backend_captures_named_screenshots(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    page.screenshot.return_value = b"VP"
    page.locator.return_value.screenshot.return_value = b"EL"

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(
            screenshots=(Screenshot("full", "viewport"), Screenshot("chart", "#chart"))
        ),
    )

    assert resp.screenshots == {"full": b"VP", "chart": b"EL"}
    page.locator.assert_called_once_with("#chart")


def test_patchright_backend_no_screenshots_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.screenshots == {}


def test_patchright_backend_uses_wait_until_from_render(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(wait_until="networkidle"),
    )

    page.goto.assert_called_once_with("https://example.com", wait_until="commit", timeout=5000)
    page.wait_for_load_state.assert_any_call("networkidle", timeout=5000)


def test_patchright_backend_challenge_403_under_networkidle_is_a_block_not_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A challenge page keeps polling, so it never reaches networkidle. The 403 must be seen
    at commit and reported as a FingerprintBlock, not retried as a navigation timeout."""
    page, response = _make_pw_chain(
        monkeypatch,
        response_status=403,
        response_headers={"content-type": "text/html", "cf-mitigated": "challenge"},
        page_content="<html>checking your browser</html>",
    )

    def goto(_url: str, *, wait_until: str, timeout: int) -> Any:
        if wait_until == "networkidle":
            raise pw_sync.TimeoutError("networkidle never reached")
        return response

    def wait_for_load_state(state: str = "load", **_kw: Any) -> None:
        if state == "networkidle":
            raise pw_sync.TimeoutError("networkidle never reached")

    page.goto.side_effect = goto
    page.wait_for_load_state.side_effect = wait_for_load_state

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
            render=RenderOptions(wait_until="networkidle"),
        )

    assert excinfo.value.status == 403
    assert excinfo.value.headers is not None
    assert excinfo.value.headers.get("cf-mitigated") == "challenge"
    assert "checking your browser" in (excinfo.value.body_excerpt or "")


def test_patchright_backend_load_state_timeout_after_commit_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 200 that never settles stays a retryable timeout attempt, as a goto timeout was."""
    page, _ = _make_pw_chain(monkeypatch)
    page.wait_for_load_state.side_effect = pw_sync.TimeoutError("load never reached")

    with pytest.raises(FetchError, match="TimeoutError"):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert page.goto.call_count == 2


def test_patchright_backend_waits_for_function(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(wait_for_function="() => window.ready"),
    )

    page.wait_for_function.assert_called_once_with("() => window.ready", timeout=5000)


def test_patchright_backend_retries_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # First call raises TimeoutError; second succeeds
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {}

    page, _ = _make_pw_chain(
        monkeypatch, goto_side_effect=[pw_sync.TimeoutError("nav timeout"), response_ok]
    )

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page.goto.call_count == 2


def test_patchright_backend_raises_fetcherror_on_persistent_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch, goto_side_effect=pw_sync.TimeoutError("perma timeout"))

    with pytest.raises(FetchError):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )


def test_patchright_backend_retries_on_5xx_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    # First response is a retryable 503; second is a 200 — should retry, not return the 503.
    response_503 = MagicMock(spec=pw_sync.Response)
    response_503.status = 503
    response_503.all_headers.return_value = {}

    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}

    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=[response_503, response_ok])

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page.goto.call_count == 2


def test_patchright_backend_raises_fetcherror_on_persistent_5xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch, response_status=503)

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    # A 5xx is a plain retry-exhaustion FetchError, never the fingerprint (403) path.
    assert not isinstance(excinfo.value, FingerprintBlock)
    assert "status=503" in str(excinfo.value)


def test_patchright_backend_persistent_5xx_is_not_browsercrashed_after_close_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review regression: a real Browser.close() flips is_connected() to False
    unconditionally (verified locally against a real browser) -- so checking
    browser.is_connected() for the exhaustion raise AFTER attempt()'s own
    `finally: browser.close()` has already run would misreport EVERY exhausted attempt
    (a persistent 5xx here, unrelated to any crash) as BrowserCrashed. The disconnected
    state must be captured on the _Attempt at the moment it happens, not re-queried from
    the browser after it's been closed."""
    page, _ = _make_pw_chain(monkeypatch, response_status=503)
    browser = page._test_browser
    browser.close.side_effect = lambda: setattr(browser.is_connected, "return_value", False)

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert type(excinfo.value) is FetchError


def test_patchright_backend_honors_retry_after_on_5xx(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.time.sleep",
        lambda s: delays.append(s),
    )

    response_503 = MagicMock(spec=pw_sync.Response)
    response_503.status = 503
    response_503.all_headers.return_value = {"retry-after": "7"}

    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}

    _make_pw_chain(monkeypatch, goto_side_effect=[response_503, response_ok])

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    # Server Retry-After wins over exponential backoff.
    assert delays == [7.0]


# --------------------------------------------------------------------------- #
# Crashed render target (#183): a raw Patchright Error naming a crashed target
# becomes a retryable failed attempt, not a raw escape from fetch().
# --------------------------------------------------------------------------- #


def test_patchright_backend_retries_past_a_crash_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash on attempt 1, success on attempt 2 -- the response is returned normally."""
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}

    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=[pw_sync.Error("Page.goto: Target crashed"), response_ok],
    )
    page._test_browser.is_connected.return_value = True

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page.goto.call_count == 2
    page._test_browser.is_connected.assert_called_once()  # checked once, to decide on relaunch
    page._test_chromium.launch.assert_called_once()  # still connected -- no relaunch needed


def test_patchright_backend_raises_browsercrashed_when_every_attempt_crashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crashes on every attempt exhaust the policy and raise the typed error, chained."""
    page, _ = _make_pw_chain(
        monkeypatch, goto_side_effect=pw_sync.Error("Page.goto: Target crashed")
    )
    page._test_browser.is_connected.return_value = True

    with pytest.raises(BrowserCrashed) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert isinstance(excinfo.value, FetchError)
    assert isinstance(excinfo.value.__cause__, pw_sync.Error)
    assert page.goto.call_count == 2


def test_patchright_backend_relaunches_browser_exactly_once_when_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disconnected browser (whole process gone, not just one renderer) triggers exactly
    one relaunch before the next attempt -- each attempt already uses a fresh context, so a
    relaunch is needed only when the BROWSER itself, not just the crashed page, is gone."""
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}

    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=[pw_sync.Error("Page.goto: Target crashed"), response_ok],
    )
    page._test_browser.is_connected.return_value = False

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page._test_chromium.launch.call_count == 2  # initial launch + exactly one relaunch


@pytest.mark.parametrize(
    "code",
    [
        "net::ERR_CONNECTION_REFUSED",
        # #398: also given for interrupted navigations, which a retry can get past.
        "net::ERR_ABORTED",
        # #398 review: Chromium's 7xx cert-manager codes report a local config change during
        # the request, not a verdict on the server's certificate, so they stay retried.
        "net::ERR_CERT_DATABASE_CHANGED",
        "net::ERR_CERT_VERIFIER_CHANGED",
    ],
)
def test_patchright_backend_net_error_from_goto_is_retried_then_fetcherror(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """#392: a navigation net::ERR_* from goto (refused, unresolvable, ...) is a failed
    attempt like a timeout: retried, then a plain FetchError chained to the Patchright error,
    never the raw Patchright Error."""
    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=pw_sync.Error(f"Page.goto: {code} at http://h/"),
    )

    with pytest.raises(FetchError, match=code) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="http://h/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert type(excinfo.value) is FetchError
    assert isinstance(excinfo.value.__cause__, pw_sync.Error)
    assert page.goto.call_count == 2


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Page.goto: Download is starting", "download"),
        ("Page.goto: net::ERR_BLOCKED_BY_CLIENT at http://10.0.0.1/", "client blocked"),
        # #398: messages as Chromium gave them on a loopback probe (2026-12-14).
        (
            "Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://10.0.0.1/",
            "certificate was rejected",
        ),
        ("Page.goto: net::ERR_CERT_DATE_INVALID at https://10.0.0.1/", "certificate was rejected"),
        ("Page.goto: net::ERR_UNSAFE_PORT at http://10.0.0.1:6000/", "port"),
    ],
)
def test_patchright_backend_deterministic_goto_failure_fails_fast(
    monkeypatch: pytest.MonkeyPatch, message: str, expected: str
) -> None:
    """#392: a download, or our own read_only/block_internal guard aborting the navigation,
    gives the same answer on every try -- a plain FetchError at the first attempt, no retry."""
    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=pw_sync.Error(message))

    with pytest.raises(FetchError, match=expected) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="http://10.0.0.1/",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert type(excinfo.value) is FetchError
    assert isinstance(excinfo.value.__cause__, pw_sync.Error)
    page.goto.assert_called_once()


@pytest.mark.parametrize(
    "code",
    ["net::ERR_HTTP2_PROTOCOL_ERROR", "net::ERR_HTTP_1_1_REQUIRED", "net::ERR_ABORTED"],
)
def test_navigation_failure_keeps_digits_in_the_net_error_code(code: str) -> None:
    """Chromium net error codes can contain digits; the reported cause is the whole code."""
    error = pw_sync.Error(f"Page.goto: {code} at https://h/")

    assert patchright_backend.navigation_failure(error) == code


def test_patchright_backend_other_pwerror_from_goto_propagates_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The #392 catch is narrow: a goto PwError that is neither a crash, a net::ERR_* nor a
    download keeps escaping as-is, unretried."""
    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=pw_sync.Error("Protocol error: boom"))

    with pytest.raises(pw_sync.Error, match="Protocol error"):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    page.goto.assert_called_once()


def test_patchright_backend_net_error_with_crashed_in_url_is_not_browsercrashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A word-collision regression: the crashed-target message substring must be scoped to
    "target crashed" / "page crashed", not a bare "crashed" -- otherwise a net error whose
    URL (from Patchright's own call-log text) happens to contain "crashed" (e.g. a path like
    /plane-crashed) wrongly surfaces as BrowserCrashed instead of a plain FetchError."""
    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=pw_sync.Error(
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/plane-crashed"
        ),
    )

    with pytest.raises(FetchError, match="ERR_NAME_NOT_RESOLVED") as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com/plane-crashed",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert type(excinfo.value) is FetchError
    assert page.goto.call_count == 2  # retried as a network error, not a crash


def test_patchright_backend_relaunch_failure_raises_browsercrashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review (BLOCKER): if the relaunch itself fails after a crash disconnected the
    browser, a raw Patchright launch error must not escape fetch() -- it becomes the typed
    BrowserCrashed, chained."""
    page, _ = _make_pw_chain(
        monkeypatch, goto_side_effect=pw_sync.Error("Page.goto: Target crashed")
    )
    page._test_browser.is_connected.return_value = False
    launch_error = pw_sync.Error("BrowserType.launch: Failed to launch")
    page._test_chromium.launch.side_effect = [page._test_browser, launch_error]

    with pytest.raises(BrowserCrashed) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert excinfo.value.__cause__ is launch_error
    page.goto.assert_called_once()  # the second attempt never ran -- relaunch failed first
    assert page._test_chromium.launch.call_count == 2  # initial launch + the failed relaunch


def test_patchright_backend_whole_browser_disconnect_retries_and_relaunches_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review (SHOULD-FIX 1): a whole-browser death can surface with no "crashed"
    phrase at all -- TargetClosedError's own default message never says it. _attempt_once
    itself raises the PwError (uncaught by _run_page's phrase match), and the browser is
    disconnected -- attempt() must still retry it and relaunch, the same as a phrase-matched
    crash."""
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}

    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=[TargetClosedError(), response_ok])
    page._test_browser.is_connected.return_value = False

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page._test_chromium.launch.call_count == 2  # initial launch + exactly one relaunch


def test_patchright_backend_context_close_raising_on_dead_browser_retries_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 follow-up: _attempt_once's own `finally: context.close()` raising on a dead
    connection masks whatever _run_page returned. With the browser disconnected that PwError
    is a retryable attempt (relaunch, then retry), not a raw error escaping fetch()."""
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value
    context.close.side_effect = [TargetClosedError(), None]
    page._test_browser.is_connected.return_value = False

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert page.goto.call_count == 2  # the first attempt's result was masked, so retried
    assert page._test_chromium.launch.call_count == 2  # initial launch + exactly one relaunch


def test_patchright_backend_raises_browsercrashed_when_browser_stays_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review (SHOULD-FIX 1): if every attempt ends with the browser disconnected --
    not just a phrase-matched crash -- fetch() still raises BrowserCrashed once attempts are
    exhausted, chained from the TargetClosedError."""
    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=TargetClosedError())
    page._test_browser.is_connected.return_value = False

    with pytest.raises(BrowserCrashed) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    assert isinstance(excinfo.value, FetchError)
    assert isinstance(excinfo.value.__cause__, TargetClosedError)
    assert page.goto.call_count == 2


def test_patchright_backend_non_crash_pwerror_while_connected_propagates_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183 review (SHOULD-FIX 1, narrow guard): a PwError escaping _attempt_once while the
    browser is STILL connected is some other failure entirely and must keep propagating
    unchanged, unretried -- disconnection, not the exception type, is what gates the new
    whole-browser-crash retry path."""
    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=TargetClosedError())
    page._test_browser.is_connected.return_value = True

    with pytest.raises(TargetClosedError):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )

    page.goto.assert_called_once()  # not retried -- escapes on the first attempt


def test_patchright_backend_passes_wait_for_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(wait_for_selector="#main"),
    )

    page.wait_for_selector.assert_called_once_with("#main", timeout=5000)


def test_patchright_backend_omits_wait_for_selector_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    page.wait_for_selector.assert_not_called()


def test_patchright_backend_maps_each_action_verb(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    actions = (
        RenderAction("click", selector="#a"),
        RenderAction("click_text", text="Go"),
        RenderAction("fill", selector="#b", value="hi"),
        RenderAction("wait_for_selector", selector="#c"),
        RenderAction("wait_ms", ms=250),
    )
    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(actions=actions),
    )

    page.click.assert_called_once_with("#a", timeout=5000)
    page.get_by_text.assert_called_once_with("Go")
    page.get_by_text.return_value.click.assert_called_once_with(timeout=5000)
    page.fill.assert_called_once_with("#b", "hi", timeout=5000)
    page.wait_for_selector.assert_called_once_with("#c", timeout=5000)
    page.wait_for_timeout.assert_called_once_with(250)


def test_patchright_backend_runs_actions_before_waits_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(
            actions=(
                RenderAction("click", selector="#a"),
                RenderAction("fill", selector="#b", value="x"),
            ),
            wait_for_selector="#done",
        ),
    )

    # Actions fire in declared order, then _apply_waits' selector wait.
    names = [c[0] for c in page.method_calls]
    ordered = [n for n in names if n in {"click", "fill", "wait_for_selector"}]
    assert ordered == ["click", "fill", "wait_for_selector"]
    page.click.assert_called_once_with("#a", timeout=5000)
    page.fill.assert_called_once_with("#b", "x", timeout=5000)
    page.wait_for_selector.assert_called_once_with("#done", timeout=5000)


def test_patchright_backend_no_actions_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    page.click.assert_not_called()
    page.fill.assert_not_called()
    page.get_by_text.assert_not_called()
    page.wait_for_timeout.assert_not_called()


def _fake_console(msg_type: str, text: str) -> MagicMock:
    msg = MagicMock()
    msg.type = msg_type
    msg.text = text
    return msg


def _fake_request(url: str, failure: str) -> MagicMock:
    req = MagicMock()
    req.url = url
    req.failure = failure
    return req


def _fake_response(status: int, url: str) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.url = url
    return resp


def _page_handlers(page: MagicMock) -> dict[str, Any]:
    """Map each registered page.on(event) to its handler from call_args_list."""
    return {c.args[0]: c.args[1] for c in page.on.call_args_list}


def test_patchright_backend_captures_console_and_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(capture_console=True, capture_network_failures=True),
    )

    # resp.console_errors / .network_failures are the SAME list objects the handlers
    # append to, so firing synthetic events after the return is visible on resp.
    handlers = _page_handlers(page)
    handlers["console"](_fake_console("error", "boom"))
    handlers["pageerror"]("Uncaught X")
    handlers["requestfailed"](_fake_request("https://x/api", "net::ERR"))
    handlers["response"](_fake_response(500, "https://x/500"))
    handlers["response"](_fake_response(200, "https://x/ok"))  # sub-400 is not a failure

    assert "boom" in resp.console_errors
    assert "Uncaught X" in resp.console_errors
    assert {"url": "https://x/api", "error": "net::ERR"} in resp.network_failures
    assert {"url": "https://x/500", "status": 500} in resp.network_failures
    assert not any(f.get("url") == "https://x/ok" for f in resp.network_failures)


def test_patchright_backend_console_filter_ignores_non_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(capture_console=True),
    )

    _page_handlers(page)["console"](_fake_console("log", "just a log"))

    assert resp.console_errors == []


def test_patchright_backend_no_capture_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    # Opt-in gating → zero listeners registered, zero overhead.
    registered = {c.args[0] for c in page.on.call_args_list}
    assert registered & {"console", "pageerror", "requestfailed", "response"} == set()
    assert resp.console_errors == []
    assert resp.network_failures == []


# --------------------------------------------------------------------------- #
# context_kwargs: emulation + video option mapping (unit-level, no pw chain)
# --------------------------------------------------------------------------- #


def test_context_kwargs_device_preset_spreads_full_dict() -> None:
    pw = MagicMock()
    pw.devices = {"iPhone 13": dict(_IPHONE_13_DEVICE)}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(device="iPhone 13"))

    assert kwargs == _IPHONE_13_DEVICE
    assert kwargs["default_browser_type"] == "chromium"  # NOT stripped


def test_context_kwargs_explicit_viewport_overrides_device_viewport() -> None:
    pw = MagicMock()
    pw.devices = {"iPhone 13": dict(_IPHONE_13_DEVICE)}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(device="iPhone 13", viewport=(800, 600))
    )

    assert kwargs["viewport"] == {"width": 800, "height": 600}
    assert kwargs["user_agent"] == "UA-iphone"  # untouched device field survives


def test_context_kwargs_maps_emulation_fields() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(user_agent="UA-x", locale="en-US", color_scheme="dark")
    )

    assert kwargs == {"user_agent": "UA-x", "locale": "en-US", "color_scheme": "dark"}


def test_context_kwargs_video_dir_and_size() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(record_video_dir="captured-vids", record_video_size=(640, 480))
    )

    assert kwargs["record_video_dir"] == "captured-vids"
    assert kwargs["record_video_size"] == {"width": 640, "height": 480}


def test_context_kwargs_video_dir_without_size_omits_size_key() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(record_video_dir="captured-vids"))

    assert kwargs == {"record_video_dir": "captured-vids"}


def test_context_kwargs_har_path_mode_and_content() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(record_har_path="captured.har", record_har_mode="full")
    )

    assert kwargs["record_har_path"] == "captured.har"
    assert kwargs["record_har_mode"] == "full"
    assert kwargs["record_har_content"] == "omit"  # default: bodies omitted


def test_context_kwargs_har_omitted_when_not_recording() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions())

    assert "record_har_path" not in kwargs
    assert "record_har_mode" not in kwargs
    assert "record_har_content" not in kwargs


def test_context_kwargs_empty_opts_is_empty_dict() -> None:
    pw = MagicMock()
    pw.devices = {}

    assert patchright_backend.context_kwargs(pw, RenderOptions()) == {}


# --------------------------------------------------------------------------- #
# Render INPUT surface: custom devices, the type verb
# --------------------------------------------------------------------------- #


def test_context_kwargs_accepts_a_custom_device_bundle() -> None:
    """The patchright registry is not the ceiling — a caller may define its own device (#191)."""
    pw = MagicMock()
    pw.devices = {}
    custom: dict[str, Any] = {
        "user_agent": "UA-custom",
        "viewport": {"width": 411, "height": 914},
        "is_mobile": True,
        "has_touch": True,
    }

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(device=custom))

    assert kwargs == custom


def test_context_kwargs_pinning_proxy_wins_over_a_custom_device_proxy() -> None:
    pw = MagicMock()
    pw.devices = {}
    custom: dict[str, Any] = {"proxy": {"server": "http://elsewhere.test:3128"}}
    opts = RenderOptions(device=custom, block_internal=True)

    kwargs = patchright_backend.context_kwargs(pw, opts, "socks5://127.0.0.1:1080")

    assert kwargs["proxy"] == {"server": "socks5://127.0.0.1:1080"}


def test_context_kwargs_explicit_fields_still_override_a_custom_device_bundle() -> None:
    pw = MagicMock()
    pw.devices = {}
    custom: dict[str, Any] = {"user_agent": "UA-custom", "viewport": {"width": 411, "height": 914}}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(device=custom, viewport=(800, 600))
    )

    assert kwargs["viewport"] == {"width": 800, "height": 600}
    assert kwargs["user_agent"] == "UA-custom"


def test_context_kwargs_unknown_device_name_names_the_alternatives() -> None:
    """A bare KeyError told the caller nothing about what IS available (#191)."""
    pw = MagicMock()
    pw.devices = {"iPhone 13": dict(_IPHONE_13_DEVICE)}

    with pytest.raises(ValueError, match="unknown device preset") as excinfo:
        patchright_backend.context_kwargs(pw, RenderOptions(device="iPhone 99"))

    message = str(excinfo.value)
    assert "iPhone 99" in message
    assert "iPhone 13" in message


def test_patchright_backend_type_verb_types_character_by_character(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fill() leaves framework state stale; the type verb fires real key events (#177)."""
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(
            actions=(RenderAction("type", selector="#email", value="a@b.c", ms=25),)
        ),
    )

    page.locator.assert_called_once_with("#email")
    page.locator.return_value.press_sequentially.assert_called_once_with("a@b.c", delay=25)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="type verb passes no timeout= to press_sequentially, #498",
)
def test_patchright_backend_type_verb_passes_the_caller_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without it, typing waits Patchright's own default, not the caller's ``timeout``."""
    page, _ = _make_pw_chain(monkeypatch)
    locator = MagicMock(spec=pw_sync.Locator)
    page.locator.return_value = locator

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(actions=(RenderAction("type", selector="#email", value="a"),)),
    )

    assert locator.press_sequentially.call_args.kwargs.get("timeout") == 5000


# --------------------------------------------------------------------------- #
# fetch tier: context kwargs reach browser.new_context; video finalize on close
# --------------------------------------------------------------------------- #


def test_patchright_backend_passes_context_kwargs_to_new_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(device="iPhone 13", locale="en-US"),
    )

    kwargs = page._test_browser.new_context.call_args.kwargs
    assert kwargs["locale"] == "en-US"
    assert kwargs["user_agent"] == "UA-iphone"
    assert kwargs["default_browser_type"] == "chromium"


def test_patchright_backend_new_context_no_kwargs_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    page._test_browser.new_context.assert_called_once_with()


def test_patchright_backend_video_success_sets_video_path(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch, video_path="captured-videos/ok.webm")

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(record_video_dir="captured-videos"),
    )

    assert resp.video_path == Path("captured-videos/ok.webm")
    page.video.delete.assert_not_called()


def test_patchright_backend_video_deleted_on_persistent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch, goto_side_effect=pw_sync.TimeoutError("nav timeout"))

    with pytest.raises(FetchError):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=RenderOptions(record_video_dir="captured-videos"),
        )

    page.video.delete.assert_called_once_with()


def test_patchright_backend_no_video_path_when_not_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.video_path is None
    page.video.path.assert_not_called()
    page.video.delete.assert_not_called()


def test_patchright_backend_har_success_sets_har_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _make_pw_chain(monkeypatch)
    har_path = tmp_path / "session.har"

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(record_har_path=str(har_path)),
    )

    assert resp.har_path == har_path


def test_patchright_backend_har_deleted_on_persistent_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _make_pw_chain(monkeypatch, goto_side_effect=pw_sync.TimeoutError("nav timeout"))
    har_path = tmp_path / "session.har"
    har_path.write_text("{}")  # simulate Patchright having flushed a partial HAR on close

    with pytest.raises(FetchError):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=RenderOptions(record_har_path=str(har_path)),
        )

    assert not har_path.exists()


def test_patchright_backend_no_har_path_when_not_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.har_path is None


# --------------------------------------------------------------------------- #
# headless launch option (#190): headless=True hardcoded was the hidden ceiling
# that kept some anti-bot challenges from ever being clearable unattended.
# --------------------------------------------------------------------------- #


def test_patchright_backend_launches_headless_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    page._test_chromium.launch.assert_called_once_with(headless=True)


def test_patchright_backend_launches_headed_when_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(headless=False),
    )

    page._test_chromium.launch.assert_called_once_with(headless=False)


# --------------------------------------------------------------------------- #
# Authenticated sessions (#200): storage_state, cookies, extra_http_headers
# --------------------------------------------------------------------------- #


def test_context_kwargs_storage_state_passthrough() -> None:
    pw = MagicMock()
    pw.devices = {}
    state = {"cookies": [{"name": "session", "value": "abc"}], "origins": []}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(storage_state=state))

    assert kwargs["storage_state"] == state


def test_context_kwargs_storage_state_omitted_when_none() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions())

    assert "storage_state" not in kwargs


def test_apply_cookies_adds_cookies_to_context() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)
    cookie = {"name": "session", "value": "abc", "url": "https://example.com"}

    patchright_backend.apply_cookies(context, RenderOptions(cookies=(cookie,)))

    context.add_cookies.assert_called_once_with([cookie])


def test_apply_cookies_noop_when_empty() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)

    patchright_backend.apply_cookies(context, RenderOptions())

    context.add_cookies.assert_not_called()


def test_merge_extra_headers_returns_none_when_both_empty() -> None:
    assert patchright_backend._merge_extra_headers(None, None) is None


def test_merge_extra_headers_render_only() -> None:
    merged = patchright_backend._merge_extra_headers({"X-Render": "r"}, None)
    assert merged == {"X-Render": "r"}


def test_merge_extra_headers_fetch_only() -> None:
    merged = patchright_backend._merge_extra_headers(None, {"X-Fetch": "f"})
    assert merged == {"X-Fetch": "f"}


def test_merge_extra_headers_fetch_wins_on_key_collision() -> None:
    merged = patchright_backend._merge_extra_headers(
        {"X-Common": "render-value", "X-Render": "r"},
        {"X-Common": "fetch-value", "X-Fetch": "f"},
    )
    assert merged == {"X-Common": "fetch-value", "X-Render": "r", "X-Fetch": "f"}


def test_patchright_backend_merges_render_and_fetch_extra_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#200: RenderOptions.extra_http_headers merges with fetch(headers=...) -- a single
    context.set_extra_http_headers() call carrying the union, fetch(headers=...) winning per
    key, instead of a second call silently replacing the first's headers (empirically
    verified against Chromium in .scratch/probe_headers.py during Phase 1 falsification)."""
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers={"X-Fetch": "from-fetch", "X-Common": "fetch-wins"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(
            extra_http_headers={"X-Render": "from-render", "X-Common": "render-loses"}
        ),
    )

    context.set_extra_http_headers.assert_called_once_with(
        {"X-Render": "from-render", "X-Common": "fetch-wins", "X-Fetch": "from-fetch"}
    )


def test_patchright_backend_extra_headers_render_only_single_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(extra_http_headers={"X-Render": "from-render"}),
    )

    context.set_extra_http_headers.assert_called_once_with({"X-Render": "from-render"})


def test_patchright_backend_no_extra_headers_call_when_neither_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    context.set_extra_http_headers.assert_not_called()


def test_patchright_backend_applies_cookies_before_new_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value
    order: list[str] = []
    context.add_cookies.side_effect = lambda *_a: order.append("add_cookies")
    context.new_page.side_effect = lambda *_a: order.append("new_page") or page

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(cookies=({"name": "session", "value": "abc", "url": "https://x"},)),
    )

    assert order == ["add_cookies", "new_page"]


# --------------------------------------------------------------------------- #
# storage_state validation (#200 review fix): a bad path/JSON must raise a
# named FetchError before any browser work, not a raw FileNotFoundError /
# json.JSONDecodeError escaping from Patchright's own new_context() internals.
# --------------------------------------------------------------------------- #


def test_validate_storage_state_none_is_noop() -> None:
    patchright_backend.validate_storage_state(None)


def test_validate_storage_state_mapping_is_noop_no_file_check() -> None:
    patchright_backend.validate_storage_state({"cookies": [], "origins": []})


def test_validate_storage_state_missing_file_raises_fetcherror(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.json"

    with pytest.raises(FetchError, match=re.escape(str(missing))):
        patchright_backend.validate_storage_state(str(missing))


def test_validate_storage_state_invalid_json_raises_fetcherror(tmp_path: Path) -> None:
    bad = tmp_path / "bad_state.json"
    bad.write_text("{not valid json")

    with pytest.raises(FetchError, match="not valid JSON"):
        patchright_backend.validate_storage_state(str(bad))


def test_validate_storage_state_valid_file_passes(tmp_path: Path) -> None:
    good = tmp_path / "good_state.json"
    good.write_text('{"cookies": [], "origins": []}')

    patchright_backend.validate_storage_state(str(good))  # no raise


def test_attempt_raises_fetcherror_for_missing_storage_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The bug: a bad path must not escape as a raw FileNotFoundError, and must not even
    start the Patchright driver (sync_playwright is never called)."""
    sync_playwright_mock = MagicMock()
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.sync_playwright", sync_playwright_mock
    )
    missing = tmp_path / "does-not-exist.json"

    with pytest.raises(FetchError, match=re.escape(str(missing))):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=RenderOptions(storage_state=str(missing)),
        )

    sync_playwright_mock.assert_not_called()


def test_attempt_raises_fetcherror_for_invalid_json_storage_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sync_playwright_mock = MagicMock()
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.sync_playwright", sync_playwright_mock
    )
    bad_state = tmp_path / "bad_state.json"
    bad_state.write_text("{not valid json")

    with pytest.raises(FetchError, match="not valid JSON"):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=RenderOptions(storage_state=str(bad_state)),
        )

    sync_playwright_mock.assert_not_called()


def test_attempt_mapping_storage_state_skips_file_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Mapping is already in memory -- no file check, no behavior change."""
    _make_pw_chain(monkeypatch)

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(storage_state={"cookies": [], "origins": []}),
    )

    assert resp.status == 200


# --------------------------------------------------------------------------- #
# Opt-in full network capture (#182): CDP Network-domain log, incl. SSE
# --------------------------------------------------------------------------- #


def _cdp_handlers(cdp_mock: MagicMock) -> dict[str, Any]:
    """Map each registered cdp.on(event) to its handler, mirroring _page_handlers."""
    return {c.args[0]: c.args[1] for c in cdp_mock.on.call_args_list}


def test_attach_network_capture_returns_none_when_disabled() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)
    page = MagicMock(spec=pw_sync.Page)

    result = patchright_backend.attach_network_capture(context, page, RenderOptions())

    assert result is None
    context.new_cdp_session.assert_not_called()


def test_attach_network_capture_sends_only_network_enable() -> None:
    """Stealth safety (#182): the ONLY CDP command sent must be Network.enable -- never
    Runtime.enable/Console.enable/Page.enable, the leaks Patchright's own stealth model
    specifically patches around (see the installed patchright package's README)."""
    context = MagicMock(spec=pw_sync.BrowserContext)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp
    page = MagicMock(spec=pw_sync.Page)

    patchright_backend.attach_network_capture(context, page, RenderOptions(capture_network=True))

    context.new_cdp_session.assert_called_once_with(page)
    cdp.send.assert_called_once_with("Network.enable")
    sent_methods = {c.args[0] for c in cdp.send.call_args_list}
    assert sent_methods == {"Network.enable"}
    forbidden = {"Runtime.enable", "Console.enable", "Page.enable", "Runtime.evaluate"}
    assert not (forbidden & sent_methods)


def test_attach_network_capture_registers_exactly_the_expected_handlers() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp
    page = MagicMock(spec=pw_sync.Page)

    patchright_backend.attach_network_capture(context, page, RenderOptions(capture_network=True))

    registered = {c.args[0] for c in cdp.on.call_args_list}
    assert registered == {
        "Network.requestWillBeSent",
        "Network.responseReceived",
        "Network.loadingFinished",
        "Network.loadingFailed",
        "Network.eventSourceMessageReceived",
    }


def _attach(opts: RenderOptions | None = None) -> tuple[MagicMock, dict[str, Any]]:
    """Wire attach_network_capture against mocks; return (cdp, handlers)."""
    context = MagicMock(spec=pw_sync.BrowserContext)
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp
    page = MagicMock(spec=pw_sync.Page)
    capture = patchright_backend.attach_network_capture(
        context, page, opts or RenderOptions(capture_network=True)
    )
    assert capture is not None
    return capture, _cdp_handlers(cdp)


def test_network_capture_records_request_fields() -> None:
    capture, handlers = _attach()

    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "type": "XHR",
            "timestamp": 100.0,
        }
    )

    assert capture.entries == [
        {
            "url": "https://x.test/a",
            "method": "GET",
            "resource_type": "XHR",
            "status": None,
            "error": None,
            "start_ms": 100_000.0,
            "duration_ms": None,
            "sse_messages": [],
        }
    ]


def test_network_capture_records_response_status() -> None:
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    handlers["Network.responseReceived"]({"requestId": "r1", "response": {"status": 200}})

    assert capture.entries[0]["status"] == 200


def test_network_capture_records_duration_on_loading_finished() -> None:
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 100.0,
        }
    )

    handlers["Network.loadingFinished"]({"requestId": "r1", "timestamp": 100.25})

    assert capture.entries[0]["duration_ms"] == pytest.approx(250.0)


def test_network_capture_records_failure_error_text() -> None:
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 100.0,
        }
    )

    handlers["Network.loadingFailed"](
        {"requestId": "r1", "timestamp": 100.05, "errorText": "net::ERR_CONNECTION_REFUSED"}
    )

    entry = capture.entries[0]
    assert entry["error"] == "net::ERR_CONNECTION_REFUSED"
    assert entry["duration_ms"] == pytest.approx(50.0)


def test_network_capture_loading_failed_does_not_overwrite_existing_duration() -> None:
    """loadingFinished can fire before loadingFailed (a late cancel) -- the first duration
    recorded wins; loadingFailed still records the error either way."""
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 100.0,
        }
    )
    handlers["Network.loadingFinished"]({"requestId": "r1", "timestamp": 100.1})

    handlers["Network.loadingFailed"](
        {"requestId": "r1", "timestamp": 100.9, "errorText": "net::ERR_ABORTED"}
    )

    entry = capture.entries[0]
    assert entry["error"] == "net::ERR_ABORTED"
    assert entry["duration_ms"] == pytest.approx(100.0)  # from loadingFinished, not overwritten


def test_network_capture_loading_finished_ignored_for_unknown_request_id() -> None:
    capture, handlers = _attach()

    handlers["Network.loadingFinished"]({"requestId": "ghost", "timestamp": 1.0})

    assert capture.entries == []


def test_network_capture_loading_failed_ignored_for_unknown_request_id() -> None:
    capture, handlers = _attach()

    handlers["Network.loadingFailed"](
        {"requestId": "ghost", "timestamp": 1.0, "errorText": "net::ERR_ABORTED"}
    )

    assert capture.entries == []


def test_network_capture_ignores_response_for_unknown_request_id() -> None:
    capture, handlers = _attach()

    handlers["Network.responseReceived"]({"requestId": "ghost", "response": {"status": 200}})

    assert capture.entries == []


def test_network_capture_redirect_chain_records_one_entry_per_hop() -> None:
    """#182 review bug fix: CDP fires requestWillBeSent once per hop, all under the SAME
    requestId -- each later call carries redirectResponse describing the PREVIOUS hop (not a
    duplicate to discard). The old dedup kept only the first hop's URL and then wrote the
    FINAL hop's status onto it (a 302->302->200 run reported {url: "/start", status: 200},
    and "/hop2"/"/final" never appeared). Verified against real Chromium: CDP really does
    reuse one requestId across the whole chain, with responseReceived firing only once, for
    the last hop.

    Fix: on a requestWillBeSent carrying redirectResponse, finalize the hop currently tracked
    for this requestId (status + duration from redirectResponse/timestamp, plus
    redirected_to), then start a fresh entry for the new URL and track THAT as current.
    """
    capture, handlers = _attach()

    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/start", "method": "GET"},
            "timestamp": 1.0,
        }
    )
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/hop2", "method": "GET"},
            "timestamp": 1.1,
            "redirectResponse": {"status": 302, "url": "https://x.test/start"},
        }
    )
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/final", "method": "GET"},
            "timestamp": 1.2,
            "redirectResponse": {"status": 302, "url": "https://x.test/hop2"},
        }
    )
    handlers["Network.responseReceived"](
        {"requestId": "r1", "response": {"status": 200, "url": "https://x.test/final"}}
    )
    handlers["Network.loadingFinished"]({"requestId": "r1", "timestamp": 1.3})

    assert [e["url"] for e in capture.entries] == [
        "https://x.test/start",
        "https://x.test/hop2",
        "https://x.test/final",
    ]
    assert [e["status"] for e in capture.entries] == [302, 302, 200]
    assert capture.entries[0]["redirected_to"] == "https://x.test/hop2"
    assert capture.entries[1]["redirected_to"] == "https://x.test/final"
    assert "redirected_to" not in capture.entries[2]
    # each hop's duration is computed from ITS OWN start to its own finalization
    assert capture.entries[0]["duration_ms"] == pytest.approx(100.0)
    assert capture.entries[1]["duration_ms"] == pytest.approx(100.0)
    assert capture.entries[2]["duration_ms"] == pytest.approx(100.0)


def test_network_capture_redirect_chain_counts_each_hop_against_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.patchright_backend._MAX_NETWORK_ENTRIES", 2)
    capture, handlers = _attach()

    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/start", "method": "GET"},
            "timestamp": 1.0,
        }
    )
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/hop2", "method": "GET"},
            "timestamp": 1.1,
            "redirectResponse": {"status": 302, "url": "https://x.test/start"},
        }
    )
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/final", "method": "GET"},
            "timestamp": 1.2,
            "redirectResponse": {"status": 302, "url": "https://x.test/hop2"},
        }
    )

    assert len(capture.entries) == 2  # the 3rd hop was dropped by the cap
    assert capture.truncated is True
    # no current entry is tracked for the dropped hop -- a later responseReceived no-ops
    handlers["Network.responseReceived"](
        {"requestId": "r1", "response": {"status": 200, "url": "https://x.test/final"}}
    )
    assert capture.entries[1]["status"] == 302  # unaffected


def test_network_capture_redirect_does_not_overwrite_an_already_set_duration() -> None:
    """An unusual ordering (loadingFinished landing before the redirect's requestWillBeSent)
    must not clobber a duration already computed."""
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/start", "method": "GET"},
            "timestamp": 1.0,
        }
    )
    handlers["Network.loadingFinished"]({"requestId": "r1", "timestamp": 1.05})

    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/hop2", "method": "GET"},
            "timestamp": 1.1,
            "redirectResponse": {"status": 302, "url": "https://x.test/start"},
        }
    )

    assert capture.entries[0]["duration_ms"] == pytest.approx(50.0)  # from loadingFinished


def test_network_capture_ignores_repeat_request_will_be_sent_without_redirect_response() -> None:
    """Defensive: a repeat requestWillBeSent for an in-flight hop that does NOT carry
    redirectResponse is not expected from CDP, but must not create a duplicate entry."""
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 2.0,
        }
    )

    assert len(capture.entries) == 1


def test_finalize_network_capture_marks_still_open_entries_unfinished() -> None:
    """#182 review gap: a request still in flight when the context closes must not stay
    silently {status: None, error: None, duration_ms: None} forever -- finalize_network_capture
    (called once, right after context.close(), since no further CDP events can fire) marks it."""
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "done",
            "request": {"url": "https://x.test/done", "method": "GET"},
            "timestamp": 1.0,
        }
    )
    handlers["Network.responseReceived"]({"requestId": "done", "response": {"status": 200}})
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "open",
            "request": {"url": "https://x.test/open", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    patchright_backend.finalize_network_capture(capture)

    done_entry = next(e for e in capture.entries if e["url"] == "https://x.test/done")
    open_entry = next(e for e in capture.entries if e["url"] == "https://x.test/open")
    assert done_entry["status"] == 200
    assert done_entry["error"] is None  # untouched -- it finished normally
    assert open_entry["status"] is None
    assert open_entry["error"] == "unfinished at close"


def test_finalize_network_capture_noop_for_none() -> None:
    patchright_backend.finalize_network_capture(None)  # no raise


def test_network_capture_nests_sse_messages_under_their_request() -> None:
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "sse1",
            "request": {"url": "https://x.test/sse", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    handlers["Network.eventSourceMessageReceived"](
        {"requestId": "sse1", "eventName": "message", "data": "hello", "timestamp": 1.2}
    )
    handlers["Network.eventSourceMessageReceived"](
        {"requestId": "sse1", "eventName": "message", "data": "world", "timestamp": 1.4}
    )

    sse = capture.entries[0]["sse_messages"]
    assert sse == [
        {"event": "message", "data": "hello", "timestamp_ms": pytest.approx(1200.0)},
        {"event": "message", "data": "world", "timestamp_ms": pytest.approx(1400.0)},
    ]


def test_network_capture_ignores_sse_message_for_unknown_request_id() -> None:
    capture, handlers = _attach()

    handlers["Network.eventSourceMessageReceived"](
        {"requestId": "ghost", "eventName": "message", "data": "x", "timestamp": 1.0}
    )

    assert capture.entries == []


def test_network_capture_truncates_after_max_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.patchright_backend._MAX_NETWORK_ENTRIES", 2)
    capture, handlers = _attach()

    for i in range(3):
        handlers["Network.requestWillBeSent"](
            {
                "requestId": f"r{i}",
                "request": {"url": f"https://x.test/{i}", "method": "GET"},
                "timestamp": float(i),
            }
        )

    assert len(capture.entries) == 2
    assert capture.truncated is True


def test_network_capture_truncates_after_max_sse_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.patchright_backend._MAX_SSE_MESSAGES", 2)
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "sse1",
            "request": {"url": "https://x.test/sse", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    for i in range(3):
        handlers["Network.eventSourceMessageReceived"](
            {"requestId": "sse1", "eventName": "message", "data": f"m{i}", "timestamp": float(i)}
        )

    assert len(capture.entries[0]["sse_messages"]) == 2
    assert capture.truncated is True


def test_network_capture_truncates_long_sse_data() -> None:
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "sse1",
            "request": {"url": "https://x.test/sse", "method": "GET"},
            "timestamp": 1.0,
        }
    )

    handlers["Network.eventSourceMessageReceived"](
        {"requestId": "sse1", "eventName": "message", "data": "x" * 3000, "timestamp": 1.0}
    )

    data = capture.entries[0]["sse_messages"][0]["data"]
    assert len(data.encode("utf-8")) <= 2048 + len("…(truncated)".encode())
    assert data.endswith("…(truncated)")


def test_network_capture_no_bodies_or_header_values_ever_read() -> None:
    """A request/response with header values and no body field at all must not surface
    either -- the handlers never read params["request"]["headers"] / params["response"]
    ["headers"], so there is nothing to redact (unlike the HAR/diagnostics paths)."""
    capture, handlers = _attach()
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {
                "url": "https://x.test/a",
                "method": "GET",
                "headers": {"Authorization": "Bearer secret", "Cookie": "session=abc"},
            },
            "timestamp": 1.0,
        }
    )
    handlers["Network.responseReceived"](
        {
            "requestId": "r1",
            "response": {"status": 200, "headers": {"Set-Cookie": "session=abc"}},
        }
    )

    entry = capture.entries[0]
    assert "headers" not in entry
    assert "body" not in entry
    assert "secret" not in str(entry)
    assert "session=abc" not in str(entry)


def test_patchright_backend_network_log_empty_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    page._test_browser.new_context.return_value.new_cdp_session = MagicMock()

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.network_log == []
    assert resp.network_log_truncated is False
    page._test_browser.new_context.return_value.new_cdp_session.assert_not_called()


def test_patchright_backend_network_log_populated_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(capture_network=True),
    )

    handlers = _cdp_handlers(cdp)
    handlers["Network.requestWillBeSent"](
        {
            "requestId": "r1",
            "request": {"url": "https://x.test/a", "method": "GET"},
            "timestamp": 1.0,
        }
    )
    handlers["Network.responseReceived"]({"requestId": "r1", "response": {"status": 200}})

    assert resp.network_log[0]["url"] == "https://x.test/a"
    assert resp.network_log[0]["status"] == 200
    assert resp.network_log_truncated is False
    cdp.send.assert_called_once_with("Network.enable")


def test_patchright_backend_marks_inflight_request_unfinished_at_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#182 review gap: a sub-request still open when context.close() runs (e.g. a slow
    background XHR the page never awaited) must not stay silently unresolved forever."""
    page, response = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value
    cdp = MagicMock(spec=pw_sync.CDPSession)
    context.new_cdp_session.return_value = cdp

    def _goto_with_inflight_request(*_args: object, **_kwargs: object) -> MagicMock:
        handlers = _cdp_handlers(cdp)
        handlers["Network.requestWillBeSent"](
            {
                "requestId": "r1",
                "request": {"url": "https://x.test/open", "method": "GET"},
                "timestamp": 1.0,
            }
        )
        return response

    page.goto.side_effect = _goto_with_inflight_request

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(capture_network=True),
    )

    assert resp.network_log[0]["url"] == "https://x.test/open"
    assert resp.network_log[0]["status"] is None
    assert resp.network_log[0]["error"] == "unfinished at close"


_MISSING_BROWSER = pw_sync.Error(
    "BrowserType.launch: Executable doesn't exist at /x/chromium-1248/chrome-linux64/chrome\n"
    "╔═══════════════════════════════════════════════╗\n"
    "║ Please run the following command to download  ║\n"
    "║     patchright install                        ║\n"
    "╚═══════════════════════════════════════════════╝"
)


def test_patchright_backend_launch_failure_raises_fetch_error_pointing_to_doctor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#312: a missing browser executable must not escape fetch() as a raw Patchright
    error; it becomes a FetchError naming the executable and `polyfetch doctor --fix`."""
    page, _ = _make_pw_chain(monkeypatch)
    page._test_chromium.launch.side_effect = _MISSING_BROWSER

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    message = str(excinfo.value)
    assert type(excinfo.value) is FetchError
    assert excinfo.value.__cause__ is _MISSING_BROWSER
    assert "/x/chromium-1248/chrome-linux64/chrome" in message
    assert "polyfetch doctor --fix" in message
    assert "failed to start" in message
    assert "memory or address-space limit" in message  # #183: the other cause
    assert "\n" not in message  # the installer box is dropped
    page.goto.assert_not_called()


def test_patchright_backend_launch_failure_without_missing_binary_names_both_causes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#183: a launch that exits early (not a missing binary) gets the same message,
    so it reads sensibly and names the resource-limit cause."""
    page, _ = _make_pw_chain(monkeypatch)
    early_exit = pw_sync.Error("Target page, context or browser has been closed")
    page._test_chromium.launch.side_effect = early_exit

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    message = str(excinfo.value)
    assert "Target page, context or browser has been closed" in message
    assert "failed to start" in message
    assert "memory or address-space limit" in message
    assert "polyfetch doctor --fix" in message
    assert "\n" not in message


def test_patchright_backend_headed_launch_without_display_raises_display_fetch_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#59: a headed launch with no display says so instead of pointing at doctor."""
    page, _ = _make_pw_chain(monkeypatch)
    err = pw_sync.Error(
        "BrowserType.launch: Target page, context or browser has been closed\n"
        "[pid=1][err] ERROR:ui/ozone/platform/x11/ozone_platform_x11.cc:257] Missing X server"
    )
    page._test_chromium.launch.side_effect = err

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    message = str(excinfo.value)
    assert excinfo.value.__cause__ is err
    assert "display" in message
    assert "doctor" not in message


# --------------------------------------------------------------------------- #
# Chromium launch args pass-through (#333)
# --------------------------------------------------------------------------- #


def test_patchright_backend_passes_browser_args_to_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(browser_args=("--lang=de", "--enable-logging")),
    )

    page._test_chromium.launch.assert_called_once_with(
        headless=True, args=["--lang=de", "--enable-logging"]
    )


def test_patchright_backend_relaunch_keeps_browser_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}
    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=[pw_sync.Error("Page.goto: Target crashed"), response_ok],
    )
    page._test_browser.is_connected.return_value = False

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
        render=RenderOptions(browser_args=("--lang=de",)),
    )

    assert page._test_chromium.launch.call_count == 2
    for call in page._test_chromium.launch.call_args_list:
        assert call.kwargs == {"headless": True, "args": ["--lang=de"]}


def test_caller_proxy_keeps_webrtc_off_unproxied_udp_across_a_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#451: a proxy carries TCP only, so WebRTC must stay off UDP outside it, also in
    the browser relaunched after a crash."""
    response_ok = MagicMock(spec=pw_sync.Response)
    response_ok.status = 200
    response_ok.all_headers.return_value = {"content-type": "text/html"}
    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=[pw_sync.Error("Page.goto: Target crashed"), response_ok],
    )
    page._test_browser.is_connected.return_value = False

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
        render=RenderOptions(browser_args=("--lang=de",)),
        proxy=parse_proxy("http://proxy.test:8080"),
    )

    assert page._test_chromium.launch.call_count == 2
    for call in page._test_chromium.launch.call_args_list:
        assert call.kwargs == {
            "headless": True,
            "args": ["--lang=de", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
        }


def test_launch_chromium_block_internal_turns_off_unproxied_webrtc_udp() -> None:
    """#443: the pinning proxy carries TCP only, so block_internal also launches Chromium
    with WebRTC kept off non-proxied UDP. User flags come first and are kept."""
    pw = MagicMock()

    patchright_backend.launch_chromium(
        pw, RenderOptions(block_internal=True, browser_args=("--lang=de",))
    )

    pw.chromium.launch.assert_called_once_with(
        headless=True,
        args=["--lang=de", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
    )


def test_launch_chromium_without_block_internal_adds_no_webrtc_flag() -> None:
    pw = MagicMock()

    patchright_backend.launch_chromium(pw, RenderOptions())

    pw.chromium.launch.assert_called_once_with(headless=True)


@pytest.mark.parametrize("var", _ENV_PROXY_VARS)
def test_launch_chromium_with_an_env_proxy_turns_off_unproxied_webrtc_udp(
    monkeypatch: pytest.MonkeyPatch, var: str
) -> None:
    """#457: Chromium sends the page through HTTP(S)_PROXY / ALL_PROXY (e2e-tested), and
    a proxy carries TCP only, so WebRTC must stay off UDP outside it, as with proxy=."""
    monkeypatch.setenv(var, "http://proxy.test:8080")
    pw = MagicMock()

    patchright_backend.launch_chromium(pw, RenderOptions())

    pw.chromium.launch.assert_called_once_with(
        headless=True, args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
    )


def test_launch_chromium_with_an_env_proxy_keeps_the_callers_webrtc_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#457: without proxy= or block_internal a WebRTC policy flag is allowed; an
    environment proxy leaves it as the only one instead of adding a second."""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test:8080")
    pw = MagicMock()
    flag = "--force-webrtc-ip-handling-policy=default"

    patchright_backend.launch_chromium(pw, RenderOptions(browser_args=(flag,)))

    pw.chromium.launch.assert_called_once_with(headless=True, args=[flag])


def test_launch_chromium_keeps_the_webrtc_flag_when_no_proxy_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#457: NO_PROXY may send some hosts direct; the flag stays on, failing closed."""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test:8080")
    monkeypatch.setenv("NO_PROXY", "*")
    pw = MagicMock()

    patchright_backend.launch_chromium(pw, RenderOptions())

    pw.chromium.launch.assert_called_once_with(
        headless=True, args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
    )


def test_launch_chromium_ignores_an_empty_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "")
    pw = MagicMock()

    patchright_backend.launch_chromium(pw, RenderOptions())

    pw.chromium.launch.assert_called_once_with(headless=True)


# --------------------------------------------------------------------------- #
# read_only guard (#311): no writes, no top-level navigation off the start page
# --------------------------------------------------------------------------- #

_START = "https://example.com/posts/a"


def _fake_routed_request(
    url: str, *, method: str = "GET", navigation: bool = False, frame: str = "main"
) -> MagicMock:
    """A routed request. ``frame``: "main" (top level), "child" (an iframe) or "none"
    (a navigation issued before its frame exists, e.g. a popup's first request)."""
    req = MagicMock(spec=pw_sync.Request)
    req.url = url
    req.method = method
    req.is_navigation_request.return_value = navigation
    if frame == "none":
        type(req).frame = PropertyMock(side_effect=pw_sync.Error("frame not available"))
    else:
        req.frame.parent_frame = None if frame == "main" else MagicMock(spec=pw_sync.Frame)
    return req


def _guard_verdict(req: MagicMock, start: str = _START) -> str:
    context = MagicMock(spec=pw_sync.BrowserContext)
    patchright_backend.attach_read_only_guard(context, start, RenderOptions(read_only=True))
    pattern, handler = context.route.call_args.args
    assert pattern == "**/*"
    route = MagicMock(spec=pw_sync.Route)
    handler(route, req)
    assert route.abort.call_count + route.fallback.call_count == 1
    if route.abort.called:  # #392: a code fetch() can tell from a network failure
        route.abort.assert_called_once_with("blockedbyclient")
    route.continue_.assert_not_called()  # continue_ would end the handler chain
    return "abort" if route.abort.called else "continue"


@pytest.mark.parametrize(
    ("req", "verdict"),
    [
        (_fake_routed_request(_START, navigation=True), "continue"),
        (_fake_routed_request("https://example.com/posts/a?tab=2", navigation=True), "continue"),
        (_fake_routed_request("https://example.com/posts/a/photos", navigation=True), "continue"),
        (_fake_routed_request("https://cdn.example.net/app.js"), "continue"),
        (
            _fake_routed_request("https://video.example.org/embed", navigation=True, frame="child"),
            "continue",
        ),
        (_fake_routed_request("https://example.com/api/like", method="POST"), "abort"),
        (
            _fake_routed_request("https://example.com/posts/a", method="PUT", navigation=True),
            "abort",
        ),
        (_fake_routed_request("https://other.example.org/", navigation=True), "abort"),
        (_fake_routed_request("https://example.com/login", navigation=True), "abort"),
        (_fake_routed_request("https://example.com/posts/ab", navigation=True), "abort"),
        (
            _fake_routed_request("https://other.example.org/", navigation=True, frame="none"),
            "abort",
        ),
    ],
    ids=[
        "start-page",
        "same-page-query",
        "below-start-path",
        "offsite-subresource-get",
        "offsite-iframe-navigation",
        "post-subresource",
        "put-navigation",
        "offsite-top-level",
        "same-host-outside-start-path",
        "sibling-path-sharing-a-prefix",
        "popup-first-navigation-offsite",
    ],
)
def test_read_only_guard_verdicts(req: MagicMock, verdict: str) -> None:
    assert _guard_verdict(req) == verdict


@pytest.mark.parametrize(
    ("start", "target", "verdict"),
    [
        ("https://Example.com/posts/a", "https://example.com/posts/a", "continue"),
        ("https://example.com:443/posts/a", "https://example.com/posts/a", "continue"),
        ("https://user@example.com/posts/a", "https://example.com/posts/a", "continue"),
        ("https://example.com/a b", "https://example.com/a%20b", "continue"),
        ("https://example.com/x/../posts/a", "https://example.com/posts/a", "continue"),
        ("https://example.com", "https://example.com/anything", "continue"),
        ("https://example.com/posts/a", "http://example.com/posts/a", "abort"),
        ("https://example.com/posts/a", "https://example.com:8443/posts/a", "abort"),
        ("https://example.com/posts/a", "https://example.com/posts/a/../../login", "abort"),
        ("https://example.com/posts/a", "https://example.com:bad/posts/a", "abort"),
    ],
    ids=[
        "uppercase-start-host",
        "explicit-default-port",
        "userinfo-in-start",
        "unencoded-start-path",
        "dot-segments-in-start",
        "no-start-path-scopes-the-host",
        "scheme-change",
        "other-port",
        "dot-segments-escaping-the-start-path",
        "malformed-target-fails-closed",
    ],
)
def test_read_only_guard_compares_normalised_urls(start: str, target: str, verdict: str) -> None:
    assert _guard_verdict(_fake_routed_request(target, navigation=True), start) == verdict


def test_read_only_guard_not_attached_by_default() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)

    patchright_backend.attach_read_only_guard(context, _START, RenderOptions())

    context.route.assert_not_called()


def test_read_only_blocks_service_workers_so_the_route_sees_every_request() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(read_only=True))

    assert kwargs == {"service_workers": "block"}


def test_fetch_attempt_routes_before_the_page_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _response = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value

    patchright_backend.attempt(
        method="GET",
        url=_START,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(read_only=True),
    )

    names = [c[0] for c in context.mock_calls]
    assert names.index("route") < names.index("new_page")


# --------------------------------------------------------------------------- #
# block_internal guard (#240 b): abort requests to internal addresses
# --------------------------------------------------------------------------- #

_RESOLVER = "polyfetch_scrape.utils._ssrf._resolve"


def _internal_handler(opts: RenderOptions | None = None) -> Any:
    context = MagicMock(spec=pw_sync.BrowserContext)
    patchright_backend.attach_internal_guard(context, opts or RenderOptions(block_internal=True))
    pattern, handler = context.route.call_args.args
    assert pattern == "**/*"
    return handler


def _route_verdict(handler: Any, req: MagicMock) -> str:
    route = MagicMock(spec=pw_sync.Route)
    handler(route, req)
    assert route.abort.call_count + route.fallback.call_count == 1
    if route.abort.called:  # #392: a code fetch() can tell from a network failure
        route.abort.assert_called_once_with("blockedbyclient")
    route.continue_.assert_not_called()
    return "abort" if route.abort.called else "fallback"


def test_internal_guard_not_attached_by_default() -> None:
    context = MagicMock(spec=pw_sync.BrowserContext)

    patchright_backend.attach_internal_guard(context, RenderOptions())

    context.route.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://100.100.100.200/",
        "https://10.0.0.5:8443/admin",
    ],
)
def test_internal_guard_aborts_internal_literals(url: str) -> None:
    assert _route_verdict(_internal_handler(), _fake_routed_request(url)) == "abort"


def test_internal_guard_aborts_hostname_resolving_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: ["10.0.0.5"])

    assert _route_verdict(_internal_handler(), _fake_routed_request("http://x.test/")) == "abort"


def test_internal_guard_aborts_mixed_public_and_internal_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: ["93.184.216.34", "10.0.0.5"])

    assert _route_verdict(_internal_handler(), _fake_routed_request("http://x.test/")) == "abort"


def test_internal_guard_falls_back_for_public_hosts() -> None:
    handler = _internal_handler()

    assert _route_verdict(handler, _fake_routed_request("https://example.com/a")) == "fallback"
    assert _route_verdict(handler, _fake_routed_request("http://93.184.216.34/")) == "fallback"


@pytest.mark.parametrize("url", ["data:text/plain,hi", "blob:https://example.com/x", "about:blank"])
def test_internal_guard_falls_back_for_non_http_schemes(url: str) -> None:
    assert _route_verdict(_internal_handler(), _fake_routed_request(url)) == "fallback"


def test_internal_guard_fails_closed_on_unresolvable_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_RESOLVER, lambda _h: [])

    assert _route_verdict(_internal_handler(), _fake_routed_request("http://nx.test/")) == "abort"


def test_internal_guard_fails_closed_on_hostless_url() -> None:
    assert _route_verdict(_internal_handler(), _fake_routed_request("http:///x")) == "abort"


def test_internal_guard_fails_closed_when_the_verdict_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(_h: str) -> list[str]:
        raise RuntimeError("resolver blew up")

    monkeypatch.setattr(_RESOLVER, boom)

    assert _route_verdict(_internal_handler(), _fake_routed_request("http://x.test/")) == "abort"


@pytest.mark.parametrize(
    "req",
    [
        _fake_routed_request("http://127.0.0.1/", navigation=True, frame="child"),
        _fake_routed_request("http://127.0.0.1/", navigation=True),
        _fake_routed_request("http://169.254.169.254/", method="POST"),
    ],
    ids=["iframe", "top-level-navigation", "post"],
)
def test_internal_guard_aborts_every_request_kind(req: MagicMock) -> None:
    assert _route_verdict(_internal_handler(), req) == "abort"


def test_internal_guard_resolves_once_per_host_and_port_per_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Rebinding is open on the browser tier anyway (Chromium resolves on its own), so the
    # cache weakens nothing; it keeps N subresources from N blocking resolutions.
    answers = iter([["93.184.216.34"], ["10.0.0.5"], ["10.0.0.5"]])
    calls: list[str] = []

    def resolver(host: str) -> list[str]:
        calls.append(host)
        return next(answers)

    monkeypatch.setattr(_RESOLVER, resolver)
    handler = _internal_handler()

    assert _route_verdict(handler, _fake_routed_request("http://Rebind.test/a")) == "fallback"
    assert _route_verdict(handler, _fake_routed_request("http://rebind.test:80/b")) == "fallback"
    assert calls == ["rebind.test"]
    # another port is another key; a deny verdict is cached too
    assert _route_verdict(handler, _fake_routed_request("http://rebind.test:8080/")) == "abort"
    assert _route_verdict(handler, _fake_routed_request("http://rebind.test:8080/x")) == "abort"
    assert calls == ["rebind.test", "rebind.test"]
    # a fresh context starts with an empty cache
    assert _route_verdict(_internal_handler(), _fake_routed_request("http://rebind.test/")) == (
        "abort"
    )
    assert len(calls) == 3


def test_internal_guard_fails_closed_when_the_guard_import_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "polyfetch_scrape.utils._ssrf", None)

    assert _route_verdict(_internal_handler(), _fake_routed_request("http://x.test/")) == "abort"


def test_both_guards_fall_back_so_the_chain_continues_and_either_abort_wins() -> None:
    # Calls each handler on its own: this pins the per-handler contract (fallback, never
    # continue_), not the live chain. The chain order rests on Patchright's route()
    # inserting at index 0 (_impl/_browser_context.py:396) and on fallback() reporting
    # not-handled (_impl/_network.py:512), so the next handler runs.
    context = MagicMock(spec=pw_sync.BrowserContext)
    opts = RenderOptions(read_only=True, block_internal=True)
    patchright_backend.attach_read_only_guard(context, _START, opts)
    patchright_backend.attach_internal_guard(context, opts)
    assert context.route.call_count == 2
    handlers = [c.args[1] for c in context.route.call_args_list]

    def run(req: MagicMock) -> list[str]:
        out = []
        for handler in handlers:
            route = MagicMock(spec=pw_sync.Route)
            handler(route, req)
            route.continue_.assert_not_called()
            out.append("abort" if route.abort.called else "fallback")
        return out

    assert run(_fake_routed_request("https://cdn.example.net/a.js")) == ["fallback", "fallback"]
    # read_only aborts a write to a public host; the internal guard falls back on it
    assert run(_fake_routed_request("https://cdn.example.net/x", method="POST")) == [
        "abort",
        "fallback",
    ]
    # the internal guard aborts a GET read_only allows
    assert run(_fake_routed_request("http://127.0.0.1/")) == ["fallback", "abort"]


def test_block_internal_blocks_service_workers() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(pw, RenderOptions(block_internal=True))

    assert kwargs == {"service_workers": "block"}


def test_fetch_attempt_installs_internal_guard_before_the_page_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _response = _make_pw_chain(monkeypatch)
    context = page._test_browser.new_context.return_value

    patchright_backend.attempt(
        method="GET",
        url=_START,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(block_internal=True),
    )

    names = [c[0] for c in context.mock_calls]
    assert names.index("route") < names.index("new_page")


@pytest.mark.parametrize("block_internal", [True, False])
def test_fetch_attempt_uses_the_pinning_proxy_only_with_block_internal(
    monkeypatch: pytest.MonkeyPatch, block_internal: bool
) -> None:
    """#355: block_internal routes the context through a loopback SOCKS5 pinning proxy."""
    page, _response = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url=_START,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(block_internal=block_internal),
    )

    proxy = page._test_browser.new_context.call_args.kwargs.get("proxy")
    if block_internal:
        assert proxy["server"].startswith("socks5://127.0.0.1:")
    else:
        assert proxy is None


@pytest.mark.parametrize("name", sorted(MARKERS))
def test_patchright_backend_challenge_page_raises_fingerprintblock_without_retry(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    status, body, headers = MARKERS[name]
    page, _ = _make_pw_chain(
        monkeypatch,
        response_status=status,
        response_headers={"content-type": "text/html", **headers},
        page_content=body.decode(),
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert excinfo.value.status == status
    assert "challenge page" in str(excinfo.value)
    assert page.goto.call_count == 1


# --------------------------------------------------------------------------- #
# 429 stays on this tier (#354 trigger b): retried like a 5xx, never escalated.
# --------------------------------------------------------------------------- #


def _pw_response(status: int, headers: dict[str, str] | None = None) -> MagicMock:
    resp = MagicMock(spec=pw_sync.Response)
    resp.status = status
    resp.all_headers.return_value = headers or {"content-type": "text/html"}
    return resp


def test_patchright_backend_retries_429_on_same_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    page, _ = _make_pw_chain(
        monkeypatch,
        goto_side_effect=[_pw_response(429), _pw_response(429), _pw_response(200)],
    )

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=3),
    )

    assert resp.status == 200
    assert resp.backend == "patchright"
    assert page.goto.call_count == 3


def test_patchright_backend_429_exhausted_raises_plain_fetcherror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch, response_status=429)

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert type(excinfo.value) is FetchError
    assert excinfo.value.status == 429
    assert page.goto.call_count == 3


def test_patchright_backend_honors_retry_after_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.time.sleep",
        lambda s: delays.append(s),
    )
    _make_pw_chain(
        monkeypatch,
        goto_side_effect=[_pw_response(429, {"retry-after": "9"}), _pw_response(200)],
    )

    resp = patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert resp.status == 200
    assert delays == [9.0]


def test_patchright_backend_caps_retry_after_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.time.sleep",
        lambda s: delays.append(s),
    )
    _make_pw_chain(
        monkeypatch,
        goto_side_effect=[_pw_response(429, {"retry-after": "99999"}), _pw_response(200)],
    )

    patchright_backend.attempt(
        method="GET",
        url="https://example.com",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=2),
    )

    assert delays == [RETRY_AFTER_CAP_S]


def test_patchright_backend_429_not_retried_when_policy_excludes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _ = _make_pw_chain(monkeypatch, response_status=429)

    with pytest.raises(FetchError) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3, retry_on_status=frozenset({503})),
        )

    assert type(excinfo.value) is FetchError
    assert page.goto.call_count == 1


def test_context_kwargs_caller_proxy_carries_credentials_out_of_band() -> None:
    """#228: the server URL has no userinfo; the credentials go in their own fields."""
    pw = MagicMock()
    pw.devices = {}
    custom: dict[str, Any] = {"proxy": {"server": "http://elsewhere.test:3128"}}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(device=custom), proxy=parse_proxy("http://u%40x:p%3Aw@proxy.test:8080")
    )

    assert kwargs["proxy"] == {
        "server": "http://proxy.test:8080",
        "username": "u@x",
        "password": "p:w",
    }


def test_context_kwargs_caller_proxy_without_credentials() -> None:
    pw = MagicMock()
    pw.devices = {}

    kwargs = patchright_backend.context_kwargs(
        pw, RenderOptions(), proxy=parse_proxy("http://proxy.test:8080")
    )

    assert kwargs["proxy"] == {"server": "http://proxy.test:8080"}


def test_fetch_attempt_routes_the_context_through_the_caller_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, _response = _make_pw_chain(monkeypatch)

    patchright_backend.attempt(
        method="GET",
        url=_START,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        render=RenderOptions(),
        proxy=parse_proxy("http://proxy.test:8080"),
    )

    proxy = page._test_browser.new_context.call_args.kwargs.get("proxy")
    assert proxy == {"server": "http://proxy.test:8080"}


# --------------------------------------------------------------------------- #
# #478: a 2xx challenge page behind a render action or wait is a block, not a timeout.
# --------------------------------------------------------------------------- #

_WAIT_RENDERS = {
    "wait_for_selector": RenderOptions(wait_for_selector="#content"),
    "wait_for_function": RenderOptions(wait_for_function="() => window.ready"),
    "action_wait": RenderOptions(actions=(RenderAction("wait_for_selector", selector="#c"),)),
    "action_click": RenderOptions(actions=(RenderAction("click", selector="#go"),)),
}


def _time_out_waits(page: MagicMock) -> None:
    page.wait_for_selector.side_effect = pw_sync.TimeoutError("wait never satisfied")
    page.wait_for_function.side_effect = pw_sync.TimeoutError("wait never satisfied")
    page.click.side_effect = pw_sync.TimeoutError("wait never satisfied")


@pytest.mark.parametrize("wait", sorted(_WAIT_RENDERS))
def test_patchright_backend_challenge_page_behind_a_wait_timeout_is_a_block(
    monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    status, body, headers = MARKERS["imperva"]
    page, _ = _make_pw_chain(
        monkeypatch,
        response_status=status,
        response_headers={"content-type": "text/html", **headers},
        page_content=body.decode(),
    )
    _time_out_waits(page)

    with pytest.raises(FingerprintBlock) as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
            render=_WAIT_RENDERS[wait],
        )

    assert excinfo.value.status == status
    assert "challenge page" in str(excinfo.value)
    assert "interstitial-inprogress" in (excinfo.value.body_excerpt or "")


@pytest.mark.parametrize("wait", sorted(_WAIT_RENDERS))
def test_patchright_backend_wait_timeout_on_an_ordinary_page_stays_a_timeout(
    monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    page, _ = _make_pw_chain(monkeypatch, page_content="<html><body>loading</body></html>")
    _time_out_waits(page)

    with pytest.raises(pw_sync.TimeoutError, match="wait never satisfied"):
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
            render=_WAIT_RENDERS[wait],
        )

    assert page.goto.call_count == 1  # unchanged: a wait timeout is not retried


@pytest.mark.parametrize(
    "read_error",
    [pw_sync.Error("Page.content: boom"), pw_sync.Error("page is navigating")],
)
def test_patchright_backend_failed_read_after_a_wait_timeout_keeps_the_timeout(
    monkeypatch: pytest.MonkeyPatch, read_error: Exception
) -> None:
    """A page that can't be read after the timeout raises the timeout, not the read error."""
    page, _ = _make_pw_chain(monkeypatch)
    _time_out_waits(page)
    page.content.side_effect = read_error
    page.wait_for_load_state.side_effect = [None, read_error]  # navigating: re-read fails

    with pytest.raises(pw_sync.TimeoutError, match="wait never satisfied") as excinfo:
        patchright_backend.attempt(
            method="GET",
            url="https://example.com",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            render=_WAIT_RENDERS["wait_for_selector"],
        )

    assert excinfo.value.__suppress_context__
