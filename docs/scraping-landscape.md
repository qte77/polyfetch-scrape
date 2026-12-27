---
title: Web Scraping and Data Extraction — Tool Landscape
description: Pointer to the scraping/extraction catalog SSOT in ai-agents-research; retains only polyfetch-scrape's own fallback-chain probe findings
created: 2026-04-23
updated: 2026-11-12
urls_validated: 2026-07-06
---

The scraping / crawling / extraction **tool catalog** (HTTP clients, browser automation, frameworks, AI scrapers, search APIs, managed platforms, document extraction, anti-bot bypass, decision flowchart) is maintained as a single source of truth in `ai-agents-research`:

→ **[Web Scraping & Data Extraction — Tool Landscape (SSOT)](https://github.com/qte77/ai-agents-research/blob/main/docs/non-cc/infrastructure/web-scraping-extraction-landscape.md)** — catalog moved here 2026-06-16 ([ai-agents-research#248](https://github.com/qte77/ai-agents-research/pull/248)); relocated under `infrastructure/` 2026-09-25 ([ai-agents-research#495](https://github.com/qte77/ai-agents-research/pull/495)).

This repo retains only its own implementation-specific probe data below.

## Status-code taxonomy

How `fetch()` maps HTTP status codes to behaviour and exception types (RFC 9110 / RFC 7725 semantics). Terminal statuses raise on the first attempt in every backend — no retry, no tier escalation — so callers get the same typed error regardless of which tier served the request.

| Status | Meaning | polyfetch-scrape behaviour | Type |
|---|---|---|---|
| 200 | OK | returned | `Response` |
| 2xx (not 204), GET, empty body, HTML-or-missing `Content-Type` | Suspected soft block — some anti-bot layers return an empty "success" instead of an explicit 403 ([#237](https://github.com/qte77/polyfetch-scrape/issues/237)) | escalates to the next tier; the final tier raises instead of returning the empty `Response` | `FingerprintBlock` (internal) |
| 204 | No Content | returned unchanged — legitimately empty, exempt from the row above | `Response(status=204)` |
| 301 / 308 | Permanent redirect | the target is surfaced so callers can update stored URLs ([#31](https://github.com/qte77/polyfetch-scrape/issues/31)); also emitted by `fetch` / `bulk --json` ([#188](https://github.com/qte77/polyfetch-scrape/issues/188)) | `Response.permanent_redirect_to` |
| 304 | Not Modified | returned unchanged (conditional GET via `etag` / `last_modified`) | `Response(status=304)` |
| 401 / 407 | Unauthorized / Proxy Auth Required | terminal — raises, not retried/escalated | `AuthRequired` |
| 403 | Forbidden | fingerprint signal — escalates to the next tier | `FingerprintBlock` (internal) |
| 404 / 410 | Not Found / Gone | terminal — raises, not retried/escalated | `GoneError` |
| 429 / 500 / 502 / 503 / 504 | Rate-limit / server errors (`RetryPolicy.retry_on_status` default) | retried (honouring `Retry-After`), then raises after exhaustion | `FetchError` |
| 451 | Unavailable For Legal Reasons | terminal — raises, never escalated to fingerprint tiers | `LegalBlock` |

## Empirical findings — polyfetch-scrape probes (2026-04)

Probed in-tree while building the 0.2.0 / 0.3.0 fallback chain. Results are point-in-time and decay — re-run before relying on them.

| Target | plain `httpx` | `curl_cffi` `impersonate="chrome"` | Patchright `chromium.launch(headless=True)` |
|---|---|---|---|
| `httpbin.org/get` | 200 | n/a | n/a |
| `arxiv.org/abs/...` | 200 | n/a | n/a |
| `nowsecure.nl/` | **200** (was 403 in 2026-04; re-probed 2026-07-16) | **200** | 200 |
| `tls.peet.ws/api/all` | **200** (was TLS verify error in 2026-04; re-probed 2026-07-16) | 200 | n/a |
| `g2.com/` | 403 | 403 | **403** |

The `nowsecure.nl/` and `tls.peet.ws/api/all` httpx-tier results above decayed between the 2026-04 probe and a 2026-07-16 re-probe (both now `200` where they weren't) — a concrete instance of this table's own "results decay — re-run before relying" caveat.

**Session re-probe — User-Agent string vs. client fingerprint (2026-07-06):** issue [#36](https://github.com/qte77/polyfetch-scrape/issues/36) proposed a six-site "default-UA vs. browser-UA" table from an earlier agent session. On re-probe, five of those targets (`thingiverse.com`, `web.archive.org`, `ifactory3d.com`, `biqu.equipment`, `creality3dofficial.com`) now return `200` to **every** client tested — including a bare `curl` with its default UA — so they no longer illustrate a bot-block and are dropped. Only `www.hamiltoncompany.com` still discriminates, and it does so on more than the UA string:

| Client requesting `www.hamiltoncompany.com` | Status |
|---|---|
| `curl` (default `curl/*` UA) | 403 |
| `curl` + Firefox UA + browser `Accept` + Google `Referer` (issue #36 recipe) | 403 |
| polyfetch `httpx` tier (browser UA + `Accept`/`Accept-Language`, OpenSSL TLS) | **200** |
| polyfetch `curl_cffi` tier (`impersonate="chrome"` — browser UA + Chrome TLS/JA3) | **200** |

> Point-in-time observations. Anti-bot rules and site policies change; re-run before relying on these results. This table is descriptive, not prescriptive — see [RFC 9110 §15.5.4](https://datatracker.ietf.org/doc/html/rfc9110#section-15.5.4) for the formal semantics of 403.

**Session re-probe — X / x.com (2026-09-30):** a logged-out login wall that no tier gets past. One attempt per tier via `polyfetch fetch <url> --tier <tier> --max-attempts 1 --json`:

| Request | httpx | curl_cffi | Patchright |
|---|---|---|---|
| `x.com/XDevelopers` (public profile page) | 403 | 403 | 403 |
| `publish.x.com/oembed?url=https://x.com/XDevelopers` (oEmbed, profile URL) | 200 (438-byte JSON) | n/a | n/a |

Reported by another session the same day and **not re-probed here** (no post URL at hand): for a single *post* URL, the default chain returned `200` with a **0-byte body** (reported as success; the empty-2xx gap this exposed is now closed — see the status-code taxonomy table above and [#237](https://github.com/qte77/polyfetch-scrape/issues/237)), the Patchright tier raised a 403 after 3 attempts, and oEmbed for that post returned **402 Payment Required**. Treat post-level oEmbed as paid until re-probed.

Takeaway: this is an authentication wall plus datacenter/automation blocking, not a fingerprint problem that a stronger tier fixes. polyfetch deliberately does not work around it (see README "What it does not do"). The sanctioned automated route is X's paid API.

Both 403 rows carry a *browser* User-Agent, so the block does not key on the UA string alone: a hand-rolled `curl` is refused while polyfetch's browser-shaped `httpx` and `curl_cffi` clients pass the same URL. The discriminating factor is the broader client profile (header set and/or TLS/HTTP-2 signature); the exact factor was not isolated here.

**Session probe — Wayback Machine (2026-12-09, [#329](https://github.com/qte77/polyfetch-scrape/issues/329)):** reading an archived capture by hand hit three traps (an undated snapshot URL answers `302`; the availability API's `closest` capture was not the newest that day; a dated snapshot URL serves the viewer page, the `id_` form the original bytes). They are listed in [USING.md](../USING.md) "When nothing works", and `fetch --archive-fallback` ([#332](https://github.com/qte77/polyfetch-scrape/issues/332)) is built around them. The archives' APIs, rate limits and site-owner opt-outs are catalogued in the SSOT above, section "Web archives as a fallback source".

**Session probe — a challenge depends on who asks (2026-12-12):** `www.crunchbase.com` answered a bare `curl` from our dev container with `HTTP/2 200`, `server: cloudflare` and no `cf-mitigated` header, which Cloudflare sets on every one of its Challenge Pages ([Cloudflare docs](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/)). The same day, a hosted reader service (r.jina.ai, [#366](https://github.com/qte77/polyfetch-scrape/issues/366)) got a page titled "Just a moment...", Cloudflare's challenge title, for the same site. Same site and day, different client and egress IP, opposite outcome. So a challenge result describes the client and its IP at that moment, not the site alone; it is why the weekly CI probe keeps its challenge targets (g2.com, two scrapingcourse.com pages) as expected failures (xfail) rather than pass/fail checks, and why [USING.md](../USING.md) "Bot checks and challenges" says to test from the host that will run the job. In the same reader run, `idealista.com` and `congress.gov` also showed "Just a moment..." and `zoominfo.com` showed "Access to this page has been denied". A bare `curl` from our dev container the same day got:

| Site | Status | Headers | Reading |
|---|---|---|---|
| `www.congress.gov` | `403` | `server: cloudflare`, `cf-mitigated: challenge` | flagged as a Cloudflare Challenge Page by `cf-mitigated: challenge` (body not checked) |
| `www.idealista.com` | `403` | `server: cloudflare`, no `cf-mitigated` | a `403` without the challenge header; the headers don't show whether Cloudflare or the site issued it. The reader's page was titled "Just a moment...", so the two clients likely met different responses |
| `www.zoominfo.com` | `200` | `server: cloudflare` | `curl` got a `200` (body not checked); the vendor behind the reader's denial page was not identified |

**Session probe: small 2xx challenge pages (2026-12-13, [#354](https://github.com/qte77/polyfetch-scrape/issues/354)):** eleven small `2xx` pages from the #368 run were fetched again, one GET each. All reproduced their earlier status and size. The structural markers polyfetch now matches (see [USING.md](../USING.md#errors--exit-codes)), by vendor, with how each was established:

| Vendor | Marker | Basis |
|---|---|---|
| AWS WAF | response header `x-amzn-waf-action: challenge` (status `202`) | vendor-documented: [CAPTCHA and Challenge action behavior](https://docs.aws.amazon.com/waf/latest/developerguide/waf-captcha-and-challenge-actions.html), read 2026-12-13 |
| AWS WAF, header absent | `202` + element `id="challenge-container"` + a `<script src>` ending in `/challenge.js` | observed, 1 page |
| Akamai Bot Manager | `<meta http-equiv="refresh">` whose target carries the query key `bm-verify=` | observed only, 1 page |
| Akamai | element `id="sec-cpt-if"` | observed only, 1 page |
| Imperva | element `id="interstitial-inprogress"` | observed only, 1 page |
| (a retailer's captcha form) | `<form action>` ending in `/validateCaptcha` | observed only, 1 page |

Three of the eleven carry no stable marker (two block pages served as `200` with site-specific markup, one obfuscated loader) and stay uncovered. Full-chain re-run with the markers in place (one attempt per tier, observed once from Codespace egress, 2026-12-13): 8 of 11 left the httpx tier; 3 still came back from httpx as `200` (the uncovered ones). Of the 8, 5 raised `FingerprintBlock` at the last tier, 2 got a real `403` from Patchright, 1 got a terminal `401`. By vendor: AWS WAF 5 (4 `FingerprintBlock`, 1 `403`), Incapsula 1 (`401`), Akamai 4 (1 `FingerprintBlock`, 1 `403`, 2 pass on httpx), one further uncovered vendor 1 (pass on httpx). Point-in-time; sites change their pages, so re-run before relying on it.

**Takeaways (with first-party citations):**

- **A User-Agent swap alone is not enough when a site fingerprints the client independently of the UA.** `www.hamiltoncompany.com` (above) `403`s a hand-rolled `curl` that already carries a *browser* UA + browser `Accept`/`Referer`, yet returns `200` to polyfetch's `curl_cffi` tier — same UA class, different TLS/client profile. This is the concrete rationale for the TLS-impersonation tier over header-spoofing alone: `curl_cffi` replays a real browser's TLS/JA3 handshake, which header edits cannot ([curl_cffi README](https://github.com/lexiforest/curl_cffi#requests-like)). Answers [#39](https://github.com/qte77/polyfetch-scrape/issues/39).
- **Tier-1 (`httpx`) already clears some targets that refuse a raw client, and escalation is reactive — never pre-emptive.** `www.hamiltoncompany.com` returns `200` to the `httpx` tier (browser UA + `Accept` over OpenSSL) though a bare `curl` gets `403`; the orchestrator only escalates to `curl_cffi`/Patchright when a tier raises the internal `FingerprintBlock` on an actual `403`, so the cheap tier is always tried first and the expensive browser tier stays a last resort.
- `curl_cffi` `impersonate="chrome"` (no version suffix) is the documented forward-compatible alias — README: *"To keep using the latest browser version as `curl_cffi` updates, simply set `impersonate=\"chrome\"` without specifying a version"* ([curl_cffi README](https://github.com/lexiforest/curl_cffi#requests-like)). Per-version aliases (`chrome131`, `chrome142`, ...) pin a specific TLS/JA3 fingerprint and may be *easier* to fingerprint as bot traffic on targets that track unusual version distributions.
- Patchright's main detection patches are **CDP-layer**: `Runtime.enable` leak (the biggest), `Console.enable` leak, and command-flag leaks like `--enable-automation` and the `navigator.webdriver` flag ([Patchright README → Patches](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#patches)). Chromium-only by design ([README](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#usage)).
- **Caveat on the g2.com result**: my probe used the default `chromium.launch(headless=True)` config. Patchright's README claims it passes Cloudflare ✅ ([README → Stealth](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#stealth)) **but only with the recommended setup**: `launch_persistent_context(channel="chrome", headless=False, no_viewport=True)` and real Chrome rather than Chromium ([README → Best Practice](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#best-practice---use-chrome-without-fingerprint-injection)). Headless + Chromium leaves residual fingerprints (window dimensions, GPU strings, headless-shell binary) that Cloudflare Enterprise can still read. So the g2.com failure is **a config-tier limitation, not a Patchright capability ceiling** — but the recommended config (headed, real Chrome) is incompatible with most CI/server environments, which is the actually-load-bearing constraint.
- To see which of those residual signals your own session shows, call `RenderSession.fingerprint_report()` ([#179](https://github.com/qte77/polyfetch-scrape/issues/179); diagnostic only, no spoofing; see [`api-reference.md`](api-reference.md)).
- Patchright tracks upstream Playwright closely: at probe time, upstream Playwright is `v1.59.1` ([microsoft/playwright releases](https://github.com/microsoft/playwright/releases)) and Patchright is `v1.58.2` ([Patchright PyPI](https://pypi.org/project/patchright/)) — typically <1 minor version of lag. Patchright README notes: *"bugs due to Playwright codebase changes may occur. Fixes for these bugs might take a few days to be released"* ([README → Development](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#development)).
- "Stars aren't a quality signal" applies here — Patchright's star count, a small fraction of Playwright's, reflects niche audience, not maturity. Better signals: upstream-tracking releases, listed in active anti-detect comparisons (this doc), and the explicit list of bot-detection products it claims to pass ([README → Stealth](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python#stealth): Brotector, Cloudflare, Kasada, Akamai, Shape/F5, Datadome, Fingerprint.com, CreepJS, Sannysoft, Incolumitas, IPHey, Browserscan, Pixelscan).

## Benchmark: a public 100-URL list ([#368](https://github.com/qte77/polyfetch-scrape/issues/368))

String's [web-data-frontier-benchmark](https://github.com/usestring/web-data-frontier-benchmark) (MIT) publishes 100 URLs, each with a text the page should contain. We ran polyfetch's default chain against that list at upstream commit `b1094d5`, using our own script and only their URL list and pass rule. The pass rule: a `2xx` status and the expected text found in the body, ignoring case.

**Setup, the same for every run:** dev container with one datacenter IP; `fetch(url, retry=RetryPolicy(max_attempts=1), timeout=60)`, i.e. the full chain httpx → curl_cffi → patchright; one attempt per URL; 3 workers. The browser runs headless unless the Mode column says headed. Only scores and counts are published here, no page bodies. From run 5 on, the runs use `make bench` (see [CONTRIBUTING](../CONTRIBUTING.md)), which records versions, commit, the list's checksum and the shuffle seed.

| Run | Date | polyfetch | Mode | Score | Passes by the tier that returned them: httpx / curl_cffi / patchright |
|---|---|---|---|---|---|
| 1 | 2026-12-11 | before #387 | headless | 15/100 | 13 / 2 / 0 |
| 2 | 2026-12-14 | `4242f7c` (with #387) | headless | 16/100 | 13 / 3 / 0 |
| 3 | 2026-12-17 | v0.15.1 (with #406) | headless | 23/100 | 19 / 4 / 0 |
| 4 | 2026-12-26 | v0.19.0 | headless | **24/100** | 20 / 4 / 0 |
| 5a | 2026-12-27 | `a4eea8a` (v0.19.0 + `make bench`) | headless | **24/100** | 20 / 4 / 0 |
| 5b | 2026-12-27 | `a4eea8a` | headed | 22/100 | 18 / 3 / 1 |
| 5c | 2026-12-27 | `a4eea8a` | headless | 22/100 | 19 / 3 / 0 |
| 5d | 2026-12-27 | `a4eea8a` | headless | 22/100 | 19 / 3 / 0 |

All counts in this section use the pass rule above (case ignored).

- **Effect of [#387](https://github.com/qte77/polyfetch-scrape/issues/387)** (small `2xx` challenge pages count as a [soft block](glossary.md#soft-block)): `2xx` responses returned as success without the expected text fell from 13 in run 1 to 5 in run 2. It did not move the score; the one extra pass in run 2 was a site that answered differently that day.
- **Effect of [#406](https://github.com/qte77/polyfetch-scrape/issues/406)** (httpx and curl_cffi follow redirects): runs that ended on a `3xx` fell from 16 in run 2 to 1 in run 3, and 7 of those sites now pass. Sites also changed in both directions between the two runs, so not all of the 7-point gain is #406.
- **Run 3, the 77 URLs that did not pass:** 62 raised an error (`FingerprintBlock` 44, `FetchError` 12, `AuthRequired` 5, `LegalBlock` 1; see [USING.md](../USING.md#errors--exit-codes)), 14 returned a `2xx` without the expected text, and 1 ended on a redirect.
- **Runs 5a–5d, noise on one commit:** four runs of the same code within 14 hours, interleaved headless, headed, headless, headless, each in a new shuffled order. Scores 24, 22, 22, 22. 21 sites passed in all four runs, 75 in none, and 4 in one to three. So a difference of about 2 points between two runs is noise, not a code change.
- **Headed made no measurable difference.** Run 5b (headed, under a virtual display) scored 22, like the two headless runs after it. Its one browser-tier pass is the first in any run; the browser tier gave no pass in any other run.
- **Run 5a, the 76 URLs that did not pass:** 64 raised an error (`FingerprintBlock` 47, `FetchError` 11, `AuthRequired` 5, `LegalBlock` 1), 11 returned a `2xx` without the expected text, and 1 ended on a redirect. Runs 5c and 5d look the same within one or two URLs per category.
- **No pass is a challenge page.** From run 4 on, each page is also checked for polyfetch's structural challenge markers (without their size cap) and for typical challenge-page titles. No pass in runs 4–5d matched. An earlier version of this section counted 14 run-3 passes as doubtful because the word `captcha` or a DataDome marker appeared somewhere in the page; those were mentions in real content, not challenge pages.
- **Next measurement:** the same runs through one residential proxy, to tell IP reputation apart from the client fingerprint behind the `FingerprintBlock` failures. Not run yet.

> Point-in-time, one datacenter IP. Site-side drift between runs was about as large as the polyfetch changes, so read the differences as indicative. Not comparable with String's own published scores, which use residential IPs, 5 attempts and vendor APIs. Re-run before relying on these numbers.

## Camoufox licence review (2026-12-10, [#330](https://github.com/qte77/polyfetch-scrape/issues/330) / [#331](https://github.com/qte77/polyfetch-scrape/issues/331))

Question: may the `camoufox` Docker target install and fetch Camoufox? Sources are first-party only (PyPI metadata, the GitHub API, the repos' own LICENSE files and docs); all of it was read as data, nothing was run. This is a reading of the published licences, not legal advice.

**The earlier "unclear driver licence" claim does not hold.** GitHub reports `NOASSERTION` for [`CamouBrowser/camoucore`](https://github.com/CamouBrowser/camoucore) because its licence detector could not match the file to one known licence. That is not "no licence". The [LICENSE file](https://github.com/CamouBrowser/camoucore/blob/main/python/LICENSE) is the MIT text, with two copyright lines and a paragraph saying the code derives from the Camoufox launcher under the same licence; that extra wording is the likely (unconfirmed) reason the detector gave up. The PyPI metadata of `camoucore` 0.6.5 (`license_expression: MIT`) and the upstream README's Licensing table say MIT too.

| Component | Licence | Source | Status |
|---|---|---|---|
| `camoufox` 0.5.9 (PyPI package, the Python launcher) | MIT | [PyPI metadata](https://pypi.org/project/camoufox/): `license` MIT plus the MIT classifier | verified (metadata; the wheel's own LICENSE file was not opened) |
| `camoucore` 0.6.5 (the launcher newer `camoufox` releases pin; repo `CamouBrowser/camoucore`) | MIT | [LICENSE](https://github.com/CamouBrowser/camoucore/blob/main/python/LICENSE), [PyPI](https://pypi.org/project/camoucore/) | verified |
| Repo `daijro/camoufox` (browser patches, build system) | MPL-2.0, the licence of the Firefox source it modifies; the `camoufox/` wrapper directory is MIT | GitHub licence API, [LICENSE](https://github.com/daijro/camoufox/blob/main/LICENSE), README "Licensing" table | verified |
| Patched Firefox binary (what `camoufox fetch` downloads) | MPL-2.0 for the patches and build; Firefox itself is MPL-2.0 | Release zips on [daijro/camoufox releases](https://github.com/daijro/camoufox/releases) (about 1.3 GB for Linux x86_64); the launcher's `repos.yml` also lists a third-party fork as an alternative source, which we do not use | verified for the patches (README); Firefox's bundled third-party parts not checked |
| Playwright Python package (pulled in by the launcher, pinned `<1.63`) | Apache-2.0 | GitHub licence API for `microsoft/playwright-python` | verified |
| Juggler (Firefox automation protocol, part of the browser build) | not stated separately by upstream | Camoufox README says Playwright drives it through that layer | unverified |
| `fpgen` (fingerprint generator dependency) | Apache-2.0 | [PyPI metadata](https://pypi.org/project/fpgen/) | verified |
| Bundled fonts (a release asset, `font-bundle-v4`, about 1500 files staged into every browser package) | **No licence stated.** The font docs say the set holds Windows and macOS faces (for example Apple Color Emoji, Wingdings, Lucida Sans) and that Adobe fonts were removed because Adobe permits no redistribution | [docs/FONTS.md](https://github.com/daijro/camoufox/blob/main/docs/FONTS.md), [release notes](https://github.com/daijro/camoufox/releases/tag/font-bundle-v4); not covered by the README's Licensing table | unclear; zip contents not inspected |
| GeoIP database (only with the `camoufox[geoip]` extra) | GPL-3.0 per GitHub for the database repo `daijro/geoip-all-in-one` | GitHub licence API; the data's own terms not checked | verified (repo only); the image does not install the extra |

**Conclusion: conditional, not blocked.**

- The Python launcher and its dependencies are permissive (MIT, Apache-2.0). Installing them at a pinned version is fine.
- The browser is MPL-2.0. Downloading it at build time and running it is ordinary use. Passing the binary on to others carries MPL's duties (notice, and the source of modified MPL files stays available, which upstream's public repo provides).
- The font bundle is the part with no stated licence and with third-party proprietary-looking faces. That is a reason **not to publish a prebuilt camoufox image to a registry** until upstream says what the fonts are licensed under. A Dockerfile that downloads everything from upstream at build time, built for our own use and never pushed (as `docker-camoufox.yml` does), redistributes nothing.
- Skip the `[geoip]` extra. Its database is GPL-3.0 and the image has no use for it.
- Camoufox stays outside the package: no `src/` dependency, no tier in the auto fallback chain, and no fingerprint spoofing in polyfetch ([`docs/architecture.md`](architecture.md)).

Open item for the owner: whether to ask upstream for the font licence, since that is the only unclear component.
