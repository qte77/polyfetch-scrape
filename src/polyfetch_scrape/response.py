from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass(frozen=True, slots=True)
class Response:
    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    content_type: str | None
    backend: Literal["httpx", "curl_cffi", "patchright"]
    # The URL to store in place of the requested one, so callers can update stored URLs: the
    # end of the unbroken 301/308 run from the first followed hop, or an unfollowed 301/308's
    # Location (#354); None when the first redirect was temporary (302/303/307) or there was none.
    permanent_redirect_to: str | None = None
    # PNG bytes when a screenshot was requested on the patchright tier; else None.
    screenshot: bytes | None = None
    # Path to the recorded .webm when record_video_dir was set (browser tier); else None.
    video_path: Path | None = None
    # Path to the recorded HAR 1.2 file when record_har_path was set (browser tier); else None.
    # SECURITY: a HAR records every request/response header, including Cookie/Authorization —
    # treat it as a credentials-bearing artifact once an authenticated session is in play.
    har_path: Path | None = None
    # The User-Agent actually sent, when the backend can determine it cheaply: the merged
    # outgoing headers on httpx/curl_cffi, the context's user_agent on patchright. None when
    # not knowable without extra cost (e.g. curl_cffi's native impersonation profile picks
    # one internally and doesn't expose it in Python) — see #198 / USING.md.
    request_user_agent: str | None = None
    # Browser-tier diagnostics — opt-in via RenderOptions.capture_*; empty on the httpx/curl tiers.
    # NOTE: reflects only THIS process's network — a failure a real user hits (CORS / extension /
    # proxy) can read clean here. Force a known failure to trust it (AGENT_LEARNINGS.md,
    # "Headless console/network capture only reflects the runner's own network").
    console_errors: list[str] = field(default_factory=list[str])
    network_failures: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    # Bounded per-request log (incl. nested SSE message frames) when
    # RenderOptions.capture_network is set (browser tier, via a separate CDP Network-domain
    # session — never Runtime/Console/Page); empty on the httpx/curl tiers and when not
    # requested. network_log_truncated is True once the 1000-request or 1000-SSE-message cap
    # is hit. Never carries request/response bodies or header values — see
    # RenderOptions.capture_network's docstring for the full caveat.
    network_log: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    network_log_truncated: bool = False
    # Named PNGs from RenderOptions.screenshots (patchright tier); empty otherwise.
    screenshots: dict[str, bytes] = field(default_factory=dict[str, bytes])
    # The absolute Location target of an unfollowed redirect (301/302/303/307/308; a Location
    # on a 300 or 304 is not one); None otherwise (#260). fetch() follows a GET/HEAD by
    # default (#354), so this is set with follow_redirects=False, on a body request, or on a
    # non-http(s) Location.
    redirect_to: str | None = None
    # fetch(stream_to=Path) (#261): the body went to this file instead of memory, so ``body``
    # is b"". Set only after a complete, non-empty 2xx was moved onto the path; None otherwise.
    saved_to: Path | None = None
    saved_size: int | None = None
    # Hex SHA-256 of the saved bytes, computed while streaming (the integrity check #261 asks
    # for, without reading an installer-sized file back); None when nothing was saved.
    saved_sha256: str | None = None
