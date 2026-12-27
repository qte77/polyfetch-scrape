import base64
import dataclasses
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from patchright import sync_api as pw_sync
from typer.testing import CliRunner

from polyfetch_scrape._backends import FingerprintBlock
from polyfetch_scrape.cli import _browsers_path, _error_payload, app
from polyfetch_scrape.errors import AuthRequired, FetchError, GoneError, LegalBlock
from polyfetch_scrape.response import Response
from polyfetch_scrape.throttle import Throttle
from polyfetch_scrape.utils.discovery import DiscoveredSources

runner = CliRunner()


def _ok(url: str = "https://example.com", status: int = 200) -> Response:
    return Response(
        url=url,
        status=status,
        headers={"content-type": "text/html"},
        body=b"<html/>",
        content_type="text/html",
        backend="httpx",
    )


def _moved(url: str = "https://example.com", target: str = "https://example.com/moved") -> Response:
    """A bare 301 as the httpx tier surfaces it: no body, redirect target captured."""
    return Response(
        url=url,
        status=301,
        headers={"location": target},
        body=b"",
        content_type=None,
        backend="httpx",
        permanent_redirect_to=target,
    )


def test_fetch_prints_human_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: _ok())

    result = runner.invoke(app, ["fetch", "https://example.com"])

    assert result.exit_code == 0
    assert "200" in result.stdout
    assert "[httpx]" in result.stdout
    assert "https://example.com" in result.stdout


def test_fetch_json_flag_emits_valid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "polyfetch_scrape.cli.fetch",
        lambda *a, **kw: _ok(url="https://x.test", status=204),
    )

    result = runner.invoke(app, ["fetch", "https://x.test", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["url"] == "https://x.test"
    assert payload["status"] == 204
    assert payload["backend"] == "httpx"
    assert payload["bytes"] == len(b"<html/>")


def test_fetch_show_body_writes_raw_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-UTF-8 + NUL bytes: the old decode("utf-8","replace") path mangled these and
    # emitted nothing on non-UTF-8 stdout. The fix writes the raw bytes verbatim (#66).
    body = b"\xff\xfe\x00<html>caf\xc3\xa9</html>"
    resp = Response(
        url="https://x.test",
        status=200,
        headers={"content-type": "text/html"},
        body=body,
        content_type="text/html",
        backend="httpx",
    )
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: resp)

    result = runner.invoke(app, ["fetch", "https://x.test", "--show-body"])

    assert result.exit_code == 0
    assert result.stdout_bytes == body


def _temp_redirect(target: str = "https://cdn.example.com/asset") -> Response:
    """An unfollowed 302 as the httpx tier surfaces it: no body, Location captured (#260)."""
    return Response(
        url="https://x.test/dl",
        status=302,
        headers={"location": target},
        body=b"",
        content_type="text/html; charset=utf-8",
        backend="httpx",
        redirect_to=target,
    )


def test_fetch_show_body_on_unfollowed_redirect_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unfollowed 3xx is not a body: no silent 0-byte output with exit 0 (#260)."""
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: _temp_redirect())

    result = runner.invoke(app, ["fetch", "https://x.test/dl", "--show-body"])

    assert result.exit_code == 1
    assert result.stdout_bytes == b""
    assert "302" in result.stderr
    assert "https://cdn.example.com/asset" in result.stderr


def test_fetch_json_surfaces_redirect_to_for_temporary_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: _temp_redirect())

    result = runner.invoke(app, ["fetch", "https://x.test/dl", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["redirect_to"] == "https://cdn.example.com/asset"
    assert "permanent_redirect_to" not in payload


def test_fetch_json_omits_redirect_to_when_not_redirected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: _ok())

    result = runner.invoke(app, ["fetch", "https://example.com", "--json"])

    assert "redirect_to" not in json.loads(result.stdout)


def test_fetch_render_flags_build_render_options(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--tier",
            "patchright",
            "--wait-until",
            "networkidle",
            "--wait-for-selector",
            ".q",
            "--wait-for-function",
            "window.ready",
            "--screenshot",
            "viewport",
        ],
    )

    assert result.exit_code == 0
    render = captured["render"]
    assert render.wait_until == "networkidle"  # type: ignore[attr-defined]
    assert render.wait_for_selector == ".q"  # type: ignore[attr-defined]
    assert render.wait_for_function == "window.ready"  # type: ignore[attr-defined]
    assert render.screenshot == "viewport"  # type: ignore[attr-defined]


def test_fetch_emulation_and_video_flags_build_render_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--device",
            "iPhone 13",
            "--viewport",
            "800x600",
            "--color-scheme",
            "dark",
            "--user-agent",
            "UA-x",
            "--locale",
            "en-US",
            "--video-out",
            "captured-videos",
        ],
    )

    assert result.exit_code == 0
    render = captured["render"]
    assert render.device == "iPhone 13"  # type: ignore[attr-defined]
    assert render.viewport == (800, 600)  # type: ignore[attr-defined]
    assert render.color_scheme == "dark"  # type: ignore[attr-defined]
    assert render.user_agent == "UA-x"  # type: ignore[attr-defined]
    assert render.locale == "en-US"  # type: ignore[attr-defined]
    assert render.record_video_dir == Path("captured-videos")  # type: ignore[attr-defined]


def test_fetch_har_flag_builds_render_options(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--har-out", "captured.har"])

    assert result.exit_code == 0
    render = captured["render"]
    assert render.record_har_path == Path("captured.har")  # type: ignore[attr-defined]


_SIGN_IN_MODAL_PAGE = (
    b"<html><head>"
    b'<script type="application/ld+json">{"@type": "SocialMediaPosting", '
    b'"articleBody": "The full post text.", "datePublished": "2026-11-28"}</script>'
    b'<script type="application/ld+json">{broken</script>'
    b'</head><body><div role="dialog">Sign in to view more content</div></body></html>'
)


def _page(body: bytes) -> Response:
    return Response(
        url="https://x.test/post",
        status=200,
        headers={"content-type": "text/html"},
        body=body,
        content_type="text/html",
        backend="patchright",
    )


def test_fetch_jsonld_returns_blocks_behind_a_sign_in_modal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **kw: _page(_SIGN_IN_MODAL_PAGE))

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--json", "--jsonld"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["jsonld"] == [
        {
            "@type": "SocialMediaPosting",
            "articleBody": "The full post text.",
            "datePublished": "2026-11-28",
        }
    ]


def test_fetch_json_without_jsonld_flag_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **kw: _page(_SIGN_IN_MODAL_PAGE))

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--json"])

    assert result.exit_code == 0
    assert "jsonld" not in json.loads(result.stdout)


@pytest.mark.parametrize(
    "extra", [[], ["--json", "--show-body"], ["--json", "--output", "page.html"]]
)
def test_fetch_jsonld_needs_json_and_an_in_memory_body(extra: list[str]) -> None:
    result = runner.invoke(app, ["fetch", "https://x.test/post", "--jsonld", *extra])

    assert result.exit_code == 2
    # Rich styles the dashes of an option name apart from the name in CI: match the name.
    assert "jsonld" in result.output


def test_fetch_headless_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 0
    render = captured["render"]
    assert render.headless is True  # type: ignore[attr-defined]


def test_fetch_browser_arg_is_repeatable(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--browser-arg=--lang=de", "--browser-arg", "--enable-logging"],
    )

    assert result.exit_code == 0, result.output
    render = captured["render"]
    assert render.browser_args == ("--lang=de", "--enable-logging")  # type: ignore[attr-defined]


