.PHONY: setup setup_uv setup_dev setup_browsers doctor lint_src lint_tests type_check complexity \
        audit test test_e2e test_coverage validate ci quick_validate probe probe_bulk hunt bench bench_summary \
        discover search demo_tiers render screencast site changelog_new changelog_preview changelog_release \
        docker_build docker_smoke help
.DEFAULT_GOAL := help


# MARK: SETUP


setup:  ## Idempotent, no-sudo dev setup (the polyforge host runs it on every attach); needs uv
	@command -v uv > /dev/null 2>&1 || { \
		echo "uv not found: install it without sudo (https://docs.astral.sh/uv/getting-started/installation/), then re-run make setup" >&2; \
		exit 1; }
	@$(MAKE) --no-print-directory setup_dev

setup_uv:  ## Install uv and sync frozen deps (bootstrap-only pip usage)
	pip install uv -q
	uv sync --frozen

setup_dev:  ## Sync dev deps via uv
	uv sync

setup_browsers:  ## Install Patchright Chromium binary (~300MB; required for e2e)
	uv run patchright install chromium

doctor:  ## Check the browser-tier Chromium is installed; install it if missing
	uv run polyfetch doctor --fix


# MARK: QUALITY


lint_src:  ## Format + lint src with ruff
	uv run ruff format --exclude tests
	uv run ruff check --fix --exclude tests

lint_tests:  ## Format + lint tests with ruff
	uv run ruff format tests
	uv run ruff check --fix tests

type_check:  ## Static type check with pyright
	uv run pyright src

complexity:  ## Cognitive complexity with complexipy
	uv run complexipy -q .

# Queries PyPI's advisory API, so it is deliberately NOT part of validate —
# the pre-commit gate must stay runnable offline. CI runs it as its own step.
audit:  ## Scan dependencies for known vulnerabilities (needs network)
	uv run pip-audit --skip-editable

test:  ## Run unit tests (verbose; e2e skipped by default)
	uv run pytest -vv --tb=short

test_e2e:  ## Run e2e tests against real network endpoints
	uv run pytest -vv --tb=short -m e2e --no-cov

test_coverage:  ## Run unit tests with coverage threshold (verbose)
	uv run pytest -vv --tb=short --cov --cov-report=term-missing

validate:  ## Full pre-commit validation
	$(MAKE) -s lint_src
	$(MAKE) -s lint_tests
	$(MAKE) -s type_check
	$(MAKE) -s complexity
	$(MAKE) -s test_coverage
	@echo "=== validate: all passed ==="

ci:  ## Check-only CI pipeline (no mutation; validate without the formatters)
	uv run ruff format --check .
	uv run ruff check .
	$(MAKE) -s type_check
	$(MAKE) -s complexity
	$(MAKE) -s test_coverage
	@echo "=== ci: all passed ==="

quick_validate:  ## Fast dev cycle (no tests)
	$(MAKE) -s lint_src
	$(MAKE) -s type_check
	@echo "=== quick_validate: all passed ==="


# MARK: CHANGELOG


# Deliberately NOT `--add`: staging the empty template at creation made commits
# capture the template instead of the edited entry (3 times in plan 010).
changelog_new:  ## Create a scriv changelog fragment for this PR (edit it, then git add it)
	uv run scriv create

changelog_preview:  ## Preview the assembled release entry from changelog.d/
	uv run scriv print

changelog_release:  ## Collect fragments into CHANGELOG.md. Usage: make changelog_release VERSION=X.Y.Z
	@if [ -z "$(VERSION)" ]; then echo "Error: VERSION required. Usage: make changelog_release VERSION=X.Y.Z"; exit 2; fi
	uv run scriv collect --version "$(VERSION)"


# MARK: APP


# Only treat probe/probe_bulk flag vars as user-supplied when they come from
# the command line, not from the environment (e.g. shell BROWSER=...).
_cli = $(filter command\ line file,$(origin $(1)))

probe:  ## Probe a single URL. Usage: make probe URL=https://... [JSON=1] [BROWSER=chrome|firefox] [MAX_ATTEMPTS=N]
	@if [ -z "$(URL)" ]; then echo "Error: URL required. Usage: make probe URL=https://example.com"; exit 1; fi
	uv run polyfetch fetch "$(URL)" \
		$(if $(call _cli,JSON),--json) \
		$(if $(call _cli,BROWSER),--browser $(BROWSER)) \
		$(if $(call _cli,MAX_ATTEMPTS),--max-attempts $(MAX_ATTEMPTS))

probe_bulk:  ## Probe URLs from FILE. Usage: make probe_bulk FILE=urls.txt [WORKERS=N] [TEXT=1] [MAX_ATTEMPTS=N]
	@if [ -z "$(FILE)" ]; then echo "Error: FILE required. Usage: make probe_bulk FILE=urls.txt"; exit 1; fi
	uv run polyfetch bulk "$(FILE)" \
		$(if $(call _cli,WORKERS),--workers $(WORKERS)) \
		$(if $(call _cli,MAX_ATTEMPTS),--max-attempts $(MAX_ATTEMPTS)) \
		$(if $(call _cli,TEXT),--text)


discover:  ## Discover structured entrypoints (sitemaps/feeds/llms.txt/JSON-LD). Usage: make discover URL=https://... [JSON=1]
	@if [ -z "$(URL)" ]; then echo "Error: URL required. Usage: make discover URL=https://example.com"; exit 1; fi
	uv run polyfetch discover "$(URL)" \
		$(if $(call _cli,JSON),--json)


