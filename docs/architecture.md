# Architecture

How a single `fetch(url)` call flows through the three-tier fallback chain to a typed `Response`.

## Data flow

```text
                    fetch(url, ...)                    src/polyfetch_scrape/client.py
                         │
              _with_conditional_headers    (etag / last_modified → If-None-Match / If-Modified-Since)
                         │
   _resolve_tier_range(tier / min_tier / max_tier) → active slice of the chain below
                         │   default: full chain · tier= pins one · min_tier skips cheaper · max_tier caps
                         ▼   (_run_chain walks the slice; _dispatch calls each tier)
               httpx_backend.attempt ──2xx──► Response
                         │
                FingerprintBlock (403 / TLS handshake error / empty-2xx or challenge-page soft block)
                         ▼
               curl_backend.attempt  ──2xx──► Response
                (chrome TLS impersonation)
                         │
                FingerprintBlock
                         ▼
            patchright_backend.attempt ──2xx──► Response
            (Chromium, headless by default; RenderOptions:
             wait_until / wait_for_* / screenshot
             + emulation/video/HAR/headless)
                         │
      terminal 4xx/451 ──┴── raise_for_terminal_status ──► AuthRequired / GoneError / LegalBlock
```

Every tier runs the same retry loop (`RetryPolicy`, honoring `Retry-After`) and returns the same typed
`Response`, so callers never branch on which tier succeeded — `Response.backend` records it.

## Two layers: engine and scripts

polyfetch has a supported **engine** and an unsupported-surface **scripting substrate**:

- **Engine (stable, semver'd):** `fetch`, `render_session`, `search`, `should_retry`, and the value objects `Response`, `RenderOptions`, `RenderAction`, `Screenshot`, `SearchResult`, `RetryPolicy`, `Throttle`, plus the `FetchError` hierarchy. This is the public API (the package's `__all__`). `discover` is a module-path utility (`polyfetch_scrape.utils.discovery`).
- **Scripts:** the live `render_session().page` (stealth-Patchright `Page`) for app-specific flows. `_backends/` is private; `contrib/` is unsupported and never imported by core.

**The ownership line (decidable):** polyfetch owns X iff X is **(a) generic** — true for any target site, not tied to one app's DOM/flow — **and (b) construction-time or shared plumbing** — set at browser/`new_context()` time, or boilerplate every consumer re-implements identically (install, teardown, capture, SSRF). Otherwise the consumer owns it (app-specific, or a few lines on `.page`). Applied: device/locale/video/user-agent emulation → engine (`new_context()`-time); `aria_snapshot` and multi-step walks → scripted `.page` recipes.

For how the estate consumes this substrate across repos — and the promotion rule for when a consumer's need becomes core — see [`docs/estate.md`](estate.md).

## Component responsibilities

