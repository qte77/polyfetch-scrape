# Plan 014: One caller-supplied proxy on every tier (#228), plus a networkidle challenge fix (#446)

**Status, 2026-12-19:** Part A merged as #447 (closes #446). Part B is built on
`feat/proxy-228`, with unit tests and `make validate` green. Open: `make test_e2e`, the tier-3
review, the PR, and closing #228.

**Owner decisions, 2026-12-19:**

- #228 scope: "Lean, no chain". That means:
  - `fetch(proxy=)` and `fetch --proxy` (env `POLYFETCH_PROXY`), `http://` proxies only, with
    credentials kept out of every URL;
  - proxy together with `block_internal` raises `FetchError`, and the message points to
    `block_internal=False`;
  - no chaining behind the pinning proxy, no `bulk --proxy`, no chain e2e test.
  - This replaces the earlier "chain by default" design (2026-12-18).
- `--proxy` with `--archive-fallback`: "Refuse the combination". The archive read goes direct,
  so it would expose the IP the proxy is meant to hide.
- Branch in the main checkout, with no worktree (disk was under 2 GB).

## Context

From datacenter egress, some sites block every tier because of the IP's reputation, so only a
different exit IP helps (#228 lists the data points). Before this change, the httpx and
curl_cffi tiers honoured `HTTPS_PROXY`, and the patchright tier took
`--browser-arg=--proxy-server=...`. That flag can't carry credentials, and since #355 it is
refused together with `block_internal`.

## Part A: a polling challenge under `networkidle` (#446, merged #447)

A challenge page that keeps polling never reaches `networkidle`, so the navigation timed out
and the 403 was never seen. Now the browser navigates with `wait_until="commit"` and checks the
status first. Only then does it wait for the requested load state. A blocked or non-2xx page
gets a short `domcontentloaded` wait, so its body excerpt is not empty.

## Part B: design as built

- `_backends/_proxy.py`: `parse_proxy(url)` returns a frozen `ProxyConfig(host, port, username,
  password)`, with the password left out of `repr`.
  - `.server` is `http://host:port`, with an IPv6 host bracketed. `.auth` is a tuple or `None`.
  - It accepts only `http://`, defaults to port 80, and percent-decodes the userinfo.
  - It refuses a path, query or fragment, a missing host and a bad port. Its errors never
    repeat the URL.
- `client.fetch(proxy=)`: `_checked_proxy` parses the URL and refuses a pin, `block_internal`
  and a proxy flag in `browser_args` (`render_options.BROWSER_PROXY_FLAGS`, now shared). The
  `ProxyConfig` goes through `_run_chain` and `_dispatch` to each backend.
- httpx: `httpx.Proxy(server, auth=)`. An explicit proxy already ignores the env proxies and
  `NO_PROXY`.
- curl_cffi: `proxy=`, `proxy_auth=` and `trust_env=False`. libcurl reads `no_proxy` by itself,
  and an empty `NOPROXY` stops that from bypassing the proxy.
- patchright: the context's `proxy={server, username, password}`, set only when
  `block_internal` is off.
- CLI: `fetch --proxy` with `envvar="POLYFETCH_PROXY"`. It is refused with
  `--archive-fallback` (`BadParameter`, exit 2).
- Not in scope: `render_session(proxy=)`, `bulk --proxy`, rotation and pools, and `socks5://`
  or `https://` proxies.

## Tests

- `tests/test_proxy.py` covers parsing, the refusals, and that no password shows in an error or
  in `repr`.
- `tests/conftest.py` adds `forward_proxy`, a loopback fake proxy that records each request
  line and its `Proxy-Authorization`.
- httpx and curl_cffi: real requests through that proxy, with credentials and with `NO_PROXY=*`
  set.
- patchright: unit tests of `context_kwargs` and of the context's `proxy` in `attempt()`.
- client: the proxy reaches every tier, plus each refusal. CLI: the flag, the env var, and the
  `--archive-fallback` refusal.