def test_fetch_browser_arg_on_non_browser_tier_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_request(*args: object, **kwargs: object) -> Response:
        raise AssertionError("no request may be sent")

    monkeypatch.setattr("polyfetch_scrape._backends.httpx_backend.attempt", no_request)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--tier", "httpx", "--browser-arg=--lang=de"]
    )

    assert result.exit_code == 2
    assert "browser_args" in result.output


def test_fetch_headed_flag_builds_render_options(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--headed"])

    assert result.exit_code == 0
    render = captured["render"]
    assert render.headless is False  # type: ignore[attr-defined]


def test_fetch_storage_state_flag_builds_render_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """#200: --storage-state mirrors the other render flags (patchright tier, file path)."""
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--storage-state", "saved-state.json"])

    assert result.exit_code == 0
    render = captured["render"]
    assert render.storage_state == Path("saved-state.json")  # type: ignore[attr-defined]


def test_fetch_no_storage_state_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 0
    render = captured["render"]
    assert render.storage_state is None  # type: ignore[attr-defined]


def test_fetch_storage_state_missing_file_reports_fetcherror_text(tmp_path: Path) -> None:
    """#200 review fix: a bad --storage-state path must report FetchError text/exit 1, like
    any other FetchError, not a raw traceback. Not mocked -- validation happens before any
    browser/network work, so this stays offline."""
    missing = tmp_path / "does-not-exist.json"

    result = runner.invoke(
        app,
        ["fetch", "https://example.com", "--tier", "patchright", "--storage-state", str(missing)],
    )

    assert result.exit_code == 1
    assert "FetchError" in result.stderr
    assert str(missing) in result.stderr


def test_fetch_storage_state_missing_file_reports_fetcherror_json(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.json"

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://example.com",
            "--tier",
            "patchright",
            "--storage-state",
            str(missing),
            "--json",
        ],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error_type"] == "FetchError"
    assert str(missing) in payload["message"]


def test_fetch_storage_state_invalid_json_reports_fetcherror(tmp_path: Path) -> None:
    bad_state = tmp_path / "bad_state.json"
    bad_state.write_text("{not valid json")

    result = runner.invoke(
        app,
        ["fetch", "https://example.com", "--tier", "patchright", "--storage-state", str(bad_state)],
    )

    assert result.exit_code == 1
    assert "FetchError" in result.stderr
    assert "not valid JSON" in result.stderr


def test_fetch_rejects_malformed_viewport(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake(url: str, **kwargs: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--viewport", "800"])

    assert result.exit_code == 2
    assert called is False


def test_fetch_rejects_unknown_color_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake(url: str, **kwargs: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--color-scheme", "psychedelic"])

    assert result.exit_code == 2
    assert called is False


def test_fetch_conditional_flags_reach_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--etag",
            '"abc123"',
            "--if-modified-since",
            "Wed, 21 Oct 2015 07:28:00 GMT",
        ],
    )

    assert result.exit_code == 0
    assert captured["etag"] == '"abc123"'
    assert captured["last_modified"] == "Wed, 21 Oct 2015 07:28:00 GMT"


def test_fetch_tier_range_flags_reach_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--min-tier", "curl_cffi", "--max-tier", "patchright"],
    )

    assert result.exit_code == 0
    assert captured["min_tier"] == "curl_cffi"
    assert captured["max_tier"] == "patchright"


def test_fetch_rejects_unknown_tier_value(monkeypatch: pytest.MonkeyPatch) -> None:
    # An invalid tier choice is rejected by typer (exit 2) before fetch() is ever called.
    called = False

    def fake(url: str, **kwargs: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--min-tier", "bogus"])

    assert result.exit_code == 2
    assert called is False


def test_bulk_delay_builds_shared_throttle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    urls = tmp_path / "urls.txt"
    urls.write_text("https://a.test/\n")

    result = runner.invoke(app, ["bulk", str(urls), "--delay", "0.5"])

    assert result.exit_code == 0
    throttle = captured["throttle"]
    assert isinstance(throttle, Throttle)
    assert throttle.min_interval == 0.5


def test_bulk_without_delay_passes_no_throttle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    urls = tmp_path / "urls.txt"
    urls.write_text("https://a.test/\n")

    result = runner.invoke(app, ["bulk", str(urls)])

    assert result.exit_code == 0
    assert captured["throttle"] is None


def test_fetch_screenshot_out_writes_png(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    png = b"\x89PNG\r\n\x1a\nFAKE"

    def fake(url: str, **_kw: object) -> Response:
        return Response(
            url=url,
            status=200,
            headers={"content-type": "image/png"},
            body=b"x",
            content_type="image/png",
            backend="patchright",
            screenshot=png,
        )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    out = tmp_path / "shot.png"

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--tier",
            "patchright",
            "--screenshot",
            "viewport",
            "--screenshot-out",
            str(out),
        ],
    )

    assert result.exit_code == 0
    assert out.read_bytes() == png


def test_fetch_output_paths_create_missing_parent_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing parent dir is created up front, not a FileNotFoundError after the fetch (#255)."""
    png = b"\x89PNG-fake"
    seen_dirs: dict[str, bool] = {}

    def fake(url: str, **kw: Any) -> Response:
        render = kw["render"]
        seen_dirs["video"] = Path(render.record_video_dir).is_dir()
        seen_dirs["har_parent"] = Path(render.record_har_path).parent.is_dir()
        return Response(
            url=url,
            status=200,
            headers={},
            body=b"x",
            content_type="text/html",
            backend="patchright",
            screenshot=png,
        )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    shot = tmp_path / "a" / "b" / "shot.png"

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--tier",
            "patchright",
            "--screenshot",
            "viewport",
            "--screenshot-out",
            str(shot),
            "--video-out",
            str(tmp_path / "v" / "vids"),
            "--har-out",
            str(tmp_path / "h" / "captured.har"),
        ],
    )

    assert result.exit_code == 0, result.output
    assert shot.read_bytes() == png
    assert seen_dirs == {"video": True, "har_parent": True}


def test_fetch_output_path_that_cannot_be_created_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent that can't be created (a file is in the way) exits 2 before any fetch (#255)."""
    calls: list[str] = []
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **_kw: calls.append(url))
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--screenshot-out", str(blocker / "shot.png")],
    )

    assert result.exit_code == 2
    assert calls == []
    assert "Traceback" not in result.output


def test_fetch_json_includes_screenshot_b64(monkeypatch: pytest.MonkeyPatch) -> None:
    png = b"\x89PNG-x"

    def fake(url: str, **_kw: object) -> Response:
        return Response(
            url=url,
            status=200,
            headers={"content-type": "image/png"},
            body=b"x",
            content_type="image/png",
            backend="patchright",
            screenshot=png,
        )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--json", "--tier", "patchright", "--screenshot", "viewport"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert base64.b64decode(payload["screenshot_b64"]) == png