| Module | Responsibility |
|---|---|
| `client.py` | Public `fetch()` orchestrator: conditional headers, optional per-host `Throttle` (pre-dispatch spacing), tier-range escalation (`min_tier`/`max_tier`; `tier=` pins one), request-body routing (`json`/`content`, httpx/curl only), `RenderOptions` plumbing to the patchright tier. |
| `throttle.py` | `Throttle` — thread-safe per-host minimum inter-request spacing (proactive politeness); shared across a bulk worker pool. |
| `_backends/__init__.py` | Shared backend helpers: `FingerprintBlock` sentinel, `raise_for_terminal_status` (`_TERMINAL` map), `permanent_redirect_target`, `bounded_diagnostics` (caps the final tier's blocked-response headers/body onto the raised `FetchError`, redacting `Set-Cookie` — #209). |
| `_backends/_stream.py` | `fetch(stream_to=Path)` (#261): `save_streamed_body` writes a 2xx body through a temp file beside the target and `os.replace`s it on only after a complete, non-empty transfer (an empty HTML 2xx stays a soft block); `read_excerpt` reads only the head of a streamed error body for `bounded_diagnostics`. Used by the httpx and curl_cffi tiers. `save_body` gives an in-memory body the same guarantee: the patchright tier writes the rendered page with it (#313). |
| `_backends/httpx_backend.py` | Tier 1: plain `httpx` + browser-default headers; first attempt for every request. |
| `_backends/curl_backend.py` | Tier 2: `curl_cffi` (Python **CFFI** bindings to the **curl-impersonate** fork of curl) — replays a real browser's Chrome TLS/JA3 handshake, which UA/header edits alone can't; engages on 403, a [soft block](../USING.md#errors--exit-codes) or a TLS handshake error (not a rejected certificate, #393, nor a server that doesn't speak TLS, #399). |
| `_backends/patchright_backend.py` | Tier 3: Patchright/Chromium, headless by default (`RenderOptions.headless=False` launches headed — clears some anti-bot challenges a headless launch never does; run it under `xvfb-run -a` on a display-less host, #190) — Patchright is a stealth, API-compatible **Playwright fork** (the dependency is `patchright`, never `playwright`); applies `RenderOptions` (`attach_internal_guard()` (#240 b, opt-in `block_internal`) routes every http(s) request through `_ssrf.resolve_pinned` and aborts internal, unresolvable or hostless ones, falling back (not `continue_`) for the rest so it chains with the `read_only` route; verdict cached per host+port per context; `proxy_for()` (#355) adds the pinning proxy below it, so the context's connections are pinned too; wait strategies, screenshot, opt-in console/network-failure capture); emulation/video/HAR/`storage_state` applied at `new_context()`; `apply_cookies()` seeds `RenderOptions.cookies` before the first navigation; `_merge_extra_headers()` unions `RenderOptions.extra_http_headers` with `fetch(headers=...)` into one `set_extra_http_headers()` call per context — Patchright replaces the whole header set on each call, so a second call would otherwise silently drop the first's headers (#200); `attach_network_capture()` opens a *separate* CDP session sending only `Network.enable` (never Runtime/Console/Page) for a bounded per-request log including SSE message frames (#182). |
| `_backends/_proxy.py` | Private (#228): `parse_proxy()` turns `fetch(proxy=)` into a frozen `ProxyConfig` (host, port, credentials; password left out of `repr`). Each backend gets `.server` (`http://host:port`, never with userinfo) and `.auth` separately: `httpx.Proxy(auth=)`, curl_cffi `proxy_auth=` (with `trust_env=False`, so `no_proxy` can't bypass it), Patchright context `proxy={server, username, password}`. `fetch()` refuses it with a pin, `block_internal`, a browser proxy flag or a WebRTC policy flag; the Patchright tier launches Chromium with WebRTC kept off UDP outside the proxy (#451), and also when only `HTTP(S)_PROXY`, `ALL_PROXY` or `SOCKS_SERVER` is set (#457). |
| `_backends/_pinning_proxy.py` | Private (#355): `PinningProxy`, a stdlib SOCKS5 proxy on `127.0.0.1` that `block_internal` puts under the browser context. Per CONNECT it resolves the host once through `_ssrf.resolve_pinned` and connects to that exact address, refusing internal, unresolvable or erroring targets. CONNECT and no-auth only. Threat model in its docstring. |
| `response.py` | Frozen `Response` (url, status, headers, body, content_type, backend, permanent_redirect_to, screenshot, video_path, har_path, request_user_agent, console_errors, network_failures, screenshots, network_log, network_log_truncated). |
| `render_options.py` | `RenderOptions` + `RenderAction` + `Screenshot` — patchright-tier controls (waits, screenshot, scripted actions, named multi-screenshots, capture_console, capture_network_failures, device (preset name **or** custom bundle)/viewport/color_scheme/user_agent/locale emulation, record_video_dir/record_video_size, record_har_path/record_har_mode/record_har_content, headless, browser_args, storage_state/cookies/extra_http_headers session resume — #200, capture_network full/SSE log — #182, read_only guard — #311, block_internal route guard + pinning proxy — #240 b, #355; a proxy flag in `browser_args` with `block_internal` raises `ValueError`). |
| `_backends/_fingerprint.py` | Private (#179): `fingerprint_report(page)` — one isolated-world `page.evaluate` of native getters (WebGL, `navigator.*`, outer size) plus the pure `fingerprint_tells()` classifier. Diagnostic only, no spoofing. |
| `render_session.py` | `render_session()` — managed multi-step Patchright `Page` context manager (headless by default) for interactive act→assert→act flows; reuses the backend's `launch_chromium`/`attach_capture`/`capture_screenshot`/`apply_cookies`/`attach_network_capture`; `fingerprint_report()` (#179) delegates to `_backends/_fingerprint.py`; `save_storage_state(path)` persists cookies+localStorage while the context is still alive (parent dirs created; `FetchError` if called after teardown, #200); `capture_network=True` fills `network_log`/`network_log_truncated` live (#182); `read_only=True` routes the context through the backend's `attach_read_only_guard` (#311); `block_internal=True` through `attach_internal_guard` (#240 b) and the pinning proxy, closed with the session (#355). |
| `utils/sitemap.py` | `fetch_sitemap_urls()` — sitemap.xml URL discovery (index recursion, gzip, `defusedxml`, SSRF guard) over the public `fetch()`. |
| `utils/discovery.py` | `discover()` — structured-entrypoint discovery (sitemaps/feeds/`llms.txt`/JSON-LD `@type`) over `fetch()`; soft-404-guarded; returns URLs/types only (no extraction). Also `json_ld_blocks(html)` (#314), a pure parser for the page's own JSON-LD blocks, behind `fetch --jsonld`, and `media_urls(html, base_url)` / `har_media_urls(har)` (#282), pure helpers that list a page's or HAR's video URLs. Shares the SSRF guard via `utils/_ssrf.py`. |
| `utils/robots.py` | `is_allowed(url, user_agent="*")` — **opt-in**, dual-use robots.txt compliance helper (#147); fetches/parses the origin's `/robots.txt` via `utils/discovery.py`'s `fetch_robots_txt_status()` (same SSRF guard, status-aware) and reports allow/deny with its own RFC 9309 matcher (§2.2.1 case-insensitive product-token groups, combined per agent; §2.2.2 longest match, Allow wins ties, percent-normalised path + query; §2.2.3 `*` and trailing `$`), not the stdlib `urllib.robotparser`, whose answer varies by Python version (#316). §2.2.2 `/robots.txt` is always allowed; §2.3.1.3 a 4xx (incl. 404) or an HTML soft-404 allows everything; §2.3.1.4 a 5xx or a network failure disallows everything. Never called automatically by `fetch()` or `discover()`. |
| `utils/archive.py` | `fetch_archived(url)` — **opt-in** Wayback Machine fallback (#332), behind `fetch --archive-fallback`: `archive_refusal()` keeps it to public GET URLs (no session, userinfo, query/fragment, non-http(s) scheme, local or single-label name, or internal host via `utils/_ssrf.py`'s `is_seed_internal`), then one CDX lookup for the newest `200` capture and one `id_` read of its original bytes, both over `fetch(..., max_tier="curl_cffi")`. Reads existing captures only, never `/save/` for now. |
| `utils/_ssrf.py` | Shared SSRF guard for the utils that fetch attacker-influenced URLs — **escalation-only** (owner decision, 2026-09-30): the seed a caller passes in (`discover(url)`, the sitemap `domain`, each `hunt()` seed) is **never blocked**, including a literal internal IP or `localhost` — local/dev use is intentional. Only a URL the tool *derives* from that seed (a probed path, a redirect target) is checked, and only when the seed is external: `is_seed_internal(seed)` computes that once per run; `check_ssrf(url, seed_is_internal=...)` rejects a derived literal internal IP **and** resolves a derived hostname, rejecting it when *any* answer is internal ("internal" = not `ipaddress`'s `is_global`, plus an explicit `is_multicast` check — an allowlist, not named ranges, so it also catches shared/CGNAT space, e.g. cloud metadata endpoints outside `169.254.169.254`); `check_redirect(url, response, seed_is_internal=...)` re-applies that check to the URL a response landed on and to an unfollowed 301/308 `Location`. `guarded_fetch(url, seed_is_internal=..., max_tier=...)` (#240) replaces that preventive/post-hoc split for the httpx and curl_cffi tiers: `resolve_pinned` verifies and pins the address for EVERY hop *before* it is fetched (closing the DNS-rebinding TOCTOU and the curl_cffi post-hoc gap), via the `sni_hostname` extension on httpx and `CurlOpt.RESOLVE` on curl_cffi. The `easter_hunt` contrib, which can reach the Patchright tier, stays on the `check_ssrf`/`check_redirect` pair by owner decision (2026-11-14: keep the Patchright tier) and sets `RenderOptions.block_internal` for an external seed (#240 scope (b)), which pins the Patchright tier's connections through `_backends/_pinning_proxy.py` (#355), with WebRTC kept off UDP outside that proxy (#443); `hunt()`'s httpx/curl_cffi tiers stay unpinned; see `contrib/easter_hunt/orchestrator.py`'s docstring. `utils/sitemap.py` and `utils/discovery.py` (both already capped at `max_tier="curl_cffi"`) use `guarded_fetch`. |
| `retry.py` | `RetryPolicy` + `should_retry` + `Retry-After` parsing and capped backoff. |
| `errors.py` | Exception taxonomy: `FetchError` base (carries optional `status`/`headers`/`body_excerpt` diagnostics) + terminal `AuthRequired` / `GoneError` / `LegalBlock` + patchright-tier-only `BrowserCrashed` (render target crashed on every retry attempt, #183; the retry covers relaunches, not the first browser launch, whose failure is a plain `FetchError`, #312; a navigation that fails with a network error, a download or a guard block is a plain `FetchError` too, #392). |
| `search.py` | `search()` — web search through the optional `[search]` extra (`ddgs`, imported lazily); returns `SearchResult(title, url, snippet)` and drops hits whose URL holds a non-printable character. The requests are `ddgs`'s own (none of polyfetch's tiers, SSRF guard or throttle); result URLs are never fetched. |
| `cli.py` | Thin typer CLI: `fetch` / `bulk` / `discover` / `search`, plus the `devices` (list emulation presets), `doctor` (browser-tier Chromium check) and `takeover` (headed window a person drives, then saves the storage state, #59) utilities; opt-in `contrib` subcommands. |

## Invariants

- **Every tier returns the same typed `Response`.** Callers don't branch on backend; `Response.backend`
  records which tier served the request.
- **Terminal statuses raise in every tier** (401/407 → `AuthRequired`, 404/410 → `GoneError`, 451 →
  `LegalBlock`) — no retry, no escalation; 451 never reaches the fingerprint tiers (RFC 7725).
- **Escalation is fingerprint-only.** Only `FingerprintBlock` — a 403, a TLS handshake error (not a certificate verification failure, which is a plain `FetchError` on every tier, without retry — #393, #398; nor a server that doesn't speak TLS, a plain `FetchError` on httpx and curl_cffi — #399), or a suspected
  [soft block](../USING.md#errors--exit-codes) (#237, #354) — escalates along the
  active tier range (default httpx → curl_cffi → patchright; bounded by `min_tier`/`max_tier`); every
  other outcome returns or raises immediately. The soft-block check never retries within a tier first
  (an empty body or a challenge page is deterministic, not transient) and fires the same way on a pinned `--tier`.
- **Browser-tier controls stay on the browser tier.** `RenderOptions` (wait strategies, screenshots) is
  a no-op on the httpx / curl_cffi tiers; screenshots require the patchright tier.
- **`fetch()` never waits on a person.** Manual takeover is CLI-only (`polyfetch takeover`, `fetch --manual`); the library
  call stays non-interactive.
- **Core is horizontal.** Domain API wrappers and content extraction live in downstream packages that
  consume `fetch()`; `contrib/` extras are unsupported and never imported by core.
- **No unconditional network at import.** Fetching happens only inside `fetch()` / a backend `attempt()`.
- **Core `fetch()` never contacts a third party on its own.** It fetches only the URL it is given; the
  Wayback archive fallback (`utils/archive.py`, #332) is opt-in and lives outside `fetch()`.
- **polyfetch does no fingerprint spoofing** (no renderer overrides, JS patches or presets). `browser_args` is a pass-through. Camoufox stays outside the package: a separate Docker target, never a tier in the fallback chain ([#330](https://github.com/qte77/polyfetch-scrape/issues/330)).
- **Value objects are frozen dataclasses, not validation models.** `Response` / `RenderOptions` / `RenderAction` / `Screenshot` are `@dataclass(frozen=True, slots=True)` and `RetryPolicy` is `@dataclass(frozen=True)` — *outputs and config*, not an input-validation boundary. `Throttle` is the one deliberately stateful object (it tracks per-host timing behind a lock). polyfetch therefore uses **no `pydantic` / `pydantic-settings`** and **no env/global settings** (it's a library, not an app; configuration is explicit function parameters). Untrusted input is validated where it enters: `defusedxml` / `json` parsing and the shared `utils/_ssrf.py` SSRF guard (DNS-resolved, redirect-aware). **Estate decision ([#164](https://github.com/qte77/polyfetch-scrape/issues/164), ratified):** polyfetch stays pydantic-free at the substrate; downstream consumers own their own config choice and may adopt `pydantic-settings` (as `analyze-stock-kpi` does) without that propagating back into core. The divergence is intentional, not accidental — a library's value objects are outputs, an app's are an input-validation boundary.
- **polyfetch owns the substrate, not app-specific e2e.** The engine + the `new_context()`-time knobs + shared plumbing (install/teardown/capture/SSRF) are core; per-app walks, selectors, and assertions belong to the consumer (see the ownership line above).
