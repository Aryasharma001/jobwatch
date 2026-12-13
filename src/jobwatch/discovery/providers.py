"""Optional official search API (Brave Search API). Off unless the user configured a key and enabled discovery.

Brave's terms bar storing raw results, so hits live in memory only; callers persist nothing but validated ATS links.
The API key never appears in an exception, repr or log line."""
from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlencode, urlparse

from jobwatch import net
from jobwatch.discovery.extract import Hit
from jobwatch.discovery.query import WINDOWS
from jobwatch.sources._common import clean, off_limits_site

log = logging.getLogger("jobwatch.discovery")

Fetcher = Callable[..., str]

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_COUNT = 20
TIMEOUT = 8
FRESHNESS = {"1h": "pd", "4h": "pd", "8h": "pd", "12h": "pd", "24h": "pd", "48h": "pw", "72h": "pw", "week": "pw", "month": "pm",
             "year": "py"}


class ProviderError(Exception):
    pass


class ProviderBlocked(ProviderError):
    """The provider said 429 (rate or quota limit): stop for this run, no retry."""


def redact(key: Optional[str]) -> str:
    k = str(key or "")
    if not k:
        return ""
    return "…" + k[-4:] if len(k) >= 16 else "…"


def _scrub(text: str, key: str) -> str:
    return str(text).replace(key, redact(key)) if key else str(text)


def _default_fetch_json(url: str, headers: Dict[str, str], timeout: float = TIMEOUT) -> Any:
    return json.loads(net.http_get(url, timeout=timeout, retries=0, headers=headers))


class BraveProvider:
    name = "brave"

    def __init__(self, api_key: str, fetch_json: Optional[Callable[..., Any]] = None):
        if not str(api_key or "").strip():
            raise ValueError("a Brave Search API key is required")
        self.__key = str(api_key).strip()
        self._fetch_json = fetch_json or _default_fetch_json

    def __repr__(self) -> str:
        return f"BraveProvider(key={redact(self.__key)!r})"

    __str__ = __repr__

    def search(self, query, window: str = "24h") -> List[Hit]:
        text = str(getattr(query, "text", query) or "").strip()
        window = getattr(query, "window", None) or window
        if window not in WINDOWS:
            raise ValueError(f"unknown window {window!r}")
        if not text or off_limits_site(text):
            return []
        url = BRAVE_URL + "?" + urlencode({"q": text, "count": BRAVE_COUNT, "freshness": FRESHNESS[window]})
        headers = {"Accept": "application/json", "X-Subscription-Token": self.__key}
        try:
            data = self._fetch_json(url, headers=headers, timeout=TIMEOUT)
        except Exception as e:
            status = getattr(e, "status", None)
            if status == 429:
                log.warning("brave search rate-limited (key %s); stopping for this run", redact(self.__key))
                raise ProviderBlocked("Brave Search API returned 429 (rate or quota limit)") from None
            msg = f"HTTP {status}" if status else type(e).__name__
            log.warning("brave search failed: %s", _scrub(msg, self.__key))
            raise ProviderError(_scrub(f"Brave Search API request failed: {msg}", self.__key)) from None
        out: List[Hit] = []
        for r in ((data or {}).get("web") or {}).get("results") or []:
            u = str((r or {}).get("url") or "")
            if urlparse(u).scheme in ("http", "https") and not off_limits_site(u):
                out.append(Hit(u, clean(r.get("title") or ""), ""))
        return out


def provider_from_settings(settings: Dict[str, Any], fetch_json: Optional[Callable[..., Any]] = None) -> Optional[BraveProvider]:
    s = settings or {}
    key = str(s.get("brave_api_key") or "").strip()
    if not s.get("discovery_enabled") or not key:
        return None
    return BraveProvider(key, fetch_json)


class Budget:

    def __init__(self, get: Callable[[str], Any], set: Callable[[str, Any], None], *, per_run: int = 10, per_day: int = 60,
                 key: str = "discovery_budget", today: Optional[Callable[[], date]] = None):
        self._get, self._set, self._key = get, set, key
        self.per_run, self.per_day = int(per_run), int(per_day)
        self._today = today or date.today
        self.used_run = 0

    def _state(self) -> Dict[str, Any]:
        day = self._today().isoformat()
        try:
            raw = self._get(self._key)
            st = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (TypeError, ValueError):
            st = {}
        if st.get("day") != day:
            st = {"day": day, "used": 0, "blocked": False}
        return st

    def _save(self, st: Dict[str, Any]) -> None:
        self._set(self._key, json.dumps(st, sort_keys=True))

    @property
    def blocked(self) -> bool:
        return bool(self._state().get("blocked"))

    @property
    def used_today(self) -> int:
        return int(self._state().get("used") or 0)

    def remaining(self) -> int:
        st = self._state()
        if st.get("blocked"):
            return 0
        return max(0, min(self.per_run - self.used_run, self.per_day - int(st.get("used") or 0)))

    def take(self) -> bool:
        st = self._state()
        if st.get("blocked") or self.used_run >= self.per_run or int(st.get("used") or 0) >= self.per_day:
            return False
        st["used"] = int(st.get("used") or 0) + 1
        self.used_run += 1
        self._save(st)
        return True

    def block(self) -> None:
        st = self._state()
        st["blocked"] = True
        self._save(st)