def test_fetch_json_omits_screenshot_b64_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda *a, **kw: _ok())

    result = runner.invoke(app, ["fetch", "https://example.com", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert "screenshot_b64" not in payload
    assert "video_path" not in payload
    assert "har_path" not in payload
    assert "request_user_agent" not in payload
    assert "permanent_redirect_to" not in payload


def test_fetch_json_includes_video_path(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(url: str, **_kw: object) -> Response:
        return Response(
            url=url,
            status=200,
            headers={"content-type": "text/html"},
            body=b"x",
            content_type="text/html",
            backend="patchright",
            video_path=Path("vids/rec.webm"),
        )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--json", "--tier", "patchright", "--video-out", "vids"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["video_path"] == "vids/rec.webm"


def test_fetch_json_includes_har_path(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(url: str, **_kw: object) -> Response:
        return Response(
            url=url,
            status=200,
            headers={"content-type": "text/html"},
            body=b"x",
            content_type="text/html",
            backend="patchright",
            har_path=Path("captured.har"),
        )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--json", "--tier", "patchright", "--har-out", "captured.har"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["har_path"] == "captured.har"


def test_fetch_json_includes_request_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "polyfetch_scrape.cli.fetch",
        lambda url, **_kw: Response(
            url=url,
            status=200,
            headers={"content-type": "text/html"},
            body=b"x",
            content_type="text/html",
            backend="httpx",
            request_user_agent="Mozilla/5.0 Example",
        ),
    )

    result = runner.invoke(app, ["fetch", "https://x.test", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["request_user_agent"] == "Mozilla/5.0 Example"


def test_bulk_json_includes_request_user_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listfile = tmp_path / "urls.txt"
    listfile.write_text("https://example.com\n")
    monkeypatch.setattr(
        "polyfetch_scrape.cli.fetch",
        lambda url, **_kw: Response(
            url=url,
            status=200,
            headers={"content-type": "text/html"},
            body=b"<html/>",
            content_type="text/html",
            backend="httpx",
            request_user_agent="Mozilla/5.0 Example",
        ),
    )

    result = runner.invoke(app, ["bulk", str(listfile)])

    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["request_user_agent"] == "Mozilla/5.0 Example"


def test_fetch_json_includes_permanent_redirect_to(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI consumer must be able to learn where a 301 points, or it dead-ends (#188)."""
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **_kw: _moved(url=url))

    result = runner.invoke(app, ["fetch", "https://example.com", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["permanent_redirect_to"] == "https://example.com/moved"


def test_fetch_unknown_device_exits_2_naming_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown preset used to traceback with a bare KeyError (#191)."""

    def boom(*_a: object, **_kw: object) -> Response:
        raise ValueError("unknown device preset 'iPhone 99'; available presets: iPhone 13")

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", boom)

    result = runner.invoke(app, ["fetch", "https://x.test", "--device", "iPhone 99"])

    assert result.exit_code == 2
    assert "iPhone 99" in result.output


def test_devices_command_lists_available_presets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.available_devices", lambda: ["Pixel 7", "iPhone 13"])

    result = runner.invoke(app, ["devices"])

    assert result.exit_code == 0
    assert "iPhone 13" in result.stdout
    assert "Pixel 7" in result.stdout


def test_fetch_device_json_passes_a_custom_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(url: str, **kw: Any) -> Response:
        seen["device"] = kw["render"].device
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--device-json", '{"user_agent": "UA-x"}']
    )

    assert result.exit_code == 0
    assert seen["device"] == {"user_agent": "UA-x"}


def test_fetch_device_json_rejects_malformed_json() -> None:
    result = runner.invoke(app, ["fetch", "https://x.test", "--device-json", "{not json"])

    assert result.exit_code == 2


def test_fetch_json_body_flag_reaches_fetch_as_json_kwarg(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--method", "POST", "--json-body", '{"a": 1}']
    )

    assert result.exit_code == 0
    assert captured["json"] == {"a": 1}
    assert captured["content"] is None


def test_fetch_data_flag_reaches_fetch_as_content_kwarg(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--method", "POST", "--data", "raw text"]
    )

    assert result.exit_code == 0
    assert captured["content"] == b"raw text"
    assert captured["json"] is None


def test_fetch_json_body_at_file_reads_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    body_file = tmp_path / "body.json"
    body_file.write_text('{"b": [1, 2]}')

    result = runner.invoke(app, ["fetch", "https://x.test", "--json-body", f"@{body_file}"])

    assert result.exit_code == 0
    assert captured["json"] == {"b": [1, 2]}


def test_fetch_data_at_dash_reads_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--data", "@-"], input="from stdin")

    assert result.exit_code == 0
    assert captured["content"] == b"from stdin"


def test_fetch_json_body_rejects_malformed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake(url: str, **kwargs: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["fetch", "https://x.test", "--json-body", "{not json"])

    assert result.exit_code == 2
    assert called is False


def test_fetch_json_body_and_data_together_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake(url: str, **kwargs: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--json-body", "{}", "--data", "x"],
    )

    assert result.exit_code == 2
    assert called is False


def test_fetch_patchright_tier_with_body_surfaces_fetcherror() -> None:
    # No monkeypatch: the real client.fetch() rejects a body on the patchright tier
    # before any browser dispatch (client.py's _dispatch), so this stays network-free.
    result = runner.invoke(
        app,
        ["fetch", "https://x.test", "--tier", "patchright", "--data", "payload"],
    )

    assert result.exit_code == 1
    assert "patchright" in result.output.lower()


def test_bulk_json_includes_permanent_redirect_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listfile = tmp_path / "urls.txt"
    listfile.write_text("https://example.com\n")
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **_kw: _moved(url=url))

    result = runner.invoke(app, ["bulk", str(listfile)])

    assert result.exit_code == 0
    payload = json.loads(result.stdout.strip())
    assert payload["permanent_redirect_to"] == "https://example.com/moved"


def test_browser_flag_rejects_invalid_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake(url: str, **_kw: object) -> Response:
        nonlocal called
        called = True
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    # typer validates the StrEnum → invalid choice exits 2 before fetch() is called.
    bad = runner.invoke(app, ["fetch", "https://x.test", "--browser", "safari"])
    assert bad.exit_code == 2
    assert called is False

    ok = runner.invoke(app, ["fetch", "https://x.test", "--browser", "firefox"])
    assert ok.exit_code == 0
    assert called is True


# What a probe sees when the browser is not installed, and when a headed launch has no
# X server (the driver's wording, as patchright_backend.is_no_display_error matches it).
_MISSING = RuntimeError("Executable doesn't exist at /ms-playwright/chromium/chrome")
_NO_DISPLAY = RuntimeError(
    "Target page, context or browser has been closed\n"
    "Looks like you launched a headed browser without having a XServer running."
)


def test_doctor_on_musl_exits_1_without_probing_or_installing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No musllinux patchright wheel — `--fix` cannot install a wheel that doesn't exist,
    so `doctor` must say so up front instead of touching the browser at all (#197)."""

    def _must_not_run() -> object:
        raise AssertionError("doctor must not touch the browser on musl")

    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: True)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", _must_not_run)
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", _must_not_run)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 1
    assert "musllinux" in result.output  # names the limitation
    assert "--max-tier curl_cffi" in result.output  # names the workaround


def test_doctor_ok_exits_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: None)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "chromium: ok" in result.stdout


def _fake_meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, available_kb: int) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        f"MemTotal:        8131852 kB\nMemFree:          235920 kB\n"
        f"MemAvailable:   {available_kb:>9} kB\n"
    )
    monkeypatch.setattr("polyfetch_scrape.cli._MEMINFO", meminfo)


def test_doctor_reports_available_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The memory line is advisory: printed, no warning above 2 GiB, exit unchanged (#183)."""
    _fake_meminfo(tmp_path, monkeypatch, 3_648_888)  # 3.48 GiB, printed cut to 3.4
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: None)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "memory: 3.4 GiB available" in result.stdout
    assert "below" not in result.output


def test_doctor_warns_on_low_memory_without_changing_the_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_meminfo(tmp_path, monkeypatch, 1_048_576)  # exactly 1 GiB
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: None)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "memory: 1.0 GiB available" in result.stderr
    assert "below 2 GiB" in result.stderr
    assert "chromium: ok" in result.stdout


def test_doctor_memory_just_under_the_threshold_never_reads_as_2_gib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.99 GiB must not print "2.0 GiB … below 2 GiB": the figure is cut, not rounded up."""
    _fake_meminfo(tmp_path, monkeypatch, 2_090_000)  # 1.993 GiB
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: None)

    result = runner.invoke(app, ["doctor"])

    assert "memory: 1.9 GiB available" in result.stderr
    assert "below 2 GiB" in result.stderr


def test_doctor_reports_memory_on_the_failure_path_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Low memory is a likely cause of a failed launch, so the line comes before the probe."""
    _fake_meminfo(tmp_path, monkeypatch, 524_288)  # 0.5 GiB
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert result.stderr.index("memory: 0.5 GiB") < result.stderr.index("chromium: missing")


@pytest.mark.parametrize(
    "content",
    [None, "MemTotal: 8131852 kB\n", "MemAvailable: lots kB\n", "MemAvailable: \u00b2 kB\n"],
    ids=["no-file", "no-memavailable", "malformed", "superscript-digit"],
)
def test_doctor_skips_the_memory_line_when_meminfo_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    """Off Linux (no /proc/meminfo) or on an odd kernel the line is skipped, not an error."""
    meminfo = tmp_path / "meminfo"
    if content is not None:
        meminfo.write_text(content)
    monkeypatch.setattr("polyfetch_scrape.cli._MEMINFO", meminfo)
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: None)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "memory" not in result.output
    assert "chromium: ok" in result.stdout


def test_doctor_missing_without_fix_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "missing" in result.output


def test_doctor_fix_installs_and_exits_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", lambda: 0)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 0
    assert "installed" in result.stdout


def test_doctor_default_probes_headless(monkeypatch: pytest.MonkeyPatch) -> None:
    """#190: the doctor probe's own launch() is one of the three hardcoded headless sites."""
    seen: dict[str, object] = {}

    def _fake_launch_error(headless: bool = True) -> Exception | None:
        seen["headless"] = headless
        return None

    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", _fake_launch_error)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert seen["headless"] is True


def test_doctor_headed_flag_probes_headed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def _fake_launch_error(headless: bool = True) -> Exception | None:
        seen["headless"] = headless
        return None

    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr("polyfetch_scrape.cli.chromium_launch_error", _fake_launch_error)

    result = runner.invoke(app, ["doctor", "--headed"])

    assert result.exit_code == 0
    assert seen["headless"] is False


def test_doctor_fix_install_failure_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", lambda: 1)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 1
    assert "install failed" in result.output


@pytest.mark.parametrize("args", [["doctor", "--headed"], ["doctor", "--headed", "--fix"]])
def test_doctor_headed_without_display_names_the_display_not_the_browser(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """#353: the browser is there, the display is not — `--fix` would reinstall for nothing."""

    def _must_not_install() -> int:
        raise AssertionError("doctor must not reinstall a browser that is installed")

    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _NO_DISPLAY
    )
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", _must_not_install)

    result = runner.invoke(app, args)

    assert result.exit_code == 1
    assert "needs a display" in result.output
    assert "xvfb-run -a" in result.output
    assert "missing" not in result.output
    assert "--fix" not in result.output


def _dangling_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """#315: a browsers path that is a symlink into a wiped (missing) directory."""
    target = tmp_path / "devcache" / "ms-playwright"
    link = tmp_path / "ms-playwright"
    link.symlink_to(target)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(link))
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )
    return link, target


