"""Opt-in robots.txt compliance helper, purely at the fetch layer (#147).

Given a URL and a user-agent, :func:`is_allowed` fetches and parses the origin's
``/robots.txt`` and reports whether that user-agent may fetch the URL. The allow/deny
matcher is this module's own implementation of RFC 9309 ("Robots Exclusion Protocol",
https://www.rfc-editor.org/rfc/rfc9309), not the stdlib :mod:`urllib.robotparser`: the
stdlib's answer depends on the Python version (on 3.12 it treats ``*`` and ``$`` as
literal text and returns the first matching rule, so it allows paths the RFC disallows;
3.13.15 and 3.14 get them right — #316). The matcher gives the same answer on every
supported Python:

- **Section 2.2.1 (user-agent line)**: the group is chosen by a case-insensitive match
  on the product token (``"BadBot/1.0"`` → ``badbot``); groups naming the same agent are
  combined; with no matching group the ``*`` group applies; with neither, everything is
  allowed. Records other than ``user-agent`` / ``allow`` / ``disallow`` (``Sitemap``,
  ``Crawl-delay``) are ignored.
- **Section 2.2.2 ("The 'Allow' and 'Disallow' Lines")**: the rule matching the most
  octets wins, and ``Allow`` wins a tie. The path matched is the URL's path plus its
  query. Both sides are percent-normalised before comparing: escapes of unreserved
  characters are decoded, other escapes upper-cased, non-ASCII characters encoded as
  UTF-8. Matching is case-sensitive otherwise. An empty rule matches nothing. "The /robots.txt
  URI is implicitly allowed" is checked before any fetch (:func:`is_allowed`
  short-circuits on the path).
- **Section 2.2.3 (special characters)**: ``*`` matches any run of characters, and a
  trailing ``$`` anchors the end of the path.
- **Section 2.3.1.3 ("Unavailable" Status, HTTP 4xx incl. 404)**: "the crawler MAY access
  any resources on the server" — :func:`is_allowed` returns ``True``.
- **Section 2.3.1.4 ("Unreachable" Status, HTTP 5xx, or a network/transport failure with
  no HTTP response at all)**: "the robots.txt file is undefined and the crawler MUST
  assume complete disallow" — :func:`is_allowed` returns ``False``. (The RFC also allows
  falling back to a stale cached copy after a long unreachable period; this module has no
  cache, so every call that hits this branch disallows.)

Scope: **opt-in and dual-use**, like the rest of ``utils/``. Neither
:func:`polyfetch_scrape.fetch` nor :func:`polyfetch_scrape.utils.discovery.discover`
calls this automatically — a caller that wants robots.txt enforcement calls
:func:`is_allowed` itself (#147, cross-linked with the structured-first tracker #153 and
discovery's own #135).

Security: reuses :mod:`polyfetch_scrape.utils.discovery`'s ``/robots.txt`` fetch
(``fetch_robots_txt_status``), which carries the same escalation-only SSRF guard
(:mod:`polyfetch_scrape.utils._ssrf`) as ``discover()`` — ``url`` itself (the seed) is
never blocked; only the derived ``/robots.txt`` fetch is checked, and only when the seed
is external. :func:`is_allowed` can therefore raise ``ValueError`` the same way
``discover()`` does, for the same reason.

Not reproduced: RFC 9309 doesn't define a status for an HTML soft-404 (a ``200`` SPA
shell where ``/robots.txt`` doesn't really exist) — that's this codebase's own
soft-404 guard, not an RFC status. It reports its real (non-5xx) status with no text,
so it falls through to the section 2.3.1.3 "allow" branch — the same outcome as if the
site genuinely had no robots.txt.
"""

import re
import string
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from polyfetch_scrape.utils._ssrf import is_seed_internal
from polyfetch_scrape.utils.discovery import fetch_robots_txt_status

_ROBOTS_TXT_PATH = "/robots.txt"
_UNREACHABLE_STATUS = 500  # RFC 9309 §2.3.1.4: 5xx (or no status at all) → disallow
_STAR_GROUP = "*"
_PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")  # RFC 3986 §2.3


_LINE_END = re.compile(r"\r\n|\r|\n")  # RFC 9309 §2.2: only CR, LF, CRLF end a line
_TOKEN = re.compile(r"[A-Za-z_-]+")  # RFC 9309 §2.2.1 product-token characters


@dataclass(frozen=True)
class _Rule:
    """One ``Allow`` / ``Disallow`` line: its decision, its length in octets, and its
    normalised path split on ``*`` (``anchored``: it ended in ``$``)."""

    allow: bool
    length: int
    parts: tuple[str, ...]
    anchored: bool

    def matches(self, path: str) -> bool:
        """Greedy leftmost wildcard match from the start of ``path``.

        Each segment is placed once with ``str.find``, never backtracking: robots.txt is untrusted,
        and a regex like ``/*a*a*a*ab`` took tens of seconds on a short path (#316
        review). Leftmost placement of each middle segment is always safe, since a later
        segment only gets more room."""
        first, *middle = self.parts
        if not path.startswith(first):
            return False
        if not middle:
            return not self.anchored or path == first
        *inner, last = middle
        pos = len(first)
        for part in inner:
            found = path.find(part, pos)
            if found < 0:
                return False
            pos = found + len(part)
        if self.anchored:
            return path.endswith(last) and len(path) - len(last) >= pos
        return path.find(last, pos) >= 0


