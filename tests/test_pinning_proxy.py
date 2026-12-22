"""Unit tests for the SOCKS5 pinning proxy behind ``block_internal`` (#355). Loopback only."""

import socket
import struct
import threading
from collections.abc import Callable, Iterator

import pytest

from polyfetch_scrape import RenderOptions
from polyfetch_scrape._backends._pinning_proxy import PinningProxy
from tests.conftest import REAL_GETADDRINFO

_OK, _NOT_ALLOWED, _REFUSED, _CMD_UNSUPPORTED = 0x00, 0x02, 0x05, 0x07


@pytest.fixture(autouse=True)
def _real_loopback_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    # Everything here dials 127.0.0.1 literals; the suite's stub resolver would send
    # those to its fixed public address instead. Literals need no DNS, so this stays offline.
    monkeypatch.setattr(socket, "getaddrinfo", REAL_GETADDRINFO)


@pytest.fixture
def echo_server() -> Iterator[tuple[int, list[int]]]:
    """A loopback echo server; yields (port, accepted) where accepted counts connections."""
    srv = socket.create_server(("127.0.0.1", 0))
    accepted: list[int] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            accepted.append(1)
            with conn:
                data = conn.recv(1024)
                if data:
                    conn.sendall(data)

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1], accepted
    srv.close()


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _greet(sock: socket.socket, methods: bytes = b"\x00") -> bytes:
    sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
    return sock.recv(2)


def _connect(port: int, atyp: int, addr: bytes, dst_port: int, cmd: int = 1) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    assert _greet(sock) == b"\x05\x00"
    sock.sendall(b"\x05" + bytes([cmd, 0, atyp]) + addr + struct.pack("!H", dst_port))
    return sock


def _domain(name: str) -> bytes:
    raw = name.encode()
    return bytes([len(raw)]) + raw


def _reply_code(sock: socket.socket) -> int:
    reply = sock.recv(10)
    assert reply[:1] == b"\x05"
    return reply[1]


def _recording(answer: Callable[[str], str | None]) -> tuple[list[str], Callable[..., str | None]]:
    calls: list[str] = []

    def verdict(url: str, *, seed_is_internal: bool) -> str | None:
        assert seed_is_internal is False
        calls.append(url)
        return answer(url)

    return calls, verdict


def test_allowed_connect_relays_to_the_pinned_address(echo_server: tuple[int, list[int]]) -> None:
    port, _ = echo_server
    calls, verdict = _recording(lambda _url: "127.0.0.1")
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        # "rebind.invalid" never resolves: the relay can only work via the verdict's answer.
        with _connect(proxy_port, 3, _domain("rebind.invalid"), port) as sock:
            assert _reply_code(sock) == _OK
            sock.sendall(b"ping")
            assert sock.recv(4) == b"ping"
    assert calls == [f"http://rebind.invalid:{port}/"]  # resolved exactly once


def test_server_url_is_loopback_socks5() -> None:
    with PinningProxy(verdict=lambda _u, **_k: None) as server_url:
        assert server_url.startswith("socks5://127.0.0.1:")


def test_internal_verdict_is_refused_and_never_connects(echo_server: tuple[int, list[int]]) -> None:
    port, accepted = echo_server

    def deny(url: str, *, seed_is_internal: bool) -> str | None:
        raise ValueError("SSRF guard: blocked")

    with PinningProxy(verdict=deny) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain("internal.test"), port) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED
    assert accepted == []


@pytest.mark.parametrize(
    "error", [None, RuntimeError("boom")], ids=["nothing-to-pin", "verdict-error"]
)
def test_no_verified_address_fails_closed(error: Exception | None) -> None:
    def verdict(url: str, *, seed_is_internal: bool) -> str | None:
        if error is not None:
            raise error
        return None

    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain("x.test"), 80) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED


@pytest.mark.parametrize(
    ("atyp", "addr", "expected"),
    [
        (1, socket.inet_pton(socket.AF_INET, "203.0.113.7"), "http://203.0.113.7:81/"),
        (4, socket.inet_pton(socket.AF_INET6, "2001:db8::1"), "http://[2001:db8::1]:81/"),
    ],
    ids=["ipv4", "ipv6"],
)
def test_ip_literal_targets_go_through_the_verdict(atyp: int, addr: bytes, expected: str) -> None:
    calls, verdict = _recording(lambda _url: None)
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, atyp, addr, 81) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED
    assert calls == [expected]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("203.0.113.7", "http://203.0.113.7:81/"),
        ("2001:db8::1", "http://[2001:db8::1]:81/"),
        ("::ffff:7f00:1", "http://[::ffff:7f00:1]:81/"),
        ("foo_bar.test", "http://foo_bar.test:81/"),
    ],
    ids=["ipv4", "ipv6", "ipv4-mapped", "underscore"],
)
def test_domain_targets_as_chromium_sends_them_go_through_the_verdict(
    name: str, expected: str
) -> None:
    # Chromium always sends ATYP 3, with IP literals as text and IPv6 unbracketed.
    calls, verdict = _recording(lambda _url: None)
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain(name), 81) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED
    assert calls == [expected]