def test_doctor_fix_creates_dangling_symlink_target_before_installing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link, target = _dangling_cache(tmp_path, monkeypatch)
    seen: dict[str, bool] = {}

    def _install() -> int:
        seen["target_existed"] = target.is_dir()
        return 0

    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", _install)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 0
    assert seen["target_existed"] is True
    assert str(link) in result.stdout
    assert str(target) in result.stdout


def test_doctor_without_fix_names_dangling_symlink_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link, target = _dangling_cache(tmp_path, monkeypatch)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert str(link) in result.output
    assert str(target) in result.output
    assert not target.exists()


def test_doctor_fix_creates_target_of_a_dangling_parent_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default path is ``~/.cache/ms-playwright``; a devcontainer may symlink ``~/.cache``."""
    cache = tmp_path / "cache"
    cache.symlink_to(tmp_path / "devcache" / "cache")
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setattr("polyfetch_scrape.cli.sys.platform", "linux")
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", lambda: 0)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 0
    assert (tmp_path / "devcache" / "cache" / "ms-playwright").is_dir()


def test_doctor_fix_reports_an_uncreatable_target_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink loop reads as dangling, but its target can't be created (#315 review)."""
    link = tmp_path / "a"
    link.symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(link)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(link))
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )
    monkeypatch.setattr("polyfetch_scrape.cli._install_chromium", lambda: 0)

    result = runner.invoke(app, ["doctor", "--fix"])

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "cannot create" in result.output


