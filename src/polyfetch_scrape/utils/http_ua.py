"""Browser-shape User-Agent string for the httpx tier.

Some endpoints treat ``python-httpx/...`` (the httpx default UA) as a bot
signature on first sight. Sending a current desktop-browser ``User-Agent``
blends the egress with regular visitor traffic and keeps the cheap
``httpx`` tier viable before the orchestrator falls through to
``curl_cffi`` (which solves a different problem — TLS fingerprint).

Refresh :data:`STABLE_USER_AGENT` quarterly from https://useragents.me/ — take
the top entry of the "Most common desktop user-agents" table. Background on
choosing UAs: https://hasdata.com/blog/user-agents-for-web-scraping

To confirm which UA actually leaves the wire, fetch a header-echo endpoint and
print the body: ``polyfetch fetch https://httpbin.org/user-agent --show-body``
(also ``https://postman-echo.com/headers`` for all headers, or
``https://ifconfig.me/ua`` for the bare UA).

Generalized port of ``qte77/scrape-stock-kpi/src/utils/http_ua.py``,
inlined here (no pydantic-settings dependency). The ``require_https``
guard from that module is intentionally not ported: this project's
``fetch()`` contract is "fetch a URL", not "fetch an https URL only".
"""

STABLE_USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)
