<!-- markdownlint-disable MD033 -->
# Public API reference

The complete public surface of `polyfetch_scrape`. Everything under `_backends/` is private; only the names below are importable from the package root (`from polyfetch_scrape import fetch, Response, RenderOptions, RenderAction, RetryPolicy, FetchError, ...`).

## `fetch`

```python
fetch(url, *, method="GET", headers=None, timeout=30.0, retry=None,
      browser="chrome", wait_for_selector=None, tier=None,
      min_tier=None, max_tier=None, etag=None, last_modified=None,
      json=None, content=None, throttle=None, render=None,
      pinned_ip=None, pinned_host=None, stream_to=None,
      follow_redirects=True, max_redirects=10,
      max_bytes=100 * 1024 * 1024, proxy=None) -> Response
      # tier pins one backend: "httpx"|"curl_cffi"|"patchright" (≡ min_tier==max_tier)
      # min_tier / max_tier → bound the fallback range: max_tier="curl_cffi" caps escalation
      #   (never launches the browser); min_tier="patchright" forces the JS tier
      # etag / last_modified → If-None-Match / If-Modified-Since (conditional GET)
      # json=<obj> / content=<bytes> → POST/PUT request body (mutually exclusive)
      # throttle=Throttle(min_interval=…) → proactive per-host spacing (share one across calls)
      # render=RenderOptions(...) → patchright-tier wait/screenshot controls
      # pinned_ip / pinned_host → connect to pinned_ip, keep SNI/Host/Response.url on
      #   pinned_host (httpx/curl_cffi only; both-or-neither; #240)
      # stream_to=Path → write a 2xx body to that file instead of memory (streamed on
      #   httpx/curl_cffi, #261; the rendered page after the render on patchright, #313)
      # follow_redirects / max_redirects → follow a GET/HEAD's redirects on httpx/curl_cffi,
      #   up to max_redirects hops (one more raises FetchError; #354)
      # max_bytes → largest decoded body held in memory; past it FetchError is
      #   raised (0 = no cap; stream_to is never capped; #395)
      # proxy="http://[user:password@]host[:port]" → send every tier through one
      #   forward proxy (#228)
```

A single call runs the three-tier fallback chain (or the pinned `tier`) and returns a typed `Response` regardless of which backend succeeded.

**`timeout` (seconds, default `30.0`) bounds each request.** Every retry and every redirect hop gets its own `timeout`.