def test_doctor_missing_plain_path_reports_no_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "absent"))
    monkeypatch.setattr("polyfetch_scrape.cli.is_musl", lambda: False)
    monkeypatch.setattr(
        "polyfetch_scrape.cli.chromium_launch_error", lambda headless=True: _MISSING
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "symlink" not in result.output


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("linux", {"XDG_CACHE_HOME": "/xdg"}, Path("/xdg/ms-playwright")),
        ("linux", {}, Path.home() / ".cache" / "ms-playwright"),
        ("darwin", {}, Path.home() / "Library" / "Caches" / "ms-playwright"),
        ("win32", {"LOCALAPPDATA": "/lad"}, Path("/lad/ms-playwright")),
        ("linux", {"PLAYWRIGHT_BROWSERS_PATH": "/pb"}, Path("/pb")),
        ("linux", {"PLAYWRIGHT_BROWSERS_PATH": "0"}, None),
    ],
)
def test_browsers_path_mirrors_patchright_lookup(
    monkeypatch: pytest.MonkeyPatch, platform: str, env: dict[str, str], expected: Path | None
) -> None:
    for var in ("PLAYWRIGHT_BROWSERS_PATH", "XDG_CACHE_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    monkeypatch.setattr("polyfetch_scrape.cli.sys.platform", platform)

    assert _browsers_path() == expected


def test_fetch_exits_1_on_fetcherror(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_kw: object) -> Response:
        raise FetchError("simulated")

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", boom)

    result = runner.invoke(app, ["fetch", "https://blocked"])

    assert result.exit_code == 1
    assert "simulated" in (result.stderr or "") + result.stdout


@pytest.mark.parametrize(
    ("exc", "error_type", "status"),
    [
        (GoneError("terminal HTTP 404: u", status=404), "GoneError", 404),
        (AuthRequired("terminal HTTP 401: u", status=401), "AuthRequired", 401),
        (LegalBlock("terminal HTTP 451: u", status=451), "LegalBlock", 451),
        (FetchError("retries exhausted"), "FetchError", None),
    ],
)
def test_fetch_json_emits_structured_error(
    monkeypatch: pytest.MonkeyPatch, exc: FetchError, error_type: str, status: int | None
) -> None:
    def boom(*_a: object, **_kw: object) -> Response:
        raise exc

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", boom)

    result = runner.invoke(app, ["fetch", "https://x.test", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["url"] == "https://x.test"
    assert payload["error_type"] == error_type
    assert payload["status"] == status
    assert payload["message"] == str(exc)
    assert "headers" not in payload
    assert "body_excerpt" not in payload


def test_fetch_json_error_omits_diagnostics_keys_when_absent() -> None:
    # No headers/body_excerpt supplied → the keys are absent, not null (back-compat with
    # every existing --json error consumer).
    payload = _error_payload("https://x.test", FetchError("plain"))
    assert "headers" not in payload
    assert "body_excerpt" not in payload


def test_fetch_json_error_includes_bounded_diagnostics_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exc = FetchError(
        "patchright fetch failed after 3 attempts (status=403): https://x.test",
        status=403,
        headers={"content-type": "text/html"},
        body_excerpt="<html>blocked</html>",
    )

    def boom(*_a: object, **_kw: object) -> Response:
        raise exc

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", boom)

    result = runner.invoke(app, ["fetch", "https://x.test", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["status"] == 403
    assert payload["headers"] == {"content-type": "text/html"}
    assert payload["body_excerpt"] == "<html>blocked</html>"


def test_bulk_emits_one_jsonline_per_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    urls = ["https://a.test", "https://b.test", "https://c.test"]
    listfile = tmp_path / "urls.txt"
    listfile.write_text("\n".join(urls) + "\n")

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **_kw: _ok(url=url, status=200))

    result = runner.invoke(app, ["bulk", str(listfile)])

    assert result.exit_code == 0
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 3
    payloads = [json.loads(line) for line in lines]
    assert {p["url"] for p in payloads} == set(urls)


def test_bulk_skips_comment_and_blank_lines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listfile = tmp_path / "targets.txt"
    listfile.write_text(
        "# a comment\n\nhttps://a.test\n  # indented comment\nhttps://b.test\n   \n"
    )

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", lambda url, **_kw: _ok(url=url, status=200))

    result = runner.invoke(app, ["bulk", str(listfile)])

    assert result.exit_code == 0
    emitted = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert {p["url"] for p in emitted} == {"https://a.test", "https://b.test"}


def test_bulk_continues_on_error_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    urls = ["https://a.test", "https://b.test", "https://c.test"]
    listfile = tmp_path / "urls.txt"
    listfile.write_text("\n".join(urls) + "\n")

    def fake(url: str, **_kw: object) -> Response:
        if url == "https://b.test":
            raise FetchError("middle url failed")
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)

    result = runner.invoke(app, ["bulk", str(listfile)])

    assert result.exit_code == 1
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 3
    by_url = {line["url"]: line for line in lines}
    assert by_url["https://b.test"]["error_type"] == "FetchError"
    assert by_url["https://b.test"]["status"] is None
    assert "error_type" not in by_url["https://a.test"]
    assert "error_type" not in by_url["https://c.test"]


def test_bulk_workers_runs_concurrently(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    urls = [f"https://h{i}.test" for i in range(8)]
    listfile = tmp_path / "urls.txt"
    listfile.write_text("\n".join(urls) + "\n")

    def slow(url: str, **_kw: object) -> Response:
        time.sleep(0.1)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", slow)

    start = time.monotonic()
    result = runner.invoke(app, ["bulk", str(listfile), "--workers", "8"])
    elapsed = time.monotonic() - start

    assert result.exit_code == 0
    assert elapsed < 0.5, f"expected concurrent under 0.5s, got {elapsed:.2f}s"


def test_version_prints_and_exits_0() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip()


def _sources() -> "DiscoveredSources":
    return DiscoveredSources(
        url="https://ex.com",
        sitemaps=("https://ex.com/sitemap.xml",),
        event_sitemaps=(),
        feeds=("https://ex.com/feed.xml",),
        llms_txt=(),
        json_ld_types=("Event",),
    )


def test_discover_registered_in_help() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "discover" in result.stdout


def test_discover_json_emits_full_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.discover", lambda _url: _sources())

    result = runner.invoke(app, ["discover", "https://ex.com", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload == {
        "url": "https://ex.com",
        "sitemaps": ["https://ex.com/sitemap.xml"],
        "event_sitemaps": [],
        "feeds": ["https://ex.com/feed.xml"],
        "llms_txt": [],
        "json_ld_types": ["Event"],
    }


def test_discover_text_output_lists_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.discover", lambda _url: _sources())

    result = runner.invoke(app, ["discover", "https://ex.com"])

    assert result.exit_code == 0
    # Exact first-line match (not a `url in stdout` substring check — that trips
    # CodeQL's incomplete-URL-sanitization heuristic on the URL literal).
    assert result.stdout.splitlines()[0] == "https://ex.com"
    assert "sitemaps (1)" in result.stdout
    assert "json_ld_types (1): Event" in result.stdout


def test_discover_literal_internal_seed_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    # #181 relaxed to escalation-only (owner decision, 2026-09-30): the seed
    # itself is never blocked, so a literal internal IP reaches discover() and
    # succeeds instead of exiting 2.
    monkeypatch.setattr("polyfetch_scrape.cli.discover", lambda _url: _sources())

    result = runner.invoke(app, ["discover", "http://127.0.0.1"])

    assert result.exit_code == 0


def test_discover_ssrf_on_derived_url_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    # discover() still raises ValueError when an external seed escalates to an
    # internal derived URL (a probed path or a redirect target); the CLI must
    # surface that as a bad parameter (exit 2), not crash.
    def _raise(_url: str) -> "DiscoveredSources":
        raise ValueError("SSRF guard: blocked internal address '169.254.169.254'")

    monkeypatch.setattr("polyfetch_scrape.cli.discover", _raise)

    result = runner.invoke(app, ["discover", "https://ex.com"])

    assert result.exit_code == 2
    assert "SSRF" in result.output


def test_fetch_json_missing_browser_emits_error_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """#312: `fetch --tier patchright --json` with no browser installed prints the JSON
    error object on stdout (not a traceback) and points to `polyfetch doctor --fix`."""
    pw = MagicMock(spec=pw_sync.Playwright)
    pw.chromium.launch.side_effect = pw_sync.Error(
        "BrowserType.launch: Executable doesn't exist at /x/chrome\n╔═ patchright install ═╗"
    )
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=pw)
    cm.__exit__ = MagicMock(return_value=False)
    monkeypatch.setattr(
        "polyfetch_scrape._backends.patchright_backend.sync_playwright", MagicMock(return_value=cm)
    )

    result = runner.invoke(app, ["fetch", "https://x.test", "--tier", "patchright", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error_type"] == "FetchError"
    assert "polyfetch doctor --fix" in payload["message"]


# --- --archive-fallback (#332) -------------------------------------------------------


_CAPTURE_URL = "https://web.archive.org/web/20261209174611/https://x.test/post"


def _archived() -> tuple[Response, Any]:
    from polyfetch_scrape.utils.archive import ArchiveCapture

    resp = Response(
        url="https://web.archive.org/web/20261209174611id_/https://x.test/post",
        status=200,
        headers={},
        body=b"<html>old</html>",
        content_type="text/html",
        backend="curl_cffi",
    )
    return resp, ArchiveCapture(url=_CAPTURE_URL, archived_at="2026-12-09T17:46:11+00:00")


def _blocked(*_a: object, **_kw: object) -> Response:
    raise FetchError("403 on every tier", status=403)


def test_archive_fallback_serves_the_capture_when_every_tier_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def _fetch_archived(url: str, **kw: Any) -> tuple[Response, Any]:
        calls.append((url, kw))
        return _archived()

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", _fetch_archived)

    result = runner.invoke(
        app, ["fetch", "https://x.test/post", "--archive-fallback", "--json", "--timeout", "9"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["url"] == "https://x.test/post"
    assert payload["status"] == 200
    assert payload["archive_url"] == _CAPTURE_URL
    assert payload["archived_at"] == "2026-12-09T17:46:11+00:00"
    assert calls == [("https://x.test/post", {"timeout": 9.0, "stream_to": None})]


def test_archive_fallback_text_mode_notes_the_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", lambda *a, **kw: _archived())

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--archive-fallback"])

    assert result.exit_code == 0
    assert "Wayback capture of 2026-12-09T17:46:11+00:00" in result.stderr


def test_without_the_flag_a_failure_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    archive = MagicMock()
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", archive)

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error_type"] == "FetchError"
    assert "archive_error" not in payload
    archive.assert_not_called()


@pytest.mark.parametrize("error", [GoneError, AuthRequired, LegalBlock])
def test_terminal_errors_never_fall_back(
    monkeypatch: pytest.MonkeyPatch, error: type[FetchError]
) -> None:
    def _terminal(*_a: object, **_kw: object) -> Response:
        raise error("terminal", status=410)

    archive = MagicMock()
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _terminal)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", archive)

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--archive-fallback", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.stdout)["error_type"] == error.__name__
    archive.assert_not_called()


def test_archive_failure_keeps_both_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from polyfetch_scrape.utils.archive import ArchiveUnavailable

    def _no_capture(*_a: object, **_kw: object) -> tuple[Response, Any]:
        raise ArchiveUnavailable("no capture of https://x.test/post")

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", _no_capture)

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--archive-fallback", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["error_type"] == "FetchError"
    assert payload["status"] == 403
    assert payload["archive_error"] == "no capture of https://x.test/post"


def test_archive_failure_text_mode_prints_both_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from polyfetch_scrape.utils.archive import ArchiveUnavailable

    def _no_capture(*_a: object, **_kw: object) -> tuple[Response, Any]:
        raise ArchiveUnavailable("no capture")

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", _no_capture)

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--archive-fallback"])

    assert result.exit_code == 1
    assert "FetchError: 403 on every tier" in result.stderr
    assert "archive fallback: no capture" in result.stderr


@pytest.mark.parametrize(
    ("url", "extra", "reason"),
    [
        ("https://x.test/doc?token=abc", [], "query"),
        ("http://127.0.0.1/", [], "internal"),
        ("https://x.test/post", ["--storage-state", "state.json"], "session"),
        ("https://x.test/post", ["--method", "POST"], "GET"),
        ("https://x.test/post", ["--data", "a=1"], "body"),
    ],
)
def test_a_refused_archive_fallback_is_a_usage_error_before_any_fetch(
    monkeypatch: pytest.MonkeyPatch, url: str, extra: list[str], reason: str
) -> None:
    fetch_mock = MagicMock()
    archive = MagicMock()
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fetch_mock)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", archive)

    result = runner.invoke(app, ["fetch", url, "--archive-fallback", *extra])

    assert result.exit_code == 2
    assert reason in result.output  # one word: the usage box wraps longer phrases
    fetch_mock.assert_not_called()
    archive.assert_not_called()


def test_archive_fallback_show_body_still_notes_the_capture_on_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", lambda *a, **kw: _archived())

    result = runner.invoke(
        app, ["fetch", "https://x.test/post", "--archive-fallback", "--json", "--show-body"]
    )

    assert result.exit_code == 0
    assert result.stdout == "<html>old</html>"
    assert "Wayback capture of 2026-12-09T17:46:11+00:00" in result.stderr


def test_archive_fallback_saves_the_capture_to_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "page.html"
    seen: dict[str, Any] = {}

    def _fetch_archived(url: str, **kw: Any) -> tuple[Response, Any]:
        seen.update(kw)
        resp, capture = _archived()
        kw["stream_to"].write_bytes(resp.body)
        saved = dataclasses.replace(
            resp, body=b"", saved_to=kw["stream_to"], saved_size=16, saved_sha256="ab"
        )
        return saved, capture

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", _blocked)
    monkeypatch.setattr("polyfetch_scrape.cli.fetch_archived", _fetch_archived)

    result = runner.invoke(
        app, ["fetch", "https://x.test/post", "--archive-fallback", "--json", "-o", str(out)]
    )

    assert result.exit_code == 0
    assert seen["stream_to"] == out
    payload = json.loads(result.stdout)
    assert payload["saved_to"] == str(out)
    assert payload["archived_at"] == "2026-12-09T17:46:11+00:00"


# --------------------------------------------------------------------------- #
# takeover (#59): a person passes the check in a headed window; the state is saved
# --------------------------------------------------------------------------- #


class _FakeTakeoverSession:
    def __init__(self, *, wait_error: Exception | None = None, save_error: Exception | None = None):
        self.wait_error = wait_error
        self.save_error = save_error
        self.calls: list[tuple[str, str]] = []

    def __enter__(self) -> "_FakeTakeoverSession":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def wait_for_function(self, expression: str) -> None:
        self.calls.append(("wait", expression))
        if self.wait_error is not None:
            raise self.wait_error

    def save_storage_state(self, path: Any) -> None:
        self.calls.append(("save", str(path)))
        if self.save_error is not None:
            raise self.save_error


def _patch_takeover(
    monkeypatch: pytest.MonkeyPatch, session: _FakeTakeoverSession
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def _fake(url: str, **kwargs: Any) -> _FakeTakeoverSession:
        seen["url"] = url
        seen["kwargs"] = kwargs
        return session

    monkeypatch.setattr("polyfetch_scrape.cli.render_session", _fake)
    return seen


def test_takeover_enter_saves_state_headed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    session = _FakeTakeoverSession()
    seen = _patch_takeover(monkeypatch, session)
    state = tmp_path / "state.json"

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--save-state", str(state)], "\n"
    )

    assert result.exit_code == 0
    assert seen["kwargs"]["headless"] is False
    assert seen["kwargs"]["timeout"] == 300
    assert session.calls == [("save", str(state))]
    assert "saved" in result.output


def test_takeover_wait_for_function_reads_no_stdin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeTakeoverSession()
    _patch_takeover(monkeypatch, session)
    state = tmp_path / "state.json"

    result = runner.invoke(
        app,
        ["takeover", "https://example.com", "--save-state", str(state), "--wait-for-function", "1"],
    )  # no input: a stdin read would hit EOF and abort

    assert result.exit_code == 0
    assert session.calls == [("wait", "1"), ("save", str(state))]


def test_takeover_wait_timeout_exits_1_without_saving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeTakeoverSession(wait_error=pw_sync.TimeoutError("Timeout 300000ms exceeded"))
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app,
        [
            "takeover",
            "https://example.com",
            "--save-state",
            str(tmp_path / "s.json"),
            "--wait-for-function",
            "1",
        ],
    )

    assert result.exit_code == 1
    assert ("save", str(tmp_path / "s.json")) not in session.calls


def test_takeover_eof_exits_nonzero_without_saving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeTakeoverSession()
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--save-state", str(tmp_path / "s.json")], ""
    )

    assert result.exit_code != 0
    assert session.calls == []


def test_takeover_fetch_error_on_enter_exits_1_with_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Failing:
        def __enter__(self) -> None:
            raise FetchError("headed launch needs a display")

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr("polyfetch_scrape.cli.render_session", lambda url, **kw: _Failing())

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--save-state", str(tmp_path / "s.json")], "\n"
    )

    assert result.exit_code == 1
    assert "display" in result.output


def test_takeover_closed_browser_on_save_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeTakeoverSession(save_error=pw_sync.Error("Target closed"))
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--save-state", str(tmp_path / "s.json")], "\n"
    )

    assert result.exit_code == 1
    assert "saved storage state" not in result.output


def test_takeover_unwritable_state_path_exits_1_without_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeTakeoverSession(save_error=PermissionError("denied"))
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--save-state", str(tmp_path / "s.json")], "\n"
    )

    assert result.exit_code == 1
    assert "denied" in result.output
    assert "saved storage state" not in result.output


def test_takeover_profile_keeps_the_session_in_the_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#292: --profile hands render_session a profile dir; no state file is written."""
    session = _FakeTakeoverSession()
    seen = _patch_takeover(monkeypatch, session)
    profile = tmp_path / "profile"

    result = runner.invoke(
        app, ["takeover", "https://example.com", "--profile", str(profile)], "\n"
    )

    assert result.exit_code == 0
    assert seen["kwargs"]["user_data_dir"] == profile
    assert seen["kwargs"]["headless"] is False
    assert session.calls == []
    assert str(profile) in result.output


@pytest.mark.parametrize(
    "extra", [[], ["--save-state", "s.json", "--profile", "p"], ["--profile", ""]]
)
def test_takeover_needs_exactly_one_of_save_state_and_profile(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    seen = _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["takeover", "https://example.com", *extra], "\n")

    assert result.exit_code == 2
    assert "profile" in result.output  # Rich styles "--profile" itself in CI
    assert seen == {}


# --- --proxy / POLYFETCH_PROXY (#228) -------------------------------------------------


def _capture_fetch(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    captured: dict[str, object] = {}

    def fake(url: str, **kwargs: object) -> Response:
        captured.update(kwargs)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    return captured


def test_fetch_proxy_flag_reaches_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--proxy", "http://p.test:8080"])

    assert result.exit_code == 0, result.output
    assert captured["proxy"] == "http://p.test:8080"


def test_fetch_proxy_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POLYFETCH_PROXY", "http://u:pw@p.test:8080")
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 0, result.output
    assert captured["proxy"] == "http://u:pw@p.test:8080"


def test_fetch_without_proxy_passes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 0, result.output
    assert captured["proxy"] is None


def test_fetch_refuses_proxy_with_archive_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive request would go direct, around the proxy; refuse before any fetch."""
    monkeypatch.setenv("POLYFETCH_PROXY", "http://u:s3cret@p.test:8080")
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test/post", "--archive-fallback"])

    assert result.exit_code == 2
    assert "POLYFETCH_PROXY" in result.output  # Rich styles "--proxy" itself in CI
    assert "s3cret" not in result.output
    assert captured == {}


# --- --read-only / --block-internal (#311) ---------------------------------------------


def test_fetch_safety_flags_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 0, result.output
    render = captured["render"]
    assert render.read_only is False  # type: ignore[attr-defined]
    assert render.block_internal is False  # type: ignore[attr-defined]


def test_fetch_safety_flags_build_render_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--read-only", "--block-internal"])

    assert result.exit_code == 0, result.output
    render = captured["render"]
    assert render.read_only is True  # type: ignore[attr-defined]
    assert render.block_internal is True  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "browser_arg",
    ["--browser-arg=--proxy-server=http://p.test:8080", "--browser-arg=--no-proxy-server"],
)
def test_fetch_block_internal_with_a_proxy_browser_arg_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, browser_arg: str
) -> None:
    """RenderOptions refuses the pair; the CLI shows it as a usage error, not a traceback."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--block-internal", browser_arg])

    assert result.exit_code == 2, result.output
    assert "block_internal" in result.output
    assert captured == {}


def test_fetch_block_internal_with_proxy_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The browser already goes through the guard's own proxy; refuse before any fetch."""
    monkeypatch.setenv("POLYFETCH_PROXY", "http://u:s3cret@p.test:8080")
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--block-internal"])

    assert result.exit_code == 2, result.output
    assert "POLYFETCH_PROXY" in result.output  # Rich styles "--proxy" itself in CI
    assert "s3cret" not in result.output
    assert captured == {}


@pytest.mark.parametrize(
    "extra",
    [["--method", "POST"], ["--method", "delete"], ["--data", "a=1"], ["--json-body", "{}"]],
)
def test_fetch_read_only_with_a_write_request_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    """The httpx tier would send the write itself; --read-only refuses it up front."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--read-only", *extra])

    assert result.exit_code == 2, result.output
    assert "GET" in result.output
    assert captured == {}


@pytest.mark.parametrize("method", ["GET", "head"])
def test_fetch_read_only_allows_get_and_head(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--read-only", "--method", method])

    assert result.exit_code == 0, result.output
    assert captured["render"].read_only is True  # type: ignore[attr-defined]


@pytest.mark.parametrize("flag", ["--read-only", "--block-internal"])
@pytest.mark.parametrize("tier_args", [["--tier", "httpx"], ["--max-tier", "curl_cffi"]])
def test_fetch_guard_flag_without_the_browser_tier_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, flag: str, tier_args: list[str]
) -> None:
    """Like --browser-arg: a guard that can never run is refused, not ignored."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", flag, *tier_args])

    assert result.exit_code == 2, result.output
    assert "patchright" in result.output
    assert captured == {}


