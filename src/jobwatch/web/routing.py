"""HTTP plumbing types and the declarative router: Req, Resp, redirect, json_resp, safe_next, Router.

A route is (method, pattern, handler). `pattern` is an exact path (str) or a compiled regex (full match); regex groups are
passed to the handler as extra positional string arguments: `handler(req, *groups)`. Routes are tried in registration order and
the first match wins. A path that matches no route for the request's method is a 404 (there is no 405), exactly as before.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable, List, NamedTuple, Optional, Union


class Req:
    def __init__(self, method: str, path: str, query: dict, form: dict, headers):
        self.method, self.path, self.query, self.form, self.headers = method, path, query, form, headers
        self.raw_target = path

    def q(self, name: str, default: str = "") -> str:
        v = self.query.get(name)
        return v[0] if v else default

    def f(self, name: str, default: str = "") -> str:
        v = self.form.get(name)
        return v[0] if v else default

    def fl(self, name: str) -> list:
        return list(self.form.get(name) or [])

    def header(self, name: str, default: str = "") -> str:
        try:
            return self.headers.get(name) or default
        except AttributeError:
            return default


class Resp:
    """A response. `stream`, when set, is called with a write(bytes) callable after the headers are sent and the response has no
    Content-Length (the connection closes at the end); `close`, when set, always runs afterwards (even if sending failed)."""

    def __init__(self, status: int = 200, body=b"", ctype: str = "text/html; charset=utf-8", headers: Optional[dict] = None,
                 stream: Optional[Callable[[Callable[[bytes], None]], None]] = None, close: Optional[Callable[[], None]] = None):
        self.status = status
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.ctype, self.headers = ctype, headers or {}
        self.stream, self.close = stream, close


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def safe_next(to: str) -> str:
    """A local path to go back to, else "/". An address with a control character (TAB, line break) is refused too: a browser
    drops them, so "/<TAB>/example.com" would open the other site "//example.com"."""
    to = str(to or "/")
    if not to.startswith("/") or to.startswith("//") or "\\" in to or _CONTROL.search(to):
        return "/"
    return to


def redirect(to: str) -> Resp:
    return Resp(303, b"", headers={"Location": safe_next(to)})


def json_resp(obj: Any, status: int = 200) -> Resp:
    return Resp(status, json.dumps(obj), "application/json; charset=utf-8", {"Cache-Control": "no-store"})


def to_float(s: Any, default: float, lo: float, hi: float) -> float:
    try:
        v = float(str(s).strip())
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def split_list(s: Any) -> list:
    seen, out = set(), []
    for part in re.split(r"[,\n;]", str(s or "")):
        part = part.strip()
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return out


def clean_path(p: Any) -> str:
    return str(p or "").strip().strip('"').strip("'").strip()


Pattern_ = Union[str, "re.Pattern"]


class Route(NamedTuple):
    method: str
    pattern: Pattern_
    handler: Callable[..., Resp]


class Router:
    def __init__(self, routes: Iterable[Route] = ()):
        self._routes: List[Route] = []
        self.extend(routes)

    def add(self, method: str, pattern: Pattern_, handler: Callable[..., Resp]) -> None:
        self._routes.append(Route(method.upper(), pattern, handler))

    def get(self, pattern: Pattern_, handler: Callable[..., Resp]) -> None:
        self.add("GET", pattern, handler)

    def post(self, pattern: Pattern_, handler: Callable[..., Resp]) -> None:
        self.add("POST", pattern, handler)

    def extend(self, routes: Iterable[Route]) -> None:
        for r in routes:
            self.add(r.method, r.pattern, r.handler)

    def routes(self) -> List[Route]:
        return list(self._routes)

    def dispatch(self, req: Req) -> Optional[Resp]:
        """The matching handler's response, or None when no route matches this method and path."""
        for method, pattern, handler in self._routes:
            if method != req.method:
                continue
            if isinstance(pattern, str):
                if req.path == pattern:
                    return handler(req)
                continue
            m = pattern.fullmatch(req.path)
            if m:
                return handler(req, *m.groups())
        return None
