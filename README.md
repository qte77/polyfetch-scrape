# polyfetch-scrape

> Fetch a web page with one call. polyfetch tries a plain HTTP client first, then a client that looks like Chrome, then a real headless browser, and stops at the first one the site lets through.

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-0.20.0-informational)](CHANGELOG.md)
[![Coverage](https://img.shields.io/badge/coverage-%E2%89%A590%25%20enforced-blue)](https://github.com/qte77/polyfetch-scrape/actions/workflows/test.yml)
[![CodeQL](https://github.com/qte77/polyfetch-scrape/actions/workflows/codeql.yaml/badge.svg)](https://github.com/qte77/polyfetch-scrape/actions/workflows/codeql.yaml)
[![CodeFactor](https://www.codefactor.io/repository/github/qte77/polyfetch-scrape/badge)](https://www.codefactor.io/repository/github/qte77/polyfetch-scrape)
[![Test](https://github.com/qte77/polyfetch-scrape/actions/workflows/test.yml/badge.svg)](https://github.com/qte77/polyfetch-scrape/actions/workflows/test.yml)
[![Lint MD and Links](https://github.com/qte77/polyfetch-scrape/actions/workflows/lint-md-links.yml/badge.svg)](https://github.com/qte77/polyfetch-scrape/actions/workflows/lint-md-links.yml)

**I am a:** [Library user](#quickstart) | [CLI user](#cli) | [Agent, or calling it from another repo](USING.md) | [Contributor](CONTRIBUTING.md)

## What

- **One call, typed result.** A reactive httpx → curl_cffi → Patchright fallback chain behind `fetch()`, which returns a `Response` or raises a `FetchError`.
- **Small public API.** `fetch`, `render_session`, `search` and their types (`polyfetch_scrape.__all__`); signatures in the [API reference](docs/api-reference.md).
- **Browser sessions.** `render_session(url)` keeps a page open for multi-step flows, with screenshots, video, HAR, and capture of network failures and browser-generated console errors (not page-script `console.*`, uncaught errors or unhandled rejections). `.page` is the live Patchright page ([scripting cookbook](docs/scripting.md)).
- **Person in the loop.** Headed launch, `takeover` (a person passes a check once), and a saved session or kept browser profile for later runs ([bot checks](USING.md#bot-checks-and-challenges)).
- **Your own proxy.** `--proxy` sends every tier through one `http://` forward proxy you supply.
- **Safety guards.** A `read_only` mode for surveying untrusted pages, `block_internal` to keep the browser off internal addresses, and opt-in SSRF-safe connection pinning.
- **Polite fetching.** Conditional GET, a per-host `Throttle`, an opt-in robots.txt check.
- **Finding things.** `discover(url)` (from `polyfetch_scrape.utils.discovery`) reports sitemaps, feeds, `llms.txt` and JSON-LD; `search(query)` returns titles, URLs and snippets with the `[search]` extra ([search, then fetch](USING.md#search-then-fetch)).
- **Archive fallback.** `--archive-fallback` reads the newest Wayback Machine copy of a public page when every tier fails. It sends the URL to the Internet Archive, so it refuses query strings, sessions and internal hosts.

**Not included:** proxy pools and rotation, HTML-to-markdown for LLMs, a hosted service, CAPTCHA solving, and wrappers for specific APIs (arXiv, patents, …). Those belong in tools built on `fetch()`.

## How

### Quickstart

```bash
uv add git+https://github.com/qte77/polyfetch-scrape   # not on PyPI
uv run patchright install chromium                     # once; only the browser tier needs it
```

```python
from polyfetch_scrape import fetch

r = fetch("https://example.com")
print(r.status, r.backend)  # e.g. 200 httpx; which tier answers depends on the site
```

It also runs as a container image with Chromium, or borrowed from another repo without installing ([USING.md](USING.md)). On Alpine/musl the browser tier can't run; the other two tiers work.

### CLI

```bash
polyfetch fetch https://example.com --json
polyfetch fetch https://quotes.toscrape.com/js/ --tier patchright --screenshot viewport --screenshot-out shot.png
polyfetch fetch https://example.com --max-tier curl_cffi   # never start a browser
polyfetch bulk urls.txt --workers 4 --delay 0.5            # at least 0.5 s between requests to one host
polyfetch discover https://example.com --json              # sitemaps, feeds, llms.txt, JSON-LD
polyfetch search "python packaging" --json                 # needs the [search] extra
polyfetch doctor --fix                                     # check (and install) the browser
polyfetch takeover URL --save-state session.json           # a person passes a bot check once; reuse the session
```

Every command and flag, and the `--json` schema: [USING.md → Commands](USING.md#commands).

### The fallback chain

| Tier | Backend | Used when |
|---|---|---|
| 1 | `httpx` | always, first |
| 2 | `curl_cffi` (looks like Chrome on the wire) | tier 1 gets a 403, a soft block (empty 2xx body or challenge page) or a TLS handshake error |
| 3 | Patchright (headless Chromium) | tier 2 is blocked too |

`Response.backend` names the tier that answered, and `tier`, `min_tier` and `max_tier` pin or bound the chain. A rejected certificate, or a server that doesn't speak TLS, ends the chain. 429, 500, 502, 503 and 504 are retried, honouring `Retry-After`. 401, 404, 407, 410 and 451 raise typed exceptions, and any other final status outside 2xx/3xx raises `FetchError`. Details: [architecture](docs/architecture.md#data-flow).

<!-- markdownlint-disable MD033 -->
<details>
<summary>Screencast — polyfetch's <code>render_session</code> driving a headless browser through a live site: browse pagination → open the login form → fill and submit → land logged-in (one frame per step)</summary>

<picture>
  <img alt="polyfetch render_session navigating quotes.toscrape.com: home → page 2 → login form → filled form → logged in" src="assets/usage.gif" />
</picture>

Regenerate with `make screencast` ([`examples/navigate_screencast.py`](examples/navigate_screencast.py)) — uses only the public `render_session` API.

</details>
<!-- markdownlint-enable MD033 -->

## Why

Many sites block a plain HTTP client. Often the block isn't about headers at all but about how the client looks on the wire (its TLS fingerprint), or the page only appears after JavaScript runs. polyfetch handles both behind one call, and only starts a browser when the cheaper tiers are blocked. The [scraping landscape](docs/scraping-landscape.md) has dated measurements.

| Instead of… | polyfetch gives you |
|---|---|
| `httpx` / `requests` alone | the same simple call, plus Chrome-like TLS and a browser fallback when a site blocks the plain client |
| `curl_cffi` / `cloudscraper` alone | TLS impersonation *and* a real browser behind one typed `Response` |
| raw Playwright / Patchright | install, launch, teardown, capture, retries and the SSRF guard already wired |
| a hosted scraping API | runs in your process: no per-request cost, no vendor account, no scraping vendor in the middle |

Each row is a trade-off, not a claim of superiority.

## References

- **Use it:** [USING.md](USING.md) (CLI, JSON schema, errors, stable surface) · [API reference](docs/api-reference.md) · [scripting cookbook](docs/scripting.md) · [glossary](docs/glossary.md)
- **Understand it:** [architecture](docs/architecture.md) · [scraping landscape](docs/scraping-landscape.md) · [roadmap](docs/roadmap.md) · [user stories](docs/userstory.md) · [estate model](docs/estate.md)
- **Change it:** [CONTRIBUTING.md](CONTRIBUTING.md) (`make setup && make validate`) · [AGENTS.md](AGENTS.md) · [changelog](CHANGELOG.md)
- **Related:** [web-recon-kit](https://github.com/qte77/web-recon-kit) builds its browser tier on `render_session()`

## License

[Apache-2.0](LICENSE); see also [NOTICE](NOTICE).
