<!-- markdownlint-disable MD024 -->
# Contributing to polyfetch-scrape

**This document contains technical development workflows, coding standards, and command reference shared by both human developers and AI coding agents.** For AI agent behavioural rules, see [`AGENTS.md`](AGENTS.md). For project overview and navigation, see [`README.md`](README.md).

## Instant Commands

**Setup:**

- `make setup` — the one setup entry point: checks `uv` is present, then syncs dev deps; idempotent, no sudo, safe to re-run (the polyforge host runs it on every attach; #318)
- `make setup_dev` — sync dev deps via `uv`
- `make setup_browsers` — one-off; install Patchright Chromium (~300 MB; required only for the patchright tier)
- `make doctor` — check the browser-tier Chromium is installed and install it if missing (idempotent; handy when borrowing polyfetch's venv, where the Chromium cache can get wiped). Set `PLAYWRIGHT_BROWSERS_PATH` to put the browser on a roomier volume — see [`USING.md`](USING.md)
- `make docker_build` / `make docker_smoke` — build the container image and smoke-test it (needs Docker; CI runs it via `.github/workflows/docker.yml`)

**Inner loop:**

- `make quick_validate` — fast feedback (lint + pyright)
- `make test` — unit tests (no network)
- `make validate` — full pre-commit: lint + pyright + complexipy + coverage
- `make audit` — dependency vulnerability scan (needs network; separate from `validate`)

**Probing (ad-hoc URL fetches via the CLI):**

- `make probe URL=https://example.com` — single URL, text output
- `make probe URL=https://example.com JSON=1` — single URL, JSON output
- `make probe_bulk FILE=urls.txt WORKERS=4` — bulk URLs (one per line), JSON-lines

**Emergency fallback** (if make recipes fail):

- `uv run ruff format . && uv run ruff check . --fix` — format + lint
- `uv run pyright src` — type check
- `uv run pytest` — tests

## Complete Command Reference

| Command | Purpose | Notes |
|---|---|---|
| `make setup` | Check uv is present, then sync dev deps | Idempotent, non-interactive, no sudo; what the polyforge host runs on attach. Leaves out the browser (`setup_browsers`) |
| `make setup_uv` | Bootstrap uv + sync frozen deps | Only target that uses `pip` (one-line bootstrap) |
| `make setup_dev` | Sync dev deps via uv | |
| `make setup_browsers` | Install Patchright Chromium | Required only for patchright tier; ~300 MB |
| `make doctor` | Check the browser-tier Chromium is installed; install if missing | Wraps `polyfetch doctor --fix`; idempotent; for borrowed-venv consumers. On musl (Alpine) exits non-zero with the workaround instead — see [`docs/api-reference.md`](docs/api-reference.md#cli-only-commands) |
| `make lint_src` | Format + lint `src/` with ruff | |
| `make lint_tests` | Format + lint `tests/` with ruff | |
| `make type_check` | Static type check with pyright (strict) | |
| `make complexity` | Cognitive complexity with complexipy | Default threshold 15 |
| `make audit` | Scan dependencies for known vulnerabilities (`pip-audit`) | Queries PyPI's advisory API, so it needs network — deliberately **not** part of `validate`, which must stay runnable offline. CI runs it as its own step. |
| `make test` | Run unit tests (verbose; e2e skipped) | |
| `make test_e2e` | Run e2e tests against real network | Opt-in; requires `make setup_browsers`. The headed test skips without a display; run `xvfb-run -a make test_e2e` to include it, as the weekly Canonical probe does |
| `make test_coverage` | Unit tests with coverage threshold | Threshold 90 % |
| `make validate` | Full pre-commit pipeline | lint + types + complexity + cov |
| `make ci` | Check-only CI pipeline (no mutation) | Same gates as `validate`, non-mutating; run by `.github/workflows/test.yml` |
| `make quick_validate` | Fast inner-loop validation | lint + types only |
| `make changelog_new` | Create a scriv changelog fragment for this PR | Edit the generated `changelog.d/*.md`, then `git add` it |
| `make changelog_preview` | Preview the assembled release entry | Reads `changelog.d/` fragments |
| `make changelog_release VERSION=X.Y.Z` | Collect fragments into `CHANGELOG.md` | Run by the release pipeline; manual for a local cut |
| `make probe URL=... [JSON=1] [BROWSER=chrome\|firefox] [MAX_ATTEMPTS=N]` | Probe a single URL via CLI | Wraps `polyfetch fetch` |
| `make probe_bulk FILE=... [WORKERS=N] [TEXT=1] [MAX_ATTEMPTS=N]` | Probe URLs from a file (skips `#` comments + blank lines) | Wraps `polyfetch bulk`; e.g. `FILE=examples/fallback-tier-targets.txt` |
| `make demo_tiers` | Demo all 3 fallback tiers: httpx/curl_cffi JA3 diff + Patchright render+screenshot | Wraps `examples/fallback_tiers_demo.py`; needs `make setup_browsers` |
| `make discover URL=... [JSON=1]` | Discover a site's structured entrypoints (sitemaps/feeds/llms.txt/JSON-LD) | Wraps `polyfetch discover` |
| `make search Q="..." [MAX=N] [JSON=1]` | Web search via the `[search]` extra (network) | Wraps `polyfetch search`; dev sync already installs `ddgs` |
| `make hunt [URL=...] [SEEDS=file] [JSON=1] [WELLKNOWN=1]` | Scan fetched pages for notable artifacts (`easter_hunt` contrib) | Default seeds: `examples/easter-hunt-seeds.txt` |
| `make bench LIST=... OUT=dir [HEADED=1] [PROXY_ENV=VAR] [SEED=N]` | Benchmark the fallback chain on String's 100-URL list (`bench` contrib, [#368](https://github.com/qte77/polyfetch-scrape/issues/368)) | Needs network; opt-in, never in `validate` or CI. `LIST` is the upstream `sb-tests.ts`, kept outside the repo. `OUT` (a new or empty directory outside the repo) gets `results.json` (versions, commit, list sha256, per-URL result) and the bodies. `PROXY_ENV` names an env var holding the proxy URL, which is never recorded. Before the first URL it checks that Chromium starts (headed with `HEADED=1`) and stops with exit 2 if not; run `make doctor`, e.g. after a container reset emptied the browser cache |
| `make bench_summary RUNS="dir1 dir2 dir3"` | Compare benchmark runs site by site | Prints each run's score, sites gained or lost against the first run, and how many sites passed in 0..n runs |
| `make render URL=... [OUT=dir] [DEVICE=name] [COLOR_SCHEME=light\|dark] [VIDEO_OUT=dir]` | Render a page on the Patchright tier and save `viewport.png` to `OUT` (default `examples/screenshots/`), with optional device/color-scheme emulation and video recording | Wraps `polyfetch fetch`; needs `make setup_browsers` |
| `make screencast [OUT=path]` | Re-record the README screencast GIF (`assets/usage.gif`) | Wraps `examples/navigate_screencast.py` with Pillow; needs network and `make setup_browsers` |
| `make docker_build [DOCKER_IMAGE=name:tag]` | Build the `polyfetch` container target | Needs Docker; see [`USING.md`](USING.md#container-image) |
| `make docker_smoke` | Build, then run doctor, headed doctor under xvfb, a non-root check and one fixture fetch per tier inside the image | Needs Docker; run by `docker.yml`, which never pushes |
| `make help` | Show all recipes | |

Direct CLI (when `make` doesn't fit): `uv run polyfetch fetch URL [options]` and `uv run polyfetch bulk FILE [options]`. Run `uv run polyfetch --help` for the full surface.

Consuming polyfetch from **another** project or an agent *without installing it* (env-borrow via `uv run --project`, no venv poison): see [`USING.md`](USING.md).

## Tooling discipline

- **Always go through `make` or `uv run`.** Never invoke `pip`, bare `pytest`, bare `ruff`, bare `pyright`, or bare `polyfetch`. The single exception is `pip install uv -q` inside `setup_uv` — bootstrap-only.
- **`make validate` must pass green before any commit.** No `--no-verify`, no skipping hooks.
- **Tests must not hit the network in `make test`.** Real-network checks live behind the opt-in `e2e` pytest marker.
- **Run `make test_e2e` before merging a Patchright version change** (a Dependabot or manual `uv.lock` bump). It runs the whole e2e suite; the ones that matter here are the `test_block_internal_proxy_*` tests, `test_block_internal_keeps_webrtc_off_an_internal_udp_host`, `test_proxy_keeps_webrtc_off_unproxied_udp`, `test_patchright_sends_the_page_and_credentials_through_the_caller_proxy`, `test_proxy_bypass_list_in_browser_args_does_not_skip_the_caller_proxy` and the two `test_read_only_*` tests. They are the only checks that Patchright still sends loopback and link-local traffic through the local proxy behind `block_internal`, that Chromium still honours the WebRTC flag that keeps UDP off unproxied paths (with `block_internal`, a caller's `proxy` and an `HTTP_PROXY` from the environment), that a caller's `proxy` still carries the page and its credentials with `--proxy-bypass-list=*` set, and that the `read_only` guard still aborts a real page's POST and off-scope navigation (see [`docs/api-reference.md`](docs/api-reference.md)). No pull-request check runs them; the weekly Canonical probe does, but only after merge ([#442](https://github.com/qte77/polyfetch-scrape/issues/442)).

## Pre-commit checklist

1. `make validate` — must exit 0
2. Add a scriv changelog fragment (`make changelog_new`) if your change is non-trivial (see below)
3. Update `README.md` if any user-facing surface changed (install, CLI, fallback behaviour, public API)

## CHANGELOG requirements

All non-trivial changes add a [scriv](https://scriv.readthedocs.io/) **fragment** under `changelog.d/` — **not** a manual `CHANGELOG.md` edit. Fragments are collected into a dated `## [X.Y.Z]` section by the release pipeline (see [Commit and PR conventions](#commit-and-pr-conventions)).

1. `make changelog_new` — creates `changelog.d/<timestamp>_<branch>.md` (unstaged).
2. Edit it: uncomment the relevant `### Added / Changed / Deprecated / Removed / Fixed / Security` heading (only those that apply) and write the entry in [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) style. `make changelog_preview` shows the assembled result.
3. `git add` it **after** editing, so the commit carries your entry, not the empty template.

**Requires a CHANGELOG entry:**

- New features or public-API changes
- Breaking changes
- Bug fixes that affect user-visible behaviour
- Documentation restructuring (this file's scope or README's surface)
- Dependency additions or version bumps that change behaviour
- Configuration / Makefile recipe changes

**Does not require a CHANGELOG entry:**

- Comment / typo fixes
- Pure code formatting
- Internal refactors with no user-visible effect
- Test-only changes

## Commit and PR conventions

- **Commit messages** follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`, `style:`, with optional scope like `feat(cli):`).
- **Topical commits within a PR** — split by concern, not by file. Each commit should be reviewable independently.
- **Squash-merge** PRs into `main`; keep the topical-commit list in the PR description for the merge commit body.
- **Branch names**: `feat/<slug>`, `fix/<slug>`, `docs/<slug>`, `chore/<slug>`, etc.
- **Releases** are automated — see [Releases and versioning](#releases-and-versioning) below.

## Releases and versioning

Release pipeline (two GitHub Actions workflows), mirroring the qte77 sibling repos:

1. **Bump** — run the **Bump version** workflow (`workflow_dispatch`; pick major/minor/patch). It bumps `pyproject.toml`, the `uv.lock` self-reference, and the README badge via [`bump-my-version`](https://github.com/callowayproject/bump-my-version), then collects the `changelog.d/` fragments into a dated `CHANGELOG.md` section via [`scriv`](https://scriv.readthedocs.io/), and opens a `chore(release)` PR.
2. **Start its checks** — the PR is opened by the workflow's `GITHUB_TOKEN`, so its CI runs wait for approval and the merge box shows a banner. Select **Approve workflows to run** (needs write access); closing and reopening the PR from your own account also works. All checks must pass before it can merge.
3. **Tag + release** — **merge that PR with a PAT** (a `GITHUB_TOKEN` push won't re-trigger workflows). The **Tag and Release** workflow then tags `vX.Y.Z` on the merge commit and publishes the GitHub Release from the matching `CHANGELOG.md` section.

Per PR, add a changelog fragment (`make changelog_new`) instead of editing `CHANGELOG.md` — the bump collects them into the release section.

## Project conventions (quick reference)

- **Python ≥ 3.11** (CI tests the oldest and newest supported versions, 3.11 and 3.14), src layout (`src/polyfetch_scrape/`)
- **Absolute imports only** (`from polyfetch_scrape.x import y`); never relative
- **Type hints on every signature**; modern syntax (`str | None`, `list[str]`)
- **Mocks** use `spec=RealClass` on third-party types; never mock internal functions in the same module
- **No `print()`** in `src/`; use return values or raise
- **No bare `except:`**; catch the specific exception
- **Backend modules in `_backends/`** are private; public names are the ones `polyfetch_scrape.__all__` exports, and what callers may rely on is listed in [USING.md → Stable surface](USING.md#stable-surface-what-you-may-depend-on)
- **Add deps via `uv add ...`** (or `uv add --group dev ...`); never edit `[project.dependencies]` by hand without re-locking via `uv sync`

For deeper architecture see [`docs/architecture.md`](docs/architecture.md); for the staged roadmap see [`docs/roadmap.md`](docs/roadmap.md). For empirical anti-bot findings (with first-party citations), see [`docs/scraping-landscape.md`](docs/scraping-landscape.md).
