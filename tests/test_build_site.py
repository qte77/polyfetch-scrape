"""Unit tests for scripts/build_site.py, the GitHub Pages builder (no network)."""

import importlib.util
import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
BLOB = "https://github.com/qte77/polyfetch-scrape/blob/main/"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_site", ROOT / "scripts" / "build_site.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_site = _load()


def test_strip_frontmatter_removes_only_the_leading_block() -> None:
    text = "---\ndescription: d\n---\n\n# Title\n\n---\n\nbody\n"
    assert build_site.strip_frontmatter(text) == "\n# Title\n\n---\n\nbody\n"


def test_strip_frontmatter_without_frontmatter_is_unchanged() -> None:
    assert build_site.strip_frontmatter("# Title\n\n---\n") == "# Title\n\n---\n"


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("api-reference.md", BLOB + "docs/api-reference.md"),
        ("../USING.md#errors--exit-codes", BLOB + "USING.md#errors--exit-codes"),
        ("./glossary.md", BLOB + "docs/glossary.md"),
        ("/README.md", BLOB + "README.md"),
        ("a.md?x=1&amp;y=2", BLOB + "docs/a.md?x=1&amp;y=2"),
    ],
)
def test_relative_links_become_github_urls(href: str, expected: str) -> None:
    html = build_site.rewrite_links(f'<p><a href="{href}">t</a></p>')
    assert html == f'<p><a href="{expected}">t</a></p>'


@pytest.mark.parametrize(
    "href",
    ["https://example.com/a", "http://example.com", "//example.com/a", "mailto:a@b.c", "#frag"],
)
def test_absolute_mailto_and_fragment_links_are_untouched(href: str) -> None:
    html = f'<a href="{href}">t</a>'
    assert build_site.rewrite_links(html) == html


def test_relative_image_points_at_the_raw_file() -> None:
    html = build_site.rewrite_links('<img src="../assets/usage.gif" alt="a > b">')
    assert html == f'<img src="{BLOB}assets/usage.gif?raw=true" alt="a > b">'


def test_link_text_in_code_is_not_rewritten() -> None:
    html = '<pre><code>&lt;a href="x.md"&gt; href="y.md"</code></pre>'
    assert build_site.rewrite_links(html) == html


def test_link_leaving_the_repository_is_an_error() -> None:
    with pytest.raises(ValueError, match="outside the repository"):
        build_site.rewrite_links('<a href="../../x.md">t</a>')


def test_user_content_prefix_is_dropped_from_ids_names_and_fragments() -> None:
    html = (
        '<a id="user-content-a" href="#a"></a><a name="user-content-b"></a>'
        '<a href="#user-content-c">c</a>'
    )
    assert build_site.strip_id_prefix(html) == (
        '<a id="a" href="#a"></a><a name="b"></a><a href="#c">c</a>'
    )


def test_user_content_in_text_is_kept() -> None:
    html = '<code>&lt;h1 id="user-content-zz"&gt;</code>'
    assert build_site.strip_id_prefix(html) == html


def _fake_urlopen(sent: list[urllib.request.Request], reply: str):
    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        sent.append(request)
        return io.BytesIO(reply.encode())

    return urlopen


def test_main_builds_the_site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[urllib.request.Request] = []
    reply = '<h1 id="user-content-t">T</h1><a href="../USING.md">u</a>'
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen(sent, reply))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    build_site.main(["--out", str(tmp_path / "site")])

    page = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert f'<h1 id="t">T</h1><a href="{BLOB}USING.md">u</a>' in page
    assert build_site.PLACEHOLDER not in page
    assert (tmp_path / "site" / "style.css").is_file()
    [request] = sent
    assert request.full_url == "https://api.github.com/markdown"
    assert request.get_header("Authorization") == "Bearer test-token"
    assert isinstance(request.data, bytes)
    payload = json.loads(request.data)
    assert payload["mode"] == "markdown"
    assert not payload["text"].startswith("---")


def test_main_without_token_exits_with_a_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="GITHUB_TOKEN"):
        build_site.main(["--out", str(tmp_path)])


def test_main_exits_when_the_api_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="Markdown API"):
        build_site.main(["--out", str(tmp_path / "site")])
    assert not (tmp_path / "site").exists()


def test_main_exits_with_a_message_on_a_link_leaving_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply = '<a href="../../elsewhere.md">x</a>'
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen([], reply))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    with pytest.raises(SystemExit, match=r"^error: .*outside the repository"):
        build_site.main(["--out", str(tmp_path / "site")])
    assert not (tmp_path / "site").exists()