- **httpx and curl_cffi:** it bounds the whole attempt: connect, headers and body, saved to `stream_to` or not (#394; before, httpx applied it to each read, so a body sent a byte at a time ran far past it). curl_cffi sets libcurl's whole-transfer timeout (`CURLOPT_TIMEOUT_MS`), which also ends a stall. httpx checks the deadline as each body chunk arrives, so two cases can run longer there: a stall at the deadline ends at httpx's per-read limit (at worst about twice `timeout`), and headers sent very slowly are bounded per read only.
- **patchright:** it bounds each browser step: the navigation, each action and each wait gets its own `timeout`, so a whole render can take longer.
- **`timeout=0`** means no limit on every tier (curl_cffi's 1 s low-speed abort still applies). A negative, NaN or infinite `timeout` is rejected up front with a `FetchError` before any tier runs, by `fetch()` and `render_session()` alike; the CLI's `--timeout` on `fetch`, `bulk` and `takeover` takes only 0 or more (#412, #424).

Size `timeout` to the whole download: the default `30.0` ends a large file on httpx and curl_cffi, streamed or not.

**Request bodies (`json` / `content`) use the httpx and curl_cffi tiers only.** The patchright tier is GET-only and cannot replay a body, so a body request that would otherwise escalate to patchright — or one pinned to `tier="patchright"` — raises `FetchError` instead of silently dropping the body. Passing both `json` and `content` also raises `FetchError`. POST is not idempotent, but body requests are still retried on the same connection/timeout + `retry_on_status` conditions as any other request.

**Redirects are followed by default on the httpx and curl_cffi tiers** (#354, since 0.14.0; before, neither tier followed). Only a body-less `GET`/`HEAD` without a pin is followed, and only to an `http`/`https` `Location`; anything else comes back as the 3xx, with `redirect_to` set to the absolute `Location`, as does every redirect with `follow_redirects=False`. The redirect statuses are 301, 302, 303, 307 and 308; a `Location` on a 300 or 304 is not a redirect and leaves `redirect_to` unset. Each hop:

- counts toward `max_redirects` (default `10`; `0` or more): one hop past it raises `FetchError` (`too many redirects`), never a truncated result;
- goes through `utils._ssrf.check_ssrf` before it is fetched, under the escalation-only model (an internal seed may reach internal hops; an external seed redirected to an internal address raises `FetchError`). The hop is checked but not pinned, so a name that resolves differently at connect time is not covered; `guarded_fetch` pins each hop for that. Whether the seed counts as internal is itself a DNS lookup (made at the first redirect), so the same gap applies to it: a seed name that rebinds to an internal address there lifts the check for the whole chain;
- drops `Authorization`, `Proxy-Authorization`, `Cookie` and a caller-set `Host` once it changes scheme, host or port; any other header, an API-key header included, is still sent. No cookie jar carries a `Set-Cookie` from one hop to the next;
- is retried and escalated like a single request: a `FingerprintBlock` on any hop moves to the next tier, which starts again from `url`.

The patchright tier follows as a browser does, as before. `Response.url` is where the chain ended; `permanent_redirect_to` is the end of the unbroken 301/308 run from the first hop (`None` when the first hop is temporary).

A `Location` that can't be parsed (a broken IPv6 host, a port out of range) raises `FetchError` when it would be followed, never a parser's own exception. Unfollowed, the tiers differ. curl_cffi returns the 3xx, with `redirect_to` left as sent when it can't be resolved. httpx reads the `Location` even when not following, so one it can't parse (a broken IPv6 host, `javascript:alert(1)`) raises `FetchError` on that tier.

**A body read into memory is capped at `max_bytes`** (#395, since 0.14.0): default 100 MiB (`104857600`), `0` turns the cap off, a negative value raises `FetchError`. The cap counts the decoded body, after gzip/deflate/brotli, so a small compressed response that expands past it is stopped too. The body is read in chunks and the read stops at the first chunk past the cap; the fetch then raises `FetchError` (`passed max_bytes=…`), which is neither retried nor escalated, since every attempt would get the same body. That is on the httpx and curl_cffi tiers. The patchright tier has no body stream, so there the rendered page is checked once the render is done: the browser has already loaded it, and the cap only bounds what `fetch()` returns. `stream_to` is never capped, since it writes to disk; use it for a download bigger than the cap. Error and retry bodies are read only up to the 2 KB `body_excerpt`, whatever the cap.

**`proxy` sends every tier through one forward proxy** ([#228](https://github.com/qte77/polyfetch-scrape/issues/228)). Only `http://[user:password@]host[:port]` is accepted (default port 80); an `https://` target still goes end to end through a `CONNECT` tunnel. The URL is parsed once and the credentials are passed to each library in their own fields, never inside a URL, and no error message repeats the proxy URL. With `proxy` set, `HTTP(S)_PROXY` and `NO_PROXY` are ignored. Redirect hops still pass the SSRF check before they are fetched, and that check resolves names with your local DNS, not through the proxy. So the proxy changes the exit IP but does not hide which names you look up, and a hop the local resolver maps to an internal address is refused. It is a passthrough only: no rotation, no pools. Refused with a `FetchError` before any request:

- an `https://`, `socks5://` or otherwise malformed proxy URL (for a SOCKS5 or TLS proxy, put a local converter in front, see [USING.md](../USING.md#bot-checks-and-challenges); native support is [#490](https://github.com/qte77/polyfetch-scrape/issues/490));
- `pinned_ip`/`pinned_host`: the proxy would resolve the name and defeat the pin;
- `RenderOptions(block_internal=True)`: the browser already goes through its own pinning proxy. Pass `block_internal=False` to use your proxy without that guard;
- a proxy flag in `RenderOptions.browser_args` (`--proxy-server`, `--proxy-pac-url`, `--no-proxy-server`): pass the proxy once;
- `--force-webrtc-ip-handling-policy` in `RenderOptions.browser_args`: `proxy` sets its own (below).

Both refusals also catch the single-dash spelling (`-proxy-server`), which Chromium accepted when checked on one build ([#452](https://github.com/qte77/polyfetch-scrape/issues/452)).

On the patchright tier, Chromium sent the credentials only after the proxy answered `407`. `--proxy-bypass-list=*` in `browser_args` is not refused: it did not route an `http://` target around the proxy. Both were e2e-tested on one Chromium build; other bypass rules and `https://` targets were not. The proxy carries TCP only, so Chromium is launched with `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`: a page's WebRTC STUN request no longer goes out over UDP from your real address ([#451](https://github.com/qte77/polyfetch-scrape/issues/451), e2e-tested on one Chromium build with a `stun:` server). WebRTC then gathers no UDP candidates, which a page can notice; WebRTC over TCP through the proxy (TURN over TCP) was not tested.

`render_session()` takes no proxy.

Without `proxy`, Chromium on Linux still sends the page through a proxy set in the environment (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` or `SOCKS_SERVER`, in either case). So when one is set, `fetch()` and `render_session()` launch Chromium with the same WebRTC flag ([#457](https://github.com/qte77/polyfetch-scrape/issues/457); e2e-tested on one Chromium build with `HTTP_PROXY`; `SOCKS_SERVER` drew a SOCKS5 handshake on that build, the WebRTC run was not repeated for it). The flag stays on even when the page goes direct, because `NO_PROXY` covers its host or `browser_args` has `--no-proxy-server` or `--proxy-server`; WebRTC then gathers no UDP candidates there either. Without `proxy` or `block_internal`, a `--force-webrtc-ip-handling-policy` flag in `browser_args` is allowed, and it is kept in place of the added one: that is the way out for a WebRTC page you want reachable.

**`pinned_ip`/`pinned_host` are opt-in, never a default** (#240): plain `fetch(url)` is unguarded, unchanged. They connect to the externally-verified `pinned_ip` while keeping SNI, the `Host` header, and `Response.url` on `pinned_host` — supported on the httpx and curl_cffi tiers only; passing either without the other, or either with `tier="patchright"` (or a tier range resolving to it), raises `FetchError`. `polyfetch_scrape.utils._ssrf.guarded_fetch` (internal) is the caller that computes and threads these per hop — see `docs/architecture.md`'s `utils/_ssrf.py` entry.

**`stream_to=Path` streams a 2xx body to disk instead of holding it in memory** (#261), for downloads too large to buffer. The body goes in chunks to a temp file in the target's own directory, which is moved onto the target with `os.replace` only after a complete, non-empty 2xx transfer. A failed transfer (a transport error mid-body, a retry, a tier escalation, an error status) removes the temp file and leaves the target absent, or as it was. On success `Response.body` is `b""` and `saved_to` / `saved_size` / `saved_sha256` describe the file. The rest of the contract is unchanged:

- Tier choice and TLS impersonation work as usual. The patchright tier has no body stream: there the rendered document (the bytes `Response.body` would hold) is held in memory until the render is done, then written with the same temp-file-and-rename guarantee and the same `saved_*` fields (#313). As on the other tiers, an empty HTML page is a suspected soft block (`FingerprintBlock`), and any other empty body raises `FetchError`. Use `max_tier="curl_cffi"` to keep a large download off the browser tier.
- An unfollowed 3xx is returned as-is with `redirect_to` set and nothing saved (#260).
- An empty HTML 2xx is still a suspected soft block (#237) and escalates. So is one carrying the AWS WAF challenge header (#354), under the same `GET` + 2xx (not `204`) + HTML-or-missing `Content-Type` guard, checked before anything is saved; the 32 KiB cap can't apply to a stream. The page-body challenge markers are not checked on a stream, so such a page is saved. Any other empty body raises `FetchError`: there is nothing to save.
- Error and retry responses are read only up to the 2 KB `body_excerpt`, never in full.
- `timeout` means the same as for a buffered fetch: the whole attempt on httpx and curl_cffi (see [`timeout`](#fetch) above). On curl_cffi a streamed fetch sets `CURLOPT_TIMEOUT_MS` on its session, because curl_cffi's stream mode has no total limit of its own. Measured on curl_cffi 0.17.0 against a local server, a slow drip and a stall after the first bytes both ended at about `timeout`; without that option the stall ran to about `timeout` + 6 s, until curl's low-speed abort.
- curl_cffi hands streamed chunks over through an unbounded in-memory queue, so memory stays flat only while disk writes keep up with the network.
- The parent directory must exist and the target must not be a directory (`FetchError` before any request otherwise); an existing file at the target is replaced only by a complete download (the temp file is `fsync`ed before the rename, so the target never holds unflushed data), and the saved file gets the same mode a plain write would. A symlinked target is replaced by a regular file; the file it pointed to is left untouched. A local disk error (create, write, flush, close, rename, temp-file removal) raises `FetchError` and is not retried. `max_bytes` does not apply: a saved body has no size cap.
- The CLI exposes it as `polyfetch fetch <url> --output FILE` (below); `--show-body` still buffers.

CLI: `polyfetch fetch <url> --output FILE` saves like `stream_to=` (exit `1` and no partial file on any failure, an unfollowed redirect or a `304` included; `--json` adds `saved_to`/`saved_size`/`saved_sha256`; #303). `polyfetch fetch <url> [--no-follow] [--max-redirects N]` map to `follow_redirects=False` / `max_redirects=N` (`fetch` only; `bulk` always follows; #354). `polyfetch fetch <url> --max-bytes N` maps to `max_bytes=N` (`fetch` and `bulk` both take it; #395, #416). `polyfetch fetch <url> --proxy URL` (or the `POLYFETCH_PROXY` env var) maps to `proxy=URL` (`fetch` only; not with `--archive-fallback`; #228). `polyfetch fetch <url> [--device NAME] [--viewport WxH] [--color-scheme light|dark|no-preference] [--user-agent STR] [--locale STR] [--video-out DIR] [--har-out FILE] [--headed] [--browser-arg FLAG]... [--storage-state FILE] [--read-only] [--block-internal]` — the patchright-tier emulation/video/HAR/launch/session/guard flags (`--read-only` and `--block-internal` set `read_only=True` and `block_internal=True`, #311; usage errors when the tier range excludes patchright, with a write request (`--read-only`) and with `--proxy` (`--block-internal`), see [USING.md](../USING.md); `--headed` launches Chromium headed instead of headless; default headless — clears some anti-bot challenges a headless launch never does, #190; `--browser-arg` passes an extra Chromium flag through, repeatable, #333; `--storage-state FILE` resumes a session from a saved Playwright storage-state JSON file, #200); `--json` additionally surfaces `screenshot_b64` (PNG), `video_path` and `har_path` (recordings) when requested, and `request_user_agent` (the UA actually sent, when cheaply knowable — on `fetch` and every `bulk` line; #198). `[--json-body VALUE | --data VALUE]` attach a request body (`VALUE` is a literal string, `@path`, or `@-` for stdin) — mutually exclusive, httpx/curl_cffi-tier only. `cookies=`/`extra_http_headers=` are Python-API-only (`render_session`/`RenderOptions`) — no CLI flag shape fits a cookie list or a repeatable header yet. Full flag list: [USING.md](../USING.md).

## Throttle (optional per-host rate limit)

```python
Throttle(min_interval: float)   # seconds between same-host requests; 0 disables (no-op), negative raises ValueError
throttle.acquire(url)           # thread-safe; blocks to enforce this host's next slot
```

Proactive politeness: pass one **shared** `Throttle` to many `fetch(url, throttle=t)` calls (or use
`polyfetch bulk --delay SECONDS`, which builds one shared across the worker pool) to keep at least
`min_interval` seconds between requests to the **same host** (keyed by hostname); different hosts never
block each other. It spaces distinct `fetch()` calls — internal retries / tier-escalation within one
call already honor `Retry-After` / backoff. Per-process (not distributed).

## Render controls (patchright tier)

```python
RenderOptions(
    wait_until="domcontentloaded" | "load" | "networkidle",
    wait_for_selector=None,
    wait_for_function=None,
    screenshot=None,
    actions=(),
    screenshots=(),
    capture_console=False,
    capture_network_failures=False,
    viewport=None,
    device=None,
    color_scheme=None,
    user_agent=None,
    locale=None,
    record_video_dir=None,
    record_video_size=None,
    record_har_path=None,
    record_har_mode="minimal",
    record_har_content="omit",
    headless=True,
    browser_args=(),
    storage_state=None,
    cookies=(),
    extra_http_headers=None,
    capture_network=False,
    read_only=False,
    block_internal=False,
)
# patchright tier only; screenshot="viewport"|"full_page"|"<css-selector>" → Response.screenshot (PNG bytes)
# actions=(RenderAction(...), ...) run in order BEFORE waits/capture (drive → settle → capture)
# screenshots=(Screenshot(...), ...) → Response.screenshots (dict[name, PNG bytes]); after waits
# capture_console → Response.console_errors — browser-generated messages only (e.g. a CORS
#     failure); page-script console.* calls and, very likely, page-script uncaught exceptions
#     are NOT captured (patchright disables the Console API and avoids Runtime.enable — see
#     USING.md § DevTools capture caveat for the verified source and a DOM-attribute alternative)
# capture_network_failures → Response.network_failures (failed requests + HTTP >= 400)
# --- emulation + video: set at browser new_context() time (both the fetch tier and
#     render_session apply these the same way) ---
# device="<preset name>" (e.g. "iPhone 13") → spreads Patchright's device dict
#     (user_agent/viewport/is_mobile/has_touch/device_scale_factor/default_browser_type/...);
#     explicit viewport/user_agent/locale/color_scheme below override the preset's values.
#     NOTE: on an is_mobile device the "full-page" screenshot clips rather than scrolling.
#     device={...} — a CUSTOM bundle for a device the registry does not carry; same
#     override precedence. An unknown preset NAME raises ValueError naming near-misses;
#     list the presets with `polyfetch devices`.
# viewport=(width, height) — also changeable post-hoc via page.set_viewport_size(...)
# color_scheme="light"|"dark"|"no-preference" — also changeable post-hoc via
#     page.emulate_media(color_scheme=...)
# user_agent=<str> / locale=<str> (BCP 47, e.g. "en-US") — context-time only
# record_video_dir=<path> (+ optional record_video_size=(width, height)) → records a
#     VP8 .webm of the session into that directory; Patchright only finalizes the file on
#     context.close(), so the path lands on Response.video_path once fetch() returns
# record_har_path=<path> (+ optional record_har_mode="full"|"minimal",
#     record_har_content="omit"|"embed"|"attach") → records a HAR 1.2 file of every
#     request the session makes, at that exact path; lands on Response.har_path once
#     fetch() returns (same context.close()-finalization timing as the video).
#     Defaults: "minimal" mode, "omit" content (no response bodies).
#     SECURITY: a HAR records every request/response header, including Cookie and
#     Authorization — treat it as a credentials-bearing artifact once an authenticated
#     session is in play, and never commit or share one uninspected.
# headless=True|False — launch Chromium headless (default) or headed. A headed launch is
#     heavier but clears some anti-bot challenges a headless launch never does (#190); on a
#     display-less host (e.g. CI) run it under `xvfb-run -a` to stay unattended.
# browser_args=("--lang=de", ...) — extra Chromium command-line flags, passed unchanged to
#     chromium.launch(args=...) (#333). A pass-through: polyfetch neither picks nor validates
#     flags, and a flag Chromium rejects surfaces as Chromium's error. Not ignored off the
#     browser tier: fetch() raises ValueError if the tier range excludes patchright.
#     CLI: --browser-arg=FLAG, repeatable (a usage error, exit 2, on such a range).
# RESOURCE NOTE: video recording (record_video_dir, above) is already opt-in — zero overhead
#     unless requested. Headless Chromium itself still needs adequate memory and a workable
#     /dev/shm; a starved host can crash the render target mid-navigation ("Target crashed" /
#     "Page crashed") or take the whole browser process down with it (e.g. TargetClosedError)
#     rather than failing cleanly — Chromium's own --disable-dev-shm-usage flag exists for a
#     too-small /dev/shm (pass it with browser_args / --browser-arg; not set by default).
#     Either failure is now retried like a navigation timeout inside the existing RetryPolicy
#     loop (a whole-browser death additionally relaunches the browser before the next
#     attempt); once every attempt ends this way, fetch() raises BrowserCrashed (see
#     "Exceptions", below) instead of a raw Patchright error (#183).
# --- authenticated sessions (#200): set at new_context() time, both fetch() and
#     render_session apply these the same way ---
# storage_state=<path|dict> → Playwright storage state (cookies + localStorage); the context
#     is authenticated from the FIRST navigation. Capture one with
#     RenderSession.save_storage_state(path) and reuse it non-interactively. A path that
#     doesn't exist, can't be read, or isn't valid JSON raises FetchError naming it, checked
#     before any browser work -- not the raw FileNotFoundError/json.JSONDecodeError Patchright's
#     own loader would otherwise raise, uncaught, deep inside new_context().
#     SECURITY: a storage-state file holds live session credentials — handle it like the
#     HAR/video outputs above, never commit or share one uninspected.
# cookies=({"name":..., "value":..., "url":...}, ...) → cookie dicts added to the context
#     BEFORE the first navigation (Playwright's add_cookies shape) — a targeted alternative
#     to storage_state when all that's on hand is a session token. Composes with
#     storage_state: a different-identity cookie is additive, a same-identity one
#     (name/domain/path) overwrites the storage_state value (add_cookies' own upsert
#     semantics). Sessions are per-origin.
# extra_http_headers={"Authorization": "Bearer ..."} → sent with every request on this
#     context, mirroring fetch(headers=...) for the browser tier. When fetch(headers=...) is
#     ALSO given, the two are merged (fetch(headers=...) wins per key) rather than one
#     silently replacing the other — Patchright's set_extra_http_headers() replaces the whole
#     header set on every call, so this is sent in exactly one call per context. Sent to
#     EVERY origin the page contacts — an Authorization bearer here can leak to third-party
#     CDNs/analytics the page loads.
# capture_network → Response.network_log (#182): a BOUNDED per-request log (url, method,
#     resource_type, status, failure errorText, start_ms + duration_ms), INCLUDING SSE
#     (EventSource) message frames nested under their request's sse_messages (event, data,
#     timestamp_ms) — the gap capture_network_failures doesn't cover (that one stays a cheap
#     failures-only {url,error}/{url,status} subset; keep using it when all you need is "did
#     anything fail"). A redirect chain records ONE ENTRY PER HOP (CDP reuses one requestId
#     across the whole chain) -- each finished hop gets redirected_to naming the next hop's
#     URL. A request still open when the context closes gets error: "unfinished at close"
#     instead of staying silently unresolved. Uses a SEPARATE CDP session sending only
#     Network.enable — never Runtime.enable/Console.enable/Page.enable, the leaks
#     Patchright's own stealth model specifically patches (its README's "Patches" section) —
#     GUARDED BY A UNIT TEST pinning the exact cdp.send calls. A real-browser check separately
#     confirms navigator.webdriver/window.chrome are unaffected by turning this on (a narrower
#     sanity check of those two signals, not a general detectability guarantee) and that this
#     coexists with HAR recording, page.route, and capture_network_failures. Off by default
#     (zero overhead). BOUNDED: at most 1000 request entries (each redirect hop counts on its
#     own) and 1000 SSE messages (cumulative) per session — Response.network_log_truncated /
#     RenderSession.network_log_truncated flips to True once either cap is hit. SSE data is
#     truncated to 2 KB per message (mirrors FingerprintBlock.body_excerpt). NEVER records
#     request/response bodies or header values (nothing header-shaped is read, so there is
#     nothing to redact). Detectability by anti-automation fingerprinting scripts beyond the
#     two signals checked above is UNVERIFIED.
# read_only=True — survey an untrusted page without changing anything (#311). Routes every
#     http(s) request of the context (popups too): aborts any non-GET request (form posts,
#     beacons, API writes) and any top-level navigation outside the start URL's scope —
#     another scheme, host or port, or a path outside the start path's prefix: /posts/a
#     allows /posts/a?x and /posts/a/b, not /posts/ab; a start URL with no path scopes the
#     whole host. Both URLs are normalised first (host case, default port, userinfo,
#     percent-encoding, dot segments); a URL that can't be parsed is aborted. GETs for
#     subresources and iframes continue; service workers are blocked so their requests
#     do not bypass the route. NOT covered: a redirect the browser follows after an allowed request,
#     and WebSocket traffic. A guard, not a sandbox: page scripts still run.
# block_internal=True — keep the page from making the browser reach an internal address
#     (#240 part b, #355): loopback, link-local, cloud metadata (169.254.169.254,
#     100.100.100.200), private/non-global ranges, IPv4-mapped and NAT64 (64:ff9b::/96) IPv6.
#     The context's connections go through a local SOCKS5 proxy that resolves each host once,
#     checks it with the shared SSRF guard (`_ssrf.resolve_pinned`) and connects to that exact
#     address, so DNS rebinding and redirect hops are covered; a route guard also aborts
#     internal http(s) URLs early. Both fail closed. Service workers are blocked. Composes
#     with read_only. A no-op on the httpx/curl_cffi tiers. WebRTC is kept off UDP outside
#     the proxy via --force-webrtc-ip-handling-policy=disable_non_proxied_udp (#443). A proxy
#     flag or that WebRTC flag in browser_args raises ValueError, written with one leading
#     dash or two (Chromium accepted both on one build checked, #452).
#     Details: RenderOptions.block_internal.

RenderAction(verb, selector=None, text=None, value=None, ms=None)
# verb: "click"(selector) | "click_text"(text) | "fill"(selector,value)
#     | "type"(selector,value,ms) | "wait_for_selector"(selector) | "wait_ms"(ms)
# "type" presses keys one at a time (ms = per-key delay). Prefer it over "fill" on
#     framework-controlled inputs (React/Vue/Svelte): fill() sets the DOM value without
#     firing the events onChange listens for, so the submit silently sends stale/empty data.

Screenshot(name, target="viewport")
# target: "viewport" | "full_page" | "<css-selector>" (element shot — must match ONE element)
# full_page → whole scrollable page (is_mobile devices clip to viewport, not scroll)
```

## Render session (interactive, patchright tier)

A managed Patchright `Page` for multi-step interactive flows (act → assert → act) — the interactive counterpart to single-shot `fetch(url, render=...)`. Chromium-only; headless by default (`headless=False` launches headed, #190); library-only (no CLI). Console + network-failure capture is always on — console capture is browser-generated only (see [USING.md § DevTools capture](../USING.md#devtools-capture-console-network-js-errors) caveat); page-script console/exception output needs a DOM-attribute + screenshot signal instead.

```python
with render_session(url, *, wait_until="domcontentloaded", timeout=30.0,
                     device=None, viewport=None, color_scheme=None, user_agent=None,
                     locale=None, record_video_dir=None, record_video_size=None,
                     record_har_path=None, record_har_mode="minimal",
                     record_har_content="omit", headless=True, storage_state=None,
                     cookies=(), extra_http_headers=None, capture_network=False,
                     read_only=False, block_internal=False,
                     user_data_dir=None) as s:
    s.click(sel); s.click_text(text); s.fill(sel, value); s.submit()   # drive
    s.wait_for_selector(sel); s.wait_for_function(js); s.wait_ms(ms)   # settle
    s.shot(name)     # viewport PNG bytes → s.screenshots[name] (also returned)
    s.page           # the managed Patchright Page (escape hatch for structural reads)
    s.video_path     # Path to the recorded .webm once set (only after the `with` block exits)
    s.har_path       # Path to the recorded HAR once set (only after the `with` block exits)
    s.network_log    # bounded per-request list (+ nested SSE messages), live, when requested
    s.save_storage_state(path)  # persist cookies+localStorage to path (parent dirs created);
                                 # must be called INSIDE this block — FetchError afterwards
    s.fingerprint_report()  # {"signals": {...}, "tells": [...]} — diagnostic, see below;
                            # INSIDE the block too — FetchError afterwards
# auto on exit: teardown; s.console_errors / s.network_failures / s.network_log collected
#   throughout; on an exception inside the block → an "exception" screenshot is captured
#   first; s.video_path / s.har_path are set once the context closes, when requested.
# a headed launch (headless=False) with no display raises a FetchError saying so (use
#   `xvfb-run -a`, or a display a person can see) — not the doctor hint (#59);
# a navigation timeout raises FetchError; navigation waits for the response, then for
#   wait_until, each step with the full timeout. If that wait times out after a 4xx/5xx
#   response (e.g. a polling challenge under networkidle), the FetchError names the status
#   and sets .status (#453). A storage_state path that doesn't exist, can't be read, or
#   isn't valid JSON raises FetchError too — checked before the browser even launches.
```

`device`/`viewport`/`color_scheme`/`user_agent`/`locale`/`record_video_dir`/`record_video_size`/`record_har_path`/`record_har_mode`/`record_har_content`/`headless`/`storage_state`/`cookies`/`extra_http_headers`/`capture_network`/`read_only`/`block_internal` mirror the same-named `RenderOptions` fields above (`user_data_dir` has no `RenderOptions` counterpart; see the next paragraph) — set at launch/`new_context()` time, same emulation/video/HAR/launch/session/capture semantics. `browser_args` isn't a session keyword yet: a session launches Chromium without extra flags. `viewport` and `record_video_size` are plain `(width, height)` pixel tuples (e.g. `(1280, 720)`), **not** a `RenderOptions`/dict — passing an `options=` kwarg raises `TypeError`. `submit()` presses Enter on the focused element. **Caveat:** `s.console_errors` / `s.network_failures` / `s.network_log` reflect only *this* process's network — same runner-network caveat as `Response` below. **Security:** a HAR records every request/response header, including `Cookie` and `Authorization` — treat `s.har_path`'s file as a credentials-bearing artifact once an authenticated session is in play. A `storage_state` file (passed in, or written by `save_storage_state`) holds the same kind of live session credentials — handle it identically. `s.network_log` never records bodies or header values, so there is nothing to redact there.

`user_data_dir` (a path) keeps a Chromium profile in that directory across runs, through Patchright's `launch_persistent_context` ([#292](https://github.com/qte77/polyfetch-scrape/issues/292)); a device preset's `default_browser_type` is dropped, since that call doesn't take it. `s.page` is the page the profile opens on. It raises `ValueError` when combined with `storage_state` (the profile holds the state), `read_only` or `block_internal` (a service worker saved in the profile by an earlier run would get past their route guards); An empty path raises `ValueError` too, since Patchright would quietly use a throwaway profile. `cookies` are added to the profile. A launch failure raises the same "Chromium failed to start" `FetchError` as a normal launch. That should include Patchright's own "profile is already in use" error for a second run on the same directory; this is read from the driver source, not observed. The directory is a credential, stronger than a storage-state file: see [USING.md](../USING.md#bot-checks-and-challenges) for the warning, `chmod 700`, and session cookies.

`save_storage_state(path)` persists the session's current cookies + localStorage to `path`, creating the parent directory first (Patchright does **not** create it for a storage-state path the way it does for `screenshot`/`pdf`/`video`). Must be called **inside** the `with` block: the context — and its storage — is gone once it exits, and a call after exit raises `FetchError` instead of a raw driver error against the already-closed context (#200; mirrors the #199 video-path-after-close ordering bug, in reverse).

`fingerprint_report()` ([#179](https://github.com/qte77/polyfetch-scrape/issues/179)) reports which automation tells this session shows a page, to explain a block: `signals` holds the raw native-getter values (WebGL vendor/renderer, `navigator.webdriver`, user agent, plugin and mime-type counts, languages, outer window size) and `tells` holds stable snake_case tags for the ones that look automated (`software_webgl`, `webgl_unavailable` (no WebGL, or WebGL without the renderer-info extension), `webdriver_true`, `headless_ua`, `no_plugins`, `no_languages`, `zero_outer_size`). It is **diagnostic only**, opt-in (nothing runs unless you call it), and does **no spoofing**: it changes no signal. It is one `page.evaluate` in Patchright's default isolated world, with no navigation, CDP or network. Legitimate routes when a target flags the session: reuse a real session (`storage_state`), run headed, or run on real hardware. Call it **inside** the `with` block; after exit it raises `FetchError`.

`timeout` (seconds, default `30.0`) applies to both the `RenderSession` convenience methods above **and** raw calls on `s.page` (`page.set_default_timeout` / `set_default_navigation_timeout` are set right after the page is created) — so e.g. `s.page.locator(sel).click()` honors the same budget instead of Playwright's own 30000ms default.

## `Response` and `RetryPolicy`

```python
Response(
    url,
    status,
    headers,
    body,
    content_type,
    backend,
    permanent_redirect_to=None,
    screenshot=None,
    video_path=None,
    har_path=None,
    request_user_agent=None,
    console_errors=[],
    network_failures=[],
    screenshots={},
    redirect_to=None,
    network_log=[],
    network_log_truncated=False,
    saved_to=None,
    saved_size=None,
    saved_sha256=None,
)
# permanent_redirect_to: the URL to store instead of the requested one — the end of the
#   unbroken 301/308 run from the first followed hop, or an unfollowed 301/308's Location
# redirect_to: absolute Location target of an unfollowed 301/302/303/307/308, else None
# saved_to / saved_size / saved_sha256: with fetch(stream_to=Path), the file the 2xx body was
#   saved to, its byte count and hex SHA-256 (body is then b""); None otherwise (#261)
# screenshot: PNG bytes when requested on the patchright tier, else None
# video_path: Path to the recorded VP8 .webm when RenderOptions.record_video_dir was set
#   (patchright tier), else None
# har_path: Path to the recorded HAR 1.2 file when RenderOptions.record_har_path was set
#   (patchright tier), else None. SECURITY: a HAR records every request/response header,
#   including Cookie/Authorization — treat it as a credentials-bearing artifact once an
#   authenticated session is in play
# request_user_agent: the User-Agent actually sent, when cheaply knowable — httpx/curl_cffi:
#   from the merged outgoing headers (curl_cffi's impersonate= profile picks one natively and
#   isn't readable unless you override it yourself); patchright: the context's user_agent when
#   --user-agent/--device set it. None otherwise (#198; see USING.md for the UA-substitution
#   caveat — a 200 with a substituted UA is not proof a site is open to every client)
# screenshots: dict[name, PNG bytes] from RenderOptions.screenshots; {} otherwise
# console_errors: console + uncaught-JS error strings (opt-in via RenderOptions.capture_console)
# network_failures: [{url, error}] (failed request) + [{url, status}] (HTTP >= 400)
#   opt-in via RenderOptions.capture_network_failures
# CAVEAT: console_errors / network_failures reflect only THIS process's network — a failure a
#   real user hits (CORS / extension / proxy) can read clean here; force a known failure to trust it
# CAVEAT (patchright tier): console_errors is browser-generated only — page-script console.*
#   calls and, very likely, page-script uncaught exceptions are not captured (patchright disables
#   the Console API and avoids Runtime.enable). See USING.md § DevTools capture for the verified
#   source and a DOM-attribute + screenshot alternative.
# network_log: bounded per-request list — url, method, resource_type, status, error
#   (failure errorText, e.g. "net::ERR_CONNECTION_REFUSED"; "unfinished at close" if the
#   context closed before a response or failure arrived), start_ms, duration_ms, an optional
#   redirected_to (the next hop's URL, on a hop that redirected — a chain is one entry PER
#   HOP, not per request), and sse_messages (a list of {event, data, timestamp_ms} for an
#   EventSource request) — opt-in via RenderOptions.capture_network (#182). Via a SEPARATE
#   CDP session sending only Network.enable (never Runtime/Console/Page, guarded by a unit
#   test pinning the exact cdp.send calls) — see RenderOptions.capture_network's docstring
#   for the full verification breakdown. Capped at 1000 entries (each redirect hop counts on
#   its own) and 1000 SSE messages (cumulative) per session; network_log_truncated is True
#   once either cap is hit. Never carries request/response bodies or header values.

RetryPolicy(
    max_attempts=3,
    backoff_initial=0.2,
    backoff_factor=2.0,
    retry_on_status=frozenset({429, 500, 502, 503, 504}),
)

should_retry(status: int, policy: RetryPolicy) -> bool
# True when status is in policy.retry_on_status. The default set has no 403: the
# backends check it separately, as the status that escalates to the next tier.
```

## Exceptions

All subclass `FetchError`. Terminal statuses raise on the first attempt in every tier — no retry, no escalation:

```python
FetchError  # base: retries exhausted on every tier, or a final status outside 2xx/3xx (e.g. 400, 999)
AuthRequired  # 401 / 407
GoneError  # 404 / 410
LegalBlock  # 451 (RFC 7725) — never escalated to the fingerprint tiers
```

`BrowserCrashed` (patchright tier only) is different: not a status at all. A crashed render target is retried like a navigation timeout inside the existing `RetryPolicy` loop (each attempt already gets a fresh context, so this alone never relaunches the browser). A whole-browser-process death (detected via `browser.is_connected()`, since Patchright doesn't always name it "crashed" — e.g. `TargetClosedError`) is retried the same way but DOES relaunch the browser before the next attempt; a relaunch failure itself raises `BrowserCrashed`, chained. Only once every attempt ends one of these two ways does `fetch()` raise `BrowserCrashed` instead of the raw Patchright error (#183). The retry covers relaunches only: the browser's first launch, before any attempt, is outside it, so a failure there raises a plain `FetchError` at once (#312). A navigation that fails with a network error, a download or a guard block is a plain `FetchError` too; any other Patchright navigation error still escapes raw (#392; see USING.md "Errors & exit codes"). A per-attempt `context.close()` that raises on a dead connection counts as a disconnected attempt and is retried; the final `browser.close()` when `fetch()` finishes is not guarded.

Every `FetchError` (and subclass, including the internal `FingerprintBlock` — see architecture.md) carries three diagnostic attributes, all `None` when not captured:

```python
exc.status  # int | None — the terminal/final HTTP status, when known
exc.headers  # dict[str, str] | None — the final tier's blocked/exhausted response headers
exc.body_excerpt  # str | None — that response's body, truncated to 2 KB and decoded lossily
```

`headers`/`body_excerpt` are populated only for the **final tier's** raise (the one that actually surfaces to the caller — see architecture.md's escalation loop): the response headers with `Set-Cookie` always redacted (never a request header/cookie), and the body excerpt bounded at 2 KB so a large challenge page never balloons an exception. They let a caller tell a pure TLS/fingerprint block from a session/behavioral one (see #209) without dropping to `render_session` and hand-rolling event listeners. `fetch --json`'s error payload mirrors these as optional `headers`/`body_excerpt` keys (see [USING.md](../USING.md) "Errors & exit codes").

## Structured-source discovery (`utils.discovery`)

Semi-public helper (import by module path — `from polyfetch_scrape.utils.discovery import discover`; not re-exported from the package root). Reports the cheaper-than-HTML entrypoints a site advertises, purely at the fetch layer — `discover()` returns URLs/types only and never extracts content. `json_ld_blocks()`, `media_urls()` and `har_media_urls()` below are the exceptions: they parse a page or HAR you already have.

```python
discover(url: str) -> DiscoveredSources
      # DiscoveredSources(url, sitemaps, event_sitemaps, feeds, llms_txt, json_ld_types) — frozen; tuple[str, ...] fields
      # sitemaps/event_sitemaps ← robots.txt `Sitemap:` lines + confirmed common paths (event* → event_sitemaps)
      # feeds ← <link rel="alternate" type="application/rss+xml|atom+xml|text/calendar"> (resolved absolute)
      # llms_txt ← /llms.txt, /llms-full.txt (soft-404-guarded: a 200 HTML shell is not counted)
      # json_ld_types ← <script type="application/ld+json"> @type values (handles lists + @graph nesting)
      # Never raises for an absent source, and never for url itself — the seed is never
      # blocked (even a literal internal IP or localhost). Raises ValueError if a URL
      # discover() derives from url (a probed path, a redirect target) is internal, and
      # url is external (SSRF guard, escalation-only — see architecture.md's utils/_ssrf.py row).
```

CLI: `polyfetch discover <url> [--json]` (the `--json` payload is `asdict(DiscoveredSources)`).

```python
json_ld_blocks(html: str) -> list[Json]
      # The parsed <script type="application/ld+json"> blocks of a page, in page order (#314).
      # Best effort and bounded: a malformed, too deeply nested or over-256-KB block is skipped;
      # at most 32 returned. discover()'s json_ld_types come from the same bounded parse.
      # Pure: no fetch. On a Response you already have:
      #   json_ld_blocks(resp.body.decode("utf-8", errors="replace"))
```

CLI: `polyfetch fetch <url> --json --jsonld` adds the result as the `jsonld` key (see [USING.md](../USING.md) "Output schema").

```python
media_urls(html: str, base_url: str) -> list[str]
      # A page's embedded video URLs (#282), in this order: og:video / og:video:url /
      # og:video:secure_url meta content, <video src> and the <source src> tags inside a <video>,
      # then each JSON-LD VideoObject's contentUrl (via json_ld_blocks(); nested up to 32 levels).
      # Resolved against the page's first <base href>, else base_url; only http/https kept (a
      # blob:/data: player source names no file); a malformed URL is skipped; duplicates
      # dropped. Site-specific data-* rendition lists are not read.
har_media_urls(har: Json) -> list[str]
      # The http/https request URLs of a parsed HAR's (json.load) responses whose
      # content.mimeType is video/*, application/vnd.apple.mpegurl, application/x-mpegurl,
      # audio/mpegurl, audio/x-mpegurl or application/dash+xml (case and parameters
      # ignored), in request order, deduplicated. Query strings are kept
      # (signed media URLs need them), so treat the result as a secret. HLS/DASH segments are
      # video/* too: take the manifest when one is listed. Malformed entries are skipped.
      # Both pure: no fetch, no download. Recipe: docs/scripting.md "Embedded video".
```

No CLI equivalent; the [scripting recipe](scripting.md#embedded-video-find-download-inspect) calls both.

## Web search (`search`, optional `[search]` extra)

```python
search(query: str, *, max_results: int = 10) -> list[SearchResult]
      # Asks public search engines through ddgs and returns at most max_results hits.
      # ValueError for a blank query or max_results < 1. FetchError when the extra is not
      # installed (the message names the install command) or ddgs fails; ddgs reports
      # "no results" as a failure too. The ddgs exception is on __cause__. ddgs
      # percent-decodes result URLs (%23 arrives as #); hits whose URL then holds a
      # non-printable character are dropped.

SearchResult(title: str, url: str, snippet: str)  # frozen; third-party text
```

The requests are `ddgs`'s own: the fallback chain, SSRF guard, throttle and `RetryPolicy` don't apply, and the result URLs are never fetched. CLI: `polyfetch search QUERY [--max N] [--json]`. Install, data handling and terms: [USING → Search, then fetch](../USING.md#search-then-fetch).

## Robots.txt compliance helper (`utils.robots`, opt-in)

Semi-public helper (import by module path — `from polyfetch_scrape.utils.robots import is_allowed`; not re-exported from the package root). **Opt-in and dual-use** (#147): neither `fetch()` nor `discover()` calls this automatically — a caller that wants robots.txt enforcement calls it itself. No CLI equivalent.

```python
is_allowed(url: str, user_agent: str = "*") -> bool
      # Fetches + parses url's origin's /robots.txt (reuses utils.discovery's
      # fetch_robots_txt_status(), the same escalation-only SSRF guard as discover()) and
      # reports allow/deny with polyfetch's own RFC 9309 matcher for a successful fetch,
      # not the stdlib urllib.robotparser, whose answer varies by Python version (#316).
      # Same result on every supported Python (3.11-3.14):
      #   - §2.2.1: group chosen by case-insensitive product token ("BadBot/1.0" →
      #     badbot); groups for the same agent combined; else the "*" group; else allow.
      #   - §2.2.2 / §2.2.3: longest matching rule (in octets) wins, Allow wins a tie;
      #     "*" matches any run of characters, a trailing "$" anchors the end; rules match
      #     path + query after percent-normalising both sides.
      #   - §2.2.2: "The /robots.txt URI is implicitly allowed" — url being /robots.txt
      #     itself short-circuits to True before any fetch.
      #   - §2.3.1.3 "Unavailable" (HTTP 4xx incl. 404, or an HTML soft-404 shell) →
      #     allow everything. §2.3.1.4 "Unreachable" (HTTP 5xx, or a network/transport
      #     failure with no HTTP response at all) → disallow everything.
      # url is the seed — never blocked (even a literal internal IP or localhost).
      # Raises ValueError if the derived /robots.txt fetch resolves to, or
      # redirects to, an internal address while url is external (SSRF guard,
      # escalation-only — see architecture.md's utils/_ssrf.py row).
```

## Wayback archive fallback (`utils.archive`, opt-in)

Semi-public helper (import by module path — `from polyfetch_scrape.utils.archive import fetch_archived`; not re-exported from the package root). **Opt-in and outward-facing** (#332): `fetch()` never calls it, and it sends the URL to the Internet Archive. It reads existing captures only; for now it does not ask the archive to make a new one (`/save/`).

```python
archive_refusal(url: str, *, private_request: bool) -> str | None
      # Why url must not go to a public archive, or None when it may. Refuses: private_request
      # (the caller's request carried a session, cookies or an auth header); a username or
      # password in the URL; any query string or fragment (either may carry a token); a
      # non-http(s) scheme; no host; a malformed URL; a local or single-label host name
      # (intranet, *.local, *.internal, ...; no DNS); a host that is or resolves to an
      # internal address (the shared SSRF guard). An opaque share-by-link path is not
      # detectable: passing only public URLs stays the caller's job.

fetch_archived(url: str, *, private_request: bool = False, timeout: float = 30.0,
               stream_to: Path | None = None) -> tuple[Response, ArchiveCapture]
      # archive_refusal first (raises before any request), then one CDX index lookup for the
      # newest 200 capture, then one read of its original bytes (/web/<timestamp>id_/<url>).
      # Both go through fetch(..., max_tier="curl_cffi"); stream_to applies to the read only.
      # Raises ArchiveUnavailable on a refusal, no usable capture (an index row without a
      # valid timestamp or http(s) URL counts as none), a failed lookup or read, or a
      # non-2xx read.

ArchiveCapture(url: str, archived_at: str)  # frozen; the dated capture URL, and when the
      # archive captured the page (ISO 8601, UTC). Date what you read to archived_at.
ArchiveUnavailable(FetchError)
```

CLI: `polyfetch fetch <url> --archive-fallback` calls it when every tier fails, except on `401`/`407`/`404`/`410`/`451` (see [USING.md](../USING.md) "When nothing works" for the refusals, the `archived_at`/`archive_url` keys and `archive_error`).

## CLI-only commands

`polyfetch doctor [--fix] [--headed]` — checks whether the browser-tier (patchright) Chromium binary is installed; exits non-zero when it's missing. `--fix` installs it. `--headed` probes a headed launch instead of headless — useful to verify a display (e.g. `xvfb-run -a`) actually works, not just that the binary is installed (#190); when the browser is installed but no display is available, it says so and exits non-zero without suggesting `--fix` (#353). No Python equivalent — CLI-only. Handy when borrowing this repo's venv via `uv run --project` (see [USING.md](../USING.md)), where the Chromium cache can get wiped between runs. If the browsers path (`PLAYWRIGHT_BROWSERS_PATH`, else the per-OS cache directory) or a parent of it is a symlink whose target is missing, `doctor` names it, and `--fix` creates the target directory before installing, so patchright's installer doesn't fail with ENOENT (#315). **On musl (Alpine)** — patchright publishes no `musllinux` wheel, so the browser tier cannot run there at all; `doctor` detects this and exits non-zero with a message naming the workaround (`--max-tier curl_cffi` / `max_tier="curl_cffi"`) before probing or trying to install anything (#197). The httpx and curl_cffi tiers are unaffected. On glibc Linux, before probing, `doctor` prints `memory: N.N GiB available` (`MemAvailable` from `/proc/meminfo`); below 2 GiB the line goes to stderr with a warning. It is advisory and never changes the exit code; without a readable `/proc/meminfo` (macOS, Windows) the line is skipped. It reads host memory, so a cgroup or `ulimit -v` limit is not seen (#183; sizing notes in [USING.md](../USING.md#fallback-tiers-automatic)).

`polyfetch devices` — lists the Patchright device preset names usable with `fetch --device` (or `RenderOptions(device=...)`), one per line. Starts the Patchright driver but launches no browser. No public Python equivalent — the enumeration lives in the private backend. For a device the registry doesn't carry, pass a custom bundle instead: `fetch --device-json '{...}'` / `RenderOptions(device={...})`.

`polyfetch takeover URL (--save-state FILE | --profile DIR) [--wait-for-function JS] [--timeout 300]` — opens `URL` in a headed `render_session`, waits for a person to pass the check (Enter at the prompt, or `JS` turning truthy), then calls `save_storage_state(FILE)` and prints `saved storage state to FILE`. With `--profile DIR` instead, the session runs with `user_data_dir=DIR`, nothing is written besides the profile, and it prints `session kept in profile DIR` ([#292](https://github.com/qte77/polyfetch-scrape/issues/292)). Exactly one of the two is required: neither or both is a usage error (exit `2`). An empty `--profile ""` is a usage error too. Exits `1` and writes no `FILE` (a profile keeps whatever the site set before the failure) on a `FetchError` (including the no-display one), a wait timeout, a closed browser, or end of input at the prompt. The prompt names `$DISPLAY`. On success it overwrites an existing `FILE` without asking; a failed write (an `OSError`, also exit `1`) can leave it truncated, since Playwright writes in place. `--timeout` covers navigation and `--wait-for-function`, not the Enter prompt. `fetch()` never waits on a person: this is CLI-only, with no Python equivalent beyond `render_session` + `save_storage_state`. The file is a credential (see [USING.md](../USING.md#bot-checks-and-challenges)); it is not chmod-ed ([#59](https://github.com/qte77/polyfetch-scrape/issues/59)).

`polyfetch fetch URL --manual` — the same takeover, started by `fetch` when the last (patchright) tier ends on a block (a `403`) or a suspected challenge page: a headed `render_session` with the request's emulation, start state and `block_internal`, then one headed retry with `tier="patchright"` and the saved state, which lives in a temporary directory deleted afterwards. Prompts on stderr. CLI-only, like `takeover`; flags, exit codes and usage errors in [USING.md](../USING.md#bot-checks-and-challenges).

## Logging

The library logs tier escalations on the `polyfetch_scrape` logger (silent by default via a `NullHandler`) — configure logging in your app to observe which tier each request escalated through.