def is_allowed(url: str, user_agent: str = "*") -> bool:
    """True if ``user_agent`` may fetch ``url`` per its origin's ``/robots.txt``.

    ``url`` is the seed — never blocked by the SSRF guard itself (see the module
    docstring); a literal internal IP or ``localhost`` is fine, for pointing this at a
    local dev server. ``url`` itself being ``/robots.txt`` is always allowed (RFC 9309
    §2.2.2, checked before any fetch). Otherwise: a 4xx (incl. 404) or absent robots.txt
    allows everything (§2.3.1.3); a 5xx, or no HTTP response at all, disallows everything
    (§2.3.1.4) — see the module docstring. Raises ``ValueError`` if the derived
    ``/robots.txt`` fetch resolves to, or redirects to, an internal address while the
    seed is external (SSRF guard — escalation-only, see ``utils/_ssrf.py``).
    """
    target = url if "://" in url else f"https://{url}"
    if urlsplit(target).path == _ROBOTS_TXT_PATH:
        return True  # RFC 9309 §2.2.2
    result = fetch_robots_txt_status(_origin(target), is_seed_internal(target))
    if result.text is None:
        return not _is_unreachable(result.status)
    groups = _parse_groups(result.text)
    token = _product_token(user_agent)
    rules = groups.get(token, groups.get(_STAR_GROUP, []))
    return _decide(rules, _match_path(target))


def _decide(rules: list[_Rule], path: str) -> bool:
    """RFC 9309 §2.2.2: the longest matching rule decides, ``Allow`` wins a tie, and no
    matching rule means allowed."""
    best: _Rule | None = None
    for rule in rules:
        if rule.matches(path) and (
            best is None or (rule.length, rule.allow) > (best.length, best.allow)
        ):
            best = rule
    return True if best is None else best.allow


def _parse_groups(text: str) -> dict[str, list[_Rule]]:
    """Map each lower-cased product token to its combined rules (RFC 9309 §2.1, §2.2.1).

    A run of ``user-agent`` lines opens a group; the first rule line after it closes the
    run, so the next ``user-agent`` line starts a new group. Rules before any
    ``user-agent`` line belong to no group and are dropped.
    """
    groups: dict[str, list[_Rule]] = {}
    agents: list[str] = []
    in_rules = False
    for key, value in _records(text):
        if key == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(_product_token(value))
            groups.setdefault(agents[-1], [])
        elif key in ("allow", "disallow") and agents:
            in_rules = True
            if value:
                rule = _compile_rule(allow=key == "allow", path=value)
                for agent in agents:
                    groups[agent].append(rule)
    return groups


def _records(text: str) -> list[tuple[str, str]]:
    """``(lower-cased key, value)`` per ``key: value`` line; a BOM, comments and lines
    without a colon are dropped. Only LF, CRLF and CR end a line (``str.splitlines``
    would also split on form feeds and other separators)."""
    records: list[tuple[str, str]] = []
    for line in _LINE_END.split(text.removeprefix("\ufeff")):
        key, sep, value = line.split("#", 1)[0].partition(":")
        if sep:
            records.append((key.strip().lower(), value.strip()))
    return records


def _compile_rule(*, allow: bool, path: str) -> _Rule:
    """Parse a rule path: ``*`` → any run of characters, a trailing ``$`` → end of path.
    The rule is matched from the start of the path (:meth:`_Rule.matches`)."""
    normalised = _normalise(path)
    anchored = normalised.endswith("$")
    parts = tuple(normalised.removesuffix("$").split("*"))
    return _Rule(allow, len(normalised), parts, anchored)


def _match_path(url: str) -> str:
    """The part of ``url`` that rules match against: path (``/`` if empty) plus query."""
    parts = urlsplit(url)
    path = parts.path or "/"
    return _normalise(f"{path}?{parts.query}" if parts.query else path)


def _normalise(value: str) -> str:
    """RFC 9309 §2.2.2 percent-encoding, applied to rules and URLs alike: an escape of an
    unreserved ASCII character is decoded (``%7E`` → ``~``), other escapes are upper-cased,
    and non-ASCII characters are percent-encoded as UTF-8. So ``/café``, ``/caf%c3%a9``
    and ``/caf%C3%A9`` compare equal, and an escaped ``%2A`` stays a literal, not a
    wildcard."""
    decoded = _PERCENT_ESCAPE.sub(_unescape_unreserved, value)
    return "".join(c if c.isascii() else quote(c) for c in decoded)


def _unescape_unreserved(match: re.Match[str]) -> str:
    char = chr(int(match.group(0)[1:], 16))
    return char if char in _UNRESERVED else match.group(0).upper()


def _product_token(user_agent: str) -> str:
    """Lower-cased product token, the leading ``[A-Za-z_-]+`` run (RFC 9309 §2.2.1):
    ``"BadBot/1.0"`` and ``"BadBot 1.0"`` → ``"badbot"``. A value with no token
    characters (the ``*`` group) is kept as it is."""
    value = user_agent.strip()
    token = _TOKEN.match(value)
    return (token.group(0) if token else value).lower()


def _is_unreachable(status: int | None) -> bool:
    """RFC 9309 §2.3.1.4: ``True`` for a 5xx response, or no response at all (``status`` is
    ``None`` — a transport/network failure). ``False`` (§2.3.1.3, any other failure incl.
    4xx/404) means the crawler MAY access everything.
    """
    return status is None or status >= _UNREACHABLE_STATUS


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
