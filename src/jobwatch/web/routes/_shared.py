"""Reads several page areas share: the extension's pairing, resume suggestions and the companies you are not interested in.
Every function here degrades to a quiet default instead of raising, so a missing or failing engine piece never takes a page
down. Not an area (no ROUTES)."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Set, Tuple

from ... import engine
from ...db import norm_company
from ...ext import pairing
from ..views import _ext, _resume


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _float(v: Any) -> float:
    try:
        return min(1.0, max(0.0, float(v or 0)))
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------------------------- per-run values
# A value one request leaves for the next page view (the pairing code, the last paste result). Kept on the App under the flash
# lock, like the flash itself: never in a URL, a cookie or the store.
def stash(app: Any, name: str, value: Any) -> None:
    with app._flash_lock:
        vars(app).setdefault("_stash", {})[name] = value


def take(app: Any, name: str) -> Any:
    with app._flash_lock:
        return vars(app).setdefault("_stash", {}).pop(name, None)


def peek(app: Any, name: str) -> Any:
    with app._flash_lock:
        return vars(app).setdefault("_stash", {}).get(name)


# ------------------------------------------------------------------------------------------------- extension
def ext_status(store: Any) -> Dict[str, Any]:
    try:
        st = pairing.status(store)
    except Exception:
        return {"paired": False, "origin": "", "paired_at": ""}
    return st if isinstance(st, dict) else {"paired": False, "origin": "", "paired_at": ""}


def ext_health_text(store: Any) -> str:
    try:
        return str((engine.ext_health(store) or {}).get("text") or "")
    except Exception:
        return ""


def extension_vm(store: Any, code: Optional[Tuple[str, str]] = None, port_note: str = "") -> _ext.ExtensionVM:
    st = ext_status(store)
    shown, until = code if code else ("", "")
    return _ext.ExtensionVM(paired=bool(st.get("paired")), origin=str(st.get("origin") or ""),
                            paired_at=str(st.get("paired_at") or ""), code=shown, code_until=until,
                            health=ext_health_text(store), port_note=port_note)


def port_note(req: Any) -> str:
    """One plain line when this page was opened on a port other than EXT_PORT (the only one the extension talks to), else ""."""
    host = str(req.header("Host") if hasattr(req, "header") else "") or ""
    tail = host.rsplit("]", 1)[-1]
    port = tail.rsplit(":", 1)[1] if ":" in tail else "80"
    if port == str(_ext.EXT_PORT):
        return ""
    return _ext.PORT_NOTE % {"port": port, "ext": _ext.EXT_PORT}


def mint_pair_code(store: Any) -> Tuple[str, str]:
    code = pairing.mint_code(store)
    until = datetime.fromtimestamp(time.time() + pairing.CODE_TTL_S).strftime("%H:%M")
    return code, until


# --------------------------------------------------------------------------------------------- resume suggestions
def resume_vm(store: Any) -> _resume.ResumeVM:
    """engine.resume_suggestions as a view-model: only the key, label, the engine's preview, the confidence and an evidence
    snippet of at most 80 characters survive; a missing or failing engine gives the "not available" state."""
    fn = getattr(engine, "resume_suggestions", None)
    if fn is None:
        return _resume.ResumeVM()
    try:
        st = fn(store)
    except Exception:
        return _resume.ResumeVM()
    if not isinstance(st, dict):
        return _resume.ResumeVM()
    items = []
    for it in (st.get("items") or ())[:50]:
        if not isinstance(it, Mapping) or not str(it.get("key") or ""):
            continue
        items.append(_resume.Suggestion(key=str(it["key"])[:120], label=str(it.get("label") or "")[:200],
                                        preview=str(it.get("value_preview") or "")[:120], confidence=_float(it.get("confidence")),
                                        evidence=str(it.get("evidence") or "")[:80],
                                        needs_confirmation=bool(it.get("needs_confirmation", True))))
    try:
        auto = (engine.apply_api().load_answers() or {}).get("resume_auto") is True
    except Exception:
        auto = False
    return _resume.ResumeVM(available=True, has_resume=bool(st.get("has_resume")), items=tuple(items), auto=auto)


# ------------------------------------------------------------------------------------------ suppressed companies
def _spelled(store: Any, norms: Set[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for name in store.company_names():
            n = norm_company(name)
            if n in norms:
                out.setdefault(n, name)
    except Exception:
        pass
    return out


def suppressed_vm(store: Any) -> Tuple[Tuple[str, str], ...]:
    """(normalised name, name as the job boards spell it) of every company you are not interested in: its jobs stay hidden."""
    try:
        names = list(store.suppressed_companies())
    except Exception:
        return ()
    spelled = _spelled(store, set(names)) if names else {}
    return tuple((n, spelled.get(n, n)) for n in names)


def suppressed_label(store: Any, norm: str) -> str:
    return _spelled(store, {norm_company(norm)}).get(norm_company(norm), norm)
