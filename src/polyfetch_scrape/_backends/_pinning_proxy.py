"""Local SOCKS5 proxy that pins every browser connection to a verified address (#355).

``RenderOptions(block_internal=True)`` points the browser context at one of these.
Chromium hands SOCKS5 the host name unresolved, so each CONNECT target is resolved
exactly once, here, by the same verdict the httpx/curl guard uses
(``utils._ssrf.resolve_pinned``), and the proxy connects to the address that verdict
returned. An internal answer, no answer, or a verdict error refuses the CONNECT.

Closed by this, because it sits under every TCP connection the context makes: DNS
rebinding (no second lookup) and redirect hops, both tested; workers, WebSockets,
preconnects and requests a user route handler continues, per Chromium's proxy docs
(``net/docs/proxy.md``), not tested here. Link-local targets reach the proxy too:
Patchright adds ``<-loopback>`` to the bypass list, which removes Chromium's implicit
loopback and link-local bypass rules (the 169.254.169.254 e2e test checks this).

SOCKS5 CONNECT carries no UDP, so the backend also launches Chromium with WebRTC kept
off UDP outside the proxy (#443; see ``_launch_kwargs`` in ``patchright_backend``).

Still open: the listener has no authentication, so any local process can use it while
it runs, but it only binds to loopback and only reaches addresses that pass the guard.
``browser_args`` is trusted, which is why ``RenderOptions`` refuses a user proxy flag
or WebRTC policy flag with ``block_internal``.
"""

import contextlib
import ipaddress
import re
import selectors
import socket
import socketserver
import struct
import threading
from collections.abc import Callable
from types import TracebackType
from typing import cast

Verdict = Callable[..., str | None]

_HANDSHAKE_TIMEOUT = 30.0
_CONNECT_TIMEOUT = 10.0
_CHUNK = 65536

_SUCCEEDED, _NOT_ALLOWED, _REFUSED, _CMD_UNSUPPORTED, _ATYP_UNSUPPORTED = 0, 2, 5, 7, 8

# A CONNECT name: host-name characters (underscore included, which real hosts use)
# plus ":" for an IPv6 literal. Nothing a URL parser treats as a delimiter.
_SOCKS_NAME_RE = re.compile(r"[A-Za-z0-9_.:-]{1,255}")


