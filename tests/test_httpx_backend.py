import socket
import ssl

import httpx
import pytest
import respx

from polyfetch_scrape._backends import FingerprintBlock, httpx_backend
from polyfetch_scrape._backends._proxy import parse_proxy
from polyfetch_scrape.errors import AuthRequired, FetchError, GoneError, LegalBlock
from polyfetch_scrape.retry import RETRY_AFTER_CAP_S, RetryPolicy
from polyfetch_scrape.utils.http_ua import STABLE_USER_AGENT
from tests._challenge_pages import MARKERS
from tests.conftest import REAL_GETADDRINFO


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("polyfetch_scrape._backends.httpx_backend.time.sleep", lambda _s: None)


@respx.mock
def test_httpx_backend_raises_fingerprintblock_on_403() -> None:
    # Arrange
    url = "https://example.com/blocked"
    respx.get(url).mock(return_value=httpx.Response(403))

    # Act / Assert
    with pytest.raises(FingerprintBlock):
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )


@respx.mock
def test_httpx_backend_fingerprintblock_carries_bounded_diagnostics() -> None:
    url = "https://example.com/blocked-diag"
    respx.get(url).mock(
        return_value=httpx.Response(
            403,
            headers={"content-type": "text/html", "set-cookie": "sid=abc123"},
            content=b"<html>blocked</html>",
        )
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    exc = excinfo.value
    assert exc.status == 403
    assert exc.headers is not None
    assert exc.headers.get("content-type") == "text/html"
    assert "set-cookie" not in {k.lower() for k in exc.headers}
    assert exc.body_excerpt == "<html>blocked</html>"


@respx.mock
def test_httpx_backend_tls_fingerprintblock_has_no_diagnostics() -> None:
    """A transport-level TLS error has no HTTP response to diagnose from."""
    url = "https://example.com/tls-diag"
    respx.get(url).mock(side_effect=httpx.ConnectError("[SSL: TLSV1_ALERT_INTERNAL_ERROR]"))

    with pytest.raises(FingerprintBlock) as excinfo:
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )

    assert excinfo.value.headers is None
    assert excinfo.value.body_excerpt is None


@respx.mock
@pytest.mark.parametrize(
    ("status", "exc_type"),
    [(401, AuthRequired), (404, GoneError), (451, LegalBlock)],
)
def test_httpx_backend_raises_terminal_status(status: int, exc_type: type[Exception]) -> None:
    # Arrange
    url = "https://example.com/terminal"
    route = respx.get(url).mock(return_value=httpx.Response(status))

    # Act / Assert: terminal status raises its typed error on the first attempt (no retry)
    with pytest.raises(exc_type):
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )
    assert route.call_count == 1


@respx.mock
@pytest.mark.parametrize("status", [400, 405, 999])
def test_httpx_backend_raises_on_non_success_status(status: int) -> None:
    """A final status outside 2xx/3xx is an error with diagnostics, not a Response (#254)."""
    url = "https://example.com/wall"
    route = respx.get(url).mock(
        return_value=httpx.Response(status, headers={"x-wall": "1"}, content=b"login wall")
    )

    with pytest.raises(FetchError) as info:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
        )

    assert type(info.value) is FetchError
    assert info.value.status == status
    assert info.value.body_excerpt == "login wall"
    assert info.value.headers is not None
    assert info.value.headers["x-wall"] == "1"
    assert route.call_count == 1  # terminal: not retried


@respx.mock
def test_httpx_backend_surfaces_permanent_redirect() -> None:
    url = "https://example.com/old"
    respx.get(url).mock(
        return_value=httpx.Response(301, headers={"location": "https://example.com/new"})
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
    )

    assert resp.status == 301
    assert resp.permanent_redirect_to == "https://example.com/new"


@respx.mock
def test_httpx_backend_ignores_temporary_redirect() -> None:
    url = "https://example.com/tmp"
    respx.get(url).mock(
        return_value=httpx.Response(302, headers={"location": "https://example.com/elsewhere"})
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
    )

    assert resp.status == 302
    assert resp.permanent_redirect_to is None
    assert resp.redirect_to == "https://example.com/elsewhere"  # any 3xx Location (#260)


