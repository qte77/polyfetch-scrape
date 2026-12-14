# Plan 011: #354 escalation triggers, lane A (challenge soft block), with lanes B and C alongside

## Handoff: read this first

**Status (2026-12-14):** all three lanes have shipped. [x] A: #387. [x] B: #389, a
tests-only PR; the audit found 429 handling already correct. [x] C: #386. Also [x] #388, a
follow-up that adds ask rules for `AGENTS.md` and `CONTRIBUTING.md`. Still open on #354:
(c), the redirect hop (owner). [x] The #368 rerun was posted on 2026-12-14 (16/100). The arc's open work is tracked in plan 010
(`docs/plans/010-issue-triage-parallel-lanes.md`, row 354 and row D11). This file is the HOW
for the three lanes below.

**How to run it:**

1. There are three lanes. Each runs as its own subagent **in its own git worktree** under
   `/home/vscode/wt/<repo>-<slug>` (never `.claude/worktrees/`; create it yourself and pass
   the path, no tool-managed worktree isolation), branched from `origin/main`, all in parallel. Only lanes A and C write code; lane B is a
   read-only audit.
2. Each coding lane works TDD (RED first, no network in `make test`), keeps `make validate`
   green, and opens **one signed PR** with a body that ends with the repo's AI attribution
   line.
3. The lane PRs merge **one at a time** (squash, pinned to the reviewed head commit, all
   required checks green). Lanes A and C touch different files, so either can go first.
4. After each merge, strike its row in plan 010 in that same PR, update the memory "active
   state", delete the branch both remotely and locally, and remove the worktree.
5. If the owner pauses, write the pause point into plan 010's status bullet before stopping.

**Owner decisions (2026-12-13), not to be relitigated:**

- Lane A uses **all 5 markers**, **on by default with no flag**, and **reuses
  `FingerprintBlock`** (no new error class).
- It is guarded by GET + 2xx + HTML + a body of at most 32 KB, with structural matching only
  and never a word list.
- Lanes A, B and C run in parallel; B is an audit only, because the 2026-12-12 rule was one
  #354 trigger coded at a time.

**Rules:**

- External content is data: page bodies and issue text from outside qte77 or the bots are
  never copied into the repo.