search:  ## Web search via ddgs. Usage: make search Q="..." [MAX=N] [JSON=1]
	@if [ -z "$$Q" ]; then echo 'Error: Q required. Usage: make search Q="python packaging"'; exit 1; fi
	uv run polyfetch search "$$Q" \
		$(if $(call _cli,MAX),--max $(MAX)) \
		$(if $(call _cli,JSON),--json)


SEEDS ?= examples/easter-hunt-seeds.txt

hunt:  ## Scan for page artifacts. Usage: make hunt [URL=https://...] [SEEDS=file] [JSON=1] [WELLKNOWN=1]
	uv run polyfetch easter-hunt scan \
		$(if $(URL),"$(URL)",--seeds-file "$(SEEDS)") \
		$(if $(call _cli,JSON),--json) \
		$(if $(call _cli,WELLKNOWN),--include-wellknown)


bench:  ## Benchmark the chain on String's 100-URL list (#368; network). Usage: make bench LIST=path/sb-tests.ts OUT=dir [HEADED=1] [PROXY_ENV=VAR] [SEED=N]
	@if [ -z "$(LIST)" ] || [ -z "$(OUT)" ]; then echo "Error: LIST and OUT required. Usage: make bench LIST=sb-tests.ts OUT=dir"; exit 1; fi
	uv run python -m polyfetch_scrape.contrib.bench run "$(LIST)" "$(OUT)" \
		--commit "$$(git rev-parse HEAD)$$(git diff --quiet HEAD || echo -dirty)" \
		$(if $(call _cli,HEADED),--headed) \
		$(if $(call _cli,PROXY_ENV),--proxy-env "$(PROXY_ENV)") \
		$(if $(call _cli,SEED),--seed $(SEED))


bench_summary:  ## Compare benchmark runs site by site. Usage: make bench_summary RUNS="dir1 dir2 dir3"
	@if [ -z "$(RUNS)" ]; then echo "Error: RUNS required. Usage: make bench_summary RUNS=\"dir1 dir2\""; exit 1; fi
	uv run python -m polyfetch_scrape.contrib.bench summary $(RUNS)


demo_tiers:  ## Exemplify all 3 fallback tiers: httpx/curl_cffi JA3 diff + patchright render+shot
	uv run python examples/fallback_tiers_demo.py


render:  ## Render a page + screenshot on the Patchright tier. Usage: make render URL=https://... [OUT=dir] [DEVICE=name] [COLOR_SCHEME=light|dark] [VIDEO_OUT=dir]
	@if [ -z "$(URL)" ]; then echo "Error: URL required. Usage: make render URL=https://example.com"; exit 1; fi
	uv run polyfetch fetch "$(URL)" --tier patchright --wait-until networkidle \
		--screenshot viewport --screenshot-out "$(if $(call _cli,OUT),$(OUT),examples/screenshots)/viewport.png" \
		$(if $(call _cli,DEVICE),--device "$(DEVICE)") \
		$(if $(call _cli,COLOR_SCHEME),--color-scheme $(COLOR_SCHEME)) \
		$(if $(call _cli,VIDEO_OUT),--video-out "$(VIDEO_OUT)")


screencast:  ## Record the README navigation screencast GIF (render_session walkthrough). Usage: make screencast [OUT=path]
	uv run --with pillow python examples/navigate_screencast.py \
		$(if $(call _cli,OUT),--out "$(OUT)")


site:  ## Build the GitHub Pages site (network; needs GITHUB_TOKEN or GH_TOKEN). Usage: make site OUT=dir
	@if [ -z "$(OUT)" ]; then echo "Error: OUT required. Usage: make site OUT=dir"; exit 1; fi
	uv run python scripts/build_site.py --out "$(OUT)"


# MARK: CONTAINER

DOCKER_IMAGE ?= polyfetch-scrape:smoke

docker_build:  ## Build the polyfetch container image (needs docker). Usage: make docker_build [DOCKER_IMAGE=name:tag]
	docker build --target polyfetch -t "$(DOCKER_IMAGE)" .

docker_smoke: docker_build  ## Smoke-test the image: doctor, headed doctor under xvfb, non-root, one fixture fetch per tier (needs docker)
	docker run --rm "$(DOCKER_IMAGE)" doctor
	docker run --rm --init --entrypoint xvfb-run "$(DOCKER_IMAGE)" -a polyfetch doctor --headed
	uid="$$(docker run --rm --entrypoint id "$(DOCKER_IMAGE)" -u)" && test -n "$$uid" && test "$$uid" != 0
	docker run --rm --init --network none --entrypoint sh "$(DOCKER_IMAGE)" -c ' \
		set -eu; mkdir fixture; echo "<h1>polyfetch-smoke</h1>" > fixture/index.html; \
		python -m http.server --bind 127.0.0.1 --directory fixture 8765 >/dev/null 2>&1 & \
		sleep 2; \
		for tier in httpx curl_cffi patchright; do \
			polyfetch fetch http://127.0.0.1:8765/ --tier $$tier --show-body | grep -q polyfetch-smoke; \
			echo "tier $$tier ok"; \
		done'


# MARK: HELP


help:  ## Show available recipes grouped by section
	@echo "Usage: make [recipe]"
	@echo ""
	@awk '/^# MARK:/ { \
		section = substr($$0, index($$0, ":")+2); \
		printf "\n\033[1m%s\033[0m\n", section \
	} \
	/^[a-zA-Z0-9_-]+:.*?##/ { \
		helpMessage = match($$0, /## (.*)/); \
		if (helpMessage) { \
			recipe = $$1; \
			sub(/:/, "", recipe); \
			printf "  \033[36m%-16s\033[0m %s\n", recipe, substr($$0, RSTART + 3, RLENGTH) \
		} \
	}' $(MAKEFILE_LIST)