@respx.mock
def test_httpx_backend_redirect_to_is_none_without_redirect() -> None:
    url = "https://example.com/ok"
    respx.get(url).mock(return_value=httpx.Response(200, content=b"<html/>"))

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
    )

    assert resp.redirect_to is None


@respx.mock
def test_httpx_backend_raises_fingerprintblock_on_tls_error() -> None:
    # Arrange: ConnectError carrying a TLS-flavoured message
    url = "https://example.com/tls"
    respx.get(url).mock(side_effect=httpx.ConnectError("[SSL: TLSV1_ALERT_INTERNAL_ERROR]"))

    # Act / Assert
    with pytest.raises(FingerprintBlock):
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=2),
        )


_CERT_VERIFY_MSG = (
    "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate"
    " (_ssl.c:1000)"
)


@respx.mock
def test_httpx_backend_cert_verify_failure_is_plain_fetcherror() -> None:
    """#393: a certificate the client rejects is the server's problem, not a fingerprint
    block; no other tier fixes it, so it must not escalate."""
    url = "https://example.com/self-signed"
    respx.get(url).mock(side_effect=httpx.ConnectError(_CERT_VERIFY_MSG))

    with pytest.raises(FetchError) as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
        )

    assert type(excinfo.value) is FetchError
    assert "CERTIFICATE_VERIFY_FAILED" in str(excinfo.value)


@respx.mock
def test_httpx_backend_cert_verify_failure_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """#393: a rejected certificate fails the same way every time, so stop at the first one."""
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/self-signed-retry"
    route = respx.get(url).mock(side_effect=httpx.ConnectError(_CERT_VERIFY_MSG))

    with pytest.raises(FetchError) as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
        )

    assert type(excinfo.value) is FetchError
    assert route.call_count == 1
    assert slept == []
    assert "certificate" in str(excinfo.value).lower()


def test_httpx_backend_cert_verify_failure_detected_from_chained_ssl_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#393: detection also works from the chained ``ssl`` exception, not only the text.

    Real httpx chains it the same way: httpx.ConnectError <- httpcore.ConnectError <-
    ssl.SSLCertVerificationError (checked on loopback, 2026-12-14). Patched at the transport,
    not via respx, because respx re-raises a side effect with its own error as the cause.
    """
    url = "https://example.com/expired"

    def raise_chained(_self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        try:
            raise ssl.SSLCertVerificationError(1, "certificate has expired")
        except ssl.SSLCertVerificationError as cause:
            raise httpx.ConnectError("TLS connect failed", request=request) from cause

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", raise_chained)

    with pytest.raises(FetchError) as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
        )

    assert type(excinfo.value) is FetchError


@respx.mock
def test_httpx_backend_wrong_version_number_ends_at_once_without_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#399: WRONG_VERSION_NUMBER means the far end isn't speaking TLS (plain HTTP on an
    https:// URL, a cleartext proxy). No fingerprint gets past that, so it is a plain
    FetchError at the first attempt, not a FingerprintBlock. Text as Python 3.11 and 3.14
    gave it on a loopback probe (2026-12-14)."""
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/cleartext"
    route = respx.get(url).mock(
        side_effect=httpx.ConnectError(
            "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1082)"
        )
    )

    with pytest.raises(FetchError, match="did not answer with TLS") as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
        )

    assert type(excinfo.value) is FetchError
    assert route.call_count == 1
    assert slept == []


@respx.mock
def test_httpx_backend_does_not_block_on_generic_connect_error() -> None:
    """A non-TLS transport error is a normal failure, not a fingerprint signal."""
    from polyfetch_scrape.errors import FetchError

    url = "https://example.com/conn"
    respx.get(url).mock(side_effect=httpx.ConnectError("Connection refused"))

    with pytest.raises(FetchError) as exc_info:
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )
    assert not isinstance(exc_info.value, FingerprintBlock)


