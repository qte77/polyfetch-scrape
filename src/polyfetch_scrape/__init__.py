import logging

from polyfetch_scrape.client import (
    AuthRequired,
    BrowserCrashed,
    FetchError,
    GoneError,
    LegalBlock,
    RenderAction,
    RenderOptions,
    Screenshot,
    fetch,
)
from polyfetch_scrape.render_session import render_session
from polyfetch_scrape.response import Response
from polyfetch_scrape.retry import RetryPolicy, should_retry
from polyfetch_scrape.search import SearchResult, search
from polyfetch_scrape.throttle import Throttle

# Library-logging convention: silent unless the application configures handlers.
logging.getLogger("polyfetch_scrape").addHandler(logging.NullHandler())

__all__ = [
    "AuthRequired",
    "BrowserCrashed",
    "FetchError",
    "GoneError",
    "LegalBlock",
    "RenderAction",
    "RenderOptions",
    "Response",
    "RetryPolicy",
    "Screenshot",
    "SearchResult",
    "Throttle",
    "fetch",
    "render_session",
    "search",
    "should_retry",
]