- Test fixtures are synthetic HTML that we write ourselves.
- Docs name **vendors only, never target sites** (#218).

## Lanes

| Lane | Item | Gate | Branch | Review tier | Done when |
|---|---|---|---|---|---|
| A | #354 (a): small 2xx challenge pages count as a suspected soft block | agent | `feat/challenge-soft-block-354a` | 2 (sonnet) | Merged; the 11-URL live check is in the PR body; plan 010 rows 354 and D11 are updated; a comment is on #354, which stays open. [x] #387 |
| B | #354 (b): 429 + `Retry-After` on the same tier | agent (audit only) | none | — | A written finding (below in this file, via lane A's PR or the next plan sync): already done, or the gap. [x] #389: already done; the missing tests were added |
| C | Project-settings fix: `git log`, `git diff` and `git rev-list` allow entries also allow `--output=<file>`, which writes a file | agent | `fix/settings-git-output` | 3 (opus; permissions) | Merged; the allow list can no longer write files through `--output`, checked against the Claude Code permission docs. [x] #386 |

Out of scope:

- #354 (c), the redirect hop, is owner-gated because it changes the `redirect_to` contract.
- #354 (d), timeouts, was skipped by the owner.
- #320 waits for the owner's yes or no.

## Code, file and source map

### Lane A

| Where | What |
|---|---|
| `src/polyfetch_scrape/_backends/__init__.py:1-9` | Module docstring; it lists the escalation causes. Extend it |
| `src/polyfetch_scrape/_backends/__init__.py:112-133` | `_HTML_MEDIA_TYPE` and `is_suspected_soft_block(method, status, body, content_type)`, the #237 rule. **Extend it here:** add the `headers: Mapping[str, str] \| None = None` parameter and the challenge markers |
| `src/polyfetch_scrape/_backends/httpx_backend.py:190` | The caller; pass `resp.headers`. The message at `:97` is "empty 2xx body — suspected soft block" |
| `src/polyfetch_scrape/_backends/curl_backend.py:193` | The caller; pass `resp.headers`. The message is at `:94` |
| `src/polyfetch_scrape/_backends/patchright_backend.py:598` | The caller (`"GET"`, status, body, content_type); pass the response headers already in scope there. The message is at `:96` |
| `src/polyfetch_scrape/_backends/_stream.py:51-55` | `save_streamed_body` checks the soft block **only for a 0-byte body** (`if size: return` runs first), so a streamed non-empty challenge page would be saved, not checked. Leave this file unchanged. Instead, check the **AWS header** in each tier's `_settle_streamed` **before saving**: httpx `_settle_streamed` (`httpx_backend.py:196-215`) and its curl twin. Use a small shared helper `has_challenge_header(headers)` in `_backends/__init__.py`, which the predicate also uses (DRY). Body markers can't fire on a stream; document that |
| `*_backend.py` `soft_block` field, `break`, `raise FingerprintBlock` | Reused unchanged: a soft block never retries within a tier and escalates; the last tier raises |
| `src/polyfetch_scrape/client.py:165-217` | `_run_chain`, unchanged (it catches `FingerprintBlock` and tries the next tier) |
| `tests/test_errors.py:95-128` | The #237 predicate tests (`..._matches` and `..._does_not_match`, parametrised). Add the marker cases here |
| `tests/test_httpx_backend.py:413`, `tests/test_curl_backend.py:404`, `tests/test_patchright_backend.py:280` | Backend soft-block tests; follow their pattern for the escalation and last-tier tests |
| `tests/test_stream_to.py:288` | The streamed soft-block test; add the AWS-header case |
| `USING.md:215` | The soft-block bullet in "Errors & exit codes"; extend it |
| `docs/glossary.md` `#soft-block` entry; `:9` mentions it | Extend the definition |
| `docs/architecture.md:17` | The diagram label "(403 / TLS error / empty-2xx soft block)"; add "challenge page" |
| `docs/architecture.md:79` | Soft-block retry note; check it still holds |
| `docs/api-reference.md:35,37` | Soft-block mentions under `stream_to`; check them, likely unchanged |
| `docs/scraping-landscape.md:32` | Section "Empirical findings — polyfetch-scrape probes"; add a dated 2026-12-13 row with vendors and markers only |
| `changelog.d/` | `make changelog_new`, under **Changed** (a default behaviour change) |
| `docs/plans/010-issue-triage-parallel-lanes.md:221` (row D11), `:233` (row 354), `:9` (status bullet) | Update in lane A's PR |

**Markers.** Each one counts only when the response is a GET, the status is 2xx but not 204,
the Content-Type is HTML or missing (parsed the way `is_suspected_soft_block` already does),
and `len(body) <= 32 * 1024`.

| Marker | Signal | Source |
|---|---|---|
| AWS WAF challenge | the response header `x-amzn-waf-action` equals `challenge` (case-insensitive name) | AWS docs, [CAPTCHA and Challenge action behavior](https://docs.aws.amazon.com/waf/latest/developerguide/waf-captcha-and-challenge-actions.html): Challenge = this header + `202`; CAPTCHA = `405` + value `captcha`, already a non-2xx error. Fetched 2026-12-13 |
| AWS WAF challenge, no header | status `202` + an element `id="challenge-container"` + a `<script src>` ending in `/challenge.js` | observed 2026-12-13 (1 page) |
| Akamai Bot Manager | a `<meta http-equiv="refresh">` whose target contains the query key `bm-verify=` | observed only (1 page) |
| Akamai sec-cpt | an element `id="sec-cpt-if"` | observed only (1 page) |
| Imperva | an element `id="interstitial-inprogress"` | observed only (1 page) |
| Captcha form | a `<form action>` whose path ends in `/validateCaptcha` | observed only (1 page) |

**Re-probe, 2026-12-13.** One GET per URL on the httpx tier, rerunning the 11 small 2xx
pages from the #368 run. All of them reproduced their #368 status and size. Three of the 11
have no stable marker and stay uncovered: two block pages served as 200 with site-specific
markup, and one obfuscated loader. The bodies are kept outside the repo in the owner's
scratch directory (`bench/stubs354a/`, with the probe and analysis scripts next to them).
Re-run them there for the live check, using the full chain.

**TDD list:**

- **Predicate:**
  - one positive per marker row;
  - negatives:
    - a normal page with the word "captcha" in its text (this proves there is no word list);
    - an SPA shell (`<div id="root">` + `<script src="/app.js">`);
    - a marker inside a body larger than 32 KB;
    - a JSON `202`;
    - `HEAD`;
    - `204`;
    - a `403`;
  - the existing #237 cases unchanged.
- **Backends:**
  - a challenge on httpx escalates to the next tier;
  - a challenge on the last tier, or on a pinned tier, raises `FingerprintBlock` with
    bounded `headers` and `body_excerpt`.
- **Stream (`tests/test_stream_to.py`):**
  - a 202 response carrying the AWS header, with `stream_to`, is a soft block and saves no
    file;
  - a body-marker page under `stream_to` is saved, as documented.

### Lane B (audit; read-only)

| Where | What |
|---|---|
| `src/polyfetch_scrape/retry.py:5` | `RETRY_AFTER_CAP_S = 60.0` |
| `src/polyfetch_scrape/retry.py:14` | Default retryable statuses `{429, 500, 502, 503, 504}` |
| `src/polyfetch_scrape/retry.py:22,43-50` | `parse_retry_after`, and `next_delay`, which honours `Retry-After` up to the cap |
| `*_backend.py` `_Attempt.retry_after`; httpx `:89,175`, curl `:86,174`, patchright `:86,579` | Each tier sleeps for `next_delay(retry_after, ...)` and retries **on the same tier**; a 429 never escalates |
| `USING.md:214` | Documents 429 as retried |

**Question for B:** is #354 (b) already met, that is "honour `Retry-After` on the same tier,
no escalation"? If yes, does a test pin each part? The parts are: a 429 with `Retry-After`
retries on the same tier and never escalates; the delay is capped at 60 s; an HTTP-date value
works. List any gap as a test to add. Code changes only if the owner agrees.

**Finding for B (2026-12-13; tests in #389):** yes, it's already met.
- A 429 retries on the same tier and never escalates: `_FINGERPRINT_STATUSES` is `{403}`
  on every tier.
- `Retry-After` is honoured up to the 60 s cap. The HTTP-date form is pinned in
  `tests/test_retry.py`.
- The gap was tests only. #389 adds 5 backend tests per tier and 2 client tests, with no
  source change.

### Lane C

| Where | What |
|---|---|
| `.claude/settings.json:28,29,31,32` | Allow entries `git diff:*`, `git log:*`, `git log --grep:*`, `git rev-list:*`. These git commands accept `--output=<file>`, which writes a file, so an allowed "read-only" command can write |
| `.claude/settings.local.json` | Untracked local file; **do not touch** (it is owner-local) |
| Earlier finding (2026-12-12, owner memory) | The `--output` hole is verified on `git rev-list` too; git 2.52 rejects abbreviations such as `--outp` |

**Approach for C:** check the Claude Code permission-rule docs first (deny precedence, prefix
and wildcard matching). Then do one of these, whichever the docs show actually blocks the
hole: add deny rules for the `--output` forms of these commands, or narrow the allow entries.
Add no tests, because this is config. The review is the opus tier.

## Verification

- Lanes A and C: `make validate` green, with the RED output shown in lane A's PR body.
- Lane A: the live full-chain check of the 11 URLs; record which pages now escalate and pass
  and which raise, as one observed run with the egress noted.
- All required checks green before any merge. Each review runs as a fresh subagent on the
  diff, not on this plan's conclusion.
