import json
import sys
from unittest.mock import MagicMock, create_autospec

import pytest
from ddgs.ddgs import DDGS
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
from typer.testing import CliRunner

from polyfetch_scrape import FetchError, SearchResult, search
from polyfetch_scrape.cli import app

runner = CliRunner()

_RAW = [
    {"title": "First", "href": "https://example.com/a", "body": "one"},
    {"title": "Second", "href": "https://example.com/b", "body": "two"},
]


@pytest.fixture
def ddgs_cls(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    cls = create_autospec(DDGS)
    cls.return_value.text.return_value = [dict(r) for r in _RAW]
    monkeypatch.setattr("ddgs.DDGS", cls)
    return cls


def test_search_maps_ddgs_keys_to_results(ddgs_cls: MagicMock) -> None:
    assert search("python") == [
        SearchResult(title="First", url="https://example.com/a", snippet="one"),
        SearchResult(title="Second", url="https://example.com/b", snippet="two"),
    ]


def test_search_passes_query_and_max_results(ddgs_cls: MagicMock) -> None:
    search("python", max_results=3)

    ddgs_cls.return_value.text.assert_called_once_with("python", max_results=3)


def test_search_defaults_to_ten_results(ddgs_cls: MagicMock) -> None:
    search("python")

    ddgs_cls.return_value.text.assert_called_once_with("python", max_results=10)


@pytest.mark.parametrize(("query", "max_results"), [("", 10), ("  \t", 10), ("python", 0)])
def test_search_rejects_bad_input(ddgs_cls: MagicMock, query: str, max_results: int) -> None:
    with pytest.raises(ValueError, match=r"query|max_results"):
        search(query, max_results=max_results)

    ddgs_cls.assert_not_called()


@pytest.mark.parametrize("error", [DDGSException, RatelimitException, TimeoutException])
def test_search_maps_ddgs_errors_to_fetch_error(
    ddgs_cls: MagicMock, error: type[DDGSException]
) -> None:
    ddgs_cls.return_value.text.side_effect = error("boom")

    with pytest.raises(FetchError, match="boom") as info:
        search("python")

    assert isinstance(info.value.__cause__, error)


def test_search_maps_other_ddgs_failures_without_echoing_them(ddgs_cls: MagicMock) -> None:
    # e.g. a malformed DDGS_PROXY: ddgs builds its HTTP client outside its own error
    # handling, and the message can carry the proxy credentials.
    ddgs_cls.return_value.text.side_effect = RuntimeError("bad proxy http://user:secret@host")

    with pytest.raises(FetchError, match="RuntimeError") as info:
        search("python")

    assert "secret" not in str(info.value)
    assert isinstance(info.value.__cause__, RuntimeError)


@pytest.mark.parametrize("href", ["https://example.com/a\nhttps://evil.test/", "https://x/\x1b[2J"])
def test_search_drops_results_whose_url_has_control_characters(
    ddgs_cls: MagicMock, href: str
) -> None:
    # ddgs percent-decodes result URLs, so %0A arrives as a real newline that would add a
    # line to a `jq -r '.[].url' > urls.txt` list.
    ddgs_cls.return_value.text.return_value = [{"title": "T", "href": href, "body": "b"}, _RAW[1]]

    assert [r.url for r in search("python")] == ["https://example.com/b"]


def test_search_without_the_extra_names_the_install_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "ddgs", None)

    with pytest.raises(FetchError) as info:
        search("python")

    # Not on PyPI, so the command must name the git source, never a bare index install.
    assert (
        "uv add 'polyfetch-scrape[search] @ git+https://github.com/qte77/polyfetch-scrape'"
        in str(info.value)
    )


def test_cli_search_json_is_a_list_of_objects(ddgs_cls: MagicMock) -> None:
    result = runner.invoke(app, ["search", "python", "--max", "2", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == [
        {"title": "First", "url": "https://example.com/a", "snippet": "one"},
        {"title": "Second", "url": "https://example.com/b", "snippet": "two"},
    ]
    ddgs_cls.return_value.text.assert_called_once_with("python", max_results=2)


def test_cli_search_text_lists_title_url_and_snippet(ddgs_cls: MagicMock) -> None:
    result = runner.invoke(app, ["search", "python"])

    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "First",
        "  https://example.com/a",
        "  one",
        "Second",
        "  https://example.com/b",
        "  two",
    ]


def test_cli_search_failure_exits_one_with_the_error_on_stderr(ddgs_cls: MagicMock) -> None:
    ddgs_cls.return_value.text.side_effect = DDGSException("No results found.")

    result = runner.invoke(app, ["search", "python"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "FetchError" in result.stderr
    assert "No results found." in result.stderr


def test_cli_search_rejects_an_empty_query(ddgs_cls: MagicMock) -> None:
    result = runner.invoke(app, ["search", " "])

    assert result.exit_code == 2
    ddgs_cls.assert_not_called()


@pytest.mark.e2e
def test_search_live_query_returns_results() -> None:
    try:
        results = search("python packaging", max_results=3)
    except FetchError as exc:
        # Engines rate-limit shared CI runner IPs; that says nothing about polyfetch.
        if isinstance(exc.__cause__, RatelimitException | TimeoutException):
            pytest.skip(f"engine unavailable: {exc}")
        raise

    assert results
    assert all(r.url.startswith("http") for r in results)
