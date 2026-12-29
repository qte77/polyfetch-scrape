# Roadmap

## 0.1.0 — HTTP Client

`httpx`-based HTTP client with retry logic and typed responses.

**Status:** shipped.

**Goals**:

- Sync `httpx` client wrapper (there is no async API)
- Configurable retry with backoff
- Typed response model (status, headers, body, content-type)

## 0.2.0 — TLS Fallback

`curl_cffi` TLS-fingerprint fallback for sites that block standard TLS stacks.

**Status:** shipped.

**Goals**:

- Drop-in fallback when `httpx` receives 403 or a TLS error (429 is retried, not escalated)
- Browser TLS profile selection (chrome, firefox)
- Unified response type shared with 0.1.0 client

## 0.3.0 — JS-Render Fallback

Patchright (headless-browser) fallback for pages requiring JavaScript execution.

**Status:** shipped.

**Goals**:

- Triggered automatically when curl_cffi fallback also fails
- Wait-for-selector + full-page HTML extraction
- Shared response type; caller receives same structure regardless of backend

## 0.3.x — Status-Code Taxonomy & Header Hygiene

Patch-stage refinements to the existing three-tier fallback so that
non-fingerprint failure modes (auth, gone, rate-limit, legal block) are
handled per RFC 9110 semantics instead of being retried/escalated blindly.

**Status:** complete. #26, #27, #28, #29, #30, and #34 had shipped by 2026-07; #31
(surfacing permanent redirects) closed on 2026-07-03.

**Goals** (each tracked as its own issue):

