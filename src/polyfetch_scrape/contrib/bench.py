"""Benchmark the default fetch chain against a list of URLs with expected text (#368).

The list is the TypeScript test file of String's web-data-frontier-benchmark
(https://github.com/usestring/web-data-frontier-benchmark), read from a path you pass in.
It is never copied into this repo. A URL passes on a 2xx with no error and the expected
text in the body, ignoring case. A challenge page is reported in its own column, never
as a fail. Results and page bodies go to an output directory outside the repo.

Run it through ``make bench`` and ``make bench_summary`` (see CONTRIBUTING.md).
"""

import hashlib
import json
import os
import platform
import random
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import typer

from polyfetch_scrape._backends import has_challenge_body
from polyfetch_scrape._backends.patchright_backend import chromium_launch_error
from polyfetch_scrape.client import fetch
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.render_options import RenderOptions
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy

TIMEOUT = 60.0  # seconds per URL, the same for every run so far
MAX_ATTEMPTS = 1  # one attempt per backend, the same for every run so far
WORKERS = 3

# A value is a double-quoted string or a backtick string, possibly on the next line.
_VALUE = r"""("(?:[^"\\]|\\.)*"|`[^`]*`)"""
_CHALLENGE_TITLES = (
    "just a moment",
    "attention required",
    "access denied",
    "pardon our interruption",
    "verify you are human",
    "are you a robot",
    "robot or human",
)
_TITLE = re.compile(r"<title[^>]*>(.{0,200}?)</title>", re.IGNORECASE | re.DOTALL)

Record = dict[str, Any]
FetchFn = Callable[[str], Response]


@dataclass(frozen=True)
class Entry:
    """One benchmark URL and the text its page must contain."""

    name: str
    url: str
    antibot: str | None  # the vendor the list names, when it names one
    expected_text: str


def _decode(raw: str) -> str:
    if raw.startswith("`"):
        if "${" in raw:
            raise ValueError(f"template string with a placeholder is not supported: {raw}")
        return raw[1:-1]
    value: str = json.loads(raw)
    return value


def _field(body: str, key: str) -> str | None:
    match = re.search(rf"^    {key}:\s*{_VALUE}", body, re.MULTILINE)
    return None if match is None else _decode(match.group(1))


def _required(body: str, key: str) -> str:
    value = _field(body, key)
    if value is None:
        raise ValueError(f"entry without a {key}: {body[:80]!r}")
    return value


def parse_list(text: str) -> list[Entry]:
    """Read the entries of the benchmark's TypeScript test list.

    Each entry is an object literal indented by two spaces. Raises ``ValueError`` when an
    entry lacks a field or the list has no entries.
    """
    entries: list[Entry] = []
    for block in re.split(r"\n  \{\n", text)[1:]:
        body = block.split("\n  }")[0]
        entries.append(
            Entry(
                name=_required(body, "name"),
                url=_required(body, "url"),
                antibot=_field(body, "antibot"),
                expected_text=_required(body, "containsText"),
            )
        )
    if not entries:
        raise ValueError("no entries found in the list")
    files = Counter(safe_name(e.name) for e in entries)
    clashes = sorted(f for f, n in files.items() if n > 1)
    if clashes:
        raise ValueError(f"entries share the same file name: {clashes}")
    return entries


