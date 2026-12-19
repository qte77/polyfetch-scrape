"""parse_proxy / ProxyConfig: one http:// proxy, credentials kept out of URLs (#228)."""

import pytest

from polyfetch_scrape._backends._proxy import ProxyConfig, parse_proxy
from polyfetch_scrape.errors import FetchError


def test_parse_proxy_without_credentials() -> None:
    cfg = parse_proxy("http://proxy.example:3128")

    assert cfg == ProxyConfig(host="proxy.example", port=3128, username=None, password=None)
    assert cfg.server == "http://proxy.example:3128"
    assert cfg.auth is None


def test_parse_proxy_defaults_to_port_80() -> None:
    assert parse_proxy("http://proxy.example").port == 80


def test_parse_proxy_accepts_a_trailing_slash() -> None:
    assert parse_proxy("http://proxy.example:8080/").server == "http://proxy.example:8080"


def test_parse_proxy_splits_out_percent_decoded_credentials() -> None:
    cfg = parse_proxy("http://us%40er:p%3Ass@proxy.example:8080")

    assert cfg.username == "us@er"
    assert cfg.password == "p:ss"  # noqa: S105 — test value, not a secret
    assert cfg.auth == ("us@er", "p:ss")
    assert cfg.server == "http://proxy.example:8080"  # no userinfo in the server URL


def test_parse_proxy_username_without_password() -> None:
    assert parse_proxy("http://user@proxy.example:8080").auth == ("user", "")


def test_parse_proxy_brackets_an_ipv6_host() -> None:
    cfg = parse_proxy("http://[2001:db8::1]:8080")

    assert cfg.host == "2001:db8::1"
    assert cfg.server == "http://[2001:db8::1]:8080"


@pytest.mark.parametrize(
    "url",
    [
        "https://proxy.example:443",
        "socks5://proxy.example:1080",
        "proxy.example:8080",
        "http://",
        "http://:8080",
        "http://proxy.example:8080/path",
        "http://proxy.example:8080?q=1",
        "http://proxy.example:8080#frag",
        "http://proxy.example:notaport",
        "http://proxy.example:0",
        "http://[::1",
        "",
    ],
)
def test_parse_proxy_rejects(url: str) -> None:
    with pytest.raises(FetchError, match="proxy"):
        parse_proxy(url)


def test_parse_proxy_error_never_echoes_the_url() -> None:
    with pytest.raises(FetchError) as excinfo:
        parse_proxy("socks5://alice:s3cret@proxy.example:1080")

    assert "s3cret" not in str(excinfo.value)
    assert "alice" not in str(excinfo.value)


def test_parse_proxy_bad_port_error_never_echoes_the_password() -> None:
    with pytest.raises(FetchError) as excinfo:
        parse_proxy("http://user:s3cret@proxy.example:99999")

    assert "s3cret" not in str(excinfo.value)


def test_proxy_config_repr_hides_the_credentials() -> None:
    cfg = parse_proxy("http://alice:s3cret@proxy.example:8080")

    assert "s3cret" not in repr(cfg)
    assert "alice" not in repr(cfg)
    assert "proxy.example" in repr(cfg)


@pytest.mark.parametrize("url", ["http://@proxy.example:8080", "http://:@proxy.example:8080"])
def test_parse_proxy_empty_userinfo_means_no_auth(url: str) -> None:
    assert parse_proxy(url).auth is None