def test_fetch_guard_flag_with_the_browser_tier_pinned_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--read-only", "--block-internal", "--tier", "patchright"]
    )

    assert result.exit_code == 0, result.output
    assert captured["render"].block_internal is True  # type: ignore[attr-defined]


def test_fetch_block_internal_with_a_webrtc_browser_arg_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--block-internal",
            "--browser-arg=--force-webrtc-ip-handling-policy=default",
        ],
    )

    assert result.exit_code == 2, result.output
    assert captured == {}


def test_fetch_block_internal_with_the_proxy_flag_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--block-internal", "--proxy", "http://u:s3cret@p.test:80"]
    )

    assert result.exit_code == 2, result.output
    assert "s3cret" not in result.output
    assert captured == {}


def test_fetch_read_only_head_with_a_body_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--read-only", "--method", "HEAD", "--data", "x"]
    )

    assert result.exit_code == 2, result.output
    assert captured == {}


def test_fetch_refused_guard_combination_creates_no_output_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The render options are checked before any output directory is created."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)
    video_dir = tmp_path / "videos"

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--block-internal",
            "--browser-arg=--proxy-server=http://p.test:8080",
            "--video-out",
            str(video_dir),
        ],
    )

    assert result.exit_code == 2, result.output
    assert not video_dir.exists()
    assert captured == {}


