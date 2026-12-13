"""Pairing: a one-time code minted in the UI is exchanged by the extension for a bearer token. Only sha256 hashes are stored."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, Optional

TOKEN_KEY = "ext_token_sha256"
ORIGIN_KEY = "ext_origin"
PAIRED_AT_KEY = "ext_paired_at"
CODE_KEY = "ext_pair_code"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
CODE_TTL_S = 600
EXT_ORIGIN_RE = re.compile(r"chrome-extension://[a-p]{32}")

_lock = threading.Lock()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _norm_code(code: Any) -> str:
    return re.sub(r"[\s-]", "", str(code or "")).upper()


def mint_code(store, clock: Callable[[], float] = time.time) -> str:
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    store.set_setting(CODE_KEY, {"sha256": _sha(code), "expires": clock() + CODE_TTL_S})
    return code


def redeem(store, code: Any, origin: str, clock: Callable[[], float] = time.time) -> Optional[str]:
    """A new token when `code` is the live one-time code and `origin` is an extension origin; None otherwise. Single use."""
    if not EXT_ORIGIN_RE.fullmatch(origin or ""):
        return None
    given = _norm_code(code)
    with _lock:
        rec = store.get_setting(CODE_KEY) or {}
        want = str(rec.get("sha256") or "") if isinstance(rec, dict) else ""
        if not want or not given:
            return None
        try:
            live = clock() < float(rec.get("expires") or 0)
        except (TypeError, ValueError):
            live = False
        if not live:
            store.set_setting(CODE_KEY, None)
            return None
        if not hmac.compare_digest(_sha(given), want):
            return None
        store.set_setting(CODE_KEY, None)
        token = secrets.token_urlsafe(32)
        store.set_setting(TOKEN_KEY, _sha(token))
        store.set_setting(ORIGIN_KEY, origin)
        store.set_setting(PAIRED_AT_KEY, datetime.now().isoformat(timespec="seconds"))
        return token


def check_token(store, token: Any) -> bool:
    want = store.get_setting(TOKEN_KEY)
    if not want or not token:
        return False
    return hmac.compare_digest(_sha(str(token)), str(want))


def pinned_origin(store) -> str:
    return str(store.get_setting(ORIGIN_KEY) or "")


def revoke(store) -> None:
    with _lock:
        for k in (TOKEN_KEY, ORIGIN_KEY, PAIRED_AT_KEY, CODE_KEY):
            store.set_setting(k, None)


def status(store) -> Dict[str, Any]:
    paired = bool(store.get_setting(TOKEN_KEY))
    return {"paired": paired, "origin": pinned_origin(store) if paired else "",
            "paired_at": str(store.get_setting(PAIRED_AT_KEY) or "") if paired else ""}
