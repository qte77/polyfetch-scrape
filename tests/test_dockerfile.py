"""Static checks on the Dockerfile and .dockerignore (no network, no docker)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
# The uv image is pinned by exact version tag: the registry needs a token to resolve a
# digest read-only, so dependabot's docker ecosystem owns that pin.
_TAG_PINNED = re.compile(r"ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+")


def _stages() -> dict[str, list[str]]:
    stages: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in DOCKERFILE.splitlines():
        match = re.match(r"FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
        if match:
            current = stages.setdefault((match.group(2) or match.group(1)).lower(), [])
        if current is not None:
            current.append(line)
    return stages


def test_polyfetch_stage_exists() -> None:
    assert "polyfetch" in _stages()


def test_every_from_pinned_by_digest() -> None:
    froms = re.findall(r"^FROM\s+(\S+)", DOCKERFILE, re.MULTILINE | re.IGNORECASE)
    assert froms
    stage_names = set(_stages())
    for image in froms:
        if image.lower() in stage_names:
            continue
        assert "@sha256:" in image or _TAG_PINNED.fullmatch(image), image


def test_polyfetch_stage_ends_non_root() -> None:
    users = [line.split()[1] for line in _stages()["polyfetch"] if line.upper().startswith("USER ")]
    assert users
    assert users[-1] not in {"root", "0"}


def test_uv_sync_frozen() -> None:
    syncs = [line for line in DOCKERFILE.splitlines() if "uv sync" in line]
    assert syncs
    assert all("--frozen" in line for line in syncs)


def test_entrypoint_is_polyfetch() -> None:
    assert 'ENTRYPOINT ["polyfetch"]' in _stages()["polyfetch"]


def test_dockerignore_is_allowlist() -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "*"


def test_no_camoufox_in_polyfetch_stage() -> None:
    assert "camoufox" not in "\n".join(_stages()["polyfetch"]).lower()
