# Glossary

Terms these docs use, in plain words. Each entry says what the term means and points to where polyfetch deals with it. How-to detail stays in [`USING.md`](../USING.md); this page only defines.

## Fetching

### Tier

One of polyfetch's three backends, tried cheapest first: [httpx](#httpx) → [curl_cffi](#curl_cffi) → [Patchright](#patchright). A `403`, a TLS handshake error (not a rejected certificate, nor a server that doesn't speak TLS) or a [soft block](#soft-block) moves the request to the next tier. `--tier` pins one backend; `--min-tier` and `--max-tier` bound the range. See [Fallback tiers](../USING.md#fallback-tiers-automatic).

### httpx

A Python HTTP client, and polyfetch's first tier. It is fast and runs no JavaScript. polyfetch sends a desktop-browser [User-Agent](#user-agent) through it by default rather than httpx's own.

### curl_cffi

Python bindings to curl-impersonate, a build of curl that copies a real browser's TLS handshake. It is the second tier: it gets past blocks that key on the [JA3](#ja3) fingerprint, which a header change alone can't. `--browser chrome|firefox` picks which browser it copies.

### User-Agent

The request header that names the client, such as a browser's version string. Sites read it to tell browsers from scripts, but it is easy to fake, so many also check [JA3](#ja3).

### JA3

A fingerprint of a TLS client, built from the first message of its handshake (TLS version, cipher suites, extensions and curve settings) and hashed. A script and a browser differ here even when they send the same [User-Agent](#user-agent). See the [JA3 project](https://github.com/salesforce/ja3).

## Browser

### Patchright

A stealth fork of Playwright with the same API, and polyfetch's third tier. It drives Chromium, so it is the only tier that runs a page's JavaScript. `render_session()` hands you its live `Page` for scripted flows.

### Headless and headed

A headless browser draws no window; that is the default. A headed browser opens a real window (`--headed`, or `RenderOptions(headless=False)`), which gets past some bot checks a headless launch fails. Headed needs a display; see [Xvfb](#xvfb).

### Xvfb

A virtual X display that draws into memory, so a headed browser can run on a machine with no screen. `xvfb-run -a <command>` starts one for that command. Nobody can see its window, so it doesn't help a [takeover](#takeover).

### CDP

The Chrome DevTools Protocol: how DevTools, and automation tools such as Playwright, inspect and control Chromium. `render_session().page` gives you that surface (console, network, screenshots).

### Isolated world

A separate JavaScript context in the same page. It shares the page's DOM but not the globals the page's own scripts define. Patchright runs `page.evaluate` in one by default; see the caveat in [DevTools capture](../USING.md#devtools-capture-console-network-js-errors).

### HAR

HTTP Archive: a JSON log of every request and response a browser session makes. `--har-out` and `record_har_path` write one. It holds every header, cookies included, so treat it as a secret.

### Storage state

A browser session's cookies and localStorage saved to a JSON file. `--storage-state FILE` loads one, so a later fetch reuses a logged-in or checked session.

### Takeover

`polyfetch takeover` opens a headed window so a person can pass a bot check or log in by hand, then saves the [storage state](#storage-state) for later fetches, or, with `--profile DIR`, keeps the whole browser profile in that directory. See [Bot checks and challenges](../USING.md#bot-checks-and-challenges).

## Blocks

### Bot check and challenge

A page a site shows instead of the content while it decides whether the client is a person, such as an interstitial titled "Just a moment…". A CAPTCHA is the kind that asks a person to solve a puzzle; polyfetch doesn't solve those. Cloudflare marks its challenge pages with a `cf-mitigated: challenge` response header. See [Bot checks and challenges](../USING.md#bot-checks-and-challenges).

### Soft block

A refusal dressed as a success: a `GET` that answers `2xx` (not `204`) with an HTML or missing `Content-Type` and either an empty body or a small (at most 32 KiB) challenge page, instead of a `403`. A challenge page is recognised by structure (a known response header, element id, meta-refresh query key or form action), never by words in the text. polyfetch treats it like a `403` and moves to the next [tier](#tier). See [Errors & exit codes](../USING.md#errors--exit-codes).

### Egress IP

The public address your requests leave from. Sites score its reputation, and data-centre ranges score badly, so a request can be blocked whatever the browser does ([#228](https://github.com/qte77/polyfetch-scrape/issues/228)).

### Reader service

A hosted service that fetches a URL for you and returns the page as text. Your request then comes from its egress IP, not yours. USING.md has a recipe for one under [Bot checks and challenges](../USING.md#bot-checks-and-challenges).

## Sources

### Sitemap

An XML list of a site's URLs, usually at `/sitemap.xml` and often named in `robots.txt`. `polyfetch discover` finds it.

### llms.txt

A proposed Markdown file at a site's root that summarises the site for language models ([llmstxt.org](https://llmstxt.org/)). `polyfetch discover` finds it.

### JSON-LD

Structured data a page embeds in a `<script type="application/ld+json">` tag, usually schema.org types such as `Article` or `Product`. `discover` lists the types; `fetch --jsonld` returns the parsed blocks.

### Wayback Machine and CDX

The Internet Archive's store of past page captures, and the CDX index that lists them. `fetch --archive-fallback` reads the newest capture when every tier fails. See "When nothing works" in [Bot checks and challenges](../USING.md#bot-checks-and-challenges).

## Safety

### SSRF

Server-side request forgery: a URL or redirect that makes your fetcher request an internal address, such as `localhost` or a cloud metadata endpoint. polyfetch blocks some of these; what is and isn't covered is in [Gotchas](../USING.md#gotchas).