# --------------------------------------------------------------------------- #
# fetch --manual (#59): a block on the last tier opens the takeover window, then one retry
# --------------------------------------------------------------------------- #


def _blocked_then_ok(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """fetch() ends on a block the first time and succeeds on the retry."""
    calls: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> Response:
        calls.append(kwargs)
        if len(calls) == 1:
            raise FingerprintBlock(f"patchright fetch failed (status=403): {url}", status=403)
        return _ok(url=url)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    return calls


def test_fetch_manual_takeover_then_headed_patchright_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession()
    seen = _patch_takeover(monkeypatch, session)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual", "--json"], "\n")

    assert result.exit_code == 0, result.output
    assert seen["url"] == "https://x.test"
    assert seen["kwargs"]["headless"] is False
    assert len(calls) == 2
    retry = calls[1]
    assert retry["tier"] == "patchright"
    assert retry["min_tier"] is None
    assert retry["max_tier"] is None
    assert retry["render"].headless is False
    assert [kind for kind, _ in session.calls] == ["save"]
    assert str(retry["render"].storage_state) == session.calls[0][1]
    # The prompt and the notice go to stderr: stdout stays one JSON document.
    assert json.loads(result.stdout)["status"] == 200
    assert "press Enter" in result.stderr


def test_fetch_manual_state_file_is_gone_after_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The saved state is a credential: it lives in a temp dir removed after the retry."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession()
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "\n")

    assert result.exit_code == 0, result.output
    assert not Path(session.calls[0][1]).parent.exists()