@respx.mock
def test_httpx_backend_sets_default_user_agent_when_caller_omits() -> None:
    url = "https://example.com/ua-default"
    # Non-empty body: not the #237 soft-block case — this test is about the sent request.
    route = respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    sent = route.calls.last.request
    assert sent.headers["user-agent"] == STABLE_USER_AGENT


@respx.mock
def test_httpx_backend_preserves_caller_supplied_user_agent() -> None:
    url = "https://example.com/ua-supplied"
    route = respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url=url,
        headers={"User-Agent": "MyCustom/1.0"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    sent = route.calls.last.request
    assert sent.headers["user-agent"] == "MyCustom/1.0"


@respx.mock
def test_httpx_backend_preserves_caller_supplied_user_agent_case_insensitive() -> None:
    url = "https://example.com/ua-lowercase"
    route = respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url=url,
        headers={"user-agent": "lower/1.0"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    sent = route.calls.last.request
    assert sent.headers["user-agent"] == "lower/1.0"


@respx.mock
def test_httpx_backend_response_carries_default_user_agent() -> None:
    url = "https://example.com/ua-response-default"
    respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="GET",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.request_user_agent == STABLE_USER_AGENT


@respx.mock
def test_httpx_backend_response_carries_caller_supplied_user_agent() -> None:
    url = "https://example.com/ua-response-supplied"
    respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="GET",
        url=url,
        headers={"user-agent": "MyCustom/1.0"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.request_user_agent == "MyCustom/1.0"


@respx.mock
def test_httpx_backend_sets_default_accept_headers_when_caller_omits() -> None:
    url = "https://example.com/accept-default"
    route = respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    sent = route.calls.last.request
    assert sent.headers["accept"] == httpx_backend._DEFAULT_ACCEPT
    assert sent.headers["accept-language"] == httpx_backend._DEFAULT_ACCEPT_LANGUAGE


@respx.mock
def test_httpx_backend_preserves_caller_supplied_accept_headers() -> None:
    url = "https://example.com/accept-supplied"
    route = respx.get(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url=url,
        headers={"Accept": "application/json", "accept-language": "de-DE"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    sent = route.calls.last.request
    assert sent.headers["accept"] == "application/json"
    assert sent.headers["accept-language"] == "de-DE"


@respx.mock
def test_httpx_backend_honors_retry_after_on_503(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/throttled"
    respx.get(url).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "2"}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=2)
    )

    assert resp.status == 200
    assert slept == [2.0]


@respx.mock
def test_httpx_backend_caps_excessive_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/abusive"
    respx.get(url).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "99999"}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=2)
    )

    assert slept == [RETRY_AFTER_CAP_S]


@respx.mock
def test_httpx_backend_empty_2xx_html_body_raises_fingerprintblock_without_retry() -> None:
    url = "https://example.com/soft-block"
    route = respx.get(url).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/html"}, content=b"")
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3),
        )

    assert excinfo.value.status == 200
    assert route.call_count == 1  # deterministic soft block — no point retrying


@respx.mock
def test_httpx_backend_empty_2xx_missing_content_type_raises_fingerprintblock() -> None:
    url = "https://example.com/soft-block-no-ct"
    respx.get(url).mock(return_value=httpx.Response(200, content=b""))

    with pytest.raises(FingerprintBlock):
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
        )


