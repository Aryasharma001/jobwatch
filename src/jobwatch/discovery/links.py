"""Search-engine link-outs the user opens in their own browser. Nothing here fetches anything: engines forbid automated
access to their result pages, so the time filter is delegated to each engine's own URL parameter."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

from jobwatch.discovery.query import WINDOWS, build_queries
from jobwatch.sources._common import off_limits_site

ENGINES: Dict[str, str] = {"google": "Google", "duckduckgo": "DuckDuckGo", "bing": "Bing", "brave": "Brave"}

_BASE: Dict[str, Tuple[str, Dict[str, str]]] = {
    "google": ("https://www.google.com/search", {}),
    "duckduckgo": ("https://duckduckgo.com/", {}),
    "bing": ("https://www.bing.com/search", {}),
    "brave": ("https://search.brave.com/search", {"source": "web"}),
}

# Per-engine date filter: window bucket -> (parameter, value). Buckets an engine lacks are coarsened, never narrowed.
_TIME: Dict[str, Tuple[str, Dict[str, str]]] = {
    "google": ("tbs", {"1h": "qdr:h1", "4h": "qdr:h4", "8h": "qdr:h8", "12h": "qdr:h12", "24h": "qdr:d", "48h": "qdr:h48",
                       "72h": "qdr:h72", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}),
    "duckduckgo": ("df", {"24h": "d", "week": "w", "month": "m", "year": "y"}),
    "bing": ("filters", {"24h": 'ex1:"ez1"', "week": 'ex1:"ez2"', "month": 'ex1:"ez3"'}),
    "brave": ("tf", {"24h": "pd", "week": "pw", "month": "pm", "year": "py"}),
}


@dataclass(frozen=True)
class LinkOut:
    label: str
    engine: str
    ats_key: str
    window: str
    url: str


def _check_engine(engine: str) -> None:
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}; expected one of {', '.join(ENGINES)}")


def coarsen(engine: str, window: str) -> Optional[str]:
    """The narrowest bucket `engine` supports that still covers `window` (e.g. Bing 48h -> week); None when it has none
    (e.g. Bing year), so callers can tell the user instead of silently dropping the date filter."""
    _check_engine(engine)
    if window not in WINDOWS:
        raise ValueError(f"unknown window {window!r}")
    supported = _TIME[engine][1]
    for w in sorted(WINDOWS, key=WINDOWS.get):
        if WINDOWS[w] >= WINDOWS[window] and w in supported:
            return w
    return None


def _host(engine: str) -> str:
    return urlparse(_BASE[engine][0]).netloc


def engine_url(engine: str, query_text: str, window: str) -> Optional[str]:
    bucket = coarsen(engine, window)
    if bucket is None or not str(query_text or "").strip() or off_limits_site(query_text):
        return None
    base, fixed = _BASE[engine]
    param, table = _TIME[engine]
    params = {"q": query_text, **fixed, param: table[bucket]}
    url = base + "?" + urlencode(params)
    p = urlparse(url)
    if p.scheme != "https" or p.netloc != _host(engine):
        raise ValueError(f"refusing to build a link off {_host(engine)}")
    return url


def link_outs(titles: Iterable[str], *, ats: Optional[Iterable[str]] = None, window: str = "24h", location: str = "",
              remote: str = "include", extra: Iterable[str] = (), exclude_boards: bool = True, max_len: int = 1800,
              engines: Iterable[str] = ("google", "duckduckgo", "bing", "brave")) -> List[LinkOut]:
    engines = list(engines)
    for e in engines:
        _check_engine(e)
    queries = build_queries(titles, ats=ats, window=window, location=location, remote=remote, extra=extra,
                            exclude_boards=exclude_boards, max_len=max_len)
    out: List[LinkOut] = []
    for q in queries:
        for e in engines:
            url = engine_url(e, q.text, q.window)
            if not url:
                continue
            bucket = coarsen(e, q.window)
            span = bucket if bucket == q.window else f"{bucket} (closest to {q.window})"
            out.append(LinkOut(f"{q.ats_key} on {ENGINES[e]}, past {span}", e, q.ats_key, bucket, url))
    return out
