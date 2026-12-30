"""Company signal for ranking: the owner's dream companies (Store.dream_companies) and the built-in researched list in
data/company_signals.json (public pay tier, rating, community view, each with source links). jobwatch never fetches these
sites itself; the list ships with the app. Standard library only.

lookup(store, company, source, token) -> {"dream": bool, "tier": 1|2|3|None, "rating": float|None,
"community": "positive"|"mixed"|"negative"|"", "sources": [url, ...]}. It never raises. The list is read once per process and
again when its file changes; the dream list is read once per store until invalidate() (call it after a dream company is added or
removed; Store.is_dream, when the store has it, keeps its own cache). Names match after normalisation (lower case,
punctuation and suffixes such as Inc, Ltd, Pvt, Technologies removed), against each entry's name and aliases, with and without
spaces.
"""
from __future__ import annotations

import json
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .domains import normalize_company

__all__ = ["lookup", "invalidate", "entries", "DATA_PATH"]

DATA_PATH = Path(__file__).resolve().parent / "data" / "company_signals.json"
COMMUNITY = ("positive", "mixed", "negative")
RECHECK_S = 5.0                # how often the data file's modification time is checked
_lock = threading.RLock()
_data: Dict[str, Any] = {"index": None, "entries": [], "mtime": None, "checked": 0.0, "path": None}
_dreams: "weakref.WeakKeyDictionary[Any, Tuple[set, set]]" = weakref.WeakKeyDictionary()


def _empty() -> Dict[str, Any]:
    return {"dream": False, "tier": None, "rating": None, "community": "", "sources": []}


def _keys(name: Any) -> List[str]:
    key = normalize_company(str(name or ""))
    return [k for k in dict.fromkeys((key, key.replace(" ", ""))) if k]


def _clean(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
        return None
    tier = raw.get("tier")
    rating = raw.get("rating")
    try:
        rating = float(rating) if rating is not None and not isinstance(rating, bool) else None
    except (TypeError, ValueError):
        rating = None
    community = str(raw.get("community") or "")
    aliases = raw.get("aliases") if isinstance(raw.get("aliases"), list) else []
    return {"name": str(raw["name"]).strip(),
            "aliases": [str(a) for a in aliases if str(a).strip()],
            "tier": tier if tier in (1, 2, 3) and not isinstance(tier, bool) else None,
            "rating": rating if rating is not None and 1.0 <= rating <= 5.0 else None,
            "community": community if community in COMMUNITY else "",
            "sources": [str(s) for s in raw.get("sources") or [] if isinstance(s, str)] if isinstance(raw.get("sources"), list)
            else []}


def _load(path: Path) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, []
    items = raw.get("companies") if isinstance(raw, dict) else None
    index: Dict[str, Dict[str, Any]] = {}
    kept: List[Dict[str, Any]] = []
    for item in items if isinstance(items, list) else []:
        e = _clean(item)
        if e is None:
            continue
        kept.append(e)
        for name in [e["name"]] + e["aliases"]:
            for k in _keys(name):
                index.setdefault(k, e)
    return index, kept


def _index() -> Dict[str, Dict[str, Any]]:
    with _lock:
        now = time.monotonic()
        if _data["index"] is not None and _data["path"] == DATA_PATH and now - _data["checked"] < RECHECK_S:
            return _data["index"]
        try:
            mtime = DATA_PATH.stat().st_mtime
        except OSError:
            mtime = None
        _data["checked"] = now
        if _data["index"] is None or mtime != _data["mtime"] or _data["path"] != DATA_PATH:
            _data["index"], _data["entries"] = _load(DATA_PATH)
            _data["mtime"], _data["path"] = mtime, DATA_PATH
        return _data["index"]


def entries() -> List[Dict[str, Any]]:
    """Every usable entry of the built-in list (a copy)."""
    _index()
    with _lock:
        return [dict(e, aliases=list(e["aliases"]), sources=list(e["sources"])) for e in _data["entries"]]


def _dream_index(store: Any) -> Optional[Tuple[set, set]]:
    """({(source, token lower)}, {name lower}) of the store's dream companies, read once until invalidate(); None when the store
    cannot list them."""
    with _lock:
        try:
            hit = _dreams.get(store)
        except TypeError:
            hit = None
    if hit is not None:
        return hit
    fn = getattr(store, "dream_companies", None)
    if fn is None:
        return None
    pairs, names = set(), set()
    for row in fn() or []:
        get = row.get if isinstance(row, dict) else (lambda k, r=row: getattr(r, k, None))
        src, tok, name = str(get("ats") or get("source") or ""), str(get("token") or ""), str(get("name") or "")
        if src and tok:
            pairs.add((src, tok.lower()))
        if name.strip():
            names.add(_name_key(name))
    hit = (pairs, names)
    with _lock:
        try:
            _dreams[store] = hit
        except TypeError:
            pass
    return hit


def _is_dream(store: Any, company: str, source: str, token: str) -> bool:
    """Store.is_dream when the store has it (it caches the list itself), else the cached Store.dream_companies rows."""
    if store is None:
        return False
    fn = getattr(store, "is_dream", None)
    if fn is not None:
        return bool(fn(company=company, source=source, token=token))
    idx = _dream_index(store)
    if idx is None:
        return False
    pairs, names = idx
    return bool((source and token and (source, token.lower()) in pairs) or _name_key(company) in names)


def _name_key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def lookup(store: Any, company: str, source: str = "", token: str = "") -> Dict[str, Any]:
    """The signal for one company (see the module docstring); an unknown company gives the empty signal."""
    out = _empty()
    try:
        company, source, token = str(company or ""), str(source or ""), str(token or "")
        out["dream"] = _is_dream(store, company, source, token)
        index = _index()
        e = next((index[k] for k in _keys(company) if k in index), None)
        if e is not None:
            out.update(tier=e["tier"], rating=e["rating"], community=e["community"], sources=list(e["sources"]))
    except Exception:
        return out
    return out


def invalidate() -> None:
    """Forget the cached dream lists (and re-read the built-in list on the next lookup)."""
    with _lock:
        _dreams.clear()
        _data["index"] = None