@respx.mock
@pytest.mark.parametrize(
    ("method", "status", "content", "headers"),
    [
        ("GET", 204, b"", {}),
        ("GET", 200, b"", {"content-type": "application/json"}),
        ("GET", 200, b"non-empty", {"content-type": "text/html"}),
    ],
)
def test_httpx_backend_does_not_soft_block_exempt_cases(
    method: str, status: int, content: bytes, headers: dict[str, str]
) -> None:
    url = "https://example.com/soft-block-exempt"
    respx.request(method, url).mock(
        return_value=httpx.Response(status, headers=headers, content=content)
    )

    resp = httpx_backend.attempt(
        method=method,
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.status == status


@respx.mock
def test_httpx_backend_head_does_not_soft_block() -> None:
    url = "https://example.com/soft-block-head"
    respx.head(url).mock(return_value=httpx.Response(200, content=b""))

    resp = httpx_backend.attempt(
        method="HEAD",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert resp.status == 200


@respx.mock
def test_httpx_backend_forwards_json_body() -> None:
    import json as _json

    url = "https://example.com/api"
    route = respx.post(url).mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="POST",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        json={"limit": 20, "offset": 0},
    )

    assert resp.status == 200
    sent = route.calls.last.request
    assert _json.loads(sent.content) == {"limit": 20, "offset": 0}
    assert sent.headers["content-type"] == "application/json"


@respx.mock
def test_httpx_backend_pins_connect_to_the_verified_ip() -> None:
    """#240 scope (a): connect to the pinned IP, keep SNI + Host + Response.url on the
    original host (the sni_hostname extension + an explicit Host header)."""
    respx.get("https://93.184.216.34/x").mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip="93.184.216.34",
        pinned_host="public.test",
    )

    assert len(respx.calls) == 1
    sent = respx.calls.last.request
    assert sent.extensions.get("sni_hostname") == "public.test"
    assert sent.headers["host"] == "public.test"
    assert resp.url == "https://public.test/x"  # not the IP-rewritten connect URL


@respx.mock
def test_httpx_backend_pin_does_not_override_a_caller_supplied_host_header() -> None:
    respx.get("https://93.184.216.34/x").mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers={"Host": "caller-chosen.test"},
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip="93.184.216.34",
        pinned_host="public.test",
    )

    sent = respx.calls.last.request
    assert sent.headers["host"] == "caller-chosen.test"


@respx.mock
def test_httpx_backend_pin_disables_trust_env_so_a_proxy_cannot_intercept_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin that still honours http_proxy/https_proxy is no pin at all — the
    connection would go to the configured proxy instead of the verified address
    (#295 round 4). ``httpx.Client.__init__`` is wrapped, not replaced: the real
    constructor still runs, so respx's transport mocking is unaffected."""
    captured: dict[str, object] = {}
    real_init = httpx.Client.__init__

    def _capturing_init(self: httpx.Client, *args: object, **kwargs: object) -> None:
        captured.update(kwargs)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", _capturing_init)
    respx.get("https://93.184.216.34/x").mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip="93.184.216.34",
        pinned_host="public.test",
    )

    assert captured["trust_env"] is False


@respx.mock
def test_httpx_backend_unpinned_path_leaves_trust_env_at_its_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    real_init = httpx.Client.__init__

    def _capturing_init(self: httpx.Client, *args: object, **kwargs: object) -> None:
        captured.update(kwargs)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", _capturing_init)
    respx.get("https://example.com/x").mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="GET",
        url="https://example.com/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert "trust_env" not in captured


@respx.mock
def test_httpx_backend_unpinned_path_connects_to_the_original_host() -> None:
    """No pin → no behaviour change: the connect URL and respx route key off the hostname."""
    route = respx.get("https://public.test/x").mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
    )

    assert route.call_count == 1
    assert "sni_hostname" not in respx.calls.last.request.extensions
    assert resp.url == "https://public.test/x"


@respx.mock
def test_httpx_backend_pin_idna_encodes_a_unicode_pinned_host() -> None:
    # pinned_host arrives as the raw (possibly unicode) hostname from urlsplit; the
    # Host header and sni_hostname extension must use the ASCII form a real client
    # (and the origin server's SNI/cert check) would actually use on the wire.
    respx.get("https://93.184.216.34/x").mock(return_value=httpx.Response(200, content=b"ok"))
    unicode_host = "тест.test"
    ascii_host = unicode_host.encode("idna").decode("ascii")

    httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip="93.184.216.34",
        pinned_host=unicode_host,
    )

    sent = respx.calls.last.request
    assert sent.extensions.get("sni_hostname") == ascii_host
    assert sent.headers["host"] == ascii_host