def safe_name(name: str) -> str:
    """Return ``name`` as a short file name that stays inside the output directory."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", name)
    return (cleaned or "_")[:100]


def passed(status: int | None, error_type: str | None, body: bytes, expected: str) -> bool:
    """A pass is a 2xx with no error whose body holds ``expected``, ignoring case."""
    if error_type is not None or status is None or not 200 <= status < 300:
        return False
    return expected.lower() in body.decode("utf-8", errors="replace").lower()


def is_challenge(status: int, body: bytes) -> bool:
    """Whether ``body`` looks like a challenge page, at any size.

    Uses polyfetch's structural markers without their 32 KiB cap, plus a list of
    challenge page titles. A page that only mentions a vendor or "captcha" is not flagged.
    """
    if has_challenge_body(status, body):
        return True
    match = _TITLE.search(body.decode("utf-8", errors="replace"))
    return match is not None and any(t in match.group(1).lower() for t in _CHALLENGE_TITLES)


def _redacted(text: str, redact: Sequence[str]) -> str:
    for secret in redact:
        text = text.replace(secret, "<proxy>")
    return text[:300]


def _run_one(entry: Entry, fetch_fn: FetchFn, bodies: Path, redact: Sequence[str]) -> Record:
    record: Record = {
        "name": entry.name,
        "antibot": entry.antibot,
        "backend": None,
        "status": None,
        "final_url": None,
        "error_type": None,
        "error": None,
    }
    started = time.monotonic()
    try:
        response = fetch_fn(entry.url)
    except FetchError as exc:
        error = _redacted(str(exc), redact)
        record.update(error_type=type(exc).__name__, error=error, status=exc.status)
        body = (exc.body_excerpt or "").encode()
    except Exception as exc:  # one URL's bug must not lose the other results
        record.update(error_type=type(exc).__name__, error=_redacted(str(exc), redact))
        body = b""
    else:
        record.update(backend=response.backend, status=response.status, final_url=response.url)
        body = response.body
    record["elapsed"] = round(time.monotonic() - started, 2)
    record["bytes"] = len(body)
    record["passed"] = passed(record["status"], record["error_type"], body, entry.expected_text)
    record["challenge"] = record["status"] is not None and is_challenge(record["status"], body)
    (bodies / f"{safe_name(entry.name)}.bin").write_bytes(body)
    return record


def run(
    entries: Sequence[Entry],
    fetch_fn: FetchFn,
    out_dir: Path,
    workers: int,
    redact: Sequence[str] = (),
) -> list[Record]:
    """Fetch every entry with ``fetch_fn`` and return one record each, in ``entries`` order.

    Each body (or a raised error's excerpt) is written to ``out_dir/bodies``. Any error,
    not only a ``FetchError``, is recorded as a fail. Each string in ``redact`` is replaced
    by ``<proxy>`` in the recorded error text.
    """
    bodies = out_dir / "bodies"
    bodies.mkdir(parents=True, exist_ok=True)

    def one(entry: Entry) -> Record:
        return _run_one(entry, fetch_fn, bodies, redact)

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one, entries))


def _load(run_dir: Path) -> tuple[str, str | None, dict[str, bool]]:
    data = json.loads((run_dir / "results.json").read_text())
    meta = data["meta"]
    passes = {r["name"]: r["passed"] for r in data["results"]}
    return meta["mode"], meta.get("list_sha256"), passes


def summarize(run_dirs: Sequence[Path]) -> dict[str, Any]:
    """Compare runs over the same list, site by site.

    Returns each run's score and the sites it gained or lost against the first run, how
    many sites passed in 0..n runs, and how many passed in more than half of the runs.
    """
    loaded = [_load(d) for d in run_dirs]
    if len({sha for _, sha, _ in loaded}) > 1:
        raise ValueError("runs must use the same list file")
    sites = set(loaded[0][2])
    if any(set(passes) != sites for _, _, passes in loaded):
        raise ValueError("runs must cover the same sites")
    base = loaded[0][2]
    runs = [
        {
            "run": str(d),
            "mode": mode,
            "score": sum(passes.values()),
            "gained": sorted(s for s in sites if passes[s] and not base[s]),
            "lost": sorted(s for s in sites if base[s] and not passes[s]),
        }
        for d, (mode, _, passes) in zip(run_dirs, loaded, strict=True)
    ]
    counts = Counter(sum(passes[s] for _, _, passes in loaded) for s in sites)
    return {
        "runs": runs,
        "sites_by_pass_count": {str(n): counts[n] for n in range(len(loaded) + 1)},
        "majority_passes": sum(c for n, c in counts.items() if n * 2 > len(loaded)),
    }


def _version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _meta(
    list_bytes: bytes, entries: int, mode: str, commit: str | None, seed: int
) -> dict[str, Any]:
    packages = ("polyfetch-scrape", "httpx", "curl-cffi", "patchright")
    return {
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "commit": commit,
        "versions": {p: _version(p) for p in packages} | {"python": platform.python_version()},
        "list_sha256": hashlib.sha256(list_bytes).hexdigest(),
        "entries": entries,
        "timeout": TIMEOUT,
        "max_attempts": MAX_ATTEMPTS,
        "workers": WORKERS,
        "seed": seed,
    }


app = typer.Typer(add_completion=False, help=__doc__)


@app.command("run")
def run_cmd(
    list_path: Annotated[Path, typer.Argument(help="The benchmark's TypeScript test list")],
    out_dir: Annotated[Path, typer.Argument(help="Output directory, outside the repo")],
    headed: Annotated[bool, typer.Option(help="Browser tier: launch Chromium headed")] = False,
    proxy_env: Annotated[
        str | None, typer.Option(help="Name of an env var holding the proxy URL (never logged)")
    ] = None,
    commit: Annotated[str | None, typer.Option(help="polyfetch commit to record")] = None,
    seed: Annotated[int | None, typer.Option(help="Seed for the shuffled URL order")] = None,
) -> None:
    """Fetch every URL once and write ``results.json`` plus the bodies to OUT_DIR."""
    proxy = os.environ.get(proxy_env) if proxy_env else None
    if proxy_env and not proxy:
        raise typer.BadParameter(f"{proxy_env} is unset or empty", param_hint="--proxy-env")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise typer.BadParameter(f"not empty, use a new directory: {out_dir}", param_hint="OUT_DIR")
    parts = urlsplit(proxy) if proxy else None
    redact = tuple(s for s in (proxy, parts.password, parts.hostname) if s) if parts else ()
    mode = ("headed" if headed else "headless") + ("+proxy" if proxy else "")
    render = RenderOptions(headless=False) if headed else None
    seed = random.randrange(2**32) if seed is None else seed  # noqa: S311 - order, not secrets
    list_bytes = list_path.read_bytes()
    entries = parse_list(list_bytes.decode("utf-8"))
    random.Random(seed).shuffle(entries)  # noqa: S311 - order, not secrets
    # Without a browser every browser-tier fetch fails, and the score looks merely low.
    launch_error = chromium_launch_error(headless=not headed)
    if launch_error is not None:
        reason = (str(launch_error).splitlines() or [type(launch_error).__name__])[0]
        typer.echo(
            "Chromium did not start, so the browser tier would fail every URL; "
            f"run `make doctor` (headed: under `xvfb-run -a`): {reason}",
            err=True,
        )
        raise typer.Exit(2)

    def fetch_fn(url: str) -> Response:
        return fetch(
            url,
            retry=RetryPolicy(max_attempts=MAX_ATTEMPTS),
            timeout=TIMEOUT,
            render=render,
            proxy=proxy,
        )

    meta = _meta(list_bytes, len(entries), mode, commit, seed)
    records = run(entries, fetch_fn, out_dir, WORKERS, redact)
    meta["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
    result = {"meta": meta, "results": records}
    (out_dir / "results.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    typer.echo(f"{mode}: {sum(r['passed'] for r in records)}/{len(records)} passed")


@app.command("summary")
def summary_cmd(
    run_dirs: Annotated[list[Path], typer.Argument(help="Run directories over the same list")],
) -> None:
    """Print each run's score, flips against the first run and the pass counts as JSON."""
    typer.echo(json.dumps(summarize(run_dirs), indent=1))


if __name__ == "__main__":
    app()