class _RefusedError(Exception):
    """A CONNECT that ends with SOCKS5 reply code ``code``."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _default_verdict(url: str, *, seed_is_internal: bool) -> str | None:
    # Lazy: _ssrf imports client, which imports _backends (see patchright_backend.py).
    from polyfetch_scrape.utils._ssrf import resolve_pinned

    return resolve_pinned(url, seed_is_internal=seed_is_internal)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("SOCKS5 client closed mid-handshake")
        data += chunk
    return data


def _reply(sock: socket.socket, code: int) -> None:
    sock.sendall(b"\x05" + bytes([code]) + b"\x00\x01" + bytes(4) + b"\x00\x00")


def _read_host(sock: socket.socket, atyp: int) -> str:
    """The CONNECT target host, bracketed when IPv6; ``_RefusedError`` for a bad one."""
    if atyp == 1:
        return socket.inet_ntop(socket.AF_INET, _recv_exact(sock, 4))
    if atyp == 4:
        return f"[{socket.inet_ntop(socket.AF_INET6, _recv_exact(sock, 16))}]"
    if atyp != 3:
        raise _RefusedError(_ATYP_UNSUPPORTED)
    raw = _recv_exact(sock, _recv_exact(sock, 1)[0])
    try:
        name = raw.decode("ascii")
    except UnicodeDecodeError:
        raise _RefusedError(_NOT_ALLOWED) from None
    # Chromium always sends ATYP 3: names, and IP literals as text (IPv6 unbracketed).
    # Only these characters reach the verdict URL, so it cannot parse differently.
    if not _SOCKS_NAME_RE.fullmatch(name):
        raise _RefusedError(_NOT_ALLOWED)
    if ":" not in name:
        return name
    try:
        ipaddress.IPv6Address(name)
    except ValueError:
        raise _RefusedError(_NOT_ALLOWED) from None
    return f"[{name}]"


def _pin(verdict: Verdict, host: str, port: int) -> str:
    """The verified address to connect to; ``_RefusedError`` when there is none."""
    try:
        pinned = verdict(f"http://{host}:{port}/", seed_is_internal=False)
    except Exception:  # an internal address (ValueError) or any verdict error: fail closed
        raise _RefusedError(_NOT_ALLOWED) from None
    if pinned is None:  # unresolvable or hostless: nothing verified, fail closed
        raise _RefusedError(_NOT_ALLOWED)
    return pinned


def _relay(a: socket.socket, b: socket.socket) -> None:
    """Copy bytes both ways until either side closes."""
    peer = {a: b, b: a}
    with selectors.DefaultSelector() as sel:
        sel.register(a, selectors.EVENT_READ)
        sel.register(b, selectors.EVENT_READ)
        while True:
            for key, _ in sel.select():
                src = cast(socket.socket, key.fileobj)
                data = src.recv(_CHUNK)
                if not data:
                    return
                peer[src].sendall(data)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, verdict: Verdict) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.verdict = verdict
        self.open_socks: set[socket.socket] = set()
        self.lock = threading.Lock()

    def track(self, sock: socket.socket, *, add: bool) -> None:
        with self.lock:
            if add:
                self.open_socks.add(sock)
            else:
                self.open_socks.discard(sock)

    def drop_all(self) -> None:
        """Shut down every open socket so the relay threads return."""
        with self.lock:
            socks = list(self.open_socks)
        for sock in socks:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = cast(_Server, self.server)
        client = cast(socket.socket, self.request)
        server.track(client, add=True)
        try:
            client.settimeout(_HANDSHAKE_TIMEOUT)
            upstream = self._handshake(client, server.verdict)
            if upstream is None:
                return
            server.track(upstream, add=True)
            try:
                client.settimeout(None)
                upstream.settimeout(None)
                _relay(client, upstream)
            finally:
                server.track(upstream, add=False)
                upstream.close()
        except OSError:
            pass  # a client or upstream that went away mid-stream
        finally:
            server.track(client, add=False)

    @staticmethod
    def _handshake(client: socket.socket, verdict: Verdict) -> socket.socket | None:
        """Negotiate no-auth and CONNECT; the connected upstream, or ``None`` if refused."""
        ver, n_methods = _recv_exact(client, 2)
        if ver != 5 or 0 not in _recv_exact(client, n_methods):
            client.sendall(b"\x05\xff")
            return None
        client.sendall(b"\x05\x00")
        ver, cmd, _rsv, atyp = _recv_exact(client, 4)
        try:
            if ver != 5 or cmd != 1:
                raise _RefusedError(_CMD_UNSUPPORTED)
            host = _read_host(client, atyp)
            (port,) = struct.unpack("!H", _recv_exact(client, 2))
            pinned = _pin(verdict, host, port)
            try:
                upstream = socket.create_connection((pinned, port), timeout=_CONNECT_TIMEOUT)
            except OSError:
                raise _RefusedError(_REFUSED) from None
        except _RefusedError as refused:
            _reply(client, refused.code)
            return None
        try:
            _reply(client, _SUCCEEDED)
        except OSError:
            upstream.close()  # the client went away before the relay started
            raise
        return upstream


class PinningProxy:
    """Context manager running the proxy on ``127.0.0.1`` with an ephemeral port.

    ``__enter__`` returns the ``socks5://127.0.0.1:<port>`` URL for
    ``new_context(proxy={"server": ...})``; ``__exit__`` stops listening and ends the
    open relays. ``verdict`` defaults to ``utils._ssrf.resolve_pinned``.
    """

    def __init__(self, verdict: Verdict | None = None) -> None:
        self._verdict = verdict if verdict is not None else _default_verdict
        self._server: _Server | None = None

    def __enter__(self) -> str:
        server = _Server(self._verdict)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server
        port: int = server.socket.getsockname()[1]
        return f"socks5://127.0.0.1:{port}"

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        server.drop_all()
