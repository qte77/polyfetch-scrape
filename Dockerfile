# syntax=docker/dockerfile:1
#
# Two build targets (see USING.md "Container image"):
#   docker build --target polyfetch .   the package + patchright Chromium + Xvfb, non-root (#331)
#   docker build --target camoufox .    Camoufox on its own; NOT part of polyfetch (#330)
#
# This file was written without a local Docker daemon: CI (docker.yml) is the build and
# smoke test.

# uv is copied from its own image. The registry needs a token to resolve a digest
# read-only, so this one is pinned by exact version tag; dependabot's docker ecosystem
# bumps it.
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

# glibc base: patchright ships no musllinux wheel.
FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
# hatchling reads README.md, LICENSE and NOTICE at build time (pyproject.toml).
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS polyfetch
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PATH=/app/.venv/bin:$PATH
COPY --from=builder /app/.venv /app/.venv
# As root: the venv's own patchright installs the Chromium that matches the lock file,
# with its system libraries; Xvfb serves `--headed` runs (xvfb-run -a).
RUN patchright install --with-deps chromium \
    && apt-get update \
    && apt-get install -y --no-install-recommends xvfb xauth \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX /ms-playwright
RUN useradd --create-home --shell /usr/sbin/nologin polyfetch
USER polyfetch
WORKDIR /home/polyfetch
ENTRYPOINT ["polyfetch"]
CMD ["--help"]

FROM debian:testing-slim@sha256:c6d4cef12c1a0f453bf3ef1c52ec1f04011339e201b839d8d81cb9ad400c10e0 AS camoufox
# Camoufox: separate image, separate base. Debian testing, because the first session that
# ran it needed an NSS newer than bookworm ships (unverified, see USING.md). Runs as a
# non-root user; the browser is fetched as that user so its cache is writable. If that
# fails at run time, the CI job reports it; do not "fix" it by switching to root.
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 ca-certificates xvfb xauth util-linux \
        libgtk-3-0t64 libdbus-glib-1-2 libxt6t64 libasound2t64 libx11-xcb1 libnss3 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /usr/sbin/nologin camoufox
USER camoufox
WORKDIR /home/camoufox
# No [geoip] extra: its database is GPL-3.0 and this image does not need it.
RUN uv venv --python /usr/bin/python3 /home/camoufox/venv \
    && uv pip install --python /home/camoufox/venv/bin/python "camoufox==0.5.9"
# `camoufox fetch` asks the GitHub API for the browser release. Without a token a shared CI
# runner IP hits the anonymous rate limit (#474), so CI passes its read-only GITHUB_TOKEN as
# an optional build secret, mounted only for this step and not kept in the image. camoufox
# 0.5.9 reads GITHUB_TOKEN and sends it only to URLs containing "api.github" (read from its
# source, pkgman.py). A build without the secret (e.g. a local `docker build --target
# camoufox .`) fetches anonymously.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN \
    /home/camoufox/venv/bin/camoufox fetch
ENV PATH=/home/camoufox/venv/bin:$PATH
ENTRYPOINT ["camoufox"]
CMD ["version"]
