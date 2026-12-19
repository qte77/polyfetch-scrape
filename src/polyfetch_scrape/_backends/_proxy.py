"""One caller-supplied forward proxy for every tier (#228).

Only ``http://[user[:pass]@]host[:port]`` is accepted; HTTPS targets still tunnel end to
end through CONNECT. The URL is parsed once, and the credentials travel in their own
fields, so no backend ever gets a URL with userinfo and no error message echoes it.
"""

from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from polyfetch_scrape.errors import FetchError

_BAD_PROXY_MSG = "proxy must look like http://[user:password@]host[:port] ({reason})"


@dataclass(frozen=True)
class ProxyConfig:
    host: str
    port: int
    username: str | None = field(repr=False)
    password: str | None = field(repr=False)

    @property
    def server(self) -> str:
        """``http://host:port``, never with credentials; an IPv6 host is bracketed."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    @property
    def auth(self) -> tuple[str, str] | None:
        if self.username is None:
            return None
        return self.username, self.password or ""


def parse_proxy(url: str) -> ProxyConfig:
    """Parse a proxy URL; a bad one raises ``FetchError`` without the URL in the message."""
    try:
        parts = urlsplit(url)
    except ValueError:  # e.g. an unclosed IPv6 bracket
        raise FetchError(_BAD_PROXY_MSG.format(reason="unparseable")) from None
    if parts.scheme.lower() != "http":
        raise FetchError(_BAD_PROXY_MSG.format(reason="only http:// proxies are supported"))
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise FetchError(_BAD_PROXY_MSG.format(reason="no path, query or fragment"))
    try:
        port = 80 if parts.port is None else parts.port
    except ValueError:  # not a number, or out of range; its message would echo the URL part
        port = 0
    if not parts.hostname:
        raise FetchError(_BAD_PROXY_MSG.format(reason="missing host"))
    if not 0 < port < 65536:
        raise FetchError(_BAD_PROXY_MSG.format(reason="bad port"))
    username = None if parts.username is None else unquote(parts.username)
    password = None if parts.password is None else unquote(parts.password)
    if not username and not password:  # `http://@host`, `http://:@host`: no credentials
        username = password = None
    return ProxyConfig(parts.hostname, port, username, password)
