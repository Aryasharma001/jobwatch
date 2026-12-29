"""Clear checks: one sitting that opens the jobs waiting in Needs you for a person, one after another, in jobwatch's visible
window with every known answer filled (the assist path: APPLY.submit with auto_submit=False, the one Reopen and apply uses;
LinkedIn and the signed-in sites go through their own lanes as always). The person solves the CAPTCHA or enters the code, ticks
any box they accept and presses Submit on the site; the run's own Submit detection records the result (SUBMITTED, UNCONFIRMED,
or the job still needs you), then the next job opens. jobwatch never presses anything for the person, never has two of these
jobs open at once and never opens a job whose Submit was already clicked unless the person ticked Apply again anyway.

Which jobs (human_jobs): Needs you's order, best fit first, of the jobs jobwatch can fill whose site is not waiting for a
sign-in or a security pause and that the AI model is not still answering (ai_pending). A run the person starts opens the form
even with questions jobwatch cannot answer (runner.run_apply attended): they and any legal box are left for the person. Only
LinkedIn and the signed-in sites still stop at such a question in their own flows, so those jobs are answered on their card.

State: the store setting KEY, so a page reload shows the same sitting; a sitting written by an earlier run of jobwatch (BOOT
differs) is over. One daemon thread looks every POLL_S seconds whether the open job's run has ended (APPLY.live_ids()) and only
then opens the next one; it exits when the sitting is over. A job whose run ended without a result (Skip closed it) or filled
but not sent goes back to Needs you with the note it had.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from . import engine, linkedinlane, sessionlane, sessions
from .applyqueue import OPENED_NOTE, SITTING
from .ext import questions as asked_mod

KEY = "clear_checks"
POLL_S = 1.5
MAX_ERRORS = 20
BOOT = uuid.uuid4().hex
SENT = ("SUBMITTED", "UNCONFIRMED")
BACK = ("FILLED", "QUEUED")         # ended without a result or without a Submit: back to Needs you with its note
_LOCK = threading.RLock()
_WAKE = threading.Event()
_thread: Optional[threading.Thread] = None
_store: Any = None                  # the store the watcher looks at (the one of the latest start or page load)
_applyable: Callable[[str], bool] = lambda source: False


# ------------------------------------------------------------------------------------------------------------- AI answers
def ai_on(store: Any) -> bool:
    """AI answers run: jobwatch.ai.client.available(store) and Auto mode (the only mode whose minute tick runs the AI pass and
    sends an answered job out by itself). False when that module is missing or fails."""
    try:
        from .ai import client
        return bool(client.available(store)) and engine.auto_mode(engine.load_profile()) == "auto"
    except Exception:
        return False


def may_answer_fn(store: Any) -> Optional[Callable[..., bool]]:
    """fn(store, job, question) -> True when the AI model may still answer this question: jobwatch.ai.answer.may_answer when
    that module has it, else the same test its answer pass makes (eligible, a question it can send, and not asked yet for
    this profile fingerprint: once it came back "not in your profile" it is the person's again). None when neither can be
    read."""
    try:
        from .ai import answer
    except Exception:
        return None
    fn = getattr(answer, "may_answer", None)
    if callable(fn):
        return fn
    try:
        eligible, item, done = answer.eligible, answer._item, answer._done
        asked, fp = answer._asked(store), answer.profile_fingerprint(_answers())
    except Exception:
        return None
    if not fp:
        return None

    def pass_would_ask(_store: Any, job: Dict[str, Any], q: Dict[str, Any]) -> bool:
        company = str(job.get("company") or "")
        if not eligible(q, company):
            return False
        it = item(q, int(job["id"]), company, job)
        return it is not None and not done(asked.get(it.key), fp)
    return pass_would_ask


def ai_waiting(store: Any, job: Dict[str, Any], answers: Dict[str, Any], fn: Optional[Callable[..., bool]],
               cached: Any = None) -> bool:
    """The job waits only for questions the AI model may still answer: a question job with at least one open stored question,
    each of them one `fn` (may_answer_fn) accepts. False without `fn` or on any error: the job then needs the person."""
    if fn is None or asked_mod.category(job.get("app_note"), job.get("apply_reason")) not in asked_mod.QUESTION_CATEGORIES:
        return False
    try:
        qs = asked_mod.open_questions(store, job, answers, cached)
        return bool(qs) and all(fn(store, job, q) is True for q in qs)
    except Exception:
        return False


def ai_pending(store: Any, fallback: bool = False, cached: Any = None) -> set:
    """The jobs in Needs you the AI pass is still answering: ai.answer.pending_ids(store) when that module has it (cheap, so
    the live status may ask); else, only with `fallback` (pages), the jobs ai_waiting finds (cached: form plans by job id).
    Never raises (empty set)."""
    try:
        from .ai import answer
        fn = getattr(answer, "pending_ids", None)
    except Exception:
        return set()
    try:
        if callable(fn):
            return {int(i) for i in fn(store)}
        may = may_answer_fn(store) if fallback and ai_on(store) else None
        if may is None:
            return set()
        answers = _answers()
        return {jid for jid in engine.queue_sets(store).needs_you_ids
                if ai_waiting(store, store.get_job(jid) or {"id": jid}, answers, may, (cached or {}).get(jid))}
    except Exception:
        return set()


# ---------------------------------------------------------------------------------------------------------- which jobs
def _answers() -> Dict[str, Any]:
    try:
        return engine.apply_api().load_answers() or {}
    except Exception:
        return {}


def parked(job: Dict[str, Any]) -> bool:
    """The job waits for its signed-in site (signed out, or paused at a security check), not for the person at the form."""
    try:
        key = sessions.site_for_job(job)
        return bool(key) and str(job.get("app_note") or "") in sessionlane.parked_notes(key)
    except Exception:
        return False


def _own_lane(store: Any, job: Dict[str, Any]) -> bool:
    try:
        return bool(linkedinlane.claims(store, job) or sessionlane.claims(store, job))
    except Exception:
        return True


def human_jobs(store: Any, applyable: Callable[[str], bool], again: bool = False, skip: Any = (),
               ai: Any = None) -> Dict[str, List[int]]:
    """{"open": the jobs a sitting opens, in order; "clicked": the ones left out because their Submit was already clicked
    (in "open" too when `again`); "asked": the LinkedIn and signed-in-site jobs a still open question holds; "opened": the
    ones opened for the person that closed without a confirmation (OPENED_NOTE: only their card's Reopen
    opens them)}. `skip`: job ids to leave out; `ai`: the jobs the AI model is still answering (default ai_pending(store))."""
    out: Dict[str, List[int]] = {"open": [], "clicked": [], "asked": [], "opened": []}
    try:
        ids = engine.queue_sets(store).needs_you_ids
    except Exception:
        return out
    answers = _answers()
    ai = ai_pending(store) if ai is None else set(ai)
    prefetch = getattr(store, "prefetch_jobs", None)
    if prefetch is not None:            # inside a page: the get_job rows below from one read (Store._prefetch_parts)
        prefetch([j for j in ids if j not in skip and j not in ai])
    for jid in ids:
        if jid in skip or jid in ai:
            continue
        job = store.get_job(jid)
        if not job or not applyable(str(job.get("source") or "")) or parked(job):
            continue
        if str(job.get("app_note") or "") == OPENED_NOTE:     # maybe sent unseen: only the card's Reopen opens it again
            out["opened"].append(jid)
            continue
        cat = asked_mod.category(job.get("app_note"), job.get("apply_reason"))
        if cat in asked_mod.QUESTION_CATEGORIES and _own_lane(store, job) and asked_mod.open_questions(store, job, answers):
            out["asked"].append(jid)
            continue
        if engine.submit_clicked(store, jid):
            out["clicked"].append(jid)
            if not again:
                continue
        out["open"].append(jid)
    return out


# ------------------------------------------------------------------------------------------------------------- the sitting
def _load(store: Any) -> Optional[Dict[str, Any]]:
    st = store.get_setting(KEY)
    return st if isinstance(st, dict) and st.get("boot") == BOOT else None


def _count(st: Dict[str, Any], what: str) -> None:
    st["tally"][what] = int(st["tally"].get(what, 0)) + 1


def _open_next(store: Any, st: Dict[str, Any]) -> bool:
    """Open the next job of the sitting (its run starts in its lane); over when none is left."""
    for jid in human_jobs(store, _applyable, bool(st.get("again")), set(st["seen"]))["open"]:
        st["seen"].append(jid)
        note, mark = str((store.get_job(jid) or {}).get("app_note") or ""), _last_event(store, jid)
        if engine.APPLY.submit(store, jid, auto_submit=False, origin=SITTING):
            st.update(current=jid, note=note, mark=mark)
            return True
        if jid in engine.APPLY.live_ids():
            st.update(current=jid, note="")         # already open or queued from its card: wait for that run
            return True
        _count(st, "not_opened")
    st.update(current=None, note="", over=True)
    return False


def _last_event(store: Any, jid: int) -> int:
    try:
        events = store.application_events(jid)
        return int(events[-1]["id"]) if events else 0
    except Exception:
        return 0


def _opened_since(store: Any, jid: int, mark: int) -> bool:
    """The job's form was opened (an "opened" application-log row) after event `mark`; True when that cannot be read."""
    try:
        return any(e.get("kind") == "opened" and int(e.get("id") or 0) > mark for e in store.application_events(jid))
    except Exception:
        return True


def _finish(store: Any, st: Dict[str, Any], jid: int) -> None:
    job = store.get_job(jid) or {}
    status = str(job.get("app_status") or "")
    opened = False
    if status in BACK and job.get("state") not in ("dismissed", "applied_manually"):
        opened = _opened_since(store, jid, int(st.get("mark") or 0))
        if opened or st.get("note"):        # open for the person and nothing seen: they decide (Mark applied or Reopen)
            store.set_application(jid, "NEEDS_HUMAN", OPENED_NOTE if opened else st["note"])
            status = "NEEDS_HUMAN"
    opened = opened or str((store.get_job(jid) or {}).get("app_note") or "") == OPENED_NOTE
    what = ("submitted" if status == "SUBMITTED" else "unconfirmed" if status == "UNCONFIRMED" else
            "opened" if opened else "skipped" if jid in st["skipped"] else "left" if status == "NEEDS_HUMAN" else "other")
    _count(st, what)
    st.update(current=None, note="", last={"job_id": jid, "outcome": what})


def _tick(store: Any) -> bool:
    """One look: the open job's run ended -> record it and open the next. -> True while there is something to watch."""
    with _LOCK:
        st = _load(store)
        if not st or st.get("current") is None:
            return False
        jid = int(st["current"])
        if jid in engine.APPLY.live_ids():
            return True
        _finish(store, st, jid)
        if not st.get("over"):
            _open_next(store, st)
        store.set_setting(KEY, st)
        return st.get("current") is not None


def _watch() -> None:
    global _thread
    errors = 0
    while True:
        _WAKE.wait(POLL_S)
        _WAKE.clear()
        store = _store
        try:
            if _tick(store):
                errors = 0
                continue
        except Exception:
            errors += 1         # a store that went away: after MAX_ERRORS the next page load starts a new watcher
        with _LOCK:
            try:
                st = _load(store) if errors < MAX_ERRORS else None
            except Exception:
                st = None
            if st and st.get("current") is not None:
                continue        # a sitting started meanwhile, or one look failed
            if _thread is threading.current_thread():
                _thread = None
            return


def _ensure_watcher(store: Any) -> None:
    global _thread, _store
    with _LOCK:
        _store = store
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(target=_watch, name="jobwatch-clear-checks", daemon=True)
        _thread.start()


def state(store: Any) -> Optional[Dict[str, Any]]:
    """This run's sitting, None when there is none: {"current": open job id or None, "seen", "skipped", "again", "tally"
    ({outcome: jobs}), "over", "stopped", "last" ({job_id, outcome} of the job that ended last)}. Never raises."""
    try:
        with _LOCK:
            st = _load(store)
    except Exception:
        return None
    if st and st.get("current") is not None:
        _ensure_watcher(store)
    return st


def start(store: Any, applyable: Callable[[str], bool], again: bool = False) -> str:
    """"started" (the first job is opening), "busy" (a sitting is on) or "none" (no job waits for the person at the form)."""
    global _applyable
    with _LOCK:
        st = _load(store)
        if st and (not st.get("over") or st.get("current") is not None):
            return "busy"
        _applyable = applyable
        st = {"boot": BOOT, "started": time.time(), "again": bool(again), "current": None, "note": "", "seen": [],
              "skipped": [], "tally": {}, "over": False, "stopped": False, "last": None}
        if not _open_next(store, st):
            store.set_setting(KEY, None)
            return "none"
        store.set_setting(KEY, st)
    _ensure_watcher(store)
    return "started"


def skip(store: Any) -> bool:
    """Close the open job without sending it (APPLY.cancel stops its run before any Submit) and open the next one: it goes back
    to Needs you with its note. False when no job is open."""
    with _LOCK:
        st = _load(store)
        if not st or st.get("over") or st.get("current") is None:
            return False
        jid = int(st["current"])
        if jid not in st["skipped"]:
            st["skipped"].append(jid)
        store.set_setting(KEY, st)
    engine.APPLY.cancel(jid)
    _WAKE.set()
    return True


def stop(store: Any) -> bool:
    """End the sitting: nothing more opens; the job that is open stays open and its result is still recorded. False when no
    sitting is on."""
    with _LOCK:
        st = _load(store)
        if not st or st.get("over"):
            return False
        st.update(over=True, stopped=True)
        store.set_setting(KEY, st)
    return True