- Send `Accept` and `Accept-Language` defaults from the httpx tier — [#26](https://github.com/qte77/polyfetch-scrape/issues/26)
  ([RFC 9110 §12.5.1](https://datatracker.ietf.org/doc/html/rfc9110#section-12.5.1),
  [§12.5.4](https://datatracker.ietf.org/doc/html/rfc9110#section-12.5.4))
- Split exception types: add `AuthRequired` (401/407) and `GoneError` (404/410)
  alongside `FingerprintBlock` and `FetchError` — [#27](https://github.com/qte77/polyfetch-scrape/issues/27)
- Don't retry terminal 4xx (401/404/410/451) inside `_attempt_once` — [#28](https://github.com/qte77/polyfetch-scrape/issues/28)
- Respect `Retry-After` header on 429/503 before falling back to exponential backoff — [#29](https://github.com/qte77/polyfetch-scrape/issues/29)
  ([RFC 9110 §10.2.3](https://datatracker.ietf.org/doc/html/rfc9110#section-10.2.3))
- Treat 451 distinctly — don't escalate to fingerprint tiers — [#30](https://github.com/qte77/polyfetch-scrape/issues/30)
  ([RFC 7725](https://datatracker.ietf.org/doc/html/rfc7725))
- Surface permanent redirects (301/308) on `Response` so callers can update
  stored URLs — [#31](https://github.com/qte77/polyfetch-scrape/issues/31)
  ([RFC 9110 §15.4.2](https://datatracker.ietf.org/doc/html/rfc9110#section-15.4.2),
  [RFC 7538](https://datatracker.ietf.org/doc/html/rfc7538))
- Document the taxonomy in `docs/scraping-landscape.md` — [#34](https://github.com/qte77/polyfetch-scrape/issues/34)

## Beyond — core directions (themes, not domains)

polyfetch-scrape is a **horizontal fetch toolkit**. Domain API wrappers
(arXiv, USPTO/patents, GitHub, legislation…) and LLM-ready extraction are **out of
scope** — they belong in downstream packages that consume `fetch()` (e.g.
`gha-rxiv-feed-action`; a USPTO adapter — see
[#89](https://github.com/qte77/polyfetch-scrape/issues/89)), never in core.
The same goes for turning a site into its own API: an adapter that calls a site's JSON
endpoints directly, instead of rendering its pages, is downstream code too. Core's part is
finding those endpoints (`render_session(capture_network=True)` and `s.network_log`, or a HAR via
`record_har_path`; see [`docs/scripting.md`](scripting.md)) and then calling them with `fetch()`
(`headers`, plus a `json` or `content` body). Core doesn't generate or ship per-site adapters
([#320](https://github.com/qte77/polyfetch-scrape/issues/320)).

Core themes (all shipped; open work is tracked in the issues):

- **Status-code completeness** — [x] shipped: permanent redirects (301/308) surfaced as `Response.permanent_redirect_to` ([#31](https://github.com/qte77/polyfetch-scrape/issues/31)) and in `fetch` / `bulk --json` ([#188](https://github.com/qte77/polyfetch-scrape/issues/188))
- **Request bodies** — [x] shipped: POST/PUT via `json` / `content` in `fetch()` (httpx/curl tiers) — [#46](https://github.com/qte77/polyfetch-scrape/issues/46)
- **Browser-tier depth** — [x] shipped: screenshots ([#68](https://github.com/qte77/polyfetch-scrape/issues/68); base64 inline in `fetch --json` [#105](https://github.com/qte77/polyfetch-scrape/issues/105)) + wait strategies / client-hydrated values ([#67](https://github.com/qte77/polyfetch-scrape/issues/67)) + scripted interactions ([#71](https://github.com/qte77/polyfetch-scrape/issues/71)) + opt-in console/network-failure capture ([#118](https://github.com/qte77/polyfetch-scrape/issues/118)) + interactive multi-step `render_session` ([#117](https://github.com/qte77/polyfetch-scrape/issues/117)) + named multi-screenshots ([#119](https://github.com/qte77/polyfetch-scrape/issues/119)) via `RenderOptions` / `render_session` + device/viewport/color-scheme/user-agent/locale emulation and VP8 video recording ([#162](https://github.com/qte77/polyfetch-scrape/issues/162)) + custom device bundles (`device={...}` / `fetch --device-json`) and preset listing (`polyfetch devices`) ([#191](https://github.com/qte77/polyfetch-scrape/issues/191)) + a `type` action verb that fires real key events for framework-controlled inputs ([#177](https://github.com/qte77/polyfetch-scrape/issues/177)) + opt-in HAR recording (`--har-out`, [#229](https://github.com/qte77/polyfetch-scrape/issues/229)) + a headed launch option (`headless=False` / `--headed`, [#190](https://github.com/qte77/polyfetch-scrape/issues/190)) + a performance-trace recipe in `docs/scripting.md` ([#230](https://github.com/qte77/polyfetch-scrape/issues/230)) + a `read_only` guard that aborts writes and off-scope navigation ([#311](https://github.com/qte77/polyfetch-scrape/issues/311)) + Chromium launch-arg pass-through (`browser_args` / `--browser-arg`, [#333](https://github.com/qte77/polyfetch-scrape/issues/333)) + a `RenderSession.fingerprint_report()` diagnostic of what the page sees ([#179](https://github.com/qte77/polyfetch-scrape/issues/179)) + an opt-in `block_internal` guard that keeps the browser off internal addresses ([#240](https://github.com/qte77/polyfetch-scrape/issues/240)), pinned through a local SOCKS5 proxy so DNS rebinding and redirect hops are covered ([#355](https://github.com/qte77/polyfetch-scrape/issues/355))
- **Politeness & control** — [x] shipped: min/max tier range (`min_tier`/`max_tier` — cap escalation or force a tier) [#80](https://github.com/qte77/polyfetch-scrape/issues/80); per-host polite throttle (`Throttle` / `bulk --delay`) [#49](https://github.com/qte77/polyfetch-scrape/issues/49); opt-in robots.txt check (`utils.robots.is_allowed`, RFC 9309) [#147](https://github.com/qte77/polyfetch-scrape/issues/147)
- **Operational tooling** — [x] shipped: `polyfetch doctor [--fix]` checks (and can install) the browser-tier Chromium — handy when borrowing this venv, where the Chromium cache can get wiped ([#145](https://github.com/qte77/polyfetch-scrape/issues/145)); a non-root container image (`docker build --target polyfetch .`, Chromium + Xvfb, built and smoke-tested in CI; [#331](https://github.com/qte77/polyfetch-scrape/issues/331)); `doctor` also prints available memory and warns below 2 GiB ([#183](https://github.com/qte77/polyfetch-scrape/issues/183)); a fallback-chain benchmark harness in `contrib` (`make bench`, [#368](https://github.com/qte77/polyfetch-scrape/issues/368))
- **Generic crawl utility** — [x] shipped: sitemap.xml URL discovery (`utils.sitemap.fetch_sitemap_urls` — index recursion, gzip, `defusedxml`, SSRF-guarded) [#33](https://github.com/qte77/polyfetch-scrape/issues/33); structured-source discovery (`utils.discovery.discover` / `polyfetch discover` — sitemaps/feeds/`llms.txt`/JSON-LD entrypoints, soft-404-guarded) [#135](https://github.com/qte77/polyfetch-scrape/issues/135); a page's parsed JSON-LD blocks (`utils.discovery.json_ld_blocks` / `fetch --jsonld`) [#314](https://github.com/qte77/polyfetch-scrape/issues/314); a page's or HAR's embedded video URLs (`utils.discovery.media_urls` / `har_media_urls`) [#282](https://github.com/qte77/polyfetch-scrape/issues/282)
- **Manual takeover** — [x] shipped: `polyfetch takeover URL --save-state FILE` opens a headed window for a person to pass a bot check and saves the session for `fetch --storage-state`, and `fetch --manual` opens it itself when the last tier is blocked, then retries once ([#59](https://github.com/qte77/polyfetch-scrape/issues/59)); `takeover --profile DIR` / `render_session(user_data_dir=...)` keep a whole browser profile across runs for sites that rotate single-use tokens ([#292](https://github.com/qte77/polyfetch-scrape/issues/292)); a headed launch with no display now says so instead of pointing at `doctor`
- **Last-resort sources** — [x] shipped: opt-in Wayback Machine fallback for public pages (`utils.archive.fetch_archived` / `fetch --archive-fallback`; reads the newest existing capture, no `/save/` for now) [#332](https://github.com/qte77/polyfetch-scrape/issues/332). Also an optional `camoufox` Docker target, a separate image outside the package and never in the fallback chain ([#330](https://github.com/qte77/polyfetch-scrape/issues/330), licence review in [`scraping-landscape.md`](scraping-landscape.md#camoufox-licence-review-2026-12-10-330--331)). One caller-supplied forward proxy on every tier (`fetch(proxy=)` / `fetch --proxy`, no rotation) [#228](https://github.com/qte77/polyfetch-scrape/issues/228).
