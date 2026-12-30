"""Reads several page areas share: the extension bridge, discovery, resume suggestions, the description-check tally and the
two apply queues. Every function here degrades to a
quiet default instead of raising, so a missing or failing engine piece never takes a page down. Not an area (no ROUTES)."""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Set, Tuple

from ... import engine
from ...applyqueue import AUTO_QUEUE_CAP, NEEDS_QUEUE_CAP
from ...db import norm_company
from ...discovery import ATS_DOMAINS, DEFAULT_ATS
from ...ext import health as ext_health
from ...ext import pairing
from ...ext import queue as ext_queue
from ...sources._common import off_limits_site
from ..views import _discovery, _ext, _resume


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


def ext_queued(store: Any) -> Set[int]:
    try:
        return set(ext_queue.list(store))
    except Exception:
        return set()


def ext_state(job: Mapping[str, Any], paired: bool, queued: Set[int]) -> _ext.ExtState:
    try:
        blocked = ext_queue.off_limits(dict(job))
    except Exception:
        blocked = ""
    return _ext.ExtState(paired=paired, queued=int(job.get("id") or 0) in queued, blocked=blocked)


def ext_banner(store: Any) -> Optional[Dict[str, Any]]:
    """engine.ext_health when the pages should show it as a banner, else None."""
    h = engine.ext_health(store)
    return h if h.get("banner") else None


def extension_vm(store: Any, code: Optional[Tuple[str, str]] = None) -> _ext.ExtensionVM:
    st = ext_status(store)
    shown, until = code if code else ("", "")
    return _ext.ExtensionVM(paired=bool(st.get("paired")), origin=str(st.get("origin") or ""),
                            paired_at=str(st.get("paired_at") or ""), code=shown, code_until=until,
                            health=engine.ext_health(store)["text"], routing=ext_health.routing_on(store))


def mint_pair_code(store: Any) -> Tuple[str, str]:
    code = pairing.mint_code(store)
    until = datetime.fromtimestamp(time.time() + pairing.CODE_TTL_S).strftime("%H:%M")
    return code, until


# ------------------------------------------------------------------------------------------------- discovery
def ats_options() -> Tuple[_discovery.AtsOption, ...]:
    """The default search set minus any board whose domain is a site jobwatch never touches."""
    out = []
    for key in DEFAULT_ATS:
        domains = ATS_DOMAINS.get(key) or []
        if any(off_limits_site("https://" + d) for d in domains if "*" not in d):
            continue
        out.append(_discovery.AtsOption(key, _discovery.ats_label(key), ", ".join(domains[:2])))
    return tuple(out)


def discovery_status(store: Any) -> Optional[Dict[str, Any]]:
    fn = getattr(engine, "discovery_status", None)
    if fn is None:
        return None
    try:
        st = fn(store)
    except Exception:
        return None
    return st if isinstance(st, dict) else None


def discovery_vm(store: Any, st: Optional[Dict[str, Any]] = None) -> _discovery.DiscoveryVM:
    st = discovery_status(store) if st is None else st
    options = ats_options()
    if st is None:
        return _discovery.DiscoveryVM(options=options)
    allowed = {o.key for o in options}
    window = str(st.get("window") or "week")
    return _discovery.DiscoveryVM(available=True, window=window if window in _discovery.WINDOW_KEYS else "week",
                                  ats=tuple(str(a) for a in (st.get("ats") or ()) if str(a) in allowed), options=options)


# ---------------------------------------------------------------------------------------------------- queues
def queue_counts(store: Any) -> Dict[str, Any]:
    """{"auto_queued", "auto_running", "auto_cap", "lane_queued", "lane_running", "needs", "needs_cap", "stalled", "next_job_id"}
    from engine.queue_status (one Needs you set for every page): the auto_* numbers are q["auto"], the unattended pool's own (its
    50-job limit); the lane_* numbers are q["lanes"], LinkedIn's lane and the signed-in sites' lanes, which do not share that
    limit (absent in an older status: 0); zeros when it cannot be read."""
    q: Dict[str, Any] = {}
    try:
        q = engine.queue_status(store)
        auto, needs = q.get("auto") or {}, q.get("needs") or {}
    except Exception:
        q, auto, needs = {}, {}, {}
    nxt = needs.get("next_job_id")
    caps = q.get("caps") if isinstance(q.get("caps"), dict) else {}
    lanes = q.get("lanes") if isinstance(q.get("lanes"), dict) else {}
    return {"auto_queued": _int(auto.get("queued")), "auto_running": _int(auto.get("running")),
            "lane_queued": _int(lanes.get("queued")), "lane_running": _int(lanes.get("running")),
            "auto_cap": _int(caps.get("auto")) or AUTO_QUEUE_CAP, "needs": _int(needs.get("count")),
            "needs_cap": _int(caps.get("needs")) or NEEDS_QUEUE_CAP, "stalled": _int(q.get("stalled")),
            "next_job_id": nxt if isinstance(nxt, int) and not isinstance(nxt, bool) else None}


def queue_blocker(store: Any) -> Tuple[str, str]:
    """(code, sentence) of why the apply queue is not moving (engine.queue_blockers), ("", "") when nothing holds it."""
    try:
        b = engine.queue_blockers(store)
    except Exception:
        return "", ""
    if not isinstance(b, dict):
        return "", ""
    code, text = str(b.get("code") or ""), str(b.get("text") or "")
    if code == "setup":                                     # Auto with Setup incomplete applies to nothing: say it plainly
        from ..views._mvp import setup_waits
        try:
            text = setup_waits(engine.setup_gap(store, engine.load_profile()))
        except Exception:
            text = setup_waits(())
    return code, text


def queue_status_line(store: Any) -> str:
    """The sentence that says why the apply queue is not moving (engine.queue_blockers), or ''."""
    return queue_blocker(store)[1]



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


# --------------------------------------------------------------------------------------------- description checks
def unusual_counts(store: Any) -> Tuple[int, int]:
    """(pending, fetched_last_sweep) from engine.unusual_status; zeros when it cannot be read."""
    fn = getattr(engine, "unusual_status", None)
    if fn is None:
        return 0, 0
    try:
        st = fn(store)
    except Exception:
        return 0, 0
    if not isinstance(st, dict):
        return 0, 0
    return _int(st.get("pending")), _int(st.get("fetched_last_sweep"))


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
    """(normalised name, name as the job boards spell it) of every company jobwatch never applies to by itself."""
    try:
        names = list(store.suppressed_companies())
    except Exception:
        return ()
    spelled = _spelled(store, set(names)) if names else {}
    return tuple((n, spelled.get(n, n)) for n in names)


def suppressed_label(store: Any, norm: str) -> str:
    return _spelled(store, {norm_company(norm)}).get(norm_company(norm), norm)


PLAN_FRESH_S = 120


def fresh_plans(app: Any) -> dict:
    """The questions of the form plans read in the last two minutes (the jobs shown on Needs you), by job id."""
    now = time.time()
    return {jid: qs for jid, (at, qs, err) in list(app.plan_cache.items()) if not err and now - at < PLAN_FRESH_S}


def question_groups(app: Any, answers: Any = None) -> list:
    """The one grouping of the questions that hold jobs in Needs you (engine.question_groups with the fresh form plans): the
    groups Needs you shows and Before tonight, Last night and the overnight checklist count, so they never disagree."""
    return engine.question_groups(app.store, answers, fresh_plans(app))
