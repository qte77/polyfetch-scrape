"""Build the GitHub Pages site from ``docs/scraping-landscape.md``.

GitHub's Markdown API renders and sanitizes the document. Its ``markdown`` mode
is the one that renders like a repository file, with heading anchors; ``gfm``
mode renders like a comment and emits no heading ids.

Usage: ``GITHUB_TOKEN=... python3 scripts/build_site.py --out DIR``
"""

import argparse
import html
import http.client
import json
import os
import posixpath
import re
import shutil
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SOURCE = "docs/scraping-landscape.md"
REPO_URL = "https://github.com/qte77/polyfetch-scrape"
API_URL = "https://api.github.com/markdown"
PLACEHOLDER = "<!-- content -->"

_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
# A start tag; quoted attribute values may contain ">". Text and code never
# match, because the rendered HTML escapes their "<".
_TAG = re.compile(r'<[a-zA-Z][^<>"]*(?:"[^"]*"[^<>"]*)*>')
_LINK = re.compile(r'(?<=\s)(href|src)="([^"]*)"')
_ID_PREFIX = re.compile(r'(\s(?:id|name)="|\shref="#)user-content-')


def strip_frontmatter(text: str) -> str:
    """Drop a leading YAML frontmatter block."""
    return _FRONTMATTER.sub("", text, count=1)


def _github_url(attribute: str, url: str) -> str:
    """Resolve a link relative to the source document to its GitHub URL."""
    parts = urlsplit(url)
    if parts.scheme or parts.netloc or not parts.path:
        return url
    path = posixpath.normpath(posixpath.join(posixpath.dirname(SOURCE), parts.path)).lstrip("/")
    if path == ".." or path.startswith("../"):
        raise ValueError(f"link points outside the repository: {url}")
    # An image needs the file itself, not the HTML page that shows it.
    query = "raw=true" if attribute == "src" else parts.query
    return parts._replace(
        scheme="https",
        netloc="github.com",
        path=f"{urlsplit(REPO_URL).path}/blob/main/{path}",
        query=query,
    ).geturl()


def _rewrite_attribute(match: re.Match[str]) -> str:
    attribute, value = match.group(1), match.group(2)
    url = _github_url(attribute, html.unescape(value))
    return f'{attribute}="{html.escape(url)}"'


def rewrite_links(content: str) -> str:
    """Point relative links and images in rendered HTML at the repository."""
    return _TAG.sub(lambda tag: _LINK.sub(_rewrite_attribute, tag.group()), content)


def strip_id_prefix(content: str) -> str:
    """Drop GitHub's ``user-content-`` id prefix so ``#anchor`` links resolve."""
    return _TAG.sub(lambda tag: _ID_PREFIX.sub(r"\1", tag.group()), content)


def render_markdown(text: str, token: str) -> str:
    """Render Markdown to sanitized HTML with GitHub's Markdown API."""
    request = urllib.request.Request(
        API_URL,
        data=json.dumps({"text": text, "mode": "markdown"}).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "build-site",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310 - fixed https URL
        return response.read().decode("utf-8")


def main(argv: list[str] | None = None) -> None:
    """Write ``index.html`` and ``style.css`` into ``--out``."""
    parser = argparse.ArgumentParser(description="Build the GitHub Pages site.")
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    out: Path = parser.parse_args(argv).out

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("error: set GITHUB_TOKEN or GH_TOKEN to call GitHub's Markdown API")

    template = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise SystemExit(f"error: ui/index.html must contain {PLACEHOLDER} exactly once")

    markdown = strip_frontmatter((ROOT / SOURCE).read_text(encoding="utf-8"))
    try:
        rendered = render_markdown(markdown, token)
    except (OSError, http.client.HTTPException) as error:
        raise SystemExit(f"error: GitHub Markdown API request failed: {error}") from error
    if not rendered.strip():
        raise SystemExit("error: GitHub Markdown API returned an empty page")

    try:
        content = rewrite_links(strip_id_prefix(rendered))
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(template.replace(PLACEHOLDER, content), encoding="utf-8")
    shutil.copyfile(ROOT / "ui" / "style.css", out / "style.css")


if __name__ == "__main__":
    main()
