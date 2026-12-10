"""Read-only report of the automation-fingerprint signals a live page can see (#179).

Diagnostic only: it reports what this environment looks like to a fingerprint-based
detector so a caller can understand a block and pick a legitimate route -- reuse a real
authenticated session (#178), a headed run, or real hardware. It never changes, spoofs or
forges a signal; that is an explicit non-goal.

One ``page.evaluate`` in Patchright's default isolated world (the DOM is shared, and the
native getters read below -- ``navigator.*``, ``outerWidth`` -- are not page-script globals).
No navigation, no CDP, no network.
"""

import re
from collections.abc import Callable, Mapping
from typing import Any

# One function, one evaluate. Every probe is wrapped so a failure yields null, not a throw.
_FINGERPRINT_JS = """() => {
  const probe = (f) => { try { return f(); } catch (e) { return null; } };
  const gl = probe(() => {
    const c = document.createElement('canvas');
    const g = c.getContext('webgl') || c.getContext('experimental-webgl');
    if (!g) return null;
    const ext = g.getExtension('WEBGL_debug_renderer_info');
    if (!ext) return null;
    return {
      vendor: g.getParameter(ext.UNMASKED_VENDOR_WEBGL),
      renderer: g.getParameter(ext.UNMASKED_RENDERER_WEBGL),
    };
  });
  return {
    webgl_vendor: gl ? gl.vendor : null,
    webgl_renderer: gl ? gl.renderer : null,
    webdriver: probe(() => navigator.webdriver),
    user_agent: probe(() => navigator.userAgent),
    plugins: probe(() => navigator.plugins.length),
    mime_types: probe(() => navigator.mimeTypes.length),
    languages: probe(() => Array.from(navigator.languages)),
    outer_width: probe(() => outerWidth),
    outer_height: probe(() => outerHeight),
  };
}"""

_SOFTWARE_GL = re.compile(r"swiftshader|llvmpipe|software", re.IGNORECASE)

# (signal key, predicate on its value, tag). A row applies only when the key is present;
# several rows may share a tag (reported once). ``webgl_unavailable`` also covers a WebGL
# context that exists but lacks the ``WEBGL_debug_renderer_info`` extension (renderer null).
_TELLS: tuple[tuple[str, Callable[[Any], bool], str], ...] = (
    ("webgl_renderer", lambda v: v is None, "webgl_unavailable"),
    (
        "webgl_renderer",
        lambda v: isinstance(v, str) and bool(_SOFTWARE_GL.search(v)),
        "software_webgl",
    ),
    ("webdriver", lambda v: v is True, "webdriver_true"),
    ("user_agent", lambda v: isinstance(v, str) and "HeadlessChrome" in v, "headless_ua"),
    ("plugins", lambda v: v == 0, "no_plugins"),
    ("languages", lambda v: isinstance(v, list) and not v, "no_languages"),
    ("outer_width", lambda v: v == 0, "zero_outer_size"),
    ("outer_height", lambda v: v == 0, "zero_outer_size"),
)


def fingerprint_tells(signals: Mapping[str, object]) -> list[str]:
    """Stable snake_case tags for the automation tells present in ``signals``."""
    tags: list[str] = []
    for key, predicate, tag in _TELLS:
        if key in signals and predicate(signals[key]) and tag not in tags:
            tags.append(tag)
    return tags


def fingerprint_report(page: Any) -> dict[str, object]:
    """``{"signals": {...}, "tells": [...]}`` for ``page``; one isolated-world evaluate."""
    signals: dict[str, object] = page.evaluate(_FINGERPRINT_JS)
    return {"signals": signals, "tells": fingerprint_tells(signals)}
