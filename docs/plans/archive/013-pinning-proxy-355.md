# Plan 013: Lean pinning proxy behind `block_internal` (#355), plus #368 rerun 3 and the Deno note

**Status, 2026-12-17:** built on `feat/pinning-proxy-355`. Unit and e2e tests are green. With
the proxy turned off, both new e2e tests fail, so they test the proxy itself. As built,
`PinningProxy.__enter__` returns the `socks5://` URL. There is no `server_url` attribute.
`proxy_for(opts)` in `patchright_backend.py` is the one switch that both `attempt()` and
`render_session` use. Open: the tier-3 review, the PR, and the #368 and #335 comments.

**Owner decisions, 2026-12-17:**

- #355: "Lean build". That means:
  - a SOCKS5 proxy;
  - keep the route guard;
  - `ValueError` on `--proxy-server` together with `block_internal`;
  - no WebRTC work, no architecture-doc threat model, and no WebSocket or route-handler e2e
    tests.
- #368: "Rerun now, same list".
- Deno: "Comment on #335".

## Context

`RenderOptions(block_internal=True)` (#240 b, #349) is a Playwright route guard. It resolves
each request's host and aborts internal addresses, but Chromium then resolves and connects on
its own. Gaps still open (`render_options.py:166-176`, `utils/_ssrf.py:72-80`):

- DNS rebinding;
- redirect hops after the first URL;
- workers, WebSockets and preconnect;
- a user route handler that calls `continue_()`.

**Fix:** a local SOCKS5 proxy, one per `block_internal` context. It resolves each host once,
checks the address with the existing `resolve_pinned`, and connects to that exact address.
Every TCP connection the browser makes goes through it, which closes those gaps where the
connection is made.

**Checked at source, 2026-12-17:**

- Patchright 1.64.4 passes `new_context(proxy=…)` to `Target.createBrowserContext`, and it
  adds `<-loopback>`.
- Chromium's `net/docs/proxy.md`:
  - `<-loopback>` subtracts the implicit loopback and link-local bypass rules.
  - SOCKS5 resolves names on the proxy side.
  - `ws://` and `wss://` are proxied.

## Changes

1. **New `src/polyfetch_scrape/_backends/_pinning_proxy.py`** (stdlib only):
   - **`PinningProxy(verdict=resolve_pinned)` context manager:**
     - Runs `socketserver.ThreadingTCPServer` on `127.0.0.1:0` with daemon threads.
     - Exposes `server_url` = `socks5://127.0.0.1:<port>`.
     - `__exit__` shuts the server down.
   - **SOCKS5:**
     - Only no-auth; any other method gets 0xFF.
     - Only CONNECT; anything else gets 0x07.
   - **Verdict:**
     - The target (domain or IP literal) goes through
       `verdict(f"http://{host}:{port}/", seed_is_internal=False)`.
     - An internal address, `None` or an exception gets 0x02 (fail closed).
   - **Connect:**
     - `socket.create_connection((pinned_ip, port), timeout)`; a connect error gets 0x05.
     - Then a two-way relay.
   - **Docstring:** a short threat model.
     - Closed: rebinding, redirect hops, workers, WebSocket, preconnect, user routes and
       link-local.
     - Open:
       - WebRTC UDP;
       - the proxy has no auth but listens on loopback only, and it can reach only addresses
         that pass the guard;
       - `browser_args` is trusted.
2. **`_backends/patchright_backend.py` `attempt()`** (`:54`; `ctx_kwargs` built at `:74`):
   when `opts.block_internal`, run the retry loop inside `with PinningProxy() as proxy:` and set
   `ctx_kwargs["proxy"] = {"server": proxy.server_url}`.
3. **`render_session.py:208`:** the same for the session's context. Close the proxy after
   `context.close()`.
4. **`render_options.py`:**
   - `__post_init__`: raise `ValueError` when `block_internal` is set and `browser_args` has
     `--proxy-server` or `--proxy-pac-url`.
   - Rewrite the `block_internal` docstring: what is closed, what stays open (WebRTC).
5. **Docs:**
   - Trim the `_ssrf.py` docstring at `:72-80` to point at the proxy.
   - Add a changelog `Changed` fragment.
   - Close #355. Comment on #228 about the `ValueError`. Strike the row in plan 010.

**Kept and reused:** `attach_internal_guard` (`patchright_backend.py:396`) stays as the fast,
clear `blockedbyclient` layer. It uses the same `resolve_pinned` verdict as the proxy.

## TDD (RED first)

**`tests/test_pinning_proxy.py`** (loopback only, no network):

- An allowed CONNECT relays to an echo server.
- A denied host gets 0x02, and no connection reaches the echo server.
- The verdict is called once per CONNECT, and the proxy connects to its answer, not to a
  re-resolved one (rebinding).
- A non-CONNECT command gets 0x07, a non-no-auth method gets 0xFF, and a verdict that raises
  gets 0x02.
- The `ValueError` from `RenderOptions`.

**e2e** (`e2e` marker; an injected verdict treats `127.0.0.1` as public and `127.0.0.2` as
internal):

- A 302 from the public host to the internal one fails, and the internal server gets no
  connection.
- `http://169.254.169.254/` reaches the proxy and is refused.

## Also in this run (no code)

- **#368 rerun 3:** run `scratch/bench/run2.py` against the same pinned upstream list (b1094d5)
  into a new scratch output directory, then score it with `score2.py` and `compare.py`. Post
  the change vs run 2 as a comment on #368, covering only the URL categories and counts (the
  publishing gate is still open, so no raw bodies). Results stay in scratch.
- **Deno:** post a short, sourced comment on #335 saying it is rejected for core, with links:
  - yt-dlp EJS wiki;
  - Cloudflare Turnstile docs;
  - PyPI `deno`;
  - our #228 IP-reputation note.

## Verification

- `make validate` green; `make test_e2e` for the new e2e tests; markdownlint and lychee on the
  changed docs.
- Tier-3 review on the strongest model, given the diff without my conclusions.
- Signed topical commits on `feat/pinning-proxy-355`. Merge pinned to the reviewed head commit
  on green CI, then clean up.

## Code anchors

| What | Where |
|---|---|
| verdict (reuse) | `utils/_ssrf.py:147` `resolve_pinned` |
| route guard (keep) | `_backends/patchright_backend.py:396`, `:438` |
| retry loop / ctx kwargs | `_backends/patchright_backend.py:54`, `:74` |
| context creation | `_backends/patchright_backend.py:562`; `render_session.py:208` |
| option + validation | `render_options.py:158-204` |