def test_fetch_block_without_manual_opens_no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _blocked_then_ok(monkeypatch)
    seen = _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["fetch", "https://x.test"])

    assert result.exit_code == 1
    assert "FingerprintBlock" in result.output
    assert seen == {}
    assert len(calls) == 1


@pytest.mark.parametrize(
    "error",
    [
        GoneError("gone", status=404),
        AuthRequired("auth", status=401),
        LegalBlock("legal", status=451),
        FetchError("redirect blocked by the SSRF guard: x"),
    ],
)
def test_fetch_manual_opens_no_window_unless_blocked(
    monkeypatch: pytest.MonkeyPatch, error: FetchError
) -> None:
    """Only a block on the last tier hands over; a 404/401/451 or any other error exits 1."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> Response:
        calls.append(kwargs)
        raise error

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    seen = _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "\n")

    assert result.exit_code == 1
    assert seen == {}
    assert len(calls) == 1


def test_fetch_manual_window_uses_the_request_emulation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The window shows the page as the retry will: same identity, start state and guard."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    _blocked_then_ok(monkeypatch)
    seen = _patch_takeover(monkeypatch, _FakeTakeoverSession())
    start_state = tmp_path / "start.json"
    start_state.write_text('{"cookies": [], "origins": []}')

    result = runner.invoke(
        app,
        [
            "fetch",
            "https://x.test",
            "--manual",
            "--user-agent",
            "UA/1",
            "--locale",
            "de-DE",
            "--color-scheme",
            "dark",
            "--viewport",
            "800x600",
            "--device-json",
            '{"viewport": {"width": 390, "height": 844}}',
            "--storage-state",
            str(start_state),
            "--block-internal",
            "--timeout",
            "45",
        ],
        "\n",
    )

    assert result.exit_code == 0, result.output
    kwargs = seen["kwargs"]
    assert kwargs["user_agent"] == "UA/1"
    assert kwargs["locale"] == "de-DE"
    assert kwargs["color_scheme"] == "dark"
    assert kwargs["viewport"] == (800, 600)
    assert kwargs["device"] == {"viewport": {"width": 390, "height": 844}}
    assert kwargs["storage_state"] == start_state
    assert kwargs["block_internal"] is True
    assert kwargs["timeout"] == 45


def test_fetch_manual_wait_for_function_reads_no_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession()
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--manual", "--wait-for-function", "window.ok"]
    )  # no input: a stdin read would hit EOF and abort

    assert result.exit_code == 0, result.output
    assert [kind for kind, _ in session.calls] == ["wait", "save"]
    assert session.calls[0] == ("wait", "window.ok")
    assert calls[1]["render"].wait_for_function == "window.ok"


def test_fetch_manual_eof_at_the_prompt_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession()
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "")

    assert result.exit_code != 0
    assert session.calls == []
    assert len(calls) == 1


def test_fetch_manual_window_fetch_error_exits_1_in_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """No display: the launch's FetchError is reported like any fetch error, no retry."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)

    def no_display(url: str, **kwargs: Any) -> _FakeTakeoverSession:
        raise FetchError("patchright: a headed launch needs a display, and none is available")

    monkeypatch.setattr("polyfetch_scrape.cli.render_session", no_display)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual", "--json"], "\n")

    assert result.exit_code == 1
    assert "needs a display" in json.loads(result.stdout)["message"]
    assert len(calls) == 1


def test_fetch_manual_closed_window_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession(save_error=pw_sync.Error("Target page has been closed"))
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "\n")

    assert result.exit_code == 1
    assert "manual takeover failed" in result.output
    assert "Target page has been closed" in result.output
    assert len(calls) == 1


def test_fetch_manual_window_wait_timeout_keeps_the_json_error_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A window that times out or closes still answers --json with the error payload."""
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    session = _FakeTakeoverSession(wait_error=pw_sync.TimeoutError("Timeout 30000ms exceeded."))
    _patch_takeover(monkeypatch, session)

    result = runner.invoke(
        app, ["fetch", "https://x.test", "--manual", "--json", "--wait-for-function", "ok"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["message"].startswith("manual takeover failed: Timeout 30000ms exceeded.")
    assert len(calls) == 1


def test_fetch_manual_retry_keeps_block_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls = _blocked_then_ok(monkeypatch)
    _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual", "--block-internal"], "\n")

    assert result.exit_code == 0, result.output
    assert calls[1]["render"].block_internal is True


def test_fetch_manual_failed_retry_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    calls: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> Response:
        calls.append(kwargs)
        raise FingerprintBlock(f"blocked try {len(calls)}: {url}", status=403)

    monkeypatch.setattr("polyfetch_scrape.cli.fetch", fake)
    _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "\n")

    assert result.exit_code == 1
    assert "blocked try 2" in result.output
    assert len(calls) == 2  # one retry, never a loop


@pytest.mark.parametrize(
    "extra",
    [
        ["--archive-fallback"],
        ["--tier", "httpx"],
        ["--max-tier", "curl_cffi"],
        ["--method", "POST"],
        ["--method", "HEAD"],
        ["--data", "x"],
        ["--read-only"],
        ["--proxy", "http://p.test:8080"],
        ["--browser-arg=--lang=de"],
    ],
)
def test_fetch_manual_refused_combinations(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)
    seen = _patch_takeover(monkeypatch, _FakeTakeoverSession())

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual", *extra], "\n")

    assert result.exit_code == 2, result.output
    assert "manual" in result.output  # Rich styles "--manual" itself in CI
    assert captured == {}
    assert seen == {}


def test_fetch_manual_refused_with_proxy_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POLYFETCH_PROXY", "http://u:s3cret@p.test:8080")
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual"], "\n")

    assert result.exit_code == 2, result.output
    assert "s3cret" not in result.output
    assert captured == {}


def test_fetch_manual_accepts_tier_patchright(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POLYFETCH_PROXY", raising=False)
    captured = _capture_fetch(monkeypatch)

    result = runner.invoke(app, ["fetch", "https://x.test", "--manual", "--tier", "patchright"])

    assert result.exit_code == 0, result.output
    assert captured["tier"] == "patchright"
