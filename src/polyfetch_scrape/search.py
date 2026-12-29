"""Web search through the optional ``ddgs`` metasearch package (the ``[search]`` extra).

The requests are ``ddgs``'s own: polyfetch's fallback chain, SSRF guard, throttle and
retry policy don't apply to them. Result URLs are external data and are never fetched
here.
"""

from dataclasses import dataclass

from polyfetch_scrape.errors import FetchError

# Not on PyPI: a bare `pip install polyfetch-scrape[search]` would ask the index for a
# name this project doesn't own, so the hint names the git source.
_INSTALL_HINT = (
    "search needs the optional 'search' extra (ddgs): "
    "uv add 'polyfetch-scrape[search] @ git+https://github.com/qte77/polyfetch-scrape'"
)


@dataclass(frozen=True)
class SearchResult:
    """One search hit. All three fields are text from a third-party engine."""

    title: str
    url: str
    snippet: str


def search(query: str, *, max_results: int = 10) -> list[SearchResult]:
    """Return up to ``max_results`` web results for ``query``.

    Raises ``ValueError`` for a blank query or ``max_results < 1``, and ``FetchError``
    when the extra is not installed or ``ddgs`` fails (it reports "no results" as a
    failure too). Results whose URL holds a non-printable character are dropped:
    ``ddgs`` percent-decodes URLs, so an encoded newline would arrive as a real one.
    """
    if not query.strip():
        raise ValueError("query must not be empty")
    if max_results < 1:
        raise ValueError(f"max_results must be at least 1, got {max_results}")
    try:
        from ddgs import DDGS  # pyright: ignore[reportUnknownVariableType] - self-typed lazy proxy
        from ddgs.exceptions import DDGSException
    except ImportError as exc:
        raise FetchError(_INSTALL_HINT) from exc
    try:
        rows = DDGS().text(query, max_results=max_results)
    except DDGSException as exc:
        raise FetchError(f"search failed: {exc}") from exc
    except Exception as exc:
        # ddgs builds its HTTP client outside its own error handling, so a bad
        # DDGS_PROXY or a broken dependency lands here; the message may echo proxy
        # credentials, so only the type is shown (the original is on __cause__).
        raise FetchError(
            f"search failed: {type(exc).__name__} (check DDGS_PROXY and the ddgs install)"
        ) from exc
    return [
        SearchResult(title=row["title"], url=row["href"], snippet=row["body"])
        for row in rows
        if row["href"].isprintable()
    ]
