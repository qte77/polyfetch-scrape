<!-- markdownlint-disable MD024 no-duplicate-heading -->
# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html).

**Types of changes**: Added, Changed, Deprecated, Removed, Fixed, Security.

Per-PR changes are staged as [scriv](https://scriv.readthedocs.io/) fragments in
`changelog.d/` and collected here on release (`make changelog_new` to add one).

<!-- scriv-insert-here -->

## [0.20.0] - 2026-12-29

### Added

- `make bench` and `make bench_summary` run and compare the #368 benchmark: the fallback chain against String's 100-URL list, read from a path you pass in (`polyfetch_scrape.contrib.bench`). A URL passes on a 2xx with no error and the expected text, ignoring case; a challenge page gets its own column instead. Each run records the polyfetch commit, package versions, the list's sha256, the mode (headless, headed, proxy) and a per-URL result. A proxy URL is read from an env var and never recorded.

- `polyfetch doctor` prints the memory available on glibc Linux (`MemAvailable` from `/proc/meminfo`) before probing Chromium, and warns on stderr below 2 GiB. The line is advisory: it never changes the exit code, and it is skipped where `/proc/meminfo` can't be read. It reads host memory, so a cgroup or `ulimit -v` limit is not seen. USING.md gains a short memory note ([#183](https://github.com/qte77/polyfetch-scrape/issues/183)).

- CI fails when a new commit holds an email address or phone number, in its author, message or added lines (shared `contact-data` action from `qte77/.github`; `tests/` is skipped).

- Web search through an optional `[search]` extra ([ddgs](https://github.com/deedy5/ddgs)):
  `search(query, max_results=10)` returns `SearchResult(title, url, snippet)` objects, with
  `polyfetch search QUERY [--max N] [--json]` and `make search Q="..."`. Result URLs are not
  fetched. See USING.md, "Search, then fetch".

### Changed

- `make bench` checks that Chromium starts (headed with `HEADED=1`) before it fetches anything, and stops with exit 2 and a `make doctor` hint if it doesn't. A run without a browser used to finish with a low score that looked real ([#368](https://github.com/qte77/polyfetch-scrape/issues/368)).

- Finished plans 011–014 and the easter-hunt plan moved to `docs/plans/archive/`. Stale lines fixed in the roadmap, glossary, `CONTRIBUTING.md` (public names, a `make screencast` row) and plan 010, and dead `lychee.toml` excludes dropped.

- Docs: the console-capture caveat and the soft-block definition now have one home in `USING.md`,
  which the other docs link to; the `CONTRIBUTING.md` quick start is shorter.

### Removed

- `examples/structured_source_discovery.py`, which nothing referenced; `polyfetch discover` and `utils.discovery.discover()` cover it.

- The random User-Agent pool in `utils/http_ua` (`USER_AGENTS`, `pick_user_agent`); no backend used it. `STABLE_USER_AGENT` keeps its value.
- `examples/render_screenshot.py`. `make render` now calls `polyfetch fetch`: it requires `URL` and writes `viewport.png` to `OUT` (default `examples/screenshots/`).

### Fixed

- A malformed URL from a fetched page, robots.txt or sitemap (an unclosed IPv6 bracket such as `http://[oops`, a host that changes under NFKC normalisation, a port out of range) no longer aborts the whole call with a bare `ValueError`, which also lost the valid URLs around it. `discover()` skips the bad feed `href` or robots.txt `Sitemap:` line and keeps the rest. `fetch_sitemap_urls()` drops a bad child sitemap and keeps the other children; for an external seed it refuses the child before fetching it. A redirect `Location` that won't parse (on a 301, 302, 303, 307 or 308) is refused, never followed, as a `FetchError`, so these callers treat it like an absent source, and `hunt` / `polyfetch hunt` skips that URL and scans the other seeds. `fetch(..., throttle=...)` (and `polyfetch bulk --delay`) now reports a malformed URL as a `FetchError`, the same as without a throttle, so one bad line no longer stops the run ([#483](https://github.com/qte77/polyfetch-scrape/issues/483)).

- Docs corrections: the scripting cookbook no longer promises page `console.*` or uncaught-JS capture on the patchright tier, and its HAR warning covers logged-in sessions; `should_retry` is documented and, with `Throttle`, listed as public; the roadmap says the TLS fallback starts on 403, not 429; `min_interval` below 0 is documented as an error; stale code comments and an issue pointer are updated.

- Docs and package description no longer promise page-script console or JS-error capture: on the
  browser tier only browser-generated console errors arrive.
- Docs: corrected what `block_internal` covers, the public engine names, the soft block as a tier-2
  trigger, the `easter-hunt scan` command name and the description of the default User-Agent.

## [0.19.0] - 2026-12-26

### Added

- `render_session(user_data_dir=DIR)` keeps a Chromium profile in `DIR` across runs, for sites whose single-use session tokens rotate, so a saved storage state goes stale after one run. It refuses `storage_state`, `read_only` and `block_internal` together with a profile. `polyfetch takeover URL --profile DIR` is an alternative to `--save-state` (exactly one of the two). The profile holds credentials for every site used in it: keep it private (`chmod 700`), see `USING.md` ([#292](https://github.com/qte77/polyfetch-scrape/issues/292)).

- `utils.discovery.media_urls(html, base_url)` lists a page's embedded video URLs from `og:video`
  meta tags, `<video>`/`<source>` tags and JSON-LD `VideoObject` `contentUrl`, resolved and
  deduplicated. `utils.discovery.har_media_urls(har)` lists a HAR's video and HLS/DASH manifest
  responses, keeping each query string. Both are pure (no fetch, no download). The "Embedded
  video" recipe in `docs/scripting.md` now calls them instead of a hand-written parser and a `jq`
  filter (#282).

### Fixed

- The `camoufox` Docker target takes an optional `github_token` build secret for `camoufox fetch`, which otherwise asks the GitHub API without a token and can hit the anonymous rate limit. CI passes its read-only job token; the secret is mounted only for that step and not kept in the image. A build without it fetches anonymously, as before ([#474](https://github.com/qte77/polyfetch-scrape/issues/474)).

- Patchright tier: a challenge page served with a `2xx` status that makes a render action or wait time out (`--wait-for-selector`, `--wait-for-function`, or a scripted action such as `click`, `fill` or `wait_for_selector`) is now reported as a suspected soft block (`FingerprintBlock` on the last tier), not as a timeout, so `fetch --manual` opens its window. Any other timeout, including one where the page can't be read afterwards, raises the same timeout error as before (#478).

## [0.18.0] - 2026-12-25

### Added

- `polyfetch fetch --read-only` and `--block-internal` set the browser tier's existing
  `read_only` and `block_internal` guards from the command line. Combinations they
  contradict are usage errors (exit 2) before anything is fetched: either flag when the
  tier range excludes patchright (as with `--browser-arg`); `--read-only` with a
  method other than GET or HEAD, or with a request body; `--block-internal` with `--proxy`
  (or `POLYFETCH_PROXY`), or with a proxy or WebRTC policy flag in `--browser-arg`.
  ([#311](https://github.com/qte77/polyfetch-scrape/issues/311))

- `polyfetch fetch --manual` ([#59](https://github.com/qte77/polyfetch-scrape/issues/59)): when the last tier ends on a block (a `403`) or a suspected challenge page, opens a headed window so a person can pass it (Enter, or `--wait-for-function`), then retries once, headed, on the patchright tier with that session. The window uses the request's emulation, `--storage-state` and `--block-internal`; the session stays in a temporary directory that is deleted after the retry, and the prompt goes to stderr. A usage error (exit `2`) with a tier range ending below patchright, a non-GET method or a request body, `--archive-fallback`, `--read-only`, `--proxy` (or `POLYFETCH_PROXY`) or `--browser-arg`. CLI-only: `fetch()` still never waits on a person.

### Changed

- `render_session(device=...)` is typed to accept a custom device mapping as well as a preset name, as `RenderOptions(device=...)` already does at runtime.

## [0.17.2] - 2026-12-23

### Security

- Browser tier: a proxy set only in the environment (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` or `SOCKS_SERVER`) now also launches Chromium with `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`. Chromium on Linux sends the page through that proxy, but a page's WebRTC STUN request still went out over UDP from the real address (e2e-tested on Chromium 156 with `HTTP_PROXY`). Covers `fetch()` and `render_session()`. `NO_PROXY` does not lift the flag; a policy flag the caller passes in `browser_args` is kept instead ([#457](https://github.com/qte77/polyfetch-scrape/issues/457)).

## [0.17.1] - 2026-12-22

### Fixed

- `render_session` now navigates in two steps like `fetch` (#446): it waits for the response, then for `wait_until`. A page that answers 4xx/5xx and never reaches that load state, such as a polling challenge under `networkidle`, now raises a `FetchError` that names the status (`.status` is set) instead of a bare "navigation timed out". Pages that load open the session as before ([#453](https://github.com/qte77/polyfetch-scrape/issues/453)).

### Security

- `RenderOptions(block_internal=True)` / `render_session(..., block_internal=True)` now also keeps WebRTC off UDP outside its pinning proxy. That proxy carries TCP only, so a page could still send a WebRTC STUN request over UDP to an internal host. Chromium is now launched with `--force-webrtc-ip-handling-policy=disable_non_proxied_udp` under `block_internal`, which stops that request (e2e-tested; WebRTC over TCP, QUIC and WebTransport are not tested) ([#443](https://github.com/qte77/polyfetch-scrape/issues/443)). A `--force-webrtc-ip-handling-policy` flag in `browser_args` together with `block_internal` now raises `ValueError`.

- With `fetch(proxy=...)` / `--proxy`, the browser tier now launches Chromium with WebRTC kept off UDP outside the proxy, so a page's STUN request no longer reveals your real IP (e2e-tested on one Chromium build); `--force-webrtc-ip-handling-policy` in `browser_args` is refused together with a proxy ([#451](https://github.com/qte77/polyfetch-scrape/issues/451)).

- The `browser_args` refusals (a proxy flag or `--force-webrtc-ip-handling-policy` with `block_internal`, or with `fetch(proxy=...)`) now also catch the single-dash spelling such as `-proxy-server`, which Chromium accepted on one build checked, and ignore surrounding whitespace. In that probe a single-dash flag did not override a per-context proxy or the WebRTC flag polyfetch appends, so this aligns the guards with what Chromium parses rather than closing a seen bypass ([#452](https://github.com/qte77/polyfetch-scrape/issues/452)).

## [0.17.0] - 2026-12-19

### Added

- `fetch(proxy=...)` and `polyfetch fetch --proxy URL` (env `POLYFETCH_PROXY`) send every tier through one caller-supplied `http://[user:password@]host[:port]` forward proxy, for sites that block the egress IP on every tier ([#228](https://github.com/qte77/polyfetch-scrape/issues/228)). Credentials go to each library in their own fields, never inside a URL, and errors never repeat the proxy URL. `HTTP(S)_PROXY` and `NO_PROXY` don't apply while it is set. Refused before any request: an `https://`/`socks5://` or malformed proxy URL, a pin (`pinned_ip`/`pinned_host`), `RenderOptions(block_internal=True)` (pass `block_internal=False` to use the proxy without that guard), a proxy flag in `browser_args`, and on the CLI `--archive-fallback`, whose archive read would go around the proxy. No rotation or pools.

### Fixed

- Patchright tier: with `wait_until="networkidle"`, a challenge page that keeps polling now reports its 403 block (status, headers, body excerpt) instead of timing out on every attempt. The status is checked when the navigation commits, before the requested load state is awaited ([#446](https://github.com/qte77/polyfetch-scrape/issues/446)).

## [0.16.0] - 2026-12-18

### Changed

- `RenderOptions(block_internal=True)` with a proxy flag in `browser_args` (`--proxy-server`,
  `--proxy-pac-url`, `--no-proxy-server`) now raises `ValueError`, since that flag would replace
  the pinning proxy.

### Security

- `RenderOptions(block_internal=True)` / `render_session(..., block_internal=True)` now also
  pins the browser's connections ([#355](https://github.com/qte77/polyfetch-scrape/issues/355)).
  The context goes through a local SOCKS5 proxy on `127.0.0.1` that resolves each host once with
  the shared SSRF guard and connects to that exact address. DNS rebinding and redirect hops to an
  internal address (including link-local metadata such as `169.254.169.254`) are now refused; the
  route guard stays as the early layer. WebRTC is still not covered.

## [0.15.1] - 2026-12-17

### Fixed

- `fetch()` and `render_session()` reject a NaN or infinite `timeout` up front with a `FetchError`, as they now do a negative one; before, `fetch()` raised a raw `ValueError` or `OverflowError` and `render_session()` passed a negative value to the browser. `takeover --timeout` takes only 0 or more, like `fetch` and `bulk` (#424).

## [0.15.0] - 2026-12-16

### Added

- `polyfetch bulk --max-bytes N` caps each fetch's body, as `fetch --max-bytes` does (#416).

### Changed

- The browser launch-failure message now says Chromium failed to start and names a memory or address-space limit as a possible cause, alongside a missing browser (#183).

## [0.14.2] - 2026-12-16

### Fixed

- A non-2xx response whose body doesn't decode as its `Content-Encoding` says now keeps its status on httpx and curl_cffi: a 403 escalates, a 503 is retried, a 404 is a `GoneError` and a 3xx is followed, as with a body that decodes. The body ends where decoding failed, often empty. Since 0.14.1 such a response ended as a plain `FetchError` at the first attempt. A 2xx body that doesn't decode is still a `FetchError`. ([#417](https://github.com/qte77/polyfetch-scrape/issues/417))

## [0.14.1] - 2026-12-15

### Fixed

- A response body that doesn't decode as its `Content-Encoding` says (e.g. `gzip` on data that isn't gzip) is now a plain `FetchError` at the first attempt on httpx and curl_cffi, with no retry and no escalation. httpx used to raise a raw `httpx.DecodingError`, which also stopped a whole `polyfetch bulk` run, and curl_cffi retried it. ([#411](https://github.com/qte77/polyfetch-scrape/issues/411))

- A negative `timeout` is now rejected up front with a `FetchError`, like `max_bytes` and `max_redirects`; on the httpx tier it raised a raw `ValueError`. The CLI's `--timeout` on `fetch` and `bulk` takes only 0 or more, so `bulk --timeout -1` is a usage error (exit 2) and no longer stops the run on the raw `ValueError` ([#412](https://github.com/qte77/polyfetch-scrape/issues/412)).

## [0.14.0] - 2026-12-15

### Changed

- **Breaking:** `fetch()` now follows redirects on the httpx and curl_cffi tiers by default, up to 10 hops; one hop more raises `FetchError` (`too many redirects`). Before, neither tier followed, and a `302` came back with its target in `redirect_to`. New `fetch(follow_redirects=False, max_redirects=N)` and `polyfetch fetch --no-follow` / `--max-redirects N` control it; `bulk` always follows. Only a body-less `GET`/`HEAD` to an `http`/`https` `Location` is followed. Each hop's target is checked against the SSRF guard first, so an external seed redirected to an internal address raises `FetchError`; the hop is checked, not pinned, so a name that re-resolves between the check and the connect is not covered. `Authorization`, `Proxy-Authorization`, `Cookie` and a caller-set `Host` are dropped once a hop changes scheme, host or port (other headers are still sent), and no cookie jar carries `Set-Cookie` between hops ([#354](https://github.com/qte77/polyfetch-scrape/issues/354)).
- `permanent_redirect_to` on a followed chain is the end of the unbroken run of 301/308 redirects from the first hop, so it is the URL to store; a chain that starts with a temporary redirect sets none ([#354](https://github.com/qte77/polyfetch-scrape/issues/354)).
- `redirect_to` and `permanent_redirect_to` are now absolute URLs: a relative `Location` is resolved against the URL that answered ([#354](https://github.com/qte77/polyfetch-scrape/issues/354)).

- `fetch()` caps a body read into memory at `max_bytes`, by default 100 MiB, counted after decompression; `polyfetch fetch --max-bytes N` sets it and `0` turns it off ([#395](https://github.com/qte77/polyfetch-scrape/issues/395)). Past the cap the read stops and the fetch raises `FetchError`, without a retry or a tier escalation, so an endless or decompression-bomb response can no longer fill memory. On the patchright tier the rendered page is checked once the render is done. `stream_to` / `--output` is not capped. The httpx and curl_cffi tiers now read every body in chunks; on curl_cffi every request carries the whole-transfer timeout a streamed one already had, so `timeout` still caps the whole transfer.

- On the httpx tier `timeout` now bounds the whole attempt, as it already did on curl_cffi, instead of each read: a body that arrives a byte at a time can no longer run far past it ([#394](https://github.com/qte77/polyfetch-scrape/issues/394)). The deadline is checked as each body chunk arrives, so a stall right at the deadline can still run to about twice `timeout`. On the patchright tier `timeout` still bounds each browser step. The docs now spell out what `timeout` means on each tier, and `polyfetch fetch` / `bulk` `--timeout` have help text.

### Fixed

- A rejected server certificate now ends at the first attempt on the curl_cffi and patchright tiers too, as on httpx since [#393](https://github.com/qte77/polyfetch-scrape/issues/393): a plain `FetchError`, chained to the backend error, instead of `max_attempts` retries against the same certificate ([#398](https://github.com/qte77/polyfetch-scrape/issues/398)). curl_cffi says `server certificate verification failed`; patchright fails fast on every `net::ERR_CERT_*` code. Patchright also fails fast on `net::ERR_UNSAFE_PORT`, a port Chromium refuses before connecting. `net::ERR_ABORTED` is still retried, because Chromium also gives it for interrupted navigations that can succeed on a retry.

- An `https://` URL whose server doesn't answer with TLS (`WRONG_VERSION_NUMBER`, usually plain HTTP on that port or a cleartext proxy) now ends at the first attempt on httpx and curl_cffi with a plain `FetchError` saying `the server did not answer with TLS`. Before, httpx treated it as a fingerprint block and escalated to curl_cffi, which retried the same failure ([#399](https://github.com/qte77/polyfetch-scrape/issues/399)). Other TLS handshake errors still escalate.

- A redirect `Location` that can't be parsed no longer escapes `fetch()` as a parser's own exception: a broken IPv6 host (`http://[::1/`) on the curl_cffi tier raised a bare `ValueError`, and a `Location` httpx can't parse (`javascript:alert(1)`) raised `httpx.InvalidURL`, with following on or off. Both now return the 3xx or raise `FetchError`; see `docs/api-reference.md` for the per-tier difference ([#354](https://github.com/qte77/polyfetch-scrape/issues/354)).
- `redirect_to` and `permanent_redirect_to` are set only on a redirect status (301, 302, 303, 307, 308). A `Location` header on a `300` or `304` set `redirect_to` before ([#260](https://github.com/qte77/polyfetch-scrape/issues/260)).

- `timeout=0` on the httpx tier failed every request at once, with a connect error, because httpx put the socket in non-blocking mode. It now means no limit, as on curl_cffi and patchright ([#394](https://github.com/qte77/polyfetch-scrape/issues/394)).

## [0.13.0] - 2026-12-14

### Added

- Docs: the embedded-video recipe in `docs/scripting.md` now says to try yt-dlp first (`uvx yt-dlp -O url "<page-url>"`; not a dependency), and adds a HAR step for players that use a `blob:` source, where the manifest URL appears only as a network request (#282). USING.md points to it.

- Docs: USING.md "Bot checks and challenges" gains two recipes for when every tier fails, with no code change: fetching through a reader URL you choose (Jina Reader, `https://r.jina.ai/<url>`, with its 20-a-minute keyless limit, its `200`-wrapped challenge pages and its cache), and a short wrapper that hands a blocked URL to a hosted vendor client you pick, while keeping the terminal errors (`401`/`407`, `404`/`410`, `451`) out. Both return the service's copy, not the origin's bytes (#366 step 1).

- `docs/glossary.md`: plain definitions of 22 terms the docs use (tier, curl_cffi, JA3, CDP, isolated world, soft block, storage state, SSRF and more), each pointing to where polyfetch handles it. USING.md links each term on first use; README links the page under References.

### Changed

- CI: a new push to a pull request now cancels that PR's older Test, Lint MD and Links, and Docker runs, so superseded commits stop using runner time. Scheduled and manual runs are never cancelled. The Test job also gets a 15-minute timeout.

- Docs: USING.md "Bot checks and challenges" now waits for the real page's content (`--wait-for-selector`) instead of a vendor's challenge title, which works whatever the vendor; the "Just a moment..." title check stays as the Cloudflare example. It names Cloudflare's `cf-mitigated: challenge` header as the way to recognise its challenge, and says a challenge depends on the client and egress IP, so test from the host that will run the job. `docs/scraping-landscape.md` records the 2026-12-12 probe behind that.

- A small (at most 32 KiB) 2xx challenge page on a `GET` is now a suspected soft block, like an empty 2xx body: it escalates to the next tier, and the last tier (or a pinned `--tier`) raises `FingerprintBlock` instead of returning the page. A page is recognised by structure only: the AWS WAF `x-amzn-waf-action: challenge` header, the AWS challenge container and `challenge.js`, an Akamai `bm-verify=` meta refresh, the Akamai `sec-cpt-if` and Imperva `interstitial-inprogress` element ids, and a `/validateCaptcha` form action. On by default, no flag; with `stream_to` only the header is checked ([#354](https://github.com/qte77/polyfetch-scrape/issues/354)).

- The `read_only` and `block_internal` guards abort requests with `net::ERR_BLOCKED_BY_CLIENT` instead of the default `net::ERR_FAILED`, so their blocks are distinguishable from network failures, including in `network_failures` ([#392](https://github.com/qte77/polyfetch-scrape/issues/392)).

### Fixed

- Docs: USING.md, `docs/scripting.md` and AGENT_LEARNINGS.md said page-script globals can't be read through `page.evaluate` on the browser tier. They can: Patchright's `isolated_context=False` runs the call in the page's main world. The docs now show it and say why the isolated default stays the norm.

- The weekly Canonical probe had failed every run since 2026-10-05: the unit tests' DNS stub, which replaces `socket.getaddrinfo` for the whole test run, also applied to the real-network e2e tests, so they connected to the stub address and timed out. e2e tests now use the real resolver; unit tests still never resolve real names.
- The probe now runs under `xvfb-run -a`, so the headed-launch e2e test runs instead of skipping for lack of a display. `test_fingerprint_report_matches_main_world_native_getters`, which had never run in CI, read the window size while the page was still loading and failed intermittently; it now reads it at the same moment as the report.

- On the httpx tier, a certificate verification failure (self-signed, expired or wrong host) now raises a plain `FetchError` at the first attempt and ends the chain. Before, it was retried, classed as a `FingerprintBlock` and escalated to curl_cffi, which rejects the same certificate. TLS handshake errors still escalate as before ([#393](https://github.com/qte77/polyfetch-scrape/issues/393)).

- Patchright tier: a navigation that fails with a network error, a download or a guard block is now a plain `FetchError`, chained to the Patchright error, instead of the raw Patchright `Error` escaping `fetch()` ([#392](https://github.com/qte77/polyfetch-scrape/issues/392)). A network error (`net::ERR_*`) is retried like a navigation timeout. A URL that starts a file download, or a navigation the `read_only` / `block_internal` guard blocked, fails at once. `render_session` raises the same `FetchError` when its first navigation fails.

### Security

- The SSRF guard now blocks five IPv6 ranges that Python's `is_global` calls global on every version checked (3.11, 3.12, 3.13 and 3.14): SRv6 SIDs `5f00::/16`, the dummy prefix `100:0:0:1::/64`, site-local `fec0::/10`, and the two obsolete forms that embed an IPv4 address, IPv4-compatible `::/96` and IPv4-translated `::ffff:0:0:0/96`. The two IPv4-embedding ranges are blocked whole, whatever IPv4 they carry (#364).

## [0.12.0] - 2026-12-11

### Added

- `fetch()` gains opt-in `pinned_ip`/`pinned_host` kwargs (httpx and curl_cffi tiers
  only; raises `FetchError` on the patchright tier, or when only one of the pair is
  given). `polyfetch_scrape.utils._ssrf.resolve_pinned()` returns the externally-
  verified address a hostname resolved to, instead of only a pass/raise verdict, and
  `guarded_fetch()` checks, pins, and connects to that address for every redirect hop
  before it is fetched — closing the DNS-rebinding TOCTOU and the curl_cffi
  post-hoc-only redirect check for the three call sites already capped at
  `max_tier="curl_cffi"` (`utils/sitemap.py`'s `_fetch_and_parse`, `utils/discovery.py`'s
  `_fetch` and `_fetch_status`). `check_ssrf`/`check_redirect` stay exported and
  behaviourally unchanged (#240).

- `fetch()` gains opt-in `stream_to=Path` (httpx and curl_cffi tiers): a 2xx body is
  written to disk in chunks instead of being held in memory, through a temp file in the
  target's directory that is moved onto the target only after a complete, non-empty
  transfer, so a failed download never leaves a partial file there. `Response` gains
  `saved_to`, `saved_size` and `saved_sha256`; `body` is `b""` when streaming. The
  patchright tier raises `FetchError`; an unfollowed 3xx is returned without saving; error
  bodies are read only up to the diagnostics excerpt; on the curl_cffi tier a streamed
  fetch, error bodies included, ends at about `timeout` like a buffered one, through
  libcurl's whole-transfer timeout plus a between-chunks check (#261). The CLI flag `polyfetch fetch URL --output FILE` (`-o`) uses it: exit 1 and no partial file on any failure, an unfollowed redirect or a 304 included; `--json` reports `saved_to`, `saved_size` and `saved_sha256` (#303).

- `USING.md` "Bot checks and challenges": how to recognise a JavaScript bot check, a combined headed browser-tier recipe, session reuse with `--storage-state`, and the routes left when nothing works, including Wayback Machine traps to avoid until the archive fallback lands (#329).

- `RenderOptions.browser_args` and the repeatable `fetch --browser-arg=FLAG` pass extra Chromium command-line flags through to the patchright-tier launch, unchanged and unvalidated (e.g. `--lang=de`, or `--disable-dev-shm-usage` on a host with a small `/dev/shm`). `fetch()` raises `ValueError` (CLI: usage error) when the tier range excludes patchright, instead of ignoring them (#333).

- `make setup`: the one setup entry point. It checks that `uv` is present, then syncs the dev dependencies; idempotent, non-interactive and without sudo. The polyforge-orchestrator host runs it for this repo on every attach (#318).

- `polyfetch fetch <url> --json --jsonld` adds the page's parsed JSON-LD blocks to the JSON summary as `jsonld`, and `json_ld_blocks(html)` in `polyfetch_scrape.utils.discovery` does the same from Python. Malformed blocks and blocks over 256 KB are skipped, and at most 32 are returned. A `200` page behind an in-page sign-in modal often carries its content there; USING.md now says so (#314).

- `RenderOptions(read_only=True)` and `render_session(..., read_only=True)` survey an untrusted page without changing anything: every request of the browser context is routed, non-GET requests and top-level navigation outside the start URL's scope (another scheme, host or port, or a path outside its prefix) are aborted, and service workers are blocked. A redirect the browser follows after an allowed request and WebSocket traffic are not covered. Recipe in `docs/scripting.md` (#311).

- `polyfetch fetch --archive-fallback` and `utils.archive.fetch_archived`: when every tier fails, read the newest existing Wayback Machine capture of a public page instead (#332). Opt-in; it sends the URL to the Internet Archive, so it refuses query strings, fragments, credentials, `--storage-state`, local names and internal hosts (exit `2`), and never falls back on `401`/`404`/`410`/`451`. `--json` adds `archived_at` and `archive_url` on an archived result, and `archive_error` when the fallback fails too. It reads existing captures only; it does not request new ones (`/save/`) for now.

- `RenderSession.fingerprint_report()` ([#179](https://github.com/qte77/polyfetch-scrape/issues/179)): a diagnostic report of the automation-fingerprint signals a session shows a page (WebGL vendor/renderer, `navigator.webdriver`, user agent, plugin/mime counts, languages, outer window size) plus stable tags for the ones that look automated. Opt-in, read-only, one isolated-world `evaluate`, no spoofing.

- `polyfetch takeover URL --save-state FILE [--wait-for-function JS] [--timeout 300]` opens a headed window for a person to pass a bot check, then saves the session's cookies + localStorage for later `fetch --storage-state` runs. It exits `1` and saves nothing on a failed launch, a wait timeout, a closed browser, or end of input (#59).

- A `Dockerfile` with a `polyfetch` target (locked deps, patchright Chromium, Xvfb, non-root user, `polyfetch` entrypoint) and a separate `camoufox` target that is not part of the package (#331, #330). `make docker_build` and `make docker_smoke`, a `docker.yml` workflow that builds and smoke-tests the image, plus a `docker-camoufox.yml` that builds the camoufox image only when the Dockerfile changes; neither pushes, and a dependabot `docker` entry. The image was written without a local Docker daemon, so CI is its first build. The Camoufox licence review is in `docs/scraping-landscape.md`.

### Changed

- Documented the scope of the patchright crash retry (#183): it covers relaunching the
  browser between attempts, not the browser's first launch, which still raises the raw
  Patchright error on failure. A test now pins that `context.close()` raising on a dead
  connection is retried like any other whole-browser death.

- Claude Code `.claude/settings.json` sets `BASH_MAX_OUTPUT_LENGTH` to `15000` and `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` to `50` ([env vars](https://code.claude.com/docs/en/env-vars)); `.claude/scripts/statusline.sh` is refreshed from claude-code-plugins 60388b9e: it shows context used and the autocompact point, and guards non-numeric input

- `fetch --output FILE --json` on an unfollowed redirect or a `304` keeps its summary
  fields and now adds `"error_type": "NotSaved"` and a `"message"` with the reason also
  printed to stderr (exit `1`, as before).

- `.claude/settings.json` sets `CLAUDE_CODE_AUTO_COMPACT_WINDOW` to `200000` instead of `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` `50`: the percentage applies to the auto-compact window, so with a 200K window set at user level the pair compacted at about 100K ([env vars](https://code.claude.com/docs/en/env-vars)).

- USING.md and the docs that point to it now recommend `uv run --project <polyfetch>` instead of `uv run --directory <polyfetch>`. `--directory` makes the clone the working directory, so a relative path such as `-o page.html` was written into the clone; with `--project`, relative paths resolve against the caller's directory ([#327](https://github.com/qte77/polyfetch-scrape/issues/327)).

- `fetch(stream_to=...)` and `polyfetch fetch --output FILE` now work on the patchright tier, including when the chain escalates to it. The browser has no body stream, so the rendered page is written once the render is done, with the same guarantee: no partial file on any failure, and `saved_to`/`saved_size`/`saved_sha256` on success. Before, they raised `FetchError`. This makes `xvfb-run -a polyfetch fetch <url> --headed --output page.html --json` safe: `xvfb-run` merges stderr into stdout, so `--show-body > FILE` could write an error into the "page" ([#313](https://github.com/qte77/polyfetch-scrape/issues/313)).

- `discover`'s `json_ld_types` now come from the same bounded parse, so on a pathological page the types of a block past the 32nd, or of an oversized or too deeply nested block, are no longer reported. A too deeply nested block no longer raises (#314).

- The `read_only` route handler now calls `route.fallback()` instead of `route.continue_()`
  so it chains with the new `block_internal` guard.

- The curl_cffi tier no longer follows redirects. Like the httpx tier, it returns the 3xx
  with `redirect_to` (and `permanent_redirect_to` on a 301/308), as USING.md already said.
  Before, it followed them, so a page that redirects to a sign-in page came back as
  `status 200` on that page, and `fetch -o` saved it as if it were the requested document.
  If you relied on the old behaviour, follow `redirect_to` yourself. The patchright tier
  still follows redirects, as a browser does (#357).

- CI: the Test and Lint MD and Links workflows no longer run on every push to `main`, since every change reaches `main` as a squash-merged PR that already ran them. Each now runs weekly instead, which keeps the badges, the uv cache, the dependency audit and the link check current. CodeQL still runs on push. CONTRIBUTING's release steps now say how to start the bump PR's checks, which wait for approval.

### Removed

- `.devcontainer/`: the polyforge-orchestrator host now sets this repo up with `make setup`. A Codespace opened on this repo directly gets GitHub's default image and runs no setup, so run `make setup` yourself; the `GH_TOKEN`=`GH_PAT` alias the devcontainer set is not carried over (#318).

### Fixed

- The patchright tier no longer lets a crashed render target escape `fetch()` as a raw
  `patchright._impl._errors.Error` ("Target crashed" / "Page crashed"), breaking the
  library's typed-error contract. `_run_page` now detects a crash by the error message (a
  real crash, confirmed locally, surfaces to normal page calls as a plain `Error`, not a
  distinct type; detection is by message, not event) and treats it as a retryable failed
  attempt inside the existing `RetryPolicy` loop, the same as a navigation timeout; each
  attempt already gets a fresh context, so a crashed page is simply discarded on retry. A
  crash surfacing while the page is being re-read during a
  client-side-redirect recovery (`_read_content`'s second branch) is re-raised unwrapped
  instead of being buried inside a generic `FetchError`, so it is still recognized and
  retried. Any other Patchright error is unaffected.
- A whole-browser-process death (not just one crashed render target) is now covered too:
  `_attempt_once` raising any `PwError` (e.g. `TargetClosedError`, whose own message never
  says "crashed") while `browser.is_connected()` is `False` is treated the same way — a
  crashed renderer alone does not disconnect the browser, so a `PwError` while it is still
  connected keeps propagating unchanged. The browser is relaunched only in that
  disconnected case (the old handle is closed best-effort first); if the relaunch itself
  fails, `fetch()` raises the typed error instead of a raw launch failure. Once every
  attempt ends this way (crash-phrase match or a disconnected browser), `fetch()` raises
  the new `BrowserCrashed` (a `FetchError` subclass), chained from the last Patchright
  error, instead of the raw exception. The disconnected state is captured on the attempt
  the moment it's observed, not re-checked afterward — `Browser.close()` itself flips
  `is_connected()` to `False`, and `attempt()`'s own cleanup always calls it, so re-checking
  after the retry loop exits would misreport every exhausted attempt (e.g. a persistent
  5xx) as a crash (#183).

- `fetch(stream_to=...)` flushes the temp file to disk (`fsync`) before moving it onto the
  target, and reports a failure to remove the temp file as a `FetchError` like any other
  disk error, unless another error is already being raised: a failed temp-file removal then
  leaves that error as it is (a transport error stays retryable, an interrupt stays an
  interrupt). A failed close of the temp file can still replace it, as before. A symlinked target is replaced by a regular file, its referent untouched
  (documented).
- A streamed curl_cffi fetch with `timeout=0` now means no whole-transfer limit, as a
  buffered one does, instead of a 1 ms libcurl timeout. A negative `timeout` still fails on
  both.

- `utils.robots.is_allowed` now uses its own RFC 9309 matcher instead of the stdlib `urllib.robotparser`, whose answer depends on the Python version. On Python 3.12 the stdlib treated `*` and `$` as literal text and returned the first matching rule, so it allowed paths that robots.txt disallows (for example `Disallow: /*.pdf$`, or `Disallow: /docs/secret` after `Allow: /docs/`). The matcher supports `*`, a trailing `$`, longest match with Allow winning ties, combined groups per agent, and percent-normalised paths plus query, with the same result on Python 3.11 to 3.14. User-agent groups now match the caller's product token exactly (case-insensitive), as RFC 9309 specifies; the stdlib also matched a group whose name was a substring of it. The product token is the leading run of letters, `_` and `-`, so `BadBot/1.0` and `BadBot 1.0` both match `User-agent: BadBot`. Wildcard rules match without regex backtracking, so a pathological rule in an untrusted robots.txt cannot stall the check. (#316)

- `fetch --json` on the patchright tier with Chromium missing (e.g. a wiped browser cache) now prints the usual JSON error object (`error_type: "FetchError"`, exit `1`) instead of a traceback. The message names the missing executable and points to `polyfetch doctor --fix` (#312).

- `polyfetch doctor --fix` no longer fails with `ENOENT` when the browser cache path, or a parent of it, is a symlink into a missing directory, as in a devcontainer whose `/tmp` cache was wiped. It creates the symlink's target, says so, and then installs. `doctor` without `--fix` names the dangling symlink and its target (#315).

- `render_session()` with a missing browser now raises `FetchError` naming the missing executable and pointing to `polyfetch doctor --fix`, the same as the fetch tier since #312, instead of Patchright's raw error. Any failure while the session opens (launch, context setup, navigation) now closes the browser and stops the Patchright driver instead of leaving them running.

- A headed launch (`render_session(headless=False)`, `fetch --headed`) with no display now raises a `FetchError` that says a display is needed (`xvfb-run -a` for unattended runs), instead of the misleading "run `polyfetch doctor --fix`" hint (#59).

- `polyfetch doctor --headed` on a host with no display now says the browser is installed
  but a headed launch needs a display (run under `xvfb-run -a` or set `DISPLAY`), and exits
  1. Before, it reported the browser as missing and suggested `doctor --fix`, which would
  reinstall a browser that was already there; `--fix` no longer reinstalls in this case
  (#353).

### Security

- The `easter_hunt` contrib's `hunt()` is not yet migrated to the pinned
  `guarded_fetch` — it can still reach the unpinned patchright tier (no per-hop
  pinning primitive exists there), so an attacker-triggered fingerprint block can
  escalate it past the pinned tiers. Documented as a residual gap in
  `contrib/easter_hunt/orchestrator.py`'s module docstring; by owner decision on #240
  (2026-11-14) it keeps the patchright tier until the browser route guard (scope (b)).
- `guarded_fetch()` now **fails closed**: for an external seed, a hop whose address
  `resolve_pinned()` cannot verify (hostless URL, unresolvable host) raises
  `FetchError` instead of falling through to an unpinned fetch — previously this fell
  back to an unpinned request, which on curl_cffi meant libcurl's own
  `allow_redirects=True` default auto-following a redirect chain with nothing
  checking where it landed. `check_ssrf`/`resolve_pinned` keep their documented
  fail-open semantics for their own direct callers; an internal seed keeps today's
  unpinned behaviour. `guarded_fetch()` also keeps a defence-in-depth
  `check_redirect()` call on the landed response, so a pin bypass is still caught.
- The curl_cffi tier now verifies, after every pinned request, that curl actually
  connected to the pinned address (`Response.primary_ip`, normalised through
  `ipaddress` so an IPv4-mapped IPv6 form matches its plain-IPv4 pin) — refusing with
  `FetchError` on any mismatch. This is a second layer: the `CurlOpt.RESOLVE` entry
  itself now brackets an IPv6 pinned address (`host:port:[::1]`, curl.se's documented
  format) and IDNA-encodes a unicode pinned host to the ASCII form curl resolves. The
  httpx tier's `Host` header and `sni_hostname` extension are likewise IDNA-encoded.
- `guarded_fetch()` now converts a hop's host to ASCII/IDNA exactly ONCE, rewriting
  the URL itself before resolving or pinning it, instead of relying on two
  independent IDNA conversions (Python's stdlib codec, IDNA2003, vs. libcurl's own,
  IDNA2008) to land on the same string. The two could disagree, in which case the
  `CurlOpt.RESOLVE` override silently missed and curl fell back to its own DNS — the
  request then reached an unchecked address before the post-request `primary_ip`
  check even ran. `guarded_fetch()` also now refuses, before any resolution or fetch,
  a netloc containing a userinfo (`@`), backslash, percent-encoding, whitespace, or
  control character, and refuses an ASCII host that is not a clean IP literal or
  RFC-1035-shaped hostname — removing the `urlsplit`-vs-curl parser-differential
  surface at the root rather than enumerating every way the two parsers could
  disagree. Internal-seed behaviour is unchanged.
- Fixed: the curl_cffi pin never actually worked. curl_cffi 0.17.0's
  `Session.request()` has no `curl_options` parameter and no `**kwargs`
  (`curl_options` is a `Session`-constructor-only parameter) — every pinned curl
  request raised `TypeError`, silently caught by the broad transport-error handler
  and surfaced as an ordinary `FetchError`, while the mocked `Session.request` in
  the test suite accepted the invalid kwarg without complaint. `CurlOpt.RESOLVE` is
  now built into the `Session(...)` constructor call, one session per `attempt()`
  (already one per hop); `allow_redirects=False` stays a `.request()`-level kwarg,
  where curl_cffi does accept it. Both backends' pinned path now also sets
  `trust_env=False` on the per-pinned-hop session/client — a pin that still honours
  a configured proxy is no pin at all, since the connection would go to the proxy
  rather than the verified address (httpx's `trust_env=False` also drops the
  `SSL_CERT_FILE`/`SSL_CERT_DIR` overrides for that one pinned request, documented at
  the call site). `_ascii_pin_url` now lowercases the ASCII host explicitly, as
  defensive hardening (`urlsplit().hostname` already lowercases in this codebase,
  so this isn't a fix for a reachable mismatch). Tests: the mocked curl `Session` is
  now `create_autospec`'d so a future signature mismatch fails the test instead of
  being silently accepted, and two new tests run the real `curl_cffi`/`httpx`
  backends against a real loopback HTTP server with an RFC 2606 `.invalid` hostname
  to prove the pin takes effect against the actual libraries, not a mock.

- Opt-in `RenderOptions(block_internal=True)` and `render_session(..., block_internal=True)`
  abort every http(s) request of the Patchright context whose host is an internal address
  (loopback, link-local, cloud metadata, private ranges, IPv4-mapped IPv6), via the shared
  SSRF guard; an unresolvable or hostless URL or a guard error aborts too. Service workers
  are blocked. `easter-hunt`'s `hunt()` sets it for an external seed. Not closed: DNS
  rebinding on the browser tier, redirect hops after the first URL, WebSocket and WebRTC,
  and `hunt()`'s httpx/curl_cffi tiers (part of #240).

- The shared SSRF guard now judges a NAT64 address in the well-known prefix
  `64:ff9b::/96` (RFC 6052) by the IPv4 address it embeds, so `64:ff9b::a9fe:a9fe`
  (169.254.169.254) or `64:ff9b::7f00:1` (127.0.0.1) counts as internal. Before, Python's
  `ipaddress` called these global and they passed. Every check built on the guard follows:
  the derived-URL checks in `discover`, `fetch_sitemap_urls` and `hunt`, pinned fetches,
  the browser-tier `block_internal` guard, the internal-seed verdict, and the
  `--archive-fallback` refusal. It only mattered on hosts behind a NAT64 gateway (#352).

- The SSRF guard now treats 6to4 (`2002::/16`), NAT64 local-use (`64:ff9b:1::/48`), `3fff::/20` and `192.0.0.0/24` as internal on every supported Python. Older CPython releases (3.11.9 and earlier) and some distro builds (Ubuntu's 3.12.3 lacks `3fff::/20`) classify them as global, so on those Pythons the guard let them through. All of `192.0.0.0/24` is blocked, including the anycast `192.0.0.9` and `.10` that the stdlib calls global (#362).

## [0.11.0] - 2026-11-12

### Added

- `docs/scripting.md`: "Embedded video: find, download, inspect" recipe — fetch a page on the
  patchright tier, extract candidate media URLs from the DOM (`<video src>`/`<source>`,
  `og:video`, a `data-*` JSON-renditions attribute, HLS/DASH manifests), download with
  `--show-body`, then get `ffprobe` metadata and capped/scaled `ffmpeg` frames. `ffmpeg`/`ffprobe`
  stay external and optional, not a dependency. `USING.md` links to it.

- Authenticated sessions (#200, #178): `RenderOptions.storage_state` / `cookies` / `extra_http_headers` resume a session on both `fetch(render=...)` and `render_session()`. `RenderSession.save_storage_state(path)` persists cookies + localStorage while the session is still live (creates parent directories; raises `FetchError` if called after the session has closed). `extra_http_headers` merges with `fetch(headers=...)` into a single `set_extra_http_headers()` call rather than one silently replacing the other. A `storage_state` path that is missing, unreadable, or not valid JSON raises `FetchError` naming it, checked before any browser work, instead of a raw `FileNotFoundError`/`json.JSONDecodeError`. `storage_state` and `cookies` compose (a different-identity cookie is additive; a same-identity one overwrites the `storage_state` value). CLI `fetch --storage-state FILE` mirrors the Python API for out-of-process consumers. Storage-state files hold live session credentials — handle them like the existing HAR/video outputs; see the new security notes in USING.md and docs/api-reference.md, and the cookbook recipe in docs/scripting.md.

- Opt-in full network log + SSE capture (#182): `RenderOptions.capture_network` / `render_session(capture_network=...)` record a bounded per-request log (url, method, resource type, status, failure reason, start/duration timing) onto `Response.network_log` / `RenderSession.network_log`, including `EventSource` (SSE) message frames nested under their request — the gap `capture_network_failures` doesn't cover. A redirect chain records one entry per hop (CDP reuses one requestId across the whole chain), each finished hop naming the next via `redirected_to`; a request still open when the context closes is marked `error: "unfinished at close"` instead of staying silently unresolved. Uses a separate CDP session sending only `Network.enable`, never `Runtime.enable`/`Console.enable`/`Page.enable` (the leaks Patchright's own stealth model patches around) — guarded by a unit test pinning the exact `cdp.send` calls; separately, a real-browser check confirms `navigator.webdriver`/`window.chrome` are unaffected (a narrower sanity check of those two signals, not a general detectability guarantee — see the UNVERIFIED note in the docs), and another confirms this coexists with HAR recording, `page.route`, and the existing `capture_network_failures`. Capped at 1000 request entries (each redirect hop counts on its own) and 1000 SSE messages per session (`network_log_truncated` flips once a cap is hit); SSE `data` is truncated to 2 KB; never records request/response bodies or header values. Off by default. Python-API-only for now — no existing CLI flag shape fits a structured per-request log. Documented in USING.md, docs/api-reference.md, docs/architecture.md and a new `docs/scripting.md` recipe.

### Changed

- README consolidated: it now links to USING.md, docs/architecture.md and docs/api-reference.md instead of restating them (shorter CLI list, "Two layers" reduced to its conclusion), and restores the note that `contrib/` extras are unsupported. The Python and ruff badges are removed; the coverage badge now links to the Test workflow that enforces the 90 % minimum.

- patchright 1.63.0 → 1.64.4, which bundles a new Chromium build (revision 1248). Run `polyfetch doctor --fix` (or `make doctor`) after updating so the browser tier finds its matching Chromium; this matters most when borrowing polyfetch's venv. All Patchright e2e tests passed on the new build, including the headed launch under `xvfb-run`. The same update moves pytest to 9.2.0, ruff, typer, complexipy and curl-cffi, plus anyio to 4.16.0, which pytest 9.2 needs.

### Fixed

- Docs claims corrected after a falsification pass: retries cover `429` and `500`/`502`/`503`/`504` (not every 5xx); only `Response`, `RenderOptions`, `RenderAction` and `Screenshot` are frozen+slots dataclasses (`RetryPolicy` is frozen only, `Throttle` is stateful); the WebFetch motivation no longer cites sites a re-probe showed unblocked, and states that the remaining example blocks on client fingerprint, not UA.

## [0.10.0] - 2026-11-09

### Added

- Browser-tier launch option: Chromium now launches headed instead of headless on request — `RenderOptions(headless=False)`, `render_session(..., headless=False)`, and the CLI `polyfetch fetch --headed` / `polyfetch doctor --headed` flags. Headed launch clears some anti-bot challenges a headless launch never does; on a display-less host (e.g. CI) run it under `xvfb-run -a` to stay unattended (#190).

- Opt-in `utils.robots.is_allowed(url, user_agent="*")`: fetches and parses a site's `/robots.txt` and reports allow/deny via the stdlib `urllib.robotparser`. Dual-use — `fetch()` and `discover()` never call it automatically. Reuses `discover()`'s escalation-only SSRF guard for the robots.txt fetch itself. Implements RFC 9309 explicitly rather than relying on the installed Python's own `urllib.robotparser` quirks: `/robots.txt` itself is always allowed (§2.2.2, checked before any fetch, deterministic on Python 3.11-3.14); a 4xx (incl. 404) or an HTML soft-404 allows everything (§2.3.1.3 "Unavailable"); a 5xx or a network failure disallows everything (§2.3.1.4 "Unreachable") (#147).

- `docs/scripting.md`: a performance-trace recipe using Patchright's
  `browser.start_tracing()` / `stop_tracing()` (Chromium DevTools trace), verified
  against a real browser. Navigation Timing is reachable via `page.evaluate()`, but
  paint/LCP/CLS entries are not in this headless configuration — the trace is the
  reliable source for those (#230).

- `Response.redirect_to`: the `Location` target of **any** unfollowed 3xx (temporary `302`/`303`/`307` too, not only the permanent `301`/`308` that `permanent_redirect_to` covers), on every tier. `fetch --json` and every `bulk --json` line surface it as `redirect_to` when set (#260).

### Changed

- `USING.md` documents the `PLAYWRIGHT_BROWSERS_PATH` environment variable: it relocates the
  browser-tier Chromium cache off a tight `~/.cache` volume, and must be set for both
  `polyfetch doctor --fix` and runs. It also says to re-run `doctor --fix` after a patchright
  upgrade. `CONTRIBUTING.md` points to it from `make doctor`.

- **Breaking:** only a 2xx/3xx final status is returned as a `Response`. Any other status with no typed error and no retry/escalation (e.g. `400`, `405`, `418`, or a non-standard code like LinkedIn's `999` login wall) now raises a plain `FetchError` on the first attempt, on every tier. It carries `status` and the bounded `headers` / `body_excerpt` diagnostics, and `fetch --json` prints the error schema with exit `1` instead of the success schema. Previously the page served in place of the content was returned as if it were the content (#254).

### Fixed

- Corrected `USING.md` and `docs/api-reference.md`: on the patchright tier, `console_errors` / `page.on("console")` / `page.on("pageerror")` capture browser-generated messages only, not page-script `console.*` calls or page-script uncaught exceptions. Verified against the installed `patchright` package's own README (disables the Console API; avoids `Runtime.enable`). Docs now recommend a DOM-attribute + screenshot signal instead (#253).

- `polyfetch fetch --screenshot-out PATH` no longer crashes with a raw `FileNotFoundError` after a successful fetch when `PATH`'s parent directory doesn't exist. Missing parent directories of `--screenshot-out` / `--har-out`, and the `--video-out` directory itself, are now created before the fetch; a path that can't be created (e.g. a file is in the way) exits `2` with a one-line usage error and no fetch is made (#255).

- Patchright tier: reading the page while a client-side redirect is in flight (e.g. `--wait-until domcontentloaded` on a page that then redirects to a login wall) no longer crashes with Patchright's raw `Page.content: Unable to retrieve content because the page is navigating` traceback. The backend now waits for the new document's load state and reads the settled page; if it is still navigating, it raises a `FetchError` that names the cause and suggests `--wait-until networkidle` (#256). The same guard covers the body read for a non-success status (#254), so a login wall reached by a client-side redirect keeps its `FetchError` and body excerpt.

- `polyfetch fetch --show-body` on an unfollowed redirect (e.g. the httpx tier's `302` to a release-asset CDN) no longer writes an empty body with exit `0`, which a script could not tell apart from a real empty file. It now prints `unfollowed HTTP <status> redirect to <url>` to stderr and exits `1` (#260).

- `.claude/settings.json`: multi-colon `Bash(...)` rules such as `Bash(git:add:*)` never matched,
  since `:*` is only a trailing wildcard; they are rewritten in space form. Following the
  qte77/claude-code-plugins#183 template decision, `git commit` is allowed and `git push` now asks
  (its old deny was never enforced). Read-command denies (`cat`, `find`, `grep`, `head`, `ls`,
  `tail`) are removed.
- `.gitignore` lists `.claude/settings.local.json`, so personal settings stay out of every clone.

- `easter-hunt scan`: seed-file reading moved into its own helper, so `_resolve_seeds` stays under the complexipy limit with complexipy 8.3 (it scored 17 against 15 and failed `make complexity` on the Dependabot bump #276). No behaviour change.

### Security

- Bump `certifi` to 2026.10.19, fixing PYSEC-2026-4320 flagged by `make audit` (pip-audit) on 2026.4.22.

## [0.9.0] - 2026-10-09

### Added

- Opt-in HAR 1.2 recording on the patchright tier, mirroring the existing video-recording
  surface: `RenderOptions(record_har_path=..., record_har_mode="minimal", record_har_content="omit")`
  and the matching `render_session(record_har_path=..., ...)` kwargs. The file is finalized on
  `context.close()` (the same lifecycle timing as the video path fixed in #199) and surfaces as
  `Response.har_path` / `RenderSession.har_path`. CLI: `fetch --har-out FILE`, plus `har_path` in
  `--json` output alongside `video_path`. A stdlib-`json` HAR summary recipe (requests by
  host/type, failures, total bytes, slowest requests, third-party hosts) is documented in
  `docs/scripting.md`. **Security:** a HAR records every request/response header, including
  `Cookie`/`Authorization` — documented prominently in `USING.md` and `docs/api-reference.md`;
  defaults omit response bodies.
  ([#229](https://github.com/qte77/polyfetch-scrape/issues/229))

- `FetchError` (and its subclasses, including the internal `FingerprintBlock`) now carries
  bounded diagnostics for the final tier's blocked or exhausted response: `headers`
  (`Set-Cookie` always redacted) and `body_excerpt` (truncated to 2 KB, decoded lossily).
  `fetch --json`'s error payload mirrors these as optional `headers`/`body_excerpt` keys,
  present only when captured.
  ([#209](https://github.com/qte77/polyfetch-scrape/issues/209))

- `polyfetch fetch` CLI: `--json-body VALUE` / `--data VALUE` attach a request body (a
  literal string, `@path` to read a file, or `@-` for stdin), surfaced through
  `fetch()`'s existing `json=` / `content=` kwargs. Mutually exclusive (exit 2 if both
  are given); invalid JSON in `--json-body` also exits 2. Closes #214.

- `Response.request_user_agent` and the `fetch`/`bulk` `--json` payloads now surface the
  `User-Agent` actually sent, when a tier can determine it cheaply: httpx/curl_cffi from the
  outgoing headers (curl_cffi's native impersonation profile isn't readable unless overridden),
  patchright from the context's `user_agent` when `--user-agent`/`--device` set it. `None`
  otherwise. USING.md documents the httpx tier's default-UA substitution and why a `200` isn't
  proof a site is open to every client. Closes #198.

### Changed

- `render_session`: `timeout=` now also sets `page.set_default_timeout()` /
  `page.set_default_navigation_timeout()`, so raw `s.page` calls (e.g.
  `s.page.locator(...).click()`) honor the session's timeout budget instead of silently
  falling back to Playwright's own 30000ms default. The `viewport` / `record_video_size`
  `(width, height)` tuple shape is now documented in `docs/api-reference.md` and `USING.md`.
  ([#216](https://github.com/qte77/polyfetch-scrape/issues/216))

- Bumped 5 of the 6 packages in the `python-deps` dependency group: `curl-cffi` 0.15.0 to 0.16.3, `typer` 0.27.0 to 0.27.2, `complexipy` 6.0.1 to 8.0.1, `pyright` 1.1.411 to 1.1.414, `ruff` 0.15.21 to 0.16.8. `patchright` stays at 1.61.2 for now — 1.63.0 bundles a new Chromium and moves to its own e2e-verified PR (#241). Reformatted 5 markdown files (README.md, USING.md, docs/api-reference.md, docs/plans/easter-hunt-v0.1.md, docs/scripting.md) to match ruff 0.16's changed formatting of embedded Python code fences (comment spacing, argument wrapping); no content changed.

- `make changelog_new` no longer stages the fragment it creates (`scriv create` without `--add`).
  Staging the empty template at creation let commits capture the template instead of the edited
  entry. Edit the fragment, then `git add` it; CONTRIBUTING documents the step.

- Bumped `patchright` 1.61.2 to 1.63.0 and `ruff` 0.16.8 to 0.16.9 (python-deps group; supersedes #245). Patchright 1.63 tracks a newer Playwright and bundles Chromium revision 1243 — Chrome for Testing 153.0.8010.12 (up from Chromium 149 on 1.61), confirmed via the installed `patchright/driver/package/browsers.json` and the [Playwright 1.63 release notes](https://playwright.dev/python/docs/release-notes). Consumers who **borrow polyfetch's venv** (env-borrow, see `USING.md`) must run `polyfetch doctor --fix` after pulling this change to install the matching Chromium build — the old 1.61-era Chromium cache won't satisfy 1.63. If the default browser cache location (`~/.cache/ms-playwright`) is on a tight volume, set `PLAYWRIGHT_BROWSERS_PATH` to relocate it (e.g. to a volume with more free space) before running `doctor --fix`.

### Fixed

- `render_session`: `RenderSession.video_path` is no longer always `None` when recording.
  `_teardown()` read `video.path()` after the Playwright driver had already stopped, so the
  call raised against the dead driver and the error was silently swallowed by
  `contextlib.suppress`, orphaning every recorded `.webm`. The path is now read right after
  `context.close()`, before the browser and driver tear down — mirroring the already-correct
  ordering in the `fetch()` patchright tier.
  ([#199](https://github.com/qte77/polyfetch-scrape/issues/199))

- A `GET` request that comes back `2xx` with an empty (0-byte) body and an HTML-or-missing
  `Content-Type` is no longer reported as a silent success. It's now treated as a suspected
  soft block (some anti-bot layers return an empty "success" instead of an explicit `403`):
  it escalates to the next tier the same way a `403` does, and the last tier raises
  `FingerprintBlock` instead of returning the empty `Response` — including when that tier
  was pinned via `--tier`. `204`, `HEAD`, `304`, a non-empty body, and a non-HTML content
  type (`application/json`, `text/plain`, …) are unaffected.
  ([#237](https://github.com/qte77/polyfetch-scrape/issues/237))

### Security

- Lock `urllib3` 2.7.0 → 2.8.0 (PYSEC-2026-4175, -4176, -4177). It's a **dev-only** dependency
  (pulled in by `requests` via `pip-audit` and `scriv`), so polyfetch's runtime is unaffected; the
  advisories were failing `make audit` in CI on every PR.

## [0.8.1] - 2026-09-30

### Changed

- **Relaxed, not tightened, relative to the previous guard:** a literal internal-IP
  seed used to be rejected outright (`discover("http://127.0.0.1")` raised
  `ValueError`); it is now always allowed — the guard only ever gates what the tool
  derives from an *external* seed. `fetch()` itself remains unguarded either way,
  preserving the "fetch any URL" contract. DNS rebinding remains out of scope —
  mitigating it needs pinned-IP connect, which none of the tiers expose (tracked as
  a follow-up issue).

### Fixed

- `polyfetch doctor` and the browser (patchright) tier now detect musl libc (Alpine) and fail
  loudly with an actionable message (use a glibc image, or cap escalation with
  `--max-tier curl_cffi` / `max_tier="curl_cffi"`) instead of a cryptic import/launch error or
  a silent failure. Detection is local and network-free; the httpx and curl_cffi tiers are
  unaffected. (#197)

### Security

- SSRF guard (`utils/_ssrf.py`, shared by `utils.discovery`, `utils.sitemap` and the
  `easter_hunt` contrib) is now **escalation-only** (owner decision, 2026-09-30): the
  seed a caller passes in — `discover(url)`'s argument, the sitemap `domain`, each
  `hunt()` seed — is **never blocked**, including a literal internal IP or
  `localhost`; pointing these utils at a local dev server is intentional and
  supported. Only a URL the tool **derives** from that seed (a probed path, a
  redirect target) is checked, and only when the seed itself is **external**: an
  internal seed means the caller already trusts everything reachable from it, so
  nothing derived from it is checked either. `is_seed_internal(seed)` computes that
  verdict once per `discover()`/`fetch_sitemap_urls()`/`hunt()`-per-seed run.
  ([#181](https://github.com/qte77/polyfetch-scrape/issues/181))
- When the seed is external, a derived hostname is **resolved**, and every A/AAAA
  answer must be external: `localhost`, an internal DNS name, a name pinned to a
  cloud metadata address (`169.254.169.254`), and a name that mixes one public answer
  with an internal one are all rejected before any connection. "Internal" is an
  **allowlist**, not named ranges: an address is internal unless `ipaddress`'s
  `is_global` says it is globally routable, or it is multicast (checked explicitly —
  some multicast ranges report `is_global` too). This also closes a gap the named-flag
  check missed: shared/CGNAT address space (RFC 6598, `100.64.0.0/10`), which hosts
  real cloud metadata endpoints, e.g. Alibaba Cloud's `100.100.100.200`. Literal IPs
  (IPv4, IPv6, and IPv4-mapped IPv6 literals like `::ffff:127.0.0.1`) are judged the
  same way and short-circuit the resolver. A derived name that does not resolve
  passes through — fail-open, because the HTTP client cannot connect to an address
  that does not exist either. ([#181](https://github.com/qte77/polyfetch-scrape/issues/181))
- New `check_redirect(requested_url, response, *, seed_is_internal)` applies the same
  escalation-only rule to **redirect targets** — the URL a response landed on (the
  `curl_cffi` and browser tiers follow redirects themselves) and an unfollowed
  301/308 `Location` — so an external seed can no longer be bounced onto an internal
  address via a redirect. Wired into every guarded call site; raises `ValueError`
  (not `FetchError`), so a caller that swallows fetch failures still surfaces the
  block. **Known limit:** the check is preventive on `httpx` (which does not follow
  redirects itself, so the unfollowed `Location` is checked before any connection),
  but post-hoc on `curl_cffi` (`allow_redirects` defaults to `True`) and the
  Patchright/browser tier (`page.goto` always follows) — those two have already
  connected to the redirect target by the time the check runs; it still stops the
  response body from reaching the caller.
  ([#181](https://github.com/qte77/polyfetch-scrape/issues/181))

## [0.8.0] - 2026-09-25

### Added

- `make audit` — dependency vulnerability scan via `pip-audit`. Runs as its own CI step; deliberately
  kept out of `make validate` so the pre-commit gate stays runnable offline.

- `permanent_redirect_to` is now emitted in `polyfetch fetch --json` **and** every `polyfetch bulk`
  JSON line, present only when the response was a permanent redirect (301/308). polyfetch does not
  auto-follow redirects, so previously a CLI consumer saw `status:301, bytes:0` with no way to learn
  the target and dead-ended on any redirecting URL. The library already captured it on `Response`;
  only the CLI schema was missing.

- **Custom device bundles** (#191): `RenderOptions(device=...)` now also accepts a mapping
  (`user_agent`/`viewport`/`is_mobile`/`has_touch`/`device_scale_factor`/...) for a device the
  Patchright registry doesn't carry; on the CLI, `fetch --device-json '<json object>'` (mutually
  exclusive with `--device`). Explicit `viewport`/`user_agent`/`locale`/`color_scheme` still
  override the bundle.
- **`polyfetch devices`** (#191) lists the device preset names usable with `--device`.
- **`RenderAction("type", selector, value, ms)`** (#177): types character-by-character via
  `press_sequentially`, with an optional per-key delay. Use it instead of `fill` on
  framework-controlled (React/Vue/Svelte) inputs, where `fill` leaves framework state stale and
  the submit silently sends empty values.

- `docs/estate.md` — "Consuming polyfetch across the estate": the estate model (one
  horizontal substrate, many consumers), the decidable ownership line, the env-borrow
  consumption path, and the promotion rule for when a consumer need becomes core. Linked
  from `README.md` References and `docs/architecture.md`.

- `full_page` screenshot target on the patchright tier — `--screenshot full_page`,
  `RenderOptions(screenshot="full_page")`, and `Screenshot(target="full_page")` capture the
  whole scrollable page. Previously disabled because older patchright wrote 0 bytes on tall
  pages; re-enabled after verifying patchright 1.61.2 writes the full image. On an
  `is_mobile` emulated device the capture clips to the viewport rather than scrolling.
  ([#132](https://github.com/qte77/polyfetch-scrape/issues/132))

- **`.claude/workflows/perf-cwv-pass.js`** — the estate-shared CWV perf pass (relocated here from
  a downstream consumer repo by owner decision). It drives `make <target>` (default `perf_cwv`) in a consumer repo
  passed via `args.repo` (default: the current session repo) and, given `args.baseline`, returns a
  per-combo regression verdict. **No polyfetch coupling** — polyfetch only hosts the file; the contract
  is that the consumer's recipe writes `results/ui-check/<ts>_perf/metrics.json`
  (`{"<page>-<profile>": {fcp,lcp,cls,dcl,load,requests,bytes}}`). Reference implementation:
  that consumer repo's own `scripts/perf_cwv.py`.

### Changed

- `examples/render_screenshot.py` / `make render` now demo the emulation/video
  RenderOptions (`--device`/`--color-scheme`/`--video-out`).

- Aligned the README badge block to the `qte77` sibling-repo convention (License/Version/Coverage/Python/CodeQL/CodeFactor/Test/Lint MD and Links), adding CodeQL and Lint MD and Links badges and a static coverage badge for this repo's existing workflows/threshold.
- Refreshed `examples/fallback-tier-targets.txt` and the `docs/scraping-landscape.md` empirical probe table with live 2026-07-16 re-probe results (new demo targets; two stale rows marked decayed).

- `README.md` restructured to lead with **Why** (previously stranded below ~100 lines of What/How),
  followed by a new **Quickstart** (install + a two-line `fetch()` example, moved up from How) so
  something runnable is on the first screen: hero → why → quickstart → what → how → references →
  license.
- Release/versioning detail moved from `README.md` into
  `CONTRIBUTING.md` → "Releases and versioning"; the README now
  links to it instead of duplicating it. The README's engine/scripts "where the line falls" paragraph
  likewise defers to the ownership line in `docs/architecture.md`.

- `USING.md` now documents three things consumers previously had to discover the hard way: the new
  `permanent_redirect_to` key, the **isolated-world `page.evaluate`** caveat (page-script globals read
  back `undefined` even when they exist — a silent false negative), and the **literal-IP-only scope**
  of the SSRF guard, including why `localhost` is reachable while `127.0.0.1` is not.

- `docs/architecture.md` records the ratified estate decision on pydantic (#164): polyfetch stays
  pydantic-free at the substrate; consumers own their own config choice.
- `README.md` references [web-recon-kit](https://github.com/qte77/web-recon-kit) as a downstream
  consumer whose browser tier builds on `render_session()`.

- An unknown `--device` / `RenderOptions(device=...)` preset name now raises `ValueError` naming
  up to three near-misses (CLI: exits `2`) instead of a bare `KeyError`.
- `docs/scripting.md` gains a recipe for framework-controlled inputs: prefer
  `press_sequentially()` over `fill()`.

- Release-bump commits are now created via the GitHub GraphQL `createCommitOnBranch` mutation,
  so GitHub signs them with its web-flow key and `main`'s signed-commits ruleset accepts them
  automatically. This removes the manual `git commit --amend --reset-author` re-sign step from
  every release, and needs no GPG secret and no additional allow-listed action.

### Fixed

- e2e: replaced the decay-prone `curl_cffi` auto-fallback e2e (its TLS-blocking target now answers on `httpx`) with a direct `curl_backend` capability test; corrected the README `nowsecure.nl` example (now `httpx`).

- Install instructions pointed at `uv add polyfetch-scrape`, but the package is not published to
  PyPI, so the documented install could never succeed. `README.md` and `USING.md` now use the
  `git+https://` form.

- `docs/roadmap.md` still listed permanent-redirect surfacing (#31) as ahead; it is marked shipped,
  together with the `--json` surfacing (#188), custom device bundles + `polyfetch devices` (#191),
  and the `type` action verb (#177).
- `README.md` CLI examples now show `--device-json` and `polyfetch devices`; the `docs/architecture.md`
  `cli.py` row lists every subcommand; `docs/userstory.md` notes the `--json` redirect key.

- The **Bump version** workflow failed at job setup after `callowayproject/bump-my-version` moved to
  1.5: the action became a composite that nests unpinned `actions/checkout@v7`,
  `actions/setup-python@v7` and `ad-m/github-push-action@master` (the last one force-pushes to the
  branch), which the repository's SHA-pinning Actions policy rejects. The workflow now runs the
  pinned CLI directly (`uvx bump-my-version@1.5.1`), with the same outputs, and no third-party
  action.
- Its signed-commit step (first exercised end-to-end here) died with `jq: Argument list too long`:
  each changed file's base64 was passed as a command-line argument, and `uv.lock` alone exceeds
  Linux's 128 KiB per-argument limit. The payload is now built through files, and the release
  branch is only created once the payload is ready, so a failure leaves no orphan branch.

## [0.7.0] - 2026-07-16

### Added

- Structured-source discovery at the fetch layer: `utils.discovery.discover(url) -> DiscoveredSources` reports the cheaper-than-HTML entrypoints a site advertises — sitemaps (incl. event variants, from robots.txt `Sitemap:` lines + confirmed common paths), RSS/Atom/iCal feeds (`<link rel="alternate">`), `llms.txt`, and embedded JSON-LD `@type` values. Soft-404s (a 200 HTML shell for every path) are rejected. Exposed via a new `polyfetch discover <url> [--json]` CLI command, a `make discover URL=...` recipe, and `examples/structured_source_discovery.py`. Stays at the transport-layer boundary (returns entrypoint URLs/types only; no content extraction). Closes #135.

- README screencast: a `make screencast` recipe + `examples/navigate_screencast.py` that drives the public `render_session` API through a live multi-step site navigation (paginate → login form → fill → submit → logged-in), capturing a frame per step into `assets/usage.gif`. Embedded in the README as a theme-aware `<details>` block. Reproducible — re-run on any change instead of hand-capturing.

- `polyfetch fetch --json` now surfaces the browser-tier screenshot inline as base64
  `screenshot_b64` (present only when `--screenshot` captured one), so env-borrow / agent
  consumers get the PNG without `--screenshot-out` writing a file (#105).
- `--browser` is now a validated `chrome|firefox` choice (typer rejects other values in `--help`).

- `polyfetch doctor` checks that the browser-tier Chromium is installed and exits non-zero
  when it is missing; `polyfetch doctor --fix` (or `make doctor`) installs it. Handy for
  consumers borrowing polyfetch's venv, where the Chromium cache can get wiped (#145).

- `RenderOptions` gains browser-`new_context()`-time emulation and video-recording
  controls: `device` (Patchright device preset, e.g. `"iPhone 13"`), `viewport`,
  `color_scheme`, `user_agent`, `locale`, `record_video_dir`, `record_video_size`.
  Applied on both the `fetch()` browser tier and `render_session`, since these can only
  be set at context-creation time, not on an existing `.page`.
- `Response.video_path` — path to the recorded VP8 `.webm` when `record_video_dir` was
  set; `RenderSession.video_path` mirrors it, set once the session's context closes.
- CLI: `polyfetch fetch` gains `--device`, `--viewport WxH`, `--color-scheme
  light|dark|no-preference`, `--user-agent`, `--locale`, `--video-out DIR`.

- `polyfetch fetch --json` now surfaces `video_path` (the exact recorded `.webm` path) when
  `--video-out DIR` records on the patchright tier, so CLI consumers learn Patchright's
  auto-generated filename without scanning the directory. Absent when not recording.
- `docs/scripting.md` — a scripting cookbook of `render_session().page` recipes (DevTools
  `page.on(...)` capture, `aria_snapshot`, multi-step walks, live `set_viewport_size` /
  `emulate_media`), making the "scripts" layer of the two-layer model concrete.

### Changed

- CI/release: adopted the [scriv](https://scriv.readthedocs.io/) `changelog.d/` fragment workflow — per-PR fragments (`make changelog_new`) are collected into a dated `CHANGELOG.md` section by the **Bump version** workflow (`scriv collect`), replacing manual `## [Unreleased]` editing (and its merge conflicts). `bump-my-version` no longer rewrites `CHANGELOG.md`. Mirrors the qte77 sibling repos.

- **BREAKING:** the JS-render tier is renamed `playwright` → `patchright` (the engine is Patchright, a stealth Playwright fork). `Response.backend` now returns `"patchright"`; `--tier patchright` / `tier="patchright"`. There is no `playwright` alias — `--tier playwright` is now an invalid choice. Migrate: replace `playwright` with `patchright` in `--tier`/`--min-tier`/`--max-tier` and any `tier=`/`backend==` checks.

- Docs: restated positioning around **two layers** — a stable typed engine (`fetch`/`discover`/`render_session`) and a scripting substrate you drive on `render_session().page`. Added "How it compares" and "What it does not do"; documented the ownership boundary and the no-pydantic decision in `docs/architecture.md`; neutral tone throughout.

### Fixed

- Package `description` in `pyproject.toml` no longer advertises "document-domain API wrappers" — those were removed from core in 0.5.0 (domain adapters live in downstream packages that consume `fetch()`). Project metadata (`pyproject` description, README hero, repo About) is now consistent and matches the shipped, horizontal-fetch surface; the README hero also names the already-shipped JA3 impersonation and screenshot capabilities.

## [0.6.0] - 2026-07-11

### Added

- `RenderOptions(screenshots=(Screenshot(name, target), …))` → `Response.screenshots: dict[str, bytes]` — capture **multiple named** screenshots in a single `fetch()` render (each `"viewport"` or a CSS-selector element shot), taken after the waits. Removes the "one browser launch per screenshot" tax for visual-regression across an interacted state; mirrors `render_session.shot(name)` (#117). `Screenshot` is exported from the package root. Backward-compatible (singular `screenshot`/`Response.screenshot` unchanged; new fields default `()`/`{}`). Library-only — `--json` surfacing stays with #105; `full_page` and per-`after_action` interleaving intentionally out of scope (the latter is served by `render_session`). Closes #119.
- `render_session(url, *, wait_until=…, timeout=…)` — a managed, headless Patchright **session** context manager for multi-step interactive flows (act → assert → act), the interactive counterpart to single-shot `fetch(url, render=…)`. Exposes `click`/`click_text`/`fill`/`submit`/`wait_for_selector`/`wait_for_function`/`wait_ms`, `shot(name)` (viewport PNG bytes → `s.screenshots[name]`), and the managed `.page`; console + network-failure capture is always on (`s.console_errors`/`s.network_failures`), and an exception inside the block captures an `"exception"` screenshot before teardown. Chromium-only, library-only (Python-only, no CLI — structured, like `RenderOptions.actions`). Stops every consumer re-hand-rolling raw Patchright launch/teardown/capture. Reuses the #118 capture helpers (promoted `_attach_capture`/`_capture_screenshot` → `attach_capture`/`capture_screenshot` within the private `_backends` package). Closes #117.
- `polyfetch_scrape.utils.sitemap.fetch_sitemap_urls(domain, *, max_urls=10_000)` — resolve a domain into the URLs it advertises via `/sitemap.xml`. Follows a `<sitemapindex>` one level into its child sitemaps, transparently decompresses `.xml.gz` payloads, and parses the untrusted XML with `defusedxml`. Built on the public `fetch()` (caps at `max_tier="curl_cffi"` — never launches the browser for XML); returns `[]` when there is no sitemap (404 / unparseable). Every fetched URL — the initial sitemap **and** each attacker-controlled child-sitemap URL — passes a literal-IP SSRF guard first (raises `ValueError` on an internal address; DNS-name scope only, matching the `easter_hunt` guard). Supporting infra for source wrappers. Closes #33.
- `RenderOptions(capture_console=…, capture_network_failures=…)` → `Response.console_errors` / `Response.network_failures` — opt-in browser-tier diagnostics on the playwright tier. `capture_console` collects console **and** uncaught-JS errors as strings; `capture_network_failures` collects both failed requests (`{url, error}`) and HTTP `>= 400` responses (`{url, status}`). Off by default (backward-compatible; zero overhead and zero listeners registered unless asked), empty on the httpx/curl tiers, and reused by the future managed render session (#117). **Caveat (documented on `Response` + the capture helper):** a headless capture reflects only *this* process's network — a cross-origin failure a real user hits (CORS / extension / proxy) can succeed here and read clean; force a known failure to trust it. Library-only for now (`--json` surfacing tracked in #105). Closes #118.
- `Throttle` — optional per-host polite throttle. `fetch(url, throttle=Throttle(min_interval=0.5))` and `polyfetch bulk --delay SECONDS` enforce a minimum interval between requests to the **same host** (keyed by hostname) — thread-safe, shared across `bulk`'s worker pool, and different hosts never block each other. Proactive politeness so callers stay under published limits instead of only reacting to 429s. Default off (fully backward-compatible). Closes #49.
- `fetch()` tier range — new `min_tier` / `max_tier` kwargs and `--min-tier` / `--max-tier` CLI flags bound the fallback chain: `max_tier="curl_cffi"` caps escalation (never launches the browser), `min_tier="playwright"` forces the JS tier, and `tier=` is now sugar for `min==max`. The tier CLI flags are validated choices — an invalid value is rejected with a clear error (no more type-ignore on the CLI). Closes #80.
- `fetch()` request-body support — new `json` (any JSON-serialisable object) and `content` (raw `bytes`) kwargs, threaded through the httpx and curl_cffi tiers so POST/PUT JSON APIs (search/pagination/GraphQL endpoints that reject bodyless requests) can be called. Backward-compatible (both default `None`). The playwright tier stays GET-only: a body request that would escalate to — or is pinned to — playwright raises `FetchError` rather than dropping the body; passing both `json` and `content` also raises. Closes #46.
- `docs/scraping-landscape.md` empirical findings — a re-probed (2026-07-06) "User-Agent string vs. client fingerprint" table (`www.hamiltoncompany.com` `403`s a browser-UA `curl` but `200`s polyfetch's `httpx`/`curl_cffi` tiers), plus two takeaway bullets: a UA swap is insufficient when a site fingerprints the client independently of the UA (the `curl_cffi`-tier rationale), and tier-1 `httpx` already clears some 403-for-raw-clients targets with reactive-only escalation. Closes #36, #39.
- `polyfetch fetch` conditional-GET flags — `--etag` and `--if-modified-since` send `If-None-Match` / `If-Modified-Since` so a cached URL returns `304 Not Modified` on a match (bandwidth-cheap re-fetches). Exposes the existing `fetch(..., etag=, last_modified=)` kwargs on the CLI; a caller-supplied header of the same name still wins. Closes #85.
- CI: `bump-version` + `tag-release` GitHub Actions workflows — automate the two-step release pipeline (`bump-my-version` → `chore(release)` PR → tag + GitHub Release from the CHANGELOG section), matching the qte77 sibling convention. `[tool.bumpversion]` in `pyproject.toml` drives the file/CHANGELOG rewrites (incl. the `uv.lock` self-ref). See README "Versioning".
- `USING.md` — machine-facing "use without installing" contract for consuming polyfetch from another project or agent via `uv run --directory` (env-borrow, no venv poison): canonical invocation, `--json` output schema, error/exit-code contract, and the stable public surface. Discoverable from README (role nav + References) and CONTRIBUTING. Folds in #41.
- CI: `.github/workflows/test.yml` + a check-only `make ci` recipe — runs ruff (check-only), pyright, complexipy, and pytest (coverage ≥ 90, e2e skipped) on every push/PR to `main`. Python tests/types/lint previously ran only locally via `make validate`; they now gate PRs. `make ci` is the non-mutating counterpart of `make validate` (uses `ruff format --check` / `ruff check` instead of the `--fix` formatters). Closes #98.
- `polyfetch fetch` render flags for the playwright tier — `--wait-until`, `--wait-for-selector`, `--wait-for-function`, and `--screenshot viewport|<css>` + `--screenshot-out <path>` (writes the PNG). Exposes the existing `RenderOptions` surface on the CLI so env-borrow/agent consumers can render + screenshot without an in-clone script (`actions` stay Python-only). Base64 screenshot inside `--json` deferred to #105. Closes #94.
- `RenderAction` + `RenderOptions(actions=...)` — scripted playwright steps (`click`/`click_text`/`fill`/`wait_for_selector`/`wait_ms`) run **in order, before** the waits/capture, so callers can drive a page (toggle a control, fill a field) before screenshotting. Exported from the package root alongside `RenderOptions`; library-only (not CLI-expressible — structured, not flag-shaped). Closes #71.

### Changed

- README hero + `## What` refreshed to the shipped surface — the tagline now leads with the typed `fetch()` / reactive fallback / render depth (dropped the "opt-in e2e tests" dev-detail), and `## What` gains bullets for tier pinning/range (`tier`/`min_tier`/`max_tier`), request bodies (`json`/`content`), per-host `Throttle`, and the deeper browser tier (named screenshots, `render_session`, console/network capture). Docs-only (no API/behaviour change). Also de-duplicated the "always use `make`" tooling rule: `AGENTS.md` now references [CONTRIBUTING → Tooling discipline](CONTRIBUTING.md#tooling-discipline) instead of restating it (single source of truth). Closes #124.
- README restructured to the qte77 doc-structure canon — added `## What` (value bullets) and `## Why` (incumbent → gap → differentiation) sections, a Test/CI status badge, and a standalone `## License` (SPDX + `NOTICE`); cleaned the hero to H1 + tagline + badges; reordered to Hero → Badges → What → How → Why → References → License; and moved the full public-API signatures out to a new [`docs/api-reference.md`](docs/api-reference.md) (README now links to it). No API or behaviour change. Closes #55.
- `polyfetch fetch`/`bulk` now emit **structured JSON errors** under `--json`: both share the schema `{url, error_type, status, message}` (`fetch` prints it to stdout, honoring `--json` on failure; every failed `bulk` line matches). `error_type` is the exception class (`GoneError`/`AuthRequired`/`LegalBlock`/`FetchError`) and `status` the terminal HTTP code (or `null`); terminal exceptions now carry `.status`. **Breaking for `bulk` JSON consumers:** replaces the old `{"error": "GoneError: …", "backend": null}` line shape. Closes #101.

### Fixed

- Playwright tier now **retries retryable 5xx statuses** (`{429,500,502,503,504}`) and honors `Retry-After`, matching the httpx/curl_cffi tiers. Previously a 5xx response was wrapped and returned as success instead of being retried; a persistent 5xx now raises `FetchError` after `max_attempts`. Closes #84.

### Security

- Re-added `defusedxml` (dropped in 0.5.0 with the arXiv wrapper) for the new `utils/sitemap.py`, which parses untrusted third-party sitemap XML via `defusedxml.ElementTree.fromstring` instead of stdlib `xml.etree.ElementTree` — mitigates XML attacks (billion-laughs, external-entity expansion; Bandit B314). The sitemap helper also SSRF-guards every fetched URL (initial + child sitemaps) against literal internal IPs. Part of #33.

## [0.5.0] - 2026-07-04

### Added

- `RenderOptions` + `fetch(url, *, render=RenderOptions(...))` — grouped playwright-tier controls: `wait_until` (`"networkidle"` lets XHR settle), `wait_for_selector`, `wait_for_function` (JS predicate — captures client-hydrated values), and `screenshot` (`"viewport"` or a CSS selector → PNG bytes on `Response.screenshot`; `full_page` unsupported — Chromium writes 0 bytes on tall pages). Ignored by the httpx/curl_cffi tiers. `wait_for_selector` stays as a top-level `fetch()` convenience that seeds `render`. Closes #67, #68.
- `Response.permanent_redirect_to: str | None` — set to the `Location` target on a permanent redirect (301/308) so callers can update stored URLs; `None` for temporary redirects (302/303/307) and non-redirects. Populated by all three backends. Closes #31.
- `docs/architecture.md` + `docs/userstory.md` — fallback-chain data flow / component responsibilities / invariants, and a user-story→coverage map (matches the qte77 sibling-repo doc convention); linked from README + CONTRIBUTING.

### Removed

- **BREAKING:** the arXiv source wrapper (`polyfetch_scrape.sources.arxiv`, the `sources/` namespace) and the `polyfetch arxiv get` CLI subcommand; dropped the now-unused `defusedxml` dependency. Domain API wrappers move to downstream packages that consume `fetch()` — see #89.

## [0.4.0] - 2026-07-02

### Added

- Typed terminal-status errors `AuthRequired` (401/407), `GoneError` (404/410), and `LegalBlock` (451) — all `FetchError` subclasses, exported from the package root alongside `FetchError`. A shared `raise_for_terminal_status()` in `_backends/` maps each status to its type. Closes #27.
- `fetch(url, *, etag=..., last_modified=...)` — conditional requests for polling callers: sets `If-None-Match` / `If-Modified-Since` so an unchanged resource returns `Response(status=304)` (empty body) and the caller skips re-downloading/re-parsing. Caller-supplied conditional headers (any case) win; on-disk validator cache out of scope. Closes #48.
- `README.md` "When to reach for this" section framing polyfetch-scrape against Claude Code's WebFetch ceiling (no header control, default UA 403s on hardened sites, no TLS-fingerprint control, no JS rendering). Closes #35.
- `fetch(url, *, tier="httpx"|"curl_cffi"|"playwright")` and `polyfetch fetch --tier ...` — pin a single backend and skip the fallback chain: force the browser tier for known-JS pages (#70) or fail fast on the cheap httpx tier without escalating to the slow browser tier (#47). The pinned backend's error propagates directly (no escalation); `wait_for_selector` only applies when the playwright tier runs. Closes #47, #70.
- Tier-escalation logging: `fetch()` emits an `INFO` record on the `polyfetch_scrape` logger each time it escalates a tier (httpx → curl_cffi → playwright). The package attaches a `NullHandler`, so it stays silent until the application configures logging — observability for "why did this request reach the browser tier?". Closes #44.
- `easter_hunt` contrib module (`src/polyfetch_scrape/contrib/easter_hunt/`) — opt-in page-artifact scanner built on the public `fetch()`. Three pure detectors (`html_comments` recruiting/novelty comments, `weird_headers` curated header table, `wellknown_present` with a soft-404 body sniff), a `hunt()` orchestrator, a `polyfetch easter-hunt scan` CLI subcommand (`--seeds-file`, `--include-wellknown`, `--json`), and a `make hunt` recipe + `examples/easter-hunt-seeds.txt`. Contrib is an unsupported extra: core never imports it and removing the directory leaves the core CLI functional.
- **Stage 0.4.0 part 1: arXiv source wrapper** (`polyfetch_scrape.sources.arxiv`):
  - `ArxivPaper` frozen dataclass: `arxiv_id`, `title`, `authors`, `abstract`, `categories`, `pdf_url`, `abs_url`, `published_at`, `updated_at`.
  - `get(arxiv_id, *, timeout=30.0) -> ArxivPaper` calls `fetch()` against the arXiv export API and parses Atom XML via `defusedxml.ElementTree` (mitigates Bandit B314).
  - `ArxivError(FetchError)`, `ArxivNotFoundError`, `ArxivParseError` exception types.
  - CLI: `polyfetch arxiv get ID [--json]`.
  - E2e: `test_arxiv_source_get_real_api` against real arXiv API.
- New top-level `sources/` namespace (vs private `_backends/`); first source.
- `.devcontainer/devcontainer.json` — Codespaces config mirroring qte77/polyforge-orchestrator; `containerEnv` maps `GH_PAT` user-secret to `GH_TOKEN`; `postCreateCommand: gh auth setup-git` so `git push` also honours `$GH_PAT`.
- `CONTRIBUTING.md` — three-file separation (README orientation / CONTRIBUTING commands+standards / AGENTS.md AI-rules) per qte77/Agents-eval.
- `make probe_bulk FILE=urls.txt [WORKERS=N] [TEXT=1]`; `make probe` gains `BROWSER=`, `MAX_ATTEMPTS=` overrides.
- `polyfetch_scrape.utils.http_ua` — generalized port of `qte77/scrape-stock-kpi/src/utils/http_ua.py` (no pydantic-settings dep): `USER_AGENTS` tuple of 5 desktop browser UAs (refresh quarterly from useragents.me/), `STABLE_USER_AGENT = USER_AGENTS[0]` for endpoints that profile per-UA over time, `pick_user_agent(rng=None)` for rotation with optional seeded RNG. The sibling repo's `require_https()` guard is intentionally not ported (incompatible with this project's "fetch any URL" contract).
- `polyfetch fetch --show-body` — prints the raw response body instead of the summary; handy for verifying the outbound `User-Agent` against a header-echo endpoint (e.g. `polyfetch fetch https://httpbin.org/user-agent --show-body`; also `postman-echo.com/headers` or `ifconfig.me/ua`). Takes precedence over `--json`.
- `examples/fallback-tier-targets.txt` + `examples/fallback_tiers_demo.py` (`make demo_tiers`) — the hardest ToS-safe target per fallback tier, and a runnable demo that drives each backend directly: httpx-vs-curl_cffi TLS/JA3 fingerprint diff, plus a Patchright JS render with a screenshot (`examples/screenshots/`, git-ignored). `lychee.toml` excludes the two anti-bot challenge URLs that 403 every tier by design.
- `examples/render_screenshot.py` (`make render [URL=... ] [OUT=dir]`) — minimal direct-drive Patchright/Chromium renderer for dynamic (JS) pages: waits for `networkidle`, then saves a full-page and a viewport PNG to `--out-dir` (default `examples/screenshots/`, git-ignored). Defaults to `quotes.toscrape.com/js` so `make render` is a bare demo. A stop-gap until first-class screenshots land in the toolkit (#68); richer knobs (wait strategies, `full_page`→clip fallback, console capture) are tracked against #67/#68/#72.

### Changed

- **BREAKING:** terminal HTTP statuses now **raise** a typed error instead of returning a `Response`. 401/407 → `AuthRequired`, 404/410 → `GoneError`, 451 → `LegalBlock`, raised on the first attempt in all three backends (httpx, curl_cffi, playwright) with no retry and no tier escalation — 451 in particular never reaches the fingerprint tiers (RFC 7725). Callers that previously inspected `resp.status == 404` must now catch `GoneError` (or its base `FetchError`). The CLI reflects this too: `polyfetch fetch` now exits 1 (e.g. `FetchError: terminal HTTP 404: ...`) on these statuses instead of printing a status summary, and `polyfetch bulk` counts them as failures. Closes #28, #30, #34, #75.
- Retry/backoff now honors a server `Retry-After` header on retryable responses (429/503/5xx): `_backends/{httpx,curl}_backend` parse `Retry-After` (delta-seconds or HTTP-date via `retry.parse_retry_after`) and wait that long — capped at `RETRY_AFTER_CAP_S` (60s) by `retry.next_delay` to avoid a pathological hang — instead of the exponential backoff, falling back to exponential when the header is absent/unparseable. Prevents the fixed backoff from retrying before the server's cooldown elapses (which can escalate a 429 to a hard block). Closes #29.
- `polyfetch bulk FILE` (and `make probe_bulk`) now skip blank lines and `#`-prefixed comments when reading the URL file, matching `easter-hunt scan --seeds-file`. `examples/fallback-tier-targets.txt` is now runnable as a whole: `make probe_bulk FILE=examples/fallback-tier-targets.txt`.
- `README.md` + `CONTRIBUTING.md` — surface the demo recipes: README Fallback-Chain section now points to `make demo_tiers` and `examples/fallback-tier-targets.txt` (ToS-safe targets per tier difficulty, runnable via `make probe_bulk`); CONTRIBUTING command reference gains `make demo_tiers` and `make hunt` rows. Closes #62.
- `make probe_bulk` now forwards `MAX_ATTEMPTS=N` to `polyfetch bulk` (matching `make probe`), so the tier ladder can fail fast on the Ceiling 403s.
- Example screenshots (`examples/screenshots/*.png`, including the `demo_tiers` sample) are now git-ignored and no longer tracked — regenerable via `make demo_tiers` / `make render`; stops binary churn on re-runs.
- `_backends/httpx_backend.py` — now also injects browser-default `Accept` and `Accept-Language` headers when the caller omits them (helper renamed `_with_default_ua` → `_with_default_headers`). httpx's `Accept: */*` and absent `Accept-Language` were additional bot tells on the cheap httpx tier; caller-supplied values (any case) still win. Closes #26.
- `_backends/httpx_backend.py` — outbound `User-Agent` now defaults to `STABLE_USER_AGENT` (Chrome-on-Windows desktop) when the caller doesn't supply one; httpx's `python-httpx/X.Y.Z` default was an immediate bot tell on hardened endpoints, defeating the cheap httpx tier before TLS-fingerprint fallback would even matter. Caller-supplied `User-Agent` (any case) wins. Closes #16.
- `pyproject.toml` — ruff `[tool.ruff.lint] select` graduated per py-harden-ruff §1: adds baseline `I, N, W, UP` and near-free quality + security `B, S, SIM, RUF, PT, PGH` (deferred for follow-ups: `ANN`, `D`, `TC`, `TRY`, `C90`). `tests/**` ignores `S101` (asserts) and `S311` (seeded `random.Random()` for determinism, not crypto). Closes #21.
- `README.md` Development section delegates to `CONTRIBUTING.md` (single source of truth).
- `README.md` References now points at `qte77/polyforge-orchestrator/docs/codespaces.md` as the canonical cross-qte77 home for Codespaces auth/git documentation.
- `AGENTS.md` cross-refs `CONTRIBUTING.md` and mandates `make` recipes + `make validate` before reporting task complete.
- `Makefile` adopts qte77/Agents-eval `# MARK:` section-marker convention (SETUP / QUALITY / APP / HELP) for cross-project muscle memory; `help` recipe now prints recipes grouped under bold section headings via the same awk pattern.

### Removed

- `docs/codespaces-auth.md` and `docs/codespaces-git-defaults.md` — content merged into `qte77/polyforge-orchestrator/docs/codespaces.md` as the canonical cross-qte77 home (single source of truth across qte77 ecosystem). README links now point there.
- `docs/scraping-landscape.md` — the full scraping/crawling/extraction tool catalog; reduced to a pointer stub at the `ai-agents-research` SSOT (`docs/non-cc/web-scraping-extraction-landscape.md`, moved 2026-06-16 via `ai-agents-research#248`). Retains only this repo's own `httpx → curl_cffi → Patchright` fallback-chain probe findings. Closes #52.

### Fixed

- `polyfetch fetch --show-body` now writes the raw response **bytes** via `sys.stdout.buffer` instead of decoding to text first. The old `typer.echo(body.decode("utf-8", "replace"))` emitted nothing when stdout was redirected/piped under a non-UTF-8 locale and mangled binary bodies; the byte-level write preserves the exact server response on every stdout type. Closes #66.
- `Makefile` `probe` recipe no longer leaks shell-env vars (e.g. devcontainer-set `BROWSER=...`); flag forwarding now uses `$(origin VAR)` to gate on `command line`/`file` only.
- `CONTRIBUTING.md` — replaced YAML frontmatter with a proper `# Contributing to polyfetch-scrape` H1 so `markdownlint-cli2` MD041 / MD022 / MD003 all pass (frontmatter wasn't rendered by GitHub anyway).
- `lychee.toml` — new local lychee config narrowly excluding (a) `compare/` + `releases/tag/` URLs to v0.1.0..v0.3.1 that CHANGELOG references but were never pushed as tags, (b) `www.epo.org` which intermittently returns HTTP/2 protocol errors. Both block every PR on `main` until addressed; the real fix for (a) is to push the tags retroactively.

### Security

- `sources/arxiv.py` parses XML via `defusedxml.ElementTree.fromstring` instead of stdlib `xml.etree.ElementTree.fromstring` to mitigate XML attacks (billion-laughs, external entity expansion). Stdlib `xml.etree.ElementTree.fromstring` on untrusted XML is Bandit B314.
- `easter_hunt.hunt()` enforces a literal-IP SSRF guard before every fetch: a seed whose host is a private, loopback, link-local, unspecified, reserved, or multicast IP raises `ValueError` (surfaced as exit 2 by the CLI) before any network call. Literal-IP only — DNS-based SSRF and obfuscated IP encodings (decimal/hex/octal) are documented as out of scope for v0.1.

## [0.3.1] - 2026-04-26

### Added

- `polyfetch` CLI (typer-based): `polyfetch fetch URL`, `polyfetch bulk FILE`, `polyfetch --version`. `fetch` defaults to human text; `--json` opts in. `bulk` defaults to JSON-lines; supports `--workers N` for `ThreadPoolExecutor` concurrency. Bulk continues on error and exits 1 if any URL failed.
- `make probe URL=...` recipe wrapping the CLI.
- `[project.scripts]` entrypoint in `pyproject.toml`; `typer` promoted from transitive to explicit runtime dep.

### Fixed

- `pyproject.toml` `license` field now uses the SPDX expression string per PEP 639 instead of the deprecated `{ text = "Apache-2.0" }` table form. Schema validators were rejecting the inline-table.

## [0.3.0] - 2026-04-26

### Added

- Patchright (Apache-2.0 CDP-leak-patched Playwright fork) as the third fallback tier in `_backends/playwright_backend.py`. Triggered when both httpx and curl_cffi raise `FingerprintBlock`. Headless Chromium with `wait_until="domcontentloaded"`.
- `wait_for_selector: str | None` kwarg on `fetch()`; threaded only into the playwright tier.
- `make setup_browsers` recipe (`uv run patchright install chromium`); separate from `setup_dev` because the binary is ~300 MB.
- `docs/scraping-landscape.md` → "Empirical findings — polyfetch-scrape probes" subsection with first-party citations from curl_cffi and Patchright READMEs.

### Changed

- `Response.backend` literal widened to `"httpx" | "curl_cffi" | "playwright"`.
- `client.fetch()` becomes a three-tier orchestrator: httpx → curl_cffi → playwright.

### Notes

- Hardened Cloudflare targets (g2.com tier) remain blocked in headless CI; Patchright's own README requires `launch_persistent_context(channel="chrome", headless=False)` for those, which CI doesn't provide. Documented as `test_g2_remains_blocked_in_headless_ci` xfail with the cited reason.

## [0.2.0] - 2026-04-26

### Added

- `_backends/curl_backend.py` — second fallback tier with Chrome TLS impersonation via `curl_cffi`.
- Internal `FingerprintBlock` sentinel in `_backends/__init__.py`: raised by httpx tier on persistent 403 / TLS error so the orchestrator falls through to curl_cffi.
- `browser: "chrome" | "firefox"` kwarg on `fetch()` for impersonation profile selection.
- E2e proof: `test_cloudflare_fronted_target_succeeds_via_curl_cffi` (against `nowsecure.nl`, the curl_cffi project's canonical anti-bot demo target).

### Changed

- httpx logic refactored into `_backends/httpx_backend.py`; `client.fetch()` becomes a thin orchestrator over the backend modules.
- `FetchError` moved from `client.py` to `errors.py` to break a `client` ↔ `_backends` import cycle.
- `Response.backend` literal widened to `"httpx" | "curl_cffi"`.

## [0.1.0] - 2026-04-26

### Added

- `src/polyfetch_scrape/client.py` — sync `fetch(url, *, method, headers, timeout, retry) -> Response` over `httpx.Client`. Retries `{429, 500, 502, 503, 504}` and `httpx.TransportError`; raises `FetchError` after exhausting `RetryPolicy.max_attempts`.
- `src/polyfetch_scrape/response.py` — frozen `Response` dataclass: `url`, `status`, `headers`, `body`, `content_type`, `backend`.
- `src/polyfetch_scrape/retry.py` — `RetryPolicy` + `should_retry()` predicate. Defaults: 3 attempts, 0.2 s initial backoff, ×2 factor.
- `Makefile` mirroring qte77/Agents-eval recipes (`setup_uv`, `setup_dev`, `lint_src`, `lint_tests`, `type_check`, `complexity`, `test`, `test_coverage`, `validate`, `quick_validate`); all wrap `uv run` (uv-only).
- `pyproject.toml` — `pytest filterwarnings = ["error"]`, branch coverage with `fail_under = 90`, pyright `typeCheckingMode = "strict"`.
- Opt-in `e2e` pytest marker + `make test_e2e` recipe (httpbin / arxiv smoke tests, no network in default `make test`).
