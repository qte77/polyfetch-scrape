"""Pure tests for the automation-fingerprint classifier (#179)."""

from typing import Any

import pytest

from polyfetch_scrape._backends._fingerprint import _FINGERPRINT_JS, fingerprint_tells

_CLEAN: dict[str, Any] = {
    "webgl_vendor": "NVIDIA Corporation",
    "webgl_renderer": "NVIDIA GeForce RTX 3060/PCIe/SSE2",
    "webdriver": False,
    "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0.0.0 Safari/537.36",
    "plugins": 5,
    "mime_types": 2,
    "languages": ["en-US", "en"],
    "outer_width": 1280,
    "outer_height": 720,
}


def _with(**overrides: Any) -> dict[str, Any]:
    return {**_CLEAN, **overrides}


def test_clean_signals_have_no_tells() -> None:
    assert fingerprint_tells(_CLEAN) == []


@pytest.mark.parametrize(
    "renderer",
    [
        "Google SwiftShader",
        "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)",
        "llvmpipe (LLVM 15.0.7, 256 bits)",
    ],
)
def test_software_renderer_is_tagged(renderer: str) -> None:
    assert "software_webgl" in fingerprint_tells(_with(webgl_renderer=renderer))


def test_real_gpu_is_not_software() -> None:
    assert "software_webgl" not in fingerprint_tells(_CLEAN)


def test_webgl_unavailable() -> None:
    tells = fingerprint_tells(_with(webgl_vendor=None, webgl_renderer=None))
    assert "webgl_unavailable" in tells
    assert "software_webgl" not in tells


@pytest.mark.parametrize(("value", "tagged"), [(True, True), (False, False), (None, False)])
def test_webdriver(value: object, tagged: bool) -> None:
    assert ("webdriver_true" in fingerprint_tells(_with(webdriver=value))) is tagged


def test_headless_user_agent() -> None:
    assert "headless_ua" in fingerprint_tells(_with(user_agent="Mozilla/5.0 HeadlessChrome/130"))


def test_no_plugins() -> None:
    assert "no_plugins" in fingerprint_tells(_with(plugins=0, mime_types=0))


def test_no_languages() -> None:
    assert "no_languages" in fingerprint_tells(_with(languages=[]))


def test_zero_outer_size() -> None:
    assert "zero_outer_size" in fingerprint_tells(_with(outer_width=0, outer_height=0))


def test_missing_keys_do_not_crash_or_tag() -> None:
    assert fingerprint_tells({}) == []


def test_every_classifier_key_is_collected_by_the_js() -> None:
    for key in _CLEAN:
        assert key in _FINGERPRINT_JS