@respx.mock
def test_httpx_backend_pin_brackets_an_ipv6_connect_address() -> None:
    ipv6 = "2606:2800:220:1:248:1893:25c8:1946"
    respx.get(f"https://[{ipv6}]/x").mock(return_value=httpx.Response(200, content=b"ok"))

    resp = httpx_backend.attempt(
        method="GET",
        url="https://public.test/x",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip=ipv6,
        pinned_host="public.test",
    )

    assert len(respx.calls) == 1
    assert resp.url == "https://public.test/x"  # not the IP-rewritten connect URL


def test_httpx_backend_pin_really_connects_to_the_pinned_address(
    monkeypatch: pytest.MonkeyPatch, loopback_server: int
) -> None:
    """Real proof, no mocks, no respx (#295 round 4): httpcore's sync transport calls
    ``socket.getaddrinfo`` even for an already-IP-literal connect host (via
    ``socket.create_connection``), so the suite's autouse DNS stub — which answers
    EVERY lookup with a fixed public address, see ``tests/conftest.py`` — would
    otherwise redirect this real connection away from the loopback server.
    Restoring the real resolver for just this test is what makes it a genuine proof
    rather than an artifact of that stub.

    ``pin-test-httpx.invalid`` is RFC 2606-reserved and never reaches any resolver
    here anyway: ``_pinned_connect`` rewrites the connect URL's host to the literal
    pinned IP before httpx ever sees the original hostname — exactly the mechanism
    this test proves works for real, against a real socket.
    """
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    host = "pin-test-httpx.invalid"

    resp = httpx_backend.attempt(
        method="GET",
        url=f"http://{host}:{loopback_server}/",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        pinned_ip="127.0.0.1",
        pinned_host=host,
    )

    assert resp.status == 200
    assert resp.body == b"ok-from-loopback"
    assert resp.url == f"http://{host}:{loopback_server}/"


@respx.mock
def test_httpx_backend_forwards_raw_content_body() -> None:
    url = "https://example.com/raw"
    route = respx.post(url).mock(return_value=httpx.Response(200, content=b"ok"))

    httpx_backend.attempt(
        method="POST",
        url=url,
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        content=b"raw-bytes",
    )

    assert route.calls.last.request.content == b"raw-bytes"


@respx.mock
@pytest.mark.parametrize("name", sorted(MARKERS))
def test_httpx_backend_challenge_page_raises_fingerprintblock_without_retry(name: str) -> None:
    status, body, headers = MARKERS[name]
    url = "https://example.com/challenge"
    route = respx.get(url).mock(
        return_value=httpx.Response(
            status, headers={"content-type": "text/html", **headers}, content=body
        )
    )

    with pytest.raises(FingerprintBlock) as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
        )

    assert excinfo.value.status == status
    assert "challenge page" in str(excinfo.value)
    assert route.call_count == 1
    assert excinfo.value.headers is not None
    if body:
        assert excinfo.value.body_excerpt is not None
        assert len(excinfo.value.body_excerpt) <= 2048


@respx.mock
def test_httpx_backend_challenge_page_over_32kib_is_returned() -> None:
    url = "https://example.com/big"
    body = MARKERS["imperva"][1] + b"<!-- " + b"x" * (32 * 1024) + b" -->"
    respx.get(url).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/html"}, content=body)
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=1)
    )

    assert resp.status == 200


# --------------------------------------------------------------------------- #
# 429 stays on this tier (#354 trigger b): retried like a 5xx, never escalated.
# --------------------------------------------------------------------------- #


@respx.mock
def test_httpx_backend_retries_429_on_same_tier() -> None:
    url = "https://example.com/rate-limited"
    route = respx.get(url).mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(200, content=b"ok"),
        ]
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
    )

    assert resp.status == 200
    assert resp.backend == "httpx"
    assert route.call_count == 3


