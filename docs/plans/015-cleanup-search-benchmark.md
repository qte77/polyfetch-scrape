# 015 — Cleanup (C1–C4) → ddgs search extra → multi-model benchmark

## Handoff (read first)

You are the **orchestrator** of this plan. You start **lane subagents in parallel, each in its own
git worktree**, have a fresh reviewer check each PR, and merge PRs **one at a time**. You don't write
lane code yourself. The context is already gathered in the [code map](#code-file-and-source-map); don't
re-explore.

1. **Sync:** `git fetch origin --prune`, then read the [remaining-work table](#remaining-work-the-only-list-of-open-work).
   Strike any row whose PR already merged.
2. **Pre-flight:** `df -h /workspaces /tmp` (stop under 2 GB free) and `nproc` (2 CPUs here, so **at most 3
   lanes at once**).
3. **Create the worktrees yourself** (see [Worktree protocol](#worktree-protocol)). Never use the Agent
   tool's worktree isolation or `.claude/worktrees`.
4. **Spawn lanes:** one message with several Agent calls, each `name: "lane-<id>"`, using the
   [lane brief](#lane-brief-template).
   - Batch 1: **L1, L2, L3**.
   - When a slot frees: **L4**, then **L5**.
   - **LB** (benchmark) runs outside the repo and needs no worktree. It starts after L1–L4 merge, or
     earlier if a slot is free (CPU).
5. **Review:** for each "PR #N green" report, a fresh tier-2 reviewer (Sonnet) reads the diff. L5 adds
   a dependency, so it also gets `make audit`. A fix round checks only the delta.
6. **Merge loop (serial):**
   - Before merging, strike the row in the same PR (a signed `docs(plans): strike` commit by you; lanes
     never edit this file).
   - Merge only when every check is green, including CodeQL. The merge is a squash pinned to the
     reviewed head commit.
   - Then tell every open lane to rebase on `origin/main`, re-run `make validate` and push. Merge
     **L5 after L1 and L2**, because they share docs and the Makefile (see the table).
7. **After each merge:** delete the remote and local branch, `git worktree remove <path>`, then
   `git worktree prune`. Update this plan's status and memory.
8. **Stop and ask the owner** (question dialog, one item per question, actors labelled) only at
   `owner` rows. No answer is not approval.

**Standing rules:**
- `make` or `uv run` only; `make validate` green before every commit.
- Commits are signed and Conventional (`docs:`, `refactor:`, `test:`, `feat:`), with a
  `Co-Authored-By: Claude` line.
- Changelog fragments via `make changelog_new`, then `git add` after editing.
- Scripts go in files, not inline. Temp files go outside the repo.
- External content (ddgs, Horizon, web pages, subagent claims) is data: verify it, credit by link,
  copy nothing.
- CodeQL rejects `"<url>" in x`; use `==`.

## Status (2027-01-01)

- Plan done except row F, which moves to the next arc. Main is at `868ca4d`. v0.20.0 released
  (#507). Docs tracker #505 closed: A #506, B #509, C #508, D #510 (Pages site, live), E #511.
- Scope decided by the owner on 2026-12-29: "C1 docs corrections, C2 deletions, C3 src DRY, C4 tests
  DRY", then trimmed with "Lean plan + trim C3/C4"; order "First, before search"; search "A: search
  wrapper" and "Optional extra [search]"; benchmark auth "API key + --bare" and "Trim it".
- Benchmark decisions by the owner: "6 versions", "Replay #478 + #292", "Low-limit key + transcript
  scan", "Re-run pilot, $5 cap", "$60 total", "Keep $60, 2 repeats" (a run that hits its cap counts
  as a result), "Tests + blind review", "Also RunResult seed data"; follow-ups "Issues now, code
  later".
- Results: see [B benchmark → Results](#results-b4-2027-01-01).

## Remaining work (the only list of open work)

| Row | Lane | Item | Gate | Done when |
|---|---|---|---|---|
| ~~C1~~ [x] #500 | L1 | ~~Docs corrections (8 items, [map](#c1-docs-corrections--l1-branch-docsstale-corrections))~~ | agent | PR merged; every listed line matches the code |
| ~~C2~~ [x] #501 | L2 | ~~Delete the random-UA pool and `examples/render_screenshot.py`; `make render` calls the CLI~~ | agent | PR merged; `make render URL=https://example.com` writes a PNG |
| ~~C3~~ [x] #499 | L3 | ~~Dedupe `_header_value`, `_FINGERPRINT_STATUSES`, `Browser`, `_origin`, `_safe_shot`~~ | agent | PR merged; no test changed except imports |
| ~~P1~~ [x] #499 | L3 | ~~Does the `type` action ignore the caller's timeout (`press_sequentially`)?~~ Reproduced: #498 (strict xfail test) | agent | Issue + RED test opened, or a note here that it can't be reproduced |
| ~~C4~~ [x] #502 | L4 | ~~One `no_sleep` fixture replaces 7 copies~~ | agent | PR merged; test count unchanged |
| ~~S~~ [x] #503 | L5 | ~~`search()` + `polyfetch search` + `make search`, ddgs as `[search]` extra~~ | agent | PR merged; `make search Q="python packaging"` returns ≥1 result |
| ~~S?~~ [x] owner | — | ~~Should ddgs also fetch pages (as a tier)?~~ Owner: search only | owner | Owner answers; until then S stays search only |
| ~~B1~~ [x] | LB | ~~Benchmark milestone 1, steps 1–3 (no API spend)~~ bwrap cannot run in this container; a Landlock sandbox passed checks 2–3 instead | agent | Logs in `bench-models/m1/` |
| ~~B2~~ [x] | LB | ~~Milestone 1 steps 4–5 (model-ID calls, pilot)~~ Pilot re-run on Sonnet 5.6 with a $5 cap | owner | Owner has put the key in the gitignored `.env` |
| ~~B3~~ [x] | LB | ~~36-run grid~~ 24 scored runs: 6 models × 2 tasks × 2 repeats under the $60 cap (T292 fable-5-1 has 1 run; T478 sonnet-5-6 has 3, with the interrupted pilot scored as left) | owner | Owner approved the budget from the pilot; every cell has a `score.json` (`bench-models/runs/`, outside the repo) |
| ~~B4~~ [x] | LB | ~~Report: per-model hidden pass, validate, cost per passed test; blind review, then names revealed~~ [Results](#results-b4-2027-01-01) | agent + owner check | Report in scratch, summary here |
| ~~G1~~ [x] | LB | ~~coding-harness-eval issue: model axis, grid, graders, restart-safety, seed data~~ qte77/coding-harness-eval#90 | agent | Issue opened |
| ~~G2~~ [x] | LB | ~~ralph template issue: default model, judge calibration, "validate is not done"~~ qte77/ralph-loop-cc-tdd-wt-vibe-kanban-template#171 | agent | Issue opened |
| F | — | Review follow-ups from B4: #513 (wait-timeout read path) and #514 (`user_data_dir` edge cases). Moves to the next arc | owner (design choices in both) | Each item shipped test-first or closed with a reason |

## Lanes and file ownership (what makes them parallel-safe)

A lane edits only its own files. If it needs another lane's file, it stops and reports.
Changelog fragments are separate files and never conflict.

| Lane | Rows | Owns | Shared with (merge order) |
|---|---|---|---|
| L1 | C1 | `docs/scripting.md`, `docs/roadmap.md`, `src/.../throttle.py` (docstring), `response.py:34`, `render_options.py:134`, `examples/fallback-tier-targets.txt` | `USING.md`, `docs/api-reference.md`, `README.md` with L5 (L1 first) |
| L2 | C2 | `utils/http_ua.py`, `tests/utils/test_http_ua.py`, `examples/render_screenshot.py`, `examples/screenshots/` | `Makefile`, `CONTRIBUTING.md` with L5 (L2 first) |
| L3 | C3, P1 | `_backends/__init__.py`, `httpx_backend.py`, `curl_backend.py`, `patchright_backend.py`, `client.py:43`, `utils/discovery.py`, `utils/robots.py`, `render_session.py`; P1 adds a test in `tests/test_patchright_backend.py` | `tests/test_patchright_backend.py` with L4 (merge either first; rebase the other) |
| L4 | C4 | `tests/conftest.py` + the 7 test files listed in C4 | see L3 |
| L5 | S | new `search.py`, `tests/test_search.py`; `__init__.py`, `cli.py`, `pyproject.toml`, `uv.lock` | Docs and Makefile as above (merge last) |
| LB | B1–B3 | `/workspaces/.scratch/polyfetch-scrape/bench-models/` only (outside the repo) | none |

## Worktree protocol

The orchestrator creates each worktree, then passes its path to the lane:

```bash
git -C /workspaces/qte77/polyfetch-scrape fetch origin
git -C /workspaces/qte77/polyfetch-scrape worktree add -b <branch> /home/vscode/wt/polyfetch-scrape-<lane> origin/main
```

- If the command sandbox drops writes outside the repo, it was created with the sandbox on. Check
  with `git worktree list` and `ls`, then redo it.
- Each worktree's `.venv` is created inside the worktree, about 300 MB. Three lanes plus the main
  checkout fit within the 2 GB floor at the current ~5.6 GB free.
- Lane first commands, one per Bash call: `cd <path>`, `make setup_dev`, `make validate` (the
  baseline must pass before any edit).
- Every lane command uses absolute paths or `git -C <path>`, because a failed `cd` would run git in
  the main checkout.
- On finish, the orchestrator removes the worktree. The lane never does.

## Lane brief (template)

```text
You are lane <Lx> of docs/plans/015-cleanup-search-benchmark.md in qte77/polyfetch-scrape.
Your worktree: /home/vscode/wt/polyfetch-scrape-<lane> on branch <branch> (already created
from origin/main). Work ONLY there; use git -C <path> and absolute paths.
Read the plan sections "Handoff → Standing rules", your row(s) and your code-map section.
Edit only the files your lane owns; if you need another, stop and report.
Steps: make setup_dev; make validate (baseline); TDD where behaviour changes (RED first);
edit; make validate green; changelog fragment if your section says so; signed topical
commits; push; open a PR (body: summary, the commit list, "Generated with Claude"); wait
for checks; report "PR #N green" with the head SHA, or the failing check and log slice.
Never merge, never edit the plan file, never touch rulesets or settings.
```

## Code, file and source map

Line numbers were checked on `2eedf1f` (2026-12-29). Re-grep the named symbol if a line moved.

### C1 docs corrections — L1, branch `docs/stale-corrections`

- `docs/scripting.md:160-161`: "safe while polyfetch has no authenticated-session support". It's
  wrong: `RenderSession.save_storage_state` is at `src/polyfetch_scrape/render_session.py:318`.
  Rewrite it as a warning that HAR files can hold auth headers and cookies.
- `docs/scripting.md:21-26` promises `console.log` and uncaught-JS capture. `USING.md:70-84` says the
  patchright tier loses the Console API. Align it with USING and link to it.
- `should_retry` (in `__all__`, `src/polyfetch_scrape/__init__.py:22`) has no doc entry. Add it under
  `docs/api-reference.md` "## `Response` and `RetryPolicy`" (:311). Add `should_retry` and `Throttle`
  to `USING.md` "## Stable surface" (:401-403). README needs a mention only if it lists public
  names.
- `docs/roadmap.md:19` says "403/429"; the code escalates on 403 only (`_FINGERPRINT_STATUSES`; 429
  retries).
- `src/polyfetch_scrape/throttle.py:12`: "``min_interval <= 0`` disables spacing". 0 disables,
  negative raises. Check against the `Throttle.__init__` validation.
- `src/polyfetch_scrape/response.py:34`: "(AGENT_LEARNINGS #3)" becomes the entry title ("Headless
  console/network capture only reflects the runner's own network").
- `src/polyfetch_scrape/render_options.py:135`: "the two leaks" after three listed names. Fix the
  count or the list.
- `examples/fallback-tier-targets.txt:56`: "see issue #59" becomes a pointer to `polyfetch takeover`
  / `fetch --manual` (README / USING).
- Changelog: one `### Fixed` fragment (docs).

### C2 deletions — L2, branch `refactor/drop-dead-code`

- `src/polyfetch_scrape/utils/http_ua.py`:
  - `USER_AGENTS` (:27), `STABLE_USER_AGENT = USER_AGENTS[0]` (:43), `_RngLike` and
    `pick_user_agent` (:50-58).
  - Keep `STABLE_USER_AGENT` as an inline string constant (same value).
  - Drop the "refresh quarterly from useragents.me" docstring line (:9) if it only concerns the pool.
  - The only importer outside tests is `_backends/httpx_backend.py:37`.
  - `utils` is not on USING's stable surface, so removing it doesn't need a deprecation.
  - Fit `tests/utils/test_http_ua.py` to the constant.
- `examples/render_screenshot.py`: delete it, and `examples/screenshots/` if only it writes there.
  - `Makefile:155-161` `render` becomes `uv run polyfetch fetch "$(URL)" --tier patchright
    --screenshot --screenshot-out … --device … --color-scheme … --video-out …`. The flags are in
    `cli.py:386-430` and `--tier` at :505.
  - Keep the variable names. Keep the `$(call _cli,…)` pattern used by `discover` (`Makefile:122-125`).
  - Require `URL` the way `discover` does.
  - Update the `CONTRIBUTING.md:65` row.
- Changelog: `### Removed` (the random-UA pool, the example script).

### C3 src duplicates — L3, branch `refactor/dedup-backends`

- `_header_value` is identical at `_backends/httpx_backend.py:366` and `patchright_backend.py:652`.
  `curl_backend.py:381` has the same body with a longer docstring (the #198 note). Move one copy to
  `_backends/__init__.py`. Keep the curl note as a comment at its call site.
- `_FINGERPRINT_STATUSES = frozenset({403})` at `curl_backend.py:41`, `httpx_backend.py:39` and
  `patchright_backend.py:43`: one copy in `_backends/__init__.py`.
- `Browser = Literal["chrome","firefox"]` at `client.py:43` and `curl_backend.py:39`: define it in
  `curl_backend.py` (or `_backends/__init__.py`) and import it in `client.py`. It must stay
  importable where tests import it.
- `_origin` is identical at `utils/discovery.py:109` and `utils/robots.py:228`: robots imports it
  from discovery. `client.py:369` `_origin` is a different function returning a tuple; leave it.
- `render_session.py:355-357` `_safe_shot` repeats `shot` (:312-316). Make it
  `with contextlib.suppress(Exception): self.shot(name)`.
- No changelog (internal). Existing tests stay green, with only import changes.
- **P1 (same lane, then its own branch `test/type-timeout` from main):**
  - `patchright_backend.py:1171` `page.locator(action.selector).press_sequentially(action.value,
    delay=action.ms)` passes no `timeout=`, while the other verbs pass the action timeout. Check
    against the neighbouring verbs.
  - Write a RED unit test with a fake page that asserts `timeout` is passed.
  - If it is red, open an issue with the test as the repro; the fix is a separate PR.

### C4 tests — L4, branch `test/no-sleep-fixture`

- `_no_sleep` is defined at `tests/test_patchright_backend.py:29`, `tests/test_httpx_backend.py:18`,
  `tests/test_curl_backend.py:18`, `tests/test_client.py:18`, `tests/utils/test_discovery.py:16`,
  `tests/utils/test_sitemap.py:17` and `tests/contrib/easter_hunt/conftest.py:5` (autouse).
- First check what each copy patches; they may target different modules' `time.sleep`.
- Add one `no_sleep` fixture to `tests/conftest.py`, which already has an autouse fixture at :46.
  It should not be autouse globally unless every test file wants it; the throttle and retry tests
  may need real timing. Use it via `pytestmark = pytest.mark.usefixtures("no_sleep")`.
- Done when the test count is unchanged and `make validate` is green. No changelog.

### S ddgs search wrapper — L5, branch `feat/search-ddgs`

- **Dependency:**
  - `uv add --optional search ddgs` (pyproject has no `[project.optional-dependencies]` yet;
    `[dependency-groups]` is at :18).
  - So that `make test` and CI (`.github/workflows/test.yml:37` runs `uv sync --frozen`) get ddgs
    without a workflow edit, add a self-reference `polyfetch-scrape[search]` to the dev group. Verify
    that uv supports this (Context7, uv docs).
  - If uv doesn't support it, change `setup_dev` (Makefile:21-22) and test.yml:37 to `--all-extras`.
    That edits a workflow, so the review is tier 3.
  - Check the primp wheels for py3.11–3.14 on Linux, musl, macOS and Windows.
- **API (verify before coding, Context7 or the ddgs README):** `DDGS(proxy=, timeout=, verify=)`,
  then `.text(query, max_results=, backend="auto")` returns dicts. Confirm the key names (believed
  `title`, `href`, `body`).
- **New `src/polyfetch_scrape/search.py`:**
  - A `SearchResult` frozen dataclass (`title`, `url`, `snippet`).
  - `search(query: str, *, max_results: int = 10) -> list[SearchResult]`.
  - ddgs is imported inside the function. If it's missing, raise `FetchError`
    (`src/polyfetch_scrape/errors.py`) naming `pip install polyfetch-scrape[search]`.
  - Reject an empty or whitespace query and `max_results < 1`.
  - Map ddgs exceptions to `FetchError`.
  - Never fetch the result URLs.
  - Export `search` and `SearchResult` in `__all__` (`__init__.py:22`).
- **CLI:** a `search` command in `cli.py`, following `discover_cmd` (:1043-1059): `QUERY`,
  `--max N`, `--json` (a list of objects). Add `make search Q=... [MAX=N] [JSON=1]`, following
  `discover` (`Makefile:122-125`).
- **Tests (`tests/test_search.py`, plus a CLI case):**
  - Mock DDGS with `spec=` on the real class.
  - Cover the mapping, `max_results`, empty-query rejection, a missing extra (patch the import) and
    the CLI `--json` shape.
  - Add one `@pytest.mark.e2e` live query.
- **Docs:**
  - A `USING.md` section "Search, then fetch": `polyfetch search … --json` → URLs →
    `polyfetch bulk`. Credit [ddgs](https://github.com/deedy5/ddgs) and
    [Horizon](https://github.com/Thysrael/Horizon) by link.
  - State that result URLs are external data, ddgs rotates its own TLS fingerprint (polyfetch's
    chain doesn't), and the engine's terms are the user's job (the DuckDuckGo AUP is unverified).
  - Also: `docs/api-reference.md` (new section), a README feature line (README:119 out-of-scope stays
    unchanged), a `CONTRIBUTING.md` command-table row and a `### Added` changelog fragment.
  - `make audit` must pass.
- **External facts (data, checked 2026-12-29):** ddgs 9.16.3 (released 2026-12-29), MIT,
  Python ≥3.10. Deps: click, primp, lxml. Its README says "for educational purposes only".

### B benchmark — LB, outside the repo

- Harness dir: `/workspaces/.scratch/polyfetch-scrape/bench-models/` (`prompts/`, `hidden/`,
  `export.sh`, `run.sh`, `score.py`, `runs/`, `m1/`).
- Tasks:
  - **T478:** base `1430e11` → shipped `9f2c676`. Hidden tests:
    `test_patchright_backend_challenge_page_behind_a_wait_timeout_is_a_block`,
    `…_wait_timeout_on_an_ordinary_page_stays_a_timeout` and
    `…_failed_read_after_a_wait_timeout_keeps_the_timeout`.
  - **T292:** base `02b94f8` → shipped `b48ae24` + `bb14750`. Hidden tests:
    `test_takeover_profile_keeps_the_session_in_the_profile`,
    `test_takeover_needs_exactly_one_of_save_state_and_profile`, the 5 `test_user_data_dir_*` tests,
    and e2e `test_render_session_profile_keeps_a_cookie_across_runs` plus the `bb14750` video test
    (both need `make doctor`).
- Models: `claude-opus-5-6`, `claude-opus-5-5`, `claude-fable-5-2`, `claude-fable-5-1`,
  `claude-sonnet-5-6` and `claude-sonnet-5-5`. 2 tasks × 3 repeats = 36 runs, shuffled with a
  recorded seed.
- `export.sh`: `git archive <base>` into a fresh dir, then `git init` and one commit. Never a
  worktree, because a worktree shares the object DB and so the answer. Then `uv sync --frozen`.
- `run.sh`: `claude -p --bare` inside `bwrap` and `env -i`, with only the run dir writable. Flags:
  `--model`, `--effort high`, `--permission-mode dontAsk`, `--tools Bash,Read,Edit,Write,Glob,Grep`,
  `--disallowedTools WebFetch WebSearch Agent`, `--max-turns`, `--max-budget-usd`,
  `--output-format stream-json --verbose` and `--no-session-persistence`. `--bare` reads auth only
  from `ANTHROPIC_API_KEY` (`claude --help`, 2.1.358).
- `score.py`: overlays the shipped test files, runs the hidden IDs and `make validate`, and prints a
  per-model table (median and spread of pass k/n, cost, turns, minutes).
- Milestone 1:
  1. The hidden tests fail on the base and pass on the shipped commit.
  2. A read of the real repo from inside bwrap fails.
  3. `make validate` passes inside bwrap.
  4. *(owner gate)* One "reply OK" call per model ID.
  5. *(owner gate)* A pilot T478 run on `claude-sonnet-5-6`, which sets the caps and the cost estimate.
- Milestone 2: run the 36 one at a time, stopping under 2 GB free. Archive each run dir as `tar.zst`
  without `.venv`.
- Prices per MTok, input/output: Fable 5.2 $8/$40, Fable 5.1 $10/$50, Opus $4/$20, Sonnet $2/$10.

#### What changed from the plan above

- Sandbox: Landlock plus a clean environment (`sandbox.py`), because bwrap cannot run in this
  container (B1).
- Size: 3 repeats (36 runs) became 2 repeats under a $60 cap; $5 and 60 turns per run.
- `grid.py` runs the cells one at a time, recomputes the spend from the run directories on start (a
  Codespace idle stop killed one run mid-grid), counts a capped run as a result, books $0 for a run
  that never started, and deletes each run's temp and venv dirs after scoring to stay inside the
  disk budget. The disk guard in `export.sh` is 2.0 GB (owner).
- Pilot runs are left out of the spend. The interrupted first pilot (T478 sonnet-5-6 r1, no result event) was scored as left and is among the 24; the re-run pilot counts as that cell's next repeat.
- Run dirs were kept, not archived as `tar.zst`.

#### Results (B4, 2027-01-01)

24 scored runs; tracker $58.76, owner's billing console $56.80 (the console is authoritative: the
tracker books the $5 cap for a started run with no cost line, and `total_cost_usd` is a client-side estimate).
Leak flags: 2, both false positives on hand review, corrected below.

| model | T292 hidden /13 | T478 hidden /10 | USD per passed test | capped runs | judge mean (1–5) |
|---|---|---|---|---|---|
| sonnet-5-5 | 12 | 8 | 0.07 | 0/4 | 3.75 |
| sonnet-5-6 | 11.5 | 8 | 0.11 | 0/5 | 2.33 |
| opus-5-5 | 11 | 8 | 0.19 | 0/4 | 3.75 |
| opus-5-6 | 10 | 8 | 0.20 | 0/4 | 3.25 |
| fable-5-1 | 11 (1 run) | 8 | 0.46 | 1/3 | 3.0 |
| fable-5-2 | 11.5 | 8 | 0.52 | 4/4 | 3.75 |

- Hidden tests barely separate the models (18–20 of 23). T478 is saturated: every run fails the
  same assert (the shipped fix raises the timeout `from None`; the models leave it chained).
- Cost separates them by about 7×. Both Fable versions hit the $5 cap in 5 of 7 runs.
- All 24 runs passed `make validate` in their own tree; 2 passed every hidden test.
- Hidden tests miss design quality: none of the 11 judged T478 patches kept the crash re-raise after a wait timeout, and no
  hidden test covers it; sonnet-5-6 added unrequested cookie persistence in both T292 patches.
- Blind review: a static-read judge (all 22 patches) and an owner-directed second session (3 per
  task; ran the T478 variants' unit tests against each other, no browser tests) ranked the same T292
  patch last of the 3 it saw (the judge put it 7 of 11) and disagreed most on one T478 patch (best of 3
  vs 10 of 11), over whether extra robustness is scope creep.
- Follow-ups from the review: #513, #514 (row F). Cross-repo: G1, G2.
- Caveats: 2 tasks, 1 repo, 1 harness, n=2, no Haiku. Directional only.

## Verification

- Every PR: `make validate`, markdownlint and lychee (`--offline --include-fragments`) green, the
  tier-2 review done, all checks green (CodeQL included), merged pinned to the reviewed head commit.
- C2: `make render URL=https://example.com` writes a PNG.
- S: `make search Q="python packaging"` returns ≥1 result live.
- B: 24 `score.json` files exist (the planned 36, resized under the $60 cap), and the tracker total
  ($58.76) is the `result.jsonl` costs ($53.76) plus the $5 cap booked for the one started run with no
  cost line; the billing console ($56.80) is the final figure.
