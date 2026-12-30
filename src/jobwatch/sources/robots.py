"""robots.txt as RFC 9309 reads it, for every page and list jobwatch reads from a site that publishes one.

The group for jobwatch's product token (case-insensitive, any version) is used, else every `*` group merged; the longest matching
Allow/Disallow pattern wins and Allow wins a tie; `*` matches any run of characters and a final `$` the end of the path; paths
and patterns are compared percent-encoding normalised. Answers: 2xx is parsed, other 4xx allows everything, while 401, 403, 429,
5xx and no answer at all keep jobwatch away (the last three only for RETRY_S). One read per scheme://host, kept TTL_S.
"""
from __future__ import annotations

import re
import threading
import time
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import urlsplit

from jobwatch import net
from jobwatch.sources._common import SourceError

AGENTS = ("jobwatch-personal", "jobwatch")      # the product tokens of net.UA, most specific first
TTL_S = 12 * 3600
RETRY_S = 600.0
MAX_BYTES = 500 * 1024
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_HEX = frozenset("0123456789abcdefABCDEF")

Rule = Tuple[bool, str]          # (allow, normalised pattern)

_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Union[bool, List[Rule]]]] = {}


def _norm(path: str) -> str:
    """Percent-encoding normalised: non-ASCII and unsafe octets encoded, encoded unreserved characters decoded, hex in
    capitals."""
    out, i, s = [], 0, str(path or "")
    while i < len(s):
        ch = s[i]
        if ch == "%" and i + 2 < len(s) and s[i + 1] in _HEX and s[i + 2] in _HEX:
            octet = chr(int(s[i + 1:i + 3], 16))
            out.append(octet if octet in _UNRESERVED else "%" + s[i + 1:i + 3].upper())
            i += 3
            continue
        if ord(ch) < 0x80 and ch > " " and ch != "\x7f":
            out.append(ch)
        else:
            out.append("".join("%%%02X" % b for b in ch.encode("utf-8")))
        i += 1
    return "".join(out)


def _token(value: str) -> str:
    m = re.match(r"[A-Za-z_-]+", value.strip())
    return m.group(0).lower() if m else ""


def parse(text: str, agents: Sequence[str] = AGENTS) -> List[Rule]:
    """Pure: the rules of `text` that apply to `agents` (the most specific product token that has a group, else `*`)."""
    groups: List[Tuple[List[str], List[Rule]]] = []
    current: Optional[Tuple[List[str], List[Rule]]] = None
    in_rules = False
    for raw in str(text or "")[:MAX_BYTES].splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = re.sub(r"[\s_-]", "", key).lower(), value.strip()
        if key == "useragent":
            if current is None or in_rules:
                current, in_rules = ([], []), False
                groups.append(current)
            current[0].append(value)
        elif key in ("allow", "disallow") and current is not None:
            in_rules = True
            if value:
                current[1].append((key == "allow", _norm(value)))
    for agent in agents:
        mine = [g for g in groups if any(_token(n) == agent for n in g[0])]
        if mine:
            return [r for g in mine for r in g[1]]
    return [r for g in groups if any(n.strip() == "*" for n in g[0]) for r in g[1]]


@lru_cache(maxsize=2048)
def _regex(pattern: str):
    end = pattern.endswith("$")
    body = pattern[:-1] if end else pattern
    return re.compile("".join(".*" if c == "*" else re.escape(c) for c in body) + (r"\Z" if end else ""), re.S)


def allowed(rules: Sequence[Rule], path: str) -> bool:
    """Pure: may `path` (path and query of a URL) be read under `rules`? No matching rule allows it."""
    path = _norm(path or "/")
    if path == "/robots.txt":
        return True
    best, allow = -1, True
    for is_allow, pattern in rules:
        if len(pattern) >= best and _regex(pattern).match(path):
            if len(pattern) > best or is_allow:
                best, allow = len(pattern), is_allow
    return allow


def _target(url: str) -> Tuple[str, str]:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower(), (p.path or "/") + ("?" + p.query if p.query else "")


def _read(origin: str, t: float) -> Tuple[float, Union[bool, List[Rule]]]:
    try:
        return t + TTL_S, parse(net.http_get(origin + "/robots.txt", timeout=10, retries=0))
    except net.HttpError as e:
        if e.status in (401, 403):
            return t + TTL_S, False
        if e.status == 429 or e.status >= 500:
            return t + RETRY_S, False
        return t + TTL_S, True
    except Exception:
        return t + RETRY_S, False


def can_fetch(url: str, now: Optional[float] = None) -> bool:
    """True when the robots.txt of `url`'s host lets jobwatch read `url` (one read per host, cached)."""
    origin, path = _target(url)
    t = time.time() if now is None else now
    with _lock:
        hit = _cache.get(origin)
    if hit is None or hit[0] <= t:
        hit = _read(origin, t)
        with _lock:
            _cache[origin] = hit
    rule = hit[1]
    return rule if isinstance(rule, bool) else allowed(rule, path)


def require(url: str) -> None:
    """Raise SourceError when robots.txt keeps jobwatch away from `url`: the reader then reads nothing there."""
    if not can_fetch(url):
        p = urlsplit(url)
        raise SourceError(f"{p.hostname}: robots.txt asks jobwatch not to read {p.path or '/'}")


def clear() -> None:
    with _lock:
        _cache.clear()