@respx.mock
def test_httpx_backend_429_exhausted_raises_plain_fetcherror() -> None:
    url = "https://example.com/rate-limited-forever"
    route = respx.get(url).mock(return_value=httpx.Response(429))

    with pytest.raises(FetchError) as excinfo:
        httpx_backend.attempt(
            method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=3)
        )

    assert type(excinfo.value) is FetchError
    assert excinfo.value.status == 429
    assert route.call_count == 3


@respx.mock
def test_httpx_backend_honors_retry_after_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/rate-limited-after"
    respx.get(url).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "4"}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    resp = httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=2)
    )

    assert resp.status == 200
    assert slept == [4.0]


@respx.mock
def test_httpx_backend_caps_retry_after_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "polyfetch_scrape._backends.httpx_backend.time.sleep", lambda s: slept.append(s)
    )
    url = "https://example.com/rate-limited-abusive"
    respx.get(url).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "99999"}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    httpx_backend.attempt(
        method="GET", url=url, headers=None, timeout=5.0, policy=RetryPolicy(max_attempts=2)
    )

    assert slept == [RETRY_AFTER_CAP_S]


@respx.mock
def test_httpx_backend_429_not_retried_when_policy_excludes_it() -> None:
    url = "https://example.com/rate-limited-excluded"
    route = respx.get(url).mock(return_value=httpx.Response(429))

    with pytest.raises(FetchError) as excinfo:
        httpx_backend.attempt(
            method="GET",
            url=url,
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=3, retry_on_status=frozenset({503})),
        )

    assert type(excinfo.value) is FetchError
    assert route.call_count == 1


def test_httpx_backend_sends_the_request_through_the_proxy(
    monkeypatch: pytest.MonkeyPatch, forward_proxy: tuple[int, list[tuple[str, str | None]]]
) -> None:
    """Real loopback proxy, no mocks (#228). The autouse DNS stub also answers
    ``127.0.0.1``, so restore the real resolver to reach the proxy at all."""
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    port, seen = forward_proxy

    resp = httpx_backend.attempt(
        method="GET",
        url="http://target.invalid/page",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        proxy=parse_proxy(f"http://us%40er:p%3Ass@127.0.0.1:{port}"),
    )

    assert resp.body == b"ok-from-proxy"
    assert seen == [("GET http://target.invalid/page HTTP/1.1", "Basic dXNAZXI6cDpzcw==")]


def test_httpx_backend_tunnels_an_https_target_through_the_proxy_not_https_proxy_env(
    monkeypatch: pytest.MonkeyPatch, forward_proxy: tuple[int, list[tuple[str, str | None]]]
) -> None:
    """An https target goes through the caller's proxy as a CONNECT, credentials
    included; an ``HTTPS_PROXY`` pointing elsewhere is ignored (#228 follow-up). The
    fake proxy refuses the tunnel, so the fetch fails after the CONNECT is seen."""
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")
    port, seen = forward_proxy

    with pytest.raises(FetchError):
        httpx_backend.attempt(
            method="GET",
            url="https://target.invalid/page",
            headers=None,
            timeout=5.0,
            policy=RetryPolicy(max_attempts=1),
            proxy=parse_proxy(f"http://us%40er:p%3Ass@127.0.0.1:{port}"),
        )

    assert seen == [("CONNECT target.invalid:443 HTTP/1.1", "Basic dXNAZXI6cDpzcw==")]


def test_httpx_backend_proxy_without_credentials_sends_no_proxy_auth(
    monkeypatch: pytest.MonkeyPatch, forward_proxy: tuple[int, list[tuple[str, str | None]]]
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)
    monkeypatch.setenv("NO_PROXY", "*")
    port, seen = forward_proxy

    httpx_backend.attempt(
        method="GET",
        url="http://target.invalid/page",
        headers=None,
        timeout=5.0,
        policy=RetryPolicy(max_attempts=1),
        proxy=parse_proxy(f"http://127.0.0.1:{port}"),
    )

    assert seen == [("GET http://target.invalid/page HTTP/1.1", None)]  # NO_PROXY ignored