@pytest.mark.parametrize("name", ["127.0.0.1", "::1", "::ffff:7f00:1", "169.254.169.254"])
def test_internal_literals_are_refused_by_the_real_guard(
    name: str, echo_server: tuple[int, list[int]]
) -> None:
    echo_port, accepted = echo_server
    with PinningProxy() as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain(name), echo_port) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED
    assert accepted == []


@pytest.mark.parametrize(
    "name",
    ["a@b.test", "evil.test/x", "x y", "", "x.test\n", "1::1%x", "::zz", "a:b.test", "[::1]"],
    ids=repr,
)
def test_malformed_domain_is_refused_without_a_verdict(name: str) -> None:
    calls, verdict = _recording(lambda _url: "127.0.0.1")
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain(name), 80) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED
    assert calls == []


def test_connect_error_is_reported_as_refused() -> None:
    _calls, verdict = _recording(lambda _url: "127.0.0.1")
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain("down.test"), _closed_port()) as sock:
            assert _reply_code(sock) == _REFUSED


@pytest.mark.parametrize("cmd", [2, 3], ids=["bind", "udp-associate"])
def test_only_connect_is_supported(cmd: int) -> None:
    calls, verdict = _recording(lambda _url: "127.0.0.1")
    with PinningProxy(verdict=verdict) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with _connect(proxy_port, 3, _domain("x.test"), 80, cmd=cmd) as sock:
            assert _reply_code(sock) == _CMD_UNSUPPORTED
    assert calls == []


def test_auth_methods_other_than_none_are_rejected() -> None:
    with PinningProxy(verdict=lambda _u, **_k: "127.0.0.1") as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
            assert _greet(sock, methods=b"\x02") == b"\x05\xff"


def test_default_verdict_is_the_shared_ssrf_guard() -> None:
    """No injected verdict: the real ``resolve_pinned`` refuses a loopback literal."""
    with PinningProxy() as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
        addr = socket.inet_pton(socket.AF_INET, "127.0.0.1")
        with _connect(proxy_port, 1, addr, 80) as sock:
            assert _reply_code(sock) == _NOT_ALLOWED


def test_proxy_stops_listening_on_exit() -> None:
    with PinningProxy(verdict=lambda _u, **_k: None) as server_url:
        proxy_port = int(server_url.rsplit(":", 1)[1])
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", proxy_port), timeout=2).close()


@pytest.mark.parametrize(
    "arg",
    [
        "--proxy-server=http://p:3128",
        "--proxy-pac-url=http://p/x.pac",
        "--no-proxy-server",
        # Chromium accepts a single dash too (#452)
        "-proxy-server=http://p:3128",
        "-proxy-pac-url=http://p/x.pac",
        "-no-proxy-server",
        # leading whitespace is stripped before matching
        " --proxy-server=http://p:3128",
        "\t-proxy-server=http://p:3128",
    ],
)
def test_block_internal_refuses_a_user_proxy_flag(arg: str) -> None:
    with pytest.raises(ValueError, match="block_internal"):
        RenderOptions(block_internal=True, browser_args=(arg,))


@pytest.mark.parametrize(
    "arg",
    # no leading dash is not a switch; --proxy-bypass-list only shares a prefix
    ["proxy-server=http://p:3128", "--proxy-bypass-list=*", "-lang=de"],
)
def test_block_internal_allows_args_that_are_not_proxy_flags(arg: str) -> None:
    assert RenderOptions(block_internal=True, browser_args=(arg,)).browser_args == (arg,)


@pytest.mark.parametrize("dash", ["--", "-"])
def test_block_internal_refuses_a_user_webrtc_policy_flag(dash: str) -> None:
    """#443: block_internal sets its own WebRTC IP-handling policy; a second one in
    ``browser_args`` could weaken it, so it is refused like a proxy flag, in either
    spelling Chromium accepts (#452)."""
    with pytest.raises(ValueError, match="block_internal"):
        RenderOptions(
            block_internal=True,
            browser_args=(f"{dash}force-webrtc-ip-handling-policy=default",),
        )


def test_user_proxy_flag_is_fine_without_block_internal() -> None:
    opts = RenderOptions(browser_args=("--proxy-server=http://p:3128",))
    assert opts.browser_args == ("--proxy-server=http://p:3128",)
