"""The owner's AI keys: <data folder>/ai.json (paths.ai_path()), {"on": bool, "keys": [entry, entry]}, at most MAX_KEYS entries
{provider, key, account_id, model, base_url, daily_cap, on}, the first used first. Written atomically (a temporary file in the
same folder, flushed, then os.replace); it stays in place only on --new-profile --keep-history. A key is never logged, flashed
or shown: pages get masked(key). One key per provider: the second key is another provider, never a second account of the same one.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

from .. import paths
from . import providers

MAX_KEYS = 2
CAP_LIMITS = (1, 10000)
REPLACE_TRIES = 8
REPLACE_WAIT_S = 0.05
FIELDS = ("provider", "key", "account_id", "model", "base_url", "daily_cap", "on")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
_KEY_RX = re.compile(r"^[\x21-\x7e]{8,400}$")            # printable, no spaces or line breaks (it goes into a header)
_ACCOUNT_RX = re.compile(r"^[A-Za-z0-9]{16,64}$")
_MODEL_RX = re.compile(r"^[A-Za-z0-9@:/._+-]{1,200}$")
_LOCK = threading.RLock()
LOCK = _LOCK


def masked(key: Any) -> str:
    """The last 4 characters after four dots; only the dots for a short key."""
    k = str(key or "")
    return "••••" + k[-4:] if len(k) >= 12 else "••••" if k else ""


def _read() -> Dict[str, Any]:
    try:
        data = json.loads(paths.ai_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _norm(e: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(e, Mapping):
        return None
    p = providers.get(e.get("provider"))
    if p is None:
        return None
    lo, hi = CAP_LIMITS
    return {"provider": p["key"], "key": str(e.get("key") or ""), "account_id": str(e.get("account_id") or ""),
            "model": str(e.get("model") or p["default_model"] or ""), "base_url": str(e.get("base_url") or ""),
            "daily_cap": min(hi, max(lo, _int(e.get("daily_cap"), providers.default_cap(p)))),
            "on": e.get("on", True) is not False}


def load() -> List[Dict[str, Any]]:
    """The saved keys, normalised (every field present), first one first. Never raises: an unreadable file is no keys."""
    with _LOCK:
        rows = _read().get("keys")
    out = [n for n in (_norm(e) for e in (rows if isinstance(rows, list) else [])) if n is not None]
    return out[:MAX_KEYS]


def enabled() -> bool:
    """The owner's AI answers switch (on unless switched off)."""
    with _LOCK:
        return _read().get("on", True) is not False


def _write(data: Dict[str, Any]) -> None:
    p = paths.ai_path()
    text = json.dumps(data, indent=2, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(tmp, str(p))
                break
            except PermissionError:
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(REPLACE_WAIT_S)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save(on: bool, rows: List[Dict[str, Any]]) -> None:
    _write({"on": bool(on), "keys": [{k: r[k] for k in FIELDS} for r in rows[:MAX_KEYS]]})


def set_enabled(on: bool) -> None:
    with _LOCK:
        _save(bool(on), load())


def _base_url(p: Mapping[str, Any], raw: str) -> str:
    """The checked base address of a local or other provider, else ValueError with a plain sentence."""
    raw = (raw or str(p.get("base_url") or "")).strip().rstrip("/")
    try:
        u = urlsplit(raw)
        host = (u.hostname or "").lower()
        u.port      # raises ValueError for a port that is not a number
    except ValueError:
        raise ValueError("That address is not a web address.") from None
    if not raw or u.scheme not in ("http", "https") or not host or "@" in u.netloc or u.query or u.fragment:
        raise ValueError("Type the provider's address, such as https://api.example.com/v1.")
    if p["key"] == "local":
        if host not in LOOPBACK:
            raise ValueError("A model on this computer has an address on this computer only, such as http://127.0.0.1:11434/v1.")
    elif u.scheme != "https":
        raise ValueError("The address must start with https:// so the key and your text travel encrypted.")
    elif host in LOOPBACK:
        raise ValueError("For a model on this computer choose \"A model on this computer\" as the provider.")
    return raw


def check(entry: Mapping[str, Any], others: List[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """The entry, cleaned and checked, or ValueError with one plain sentence. `others` are the other saved keys."""
    p = providers.get(entry.get("provider"))
    if p is None:
        raise ValueError("Choose a provider from the list.")
    name = p["label"]
    key = str(entry.get("key") or "").strip()
    if p["needs_key"] and not key:
        raise ValueError("Paste your %s key." % name)
    if key and not _KEY_RX.match(key):
        raise ValueError("That does not look like a %s key: copy the whole key, without spaces." % name)
    account = str(entry.get("account_id") or "").strip()
    if p["needs_account_id"] and not _ACCOUNT_RX.match(account):
        raise ValueError("Paste your %s Account ID (letters and numbers, from the dashboard)." % name)
    model = str(entry.get("model") or "").strip() or str(p["default_model"] or "")
    if not model:
        raise ValueError("Choose a model: press Load models after saving the address, or type its name.")
    if not _MODEL_RX.match(model):
        raise ValueError("That model name has characters a model name does not have.")
    base = _base_url(p, str(entry.get("base_url") or "")) if p["needs_base_url"] else ""
    raw_cap = entry.get("daily_cap")
    lo, hi = CAP_LIMITS
    cap = providers.default_cap(p) if raw_cap in (None, "") else _int(raw_cap, -1)
    if not lo <= cap <= hi:
        raise ValueError("The daily limit must be a whole number between %d and %d." % (lo, hi))
    for o in others:
        if o.get("provider") == p["key"]:
            raise ValueError("Your other key is already a key for %s. Use a different provider for the second key: jobwatch "
                             "never uses two keys of one provider." % name)
    return {"provider": p["key"], "key": key, "account_id": account if p["needs_account_id"] else "", "model": model,
            "base_url": base, "daily_cap": cap, "on": entry.get("on", True) is not False}


def save_entry(slot: int, entry: Mapping[str, Any]) -> Dict[str, Any]:
    """Save key number `slot` (1 or 2; past the last saved key it is added). A blank key keeps the key already saved in that
    slot for the same provider. Returns the saved entry; ValueError with a plain sentence when it is not saved."""
    with _LOCK:
        rows = load()
        i = max(0, min(int(slot) - 1, len(rows), MAX_KEYS - 1))
        new = dict(entry)
        old = rows[i] if i < len(rows) else None
        if not str(new.get("key") or "").strip() and old and old["provider"] == new.get("provider"):
            new["key"] = old["key"]
        clean = check(new, [r for j, r in enumerate(rows) if j != i])
        if i < len(rows):
            rows[i] = clean
        else:
            rows.append(clean)
        _save(enabled(), rows)
        return clean


def remove(slot: int) -> bool:
    """Remove key number `slot`; the other key becomes key 1. False when there was none."""
    with _LOCK:
        rows = load()
        i = int(slot) - 1
        if not 0 <= i < len(rows):
            return False
        del rows[i]
        _save(enabled(), rows)
        return True


def secrets() -> List[str]:
    """Every saved key and account id (to blank them out of any text that leaves jobwatch)."""
    out = []
    for e in load():
        out += [v for v in (e["key"], e["account_id"]) if len(v) >= 8]
    return out
