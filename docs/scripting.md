# Scripting cookbook

Worked recipes for the **scripting substrate** — the second of polyfetch's [two
layers](../README.md#two-layers-engine--scripting-substrate). `render_session(url)`
owns the browser install, launch/teardown, console/network capture, and the SSRF
guard; you own the app-specific steps once you have a live `Page` on `s.page`. Every
snippet below uses only the public `RenderSession` surface: `click` / `click_text` /
`fill` / `submit` / `wait_for_selector` / `wait_for_function` / `wait_ms` / `shot` /
`save_storage_state`, plus `.page`, `s.console_errors`, `s.network_failures`,
`s.network_log`, `s.screenshots`, `s.video_path`, and `s.har_path`.

## DevTools capture

Wire any `page.on(...)` listener to react to DevTools events as the page runs — the
same signals the Chrome DevTools console/network panels show:

```python
from polyfetch_scrape import render_session

with render_session(url) as s:
    s.page.on("console", lambda m: print(m.type, m.text))  # console.log/warn/error
    s.page.on("pageerror", lambda e: print("uncaught JS:", e))  # uncaught JS exceptions
    s.page.on("requestfailed", lambda r: print(r.url, r.failure))  # failed network requests
    s.click_text("Load more")

    print(s.console_errors)  # always-on: console + uncaught-JS errors, whole session
    print(s.network_failures)  # always-on: failed / >=400 requests, whole session
```

You don't have to wire listeners at all — `s.console_errors` and `s.network_failures`
fill for the whole session (initial page load included) with no setup.

> **Caveat:** a headless capture reflects only *this* runner's network. A cross-origin
> failure a real user hits (CORS, a browser extension, a proxy) can succeed here and
> read clean — treat an empty capture as "no error on this network", not "no error".

## Full network log + SSE capture

`s.network_failures` only sees failures. For the **full** request picture — including
`EventSource` (SSE) message frames, which `page.on(...)` cannot see at all —
`capture_network=True` opens a separate CDP session (sending only `Network.enable`)
and fills `s.network_log`:

```python
from polyfetch_scrape import render_session

with render_session(url, capture_network=True) as s:
    s.wait_for_selector(".stream-done")  # let the page's EventSource messages land

for entry in s.network_log:
    print(entry["method"], entry["url"], entry["status"], entry.get("error"))
    for msg in entry["sse_messages"]:
        print("  SSE:", msg["event"], msg["data"])

print(s.network_log_truncated)  # True if the 1000-entry / 1000-SSE-message cap was hit
```

Each entry carries `url`, `method`, `resource_type`, `status` (`None` if the request never
got a response), `error` (the CDP failure reason, e.g. `"net::ERR_CONNECTION_REFUSED"`, or
`"unfinished at close"` if the context closed before a response or failure arrived; `None`
otherwise), `start_ms`/`duration_ms`, an optional `redirected_to` (the next hop's URL, set on
a hop that redirected), and `sse_messages` — a list of `{event, data, timestamp_ms}` for an
`EventSource` request, empty for everything else. `data` is truncated to 2 KB per message.

**A redirect chain is one entry per hop, not one entry for the whole chain.** CDP reports an
entire chain under a single internal request ID, so each hop lands as its own entry, with
`redirected_to` on the finished hop naming the next one:

```python
for entry in s.network_log:
    print(entry["url"], entry["status"], entry.get("redirected_to"))
# .../start   302   .../hop2
# .../hop2    302   .../final
# .../final   200   None
```

The same flag works on the one-shot tier: `fetch(url, render=RenderOptions(capture_network=True))`
→ `Response.network_log` / `Response.network_log_truncated`.

> **Never records request/response bodies or header values.** Nothing header-shaped is
> read at all, so there is nothing to redact (unlike a HAR, which needs an explicit
> `Cookie`/`Authorization` redaction story once one exists).
>
> **Stealth safety — three separate checks, each guarding a different claim.** The extra CDP
> session sends only `Network.enable` — never `Runtime.enable`/`Console.enable`/`Page.enable`,
> the specific leaks Patchright's own stealth model patches around — and **this is guarded by
> a unit test pinning the exact `cdp.send` calls**, not by anything in the browser. Separately,
> a real-browser check confirms `navigator.webdriver`/`window.chrome` are unaffected by turning
> capture on — a narrower sanity check of those two specific signals (which are actually
> controlled by Chromium launch flags, not by which CDP domains are enabled), not a general
> detectability guarantee. A third check confirms this coexists with HAR recording,
> `page.route`, and `s.network_failures` on the same page. Detectability by anti-automation
> fingerprinting scripts beyond the two signals checked is **unverified** — this capture opens
> a second CDP attachment to the page, and no broader detection-suite probe (e.g. a full
> Brotector run) has been done against it.

## HAR summary recipe

`record_har_path` (on `render_session(...)` or `RenderOptions`) writes a standard HAR 1.2 file
of every request the session makes — openable in Chrome DevTools or any HAR viewer. This is a
**recipe, not an engine helper** (AHA): summarizing a HAR is app-specific (which breakdown you
care about varies), so it stays a snippet here rather than a `utils.har` module or `polyfetch har`
command, until a second consumer needs the same summary.

```python
import json
from collections import Counter
from urllib.parse import urlparse

from polyfetch_scrape import render_session


def _resource_type(mime_type: str) -> str:
    if "html" in mime_type:
        return "document"
    if "javascript" in mime_type:
        return "script"
    if "css" in mime_type:
        return "stylesheet"
    if mime_type.startswith("image/"):
        return "image"
    if "json" in mime_type:
        return "xhr/fetch"
    return "other"


def summarize_har(path: str) -> None:
    with open(path) as f:
        entries = json.load(f)["log"]["entries"]

    document_host = urlparse(entries[0]["request"]["url"]).netloc if entries else None
    by_host = Counter(urlparse(e["request"]["url"]).netloc for e in entries)
    by_type = Counter(_resource_type(e["response"]["content"].get("mimeType", "")) for e in entries)
    failures = [
        e for e in entries if e["response"]["status"] == 0 or e["response"]["status"] >= 400
    ]
    total_bytes = sum(max(e["response"]["content"].get("size", 0), 0) for e in entries)
    slowest = sorted(entries, key=lambda e: e.get("time", 0), reverse=True)[:5]
    third_party = sorted(h for h in by_host if h and h != document_host)

    print("Requests by host:", dict(by_host))
    print("Requests by type:", dict(by_type))
    print(f"Failures ({len(failures)}):", [e["request"]["url"] for e in failures])
    print(f"Total bytes: {total_bytes}")
    print("Slowest requests:")
    for e in slowest:
        print(f"  {e.get('time', 0):.0f}ms  {e['request']['url']}")
    print("Third-party hosts:", third_party)


with render_session(url, record_har_path="session.har") as s:
    s.wait_for_selector(".content")

summarize_har(s.har_path)
```

`response.content.mimeType` and `entry.time` are standard HAR 1.2 fields (not Patchright-specific),
so this works on a HAR from any tool. `stdlib json` only — no new dependency.

> **Security:** a HAR records every request/response header, including `Cookie` and
> `Authorization`. It's safe while polyfetch has no authenticated-session support, but once one
> lands (#200/#178) a HAR taken during a logged-in session **will** contain live credentials.
> Never commit or share a HAR file uninspected — treat it like a secret. `record_har_content`
> defaults to `"omit"` (no response bodies); headers are not redacted.

## Performance trace recipe

`browser.start_tracing()` / `browser.stop_tracing()` capture a raw Chromium trace —
openable in Chrome DevTools' Performance panel — including navigation timing and
paint markers (`firstPaint`, `firstContentfulPaint`, `largestContentfulPaint::Candidate`,
`LayoutShift`). This is a **recipe, not an engine feature** (AHA/#230): it's a low-level,
browser-wide capability, not a per-request concern, so it stays a snippet here rather than
a `capture_performance` option. Core Web Vitals scoring/pass-fail stays a consumer concern
(the estate `perf-cwv-pass` skill), per [`docs/architecture.md`](architecture.md).

Trace the **initial page load** before `render_session()` navigates, so start tracing
first and drive the navigation yourself with raw Patchright — this is the pattern
documented by Patchright itself, and the only one verified to reliably include
navigation + paint markers:

```python
import json

from patchright.sync_api import sync_playwright

TRACE_CATEGORIES = ["loading", "blink.user_timing"]  # minimal set for nav/paint/LCP marks

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    browser.start_tracing(page=page, categories=TRACE_CATEGORIES)
    page.goto("https://example.com", wait_until="load")
    page.wait_for_timeout(300)  # let the trace buffer flush before stopping
    trace_bytes = browser.stop_tracing()
    browser.close()

trace = json.loads(trace_bytes)
events = trace["traceEvents"]
nav_start = next(e for e in events if e["name"] == "navigationStart")
fcp = next(e for e in events if e["name"] == "firstContentfulPaint")
lcp = next((e for e in events if e["name"] == "largestContentfulPaint::Candidate"), None)

print("FCP (ms):", (fcp["ts"] - nav_start["ts"]) / 1000)
if lcp:
    print("LCP (ms):", (lcp["ts"] - nav_start["ts"]) / 1000)
```

To trace a specific **interaction** inside an already-open `render_session()` — e.g. "did
this click cause a layout shift" — reach the browser via `s.page.context.browser` and
start tracing around just that action. This is a **forward** capture (new events during the
window) and was reliable in testing; retroactively re-capturing marks from *before* tracing
started was not (see caveats below), so don't rely on it for the initial-load metrics:

```python
from polyfetch_scrape import render_session

with render_session(url) as s:
    browser = s.page.context.browser
    browser.start_tracing(page=s.page, categories=["loading", "blink.user_timing"])
    s.click_text("Load more")
    s.wait_ms(300)
    trace_bytes = browser.stop_tracing()

trace = json.loads(trace_bytes)
shifts = [e for e in trace["traceEvents"] if e["name"] == "LayoutShift"]
```

A `LayoutShift` event's `args.data.score` is its individual shift score; `had_recent_input`
is `True` for shifts the browser attributes to a recent user action (clicks, typing) — those
are correctly excluded from a cumulative CLS score, matching the CLS spec.

`stdlib json` only, no new dependency. The trace is a plain JSON object (`{"metadata": …,
"traceEvents": [...]}` — Chrome's "Trace Event Format"); `ts` is microseconds on an
internal monotonic clock, so always compute deltas against another event in the same
trace (e.g. `navigationStart`), never against wall-clock time.

**Verified (patchright 1.63.0 / Chromium 153.0.8010.12, 2026-10-21, against
`https://example.com` and a local `python -m http.server` page):**

- `browser.start_tracing()` / `stop_tracing()` work and return a non-empty trace. The
  default category set is large and unfocused (≈800 KB / 3,200+ events for a single trivial
  page load, no paint/LCP markers included); `categories=["loading", "blink.user_timing"]`
  is both smaller (≈100 KB / ~250 events) and the set that actually includes
  `firstContentfulPaint` / `largestContentfulPaint::Candidate` / `navigationStart`.
- `performance.getEntriesByType("navigation")` **is** reachable via `page.evaluate()` and
  returns the full Navigation Timing entry (`domContentLoadedEventEnd`, `loadEventEnd`,
  `transferSize`, etc.) — Patchright's isolated-evaluate-world caveat
  ([`AGENT_LEARNINGS.md`](../AGENT_LEARNINGS.md)) applies to page-script-defined globals (unless you pass
  `isolated_context=False`, see [What NOT to do](#what-not-to-do)), not
  to this native DOM API.
- `performance.getEntriesByType("paint" | "largest-contentful-paint" | "layout-shift")` via
  `page.evaluate()` — including a buffered `PerformanceObserver`, the standard fallback for
  entries that fire before a listener attaches — consistently returned **empty**, even though
  `PerformanceObserver.supportedEntryTypes` lists all three as supported. The *same* paint/LCP
  events are present in the Chrome trace for the same page load. Root cause (a headless-mode
  gap vs. a Patchright-specific restriction) is **UNVERIFIED**; the actionable takeaway is: use
  the trace for paint/LCP/CLS, use `evaluate()` only for Navigation Timing.
- Starting a trace on a page that already finished loading minutes/seconds earlier did
  **not** reliably reproduce that load's `navigationStart`/paint marks — results varied
  run to run. Starting the trace before `page.goto()` (as shown above) was fully reliable
  across repeated runs.
- CDP (`page.context.new_cdp_session(page)`, `Performance.enable` + `Performance.getMetrics`)
  worked without error or any observable anomaly against these benign targets. Whether
  opening a CDP session changes any automation-detection signal was **not** tested — that
  needs a dedicated fingerprinting test page, out of scope for this spike's benign-targets-only
  constraint, and stays **UNVERIFIED**.

## Embedded video: find, download, inspect

A page's own clip is not the same thing as `--video-out`'s recording — that `.webm` is a screen
recording of **the session**, not the file the page actually serves. To get at the clip itself:
fetch the page on the patchright tier, extract its candidate media URL(s) from the rendered DOM,
download with `--show-body`, then ask `ffprobe`/`ffmpeg` what's in it.

**Try [yt-dlp](https://github.com/yt-dlp/yt-dlp) first.** Its generic extractor already reads the
common static forms (a `<video>`/`<source>` tag, `og:video`, a JSON-LD `VideoObject`) and many
sites have a dedicated extractor. `uvx yt-dlp -O url "<page-url>"` prints the media URL without
downloading; drop `-O url` to download. yt-dlp is not a polyfetch dependency; `uvx` runs it on
demand. It makes its own requests without polyfetch's internal-address guard, so give it only URLs
you would let polyfetch fetch. Use the steps below when yt-dlp's own request is blocked and a polyfetch tier gets
through, or when the player uses a `blob:` source (see the HAR step).

```bash
polyfetch fetch <page-url> --tier patchright --wait-until networkidle --show-body > page.html
```

The patchright tier renders the page first, so `--show-body` is the **post-JS** HTML — the
`<video>` element is there even when a script assembles the player.

Candidate media URLs hide in more than one place: a `<video src>` or `<source src>` inside it, a
`<meta property="og:video" content="...">` tag, or a `data-*` attribute holding a JSON list of
renditions (e.g. `data-sources='[{"src": "...", "width": 1280}, ...]'`). Parse the saved HTML with
stdlib `html.parser` — not a regex, which breaks on attribute quoting and nesting:

```python
import json
from html.parser import HTMLParser


class MediaURLFinder(HTMLParser):
    """Collect candidate media URLs from a page's rendered HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.candidates: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag in ("video", "source") and attr_map.get("src"):
            self.candidates.append(attr_map["src"])
        if tag == "meta" and attr_map.get("property") == "og:video" and attr_map.get("content"):
            self.candidates.append(attr_map["content"])
        for name, value in attr_map.items():
            if name.startswith("data-") and value and value.lstrip().startswith(("[", "{")):
                try:
                    payload = json.loads(value)
                except ValueError:
                    continue
                items = payload if isinstance(payload, list) else [payload]
                self.candidates.extend(
                    item["src"] for item in items if isinstance(item, dict) and "src" in item
                )


finder = MediaURLFinder()
with open("page.html", encoding="utf-8") as f:
    finder.feed(f.read())
print(finder.candidates)  # may contain duplicates/relative paths — resolve against the page URL
```

When the `<video>` src is a `blob:` URL, the player streams through Media Source Extensions and
the rendered DOM holds no usable address. The manifest then appears only as a network request, so
record a HAR and filter it:

```bash
polyfetch fetch <page-url> --tier patchright --wait-until networkidle --har-out page.har
jq -r '.log.entries[].request.url | select(test("\\.(m3u8|mpd)([?#]|$)"))' page.har
```

Hand the URL it prints to `ffmpeg` (below) or `yt-dlp`. Keep its query string, since signed
manifest URLs need it; that also means the printed URL can carry an access token, so treat it
as a secret. The HAR holds every request and response header, cookies included, so treat it as
a secret too.

A plain file (MP4, WebM) downloads the same way as any other binary response:

```bash
polyfetch fetch "<media-url>" --show-body > video.mp4
```

An HLS (`.m3u8`) or DASH (`.mpd`) manifest is not one file — it is a playlist of segment URLs, so
don't fetch it with `--show-body` and expect a playable result. Let `ffmpeg` resolve and stitch
the segments itself:

```bash
ffmpeg -i "<manifest-url>" -c copy video.mp4
```

`ffprobe` answers "what's actually in this file" before anything else does — resolution, duration,
and, critically, whether there's an audio stream at all (worth checking *before* anyone asks for a
transcription of a silent clip):

```bash
ffprobe -v quiet -print_format json -show_format -show_streams video.mp4
```

Read `streams[].codec_type`: no `"audio"` entry means no audio track. Then pull frames — one every
*N* seconds, capped and scaled, so an agent reads them as images instead of guessing from metadata
alone (frames are ground truth here the same way screenshots are ground truth in the [`evaluate`
caveat](#what-not-to-do) below):

```bash
ffmpeg -i video.mp4 -vf "fps=1/5,scale=960:-1" -frames:v 20 frame_%03d.png
```

`fps=1/5` = one frame every 5 seconds; `-frames:v 20` caps the output regardless of clip length;
`scale=960:-1` bounds the width and keeps the aspect ratio.

**Limits:**

- `ffmpeg`/`ffprobe` are external, optional tools, not a polyfetch dependency — skip the metadata
  and frame steps if they aren't installed.
- No audio transcription: this recipe stops at "is there an audio stream", not what it says.
- Public media only: this walks a page already reachable without authentication; it does not
  bypass a login wall or DRM.
- Page content and every URL extracted from it are **untrusted input**. Parse with
  `html.parser`/`json.loads`, never a hand-rolled regex-and-`eval`. Never interpolate an extracted
  URL into a shell string unquoted — pass it as its own `subprocess` argument, or quote it
  explicitly, the same discipline as any other attacker-influenced string. If you fetch a derived
  media URL through your own HTTP client instead of `polyfetch fetch`, remember polyfetch's SSRF
  guard covers only the *discovery* paths (`discover()`, sitemap/feed resolution, `robots.txt`) —
  see [USING.md's Gotchas](../USING.md#gotchas) — not a plain fetch, so treat a URL derived from
  untrusted page content with the same care you'd give any other externally-sourced address.
- A page with no extractable media URL (an opaque blob, DRM-walled, or loaded only as a network
  request — see #182) falls back to `--video-out DIR`: a screen recording of **the session**, not
  the source file, and only for as long as the session stays open.

**Verified** (ffmpeg/ffprobe 6.1.1, patchright 1.63.0, 2026-11-12, against a local
`python -m http.server` fixture page with a synthetic `ffmpeg -f lavfi testsrc` clip, no audio
track): the `<video>`/`<source>`/`og:video`/`data-*` extraction above found the same URL from all
three forms; `--show-body` downloaded the file byte-identical to the source; `ffprobe` correctly
reported a single `video` stream and no `audio` stream; the capped/scaled `ffmpeg` frame command
produced exactly the requested frame count. The HAR step was checked on 2026-12-11 (patchright
1.64.4) against a local page whose `<video>` got a `blob:` src while its script fetched a signed
`.m3u8`: the saved HTML held only the `blob:` URL, and the `jq` filter printed the manifest URL
with its query string. The same day, `uvx yt-dlp -O url` (yt-dlp 2026.12.06) printed the `<source>`
URL of a local static page through its generic extractor.

## Accessibility snapshot

```python
with render_session(url) as s:
    snap = s.page.locator("body").aria_snapshot()
```

`aria_snapshot()` is the current Patchright API for reading the accessibility tree;
`page.accessibility.snapshot()` was removed upstream, so don't reach for it.

## Multi-step walk

A realistic act → assert → act flow — drive the page, wait for the result to settle,
then act again:

```python
with render_session(url) as s:
    s.click_text("Live")
    s.wait_for_selector("input:not([disabled])")
    s.fill("input", "hello")
    s.submit()
    s.wait_for_selector(".message:last-child")
    s.shot("after")
```

On an exception inside the `with` block, `render_session` captures an `"exception"`
screenshot into `s.screenshots` before teardown — useful for post-mortem debugging a
failed walk without adding your own try/except.

If the page answers 4xx/5xx and never reaches `wait_until` (a challenge page that keeps
polling never goes `networkidle`), opening the session raises a `FetchError` that names
the status and sets `.status`, not a bare timeout ([#453](https://github.com/qte77/polyfetch-scrape/issues/453)).
An error page that does load opens the session as usual.

## Read-only survey of an untrusted page

To survey a page's design (hover controls, scroll, open menus and tabs) without
submitting a form, following a link off the page or firing a write, pass
`read_only=True` (#311). Non-GET requests and top-level navigation outside the start
URL's scope (another scheme, host or port, or a path outside the start path's prefix)
are aborted; everything the page needs to render still loads:

```python
with render_session(url, read_only=True, viewport=(390, 844)) as s:
    s.page.hover("nav a")
    s.shot("nav-hover")
    s.page.mouse.wheel(0, 300)
    s.shot("scrolled")
    s.click_text("Menu")  # an in-page toggle: fine
    s.shot("menu-open")
```

A guard, not a sandbox: the page's scripts still run, a redirect the browser follows
after an allowed request isn't re-checked, and WebSocket traffic isn't routed. Scope:
[`docs/api-reference.md`](api-reference.md) (`read_only`). Typing is your choice: the
guard stops a POST submit, not what a GET form carries in its query string.

A blocked same-tab submit or off-scope link leaves the tab on Chromium's error page
(`chrome-error://chromewebdata/`), not on your page; `s.page.go_back()` returns to it.
That reload runs the page's scripts again.

To also keep the page from making the browser reach loopback, link-local, cloud-metadata
(169.254.169.254) or private addresses, add `block_internal=True` (#240 part b). It aborts
every http(s) request to an internal host, fails closed on an unresolvable one, and composes
with `read_only`:

```python
with render_session(url, read_only=True, block_internal=True) as s:
    s.shot("landing")
```

The browser's connections also go through a local pinning proxy (#355), so DNS rebinding
and redirect hops are covered, and WebRTC is kept off UDP outside that proxy (#443). Your own `s.page.route(...)` handler runs
before the context routes, so if it calls `continue_()` it skips both route guards (the
proxy still applies): call `fallback()` instead. Scope: [`docs/api-reference.md`](api-reference.md)
(`block_internal`).

## Framework-controlled inputs — type, don't fill

`s.fill()` (and the `fill` action verb) sets the DOM value directly. On a **controlled
component** — React/Vue/Svelte inputs whose value is bound to framework state — that
leaves the framework's internal state stale, because the `keydown`/`input` events its
`onChange` listens for never fire. The field *looks* filled and the submit sends the
old or empty value:

```python
with render_session(url) as s:
    s.fill("#email", user)  # DOM value set…
    s.fill("#password", pw)  # …framework state never updated
    s.submit()  # server receives EMPTY credentials
```

Type character-by-character instead, which fires the real key events:

```python
with render_session(url) as s:
    s.page.locator("#email").press_sequentially(user, delay=25)
    s.page.locator("#password").press_sequentially(pw, delay=25)
    s.submit()
```

Keep `s.fill()` for plain/uncontrolled forms — it is faster and perfectly correct there.
Like the `evaluate` gotcha below, this one fails *silently*: nothing raises, you just get
the wrong data submitted.

## Authenticated sessions — save once, resume non-interactively

Logging in interactively on every run is slow, and brittle for anything using
single-use/rotating refresh tokens. Log in once, save the session's `storage_state`
(cookies + localStorage), then resume it on later runs without touching the login form
again:

```python
from polyfetch_scrape import render_session

# Run once, interactively or scripted — save the authenticated session.
with render_session(login_url) as s:
    s.page.locator("#email").press_sequentially(user, delay=25)
    s.page.locator("#password").press_sequentially(pw, delay=25)
    s.submit()
    s.wait_for_selector(".dashboard")
    s.save_storage_state("session_state.json")  # creates parent dirs; call INSIDE the `with`
```

```python
# Later runs — resume the session; no login form involved.
with render_session(dashboard_url, storage_state="session_state.json") as s:
    s.wait_for_selector(".dashboard")
    s.shot("dashboard")
```

No display to log in on, or a bot check a script can't pass? `polyfetch takeover URL --save-state FILE`
opens a headed window for a person, then saves the same file (needs a display they can see; see
[USING.md](../USING.md#bot-checks-and-challenges)).

The same `storage_state=` (a path **or** a Playwright storage-state mapping) also works
on the one-shot tier: `fetch(url, render=RenderOptions(storage_state="session_state.json"))`.

**Targeted cookie, no full snapshot:** when all you have is a session token rather than a
full storage-state capture, seed just that cookie instead:

```python
with render_session(
    url, cookies=({"name": "session", "value": token, "url": "https://app.example.com"},)
) as s:
    ...
```

**Bearer-token API headers:** `extra_http_headers=` sends headers (e.g. `Authorization`)
with every request on the context — the browser-tier mirror of `fetch(headers=...)`.
Passing both (`fetch(headers=..., render=RenderOptions(extra_http_headers=...))`) merges
them into one `Authorization`-safe union, `fetch(headers=...)` winning per key, rather
than one silently replacing the other. `extra_http_headers` is sent to **every** origin
the page contacts — don't put a bearer token there if the page also loads third-party
CDNs/analytics you don't want it leaked to.

> **Caveat (per-origin sessions):** a `storage_state`/cookie captured against one origin
> does not authenticate a different subdomain — `cloud.example.com` and `app.example.com`
> need their own captures even behind the same OAuth client. Think "one profile per
> origin", not "one logged-in browser".
>
> **Security:** a `storage_state` file holds live session credentials — cookies and
> localStorage that can impersonate the authenticated user. Handle it exactly like a HAR
> recording: never commit, upload, or share one uninspected, and don't log its contents.

## Live emulation on `.page`

`s.page` exposes Patchright's live emulation calls for changes mid-session:

```python
with render_session(url) as s:
    s.page.set_viewport_size({"width": 1280, "height": 720})
    s.page.emulate_media(color_scheme="dark")
```

These are the *post-hoc* hatches. `device` / `locale` / `user_agent` / video are
context-time only — set once as `render_session(...)` (or `RenderOptions`) arguments,
because they apply at browser `new_context()` time and can't be changed after the page
exists. `viewport` and `color_scheme` sit on the seam: pass them once at
`render_session(...)` time, or change them live on `.page` as above — see
[Two layers](../README.md#two-layers-engine--scripting-substrate) for the full split.

## What NOT to do

By default `page.evaluate` runs in an **isolated execution world** under Patchright (a
stealth Playwright fork), not the page's main world. The DOM is shared, but a JS global
the page's own scripts define (`window.Foo`) reads back as `undefined`, and nothing
raises. To read such a global, pass Patchright's `isolated_context=False`:

```python
with render_session(url) as s:
    s.page.evaluate("() => typeof window.Foo")  # "undefined" — even if Foo is defined and used
    s.page.evaluate("() => typeof window.Foo", isolated_context=False)  # the real type
```

Keep the default for everything else: Patchright's README says the isolated world is how
it avoids the `Runtime.enable` detection leak, and whether a main-world call can be
detected is untested here. Use `s.shot(name)` (screenshots) as ground truth for "did it
render", and `page.on(...)` for "did it load".
