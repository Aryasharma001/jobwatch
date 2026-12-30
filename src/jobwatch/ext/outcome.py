"""POST /api/ext/result (stage -> application status, forward only) and POST /api/ext/harvest (search hits -> leads)."""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List

from .. import record as app_record
from . import queue, reasons
from .guard import State

STAGES = ("opened", "filled", "submitted", "needs_human", "failed")
RANK = {"opened": 0, "filled": 1, "needs_human": 2, "failed": 2, "unconfirmed": 3, "submitted": 4}
_STATUS = {"filled": "FILLED", "needs_human": "NEEDS_HUMAN", "failed": "ERROR", "unconfirmed": "UNCONFIRMED", "submitted": "SUBMITTED"}
_FLOOR = {"UNCONFIRMED": RANK["unconfirmed"], "SUBMITTED": RANK["submitted"]}
MAX_NOTE = 500
MAX_HITS = 100
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")


class BadRequest(ValueError):
    pass


def clean_note(v: Any) -> str:
    return _CTRL_RE.sub(" ", v if isinstance(v, str) else "").strip()[:MAX_NOTE]


def _log(store, jid: int, kind: str, text: str, data: Any = None) -> None:
    try:
        store.add_application_event(jid, "extension", kind, text, data)
    except Exception:
        pass


def _log_summary(store, st: State, jid: int, detail: Any) -> None:
    obs = st.observed.get(jid)
    if obs is None or obs.logged or not obs.rows:
        return
    obs.logged = True
    rows = obs.summary(detail if isinstance(detail, dict) else {})
    try:
        from ..ai import answer as ai_answer
        rows = ai_answer.mark_rows(store, jid, rows)
    except Exception:
        pass
    _log(store, jid, "answer_summary", app_record.summary_text(rows), app_record.summary_data(rows))


def _log_confirmation(store, st: State, jid: int, proof: Any) -> None:
    proof = proof if isinstance(proof, dict) else {}
    obs = st.observed.get(jid)
    url = app_record.safe_url(proof.get("url")) or app_record.safe_url(obs.url if obs else "")
    _log(store, jid, "confirmation", app_record.confirmation_text(proof.get("text")) or "the page confirmed the application",
         {"url": url} if url else {})


def record(store, st: State, job: Dict[str, Any], stage: Any, note: Any, confirmation: Any, detail: Any = None,
           proof: Any = None, auto: bool = False) -> Dict[str, Any]:
    """`auto`: the run is meant to end by itself (Auto mode), so a filled form is only a step of it: it is logged, but the job stays
    queued, outside the daily cap, until the run ends in a submit or in Needs you."""
    if stage not in STAGES:
        raise BadRequest(f"stage must be one of {', '.join(STAGES)}")
    step = "unconfirmed" if stage == "submitted" and confirmation is not True else stage
    floor = _FLOOR.get(str(job.get("app_status") or ""), -1)
    if step == "opened":
        st.observed.pop(job["id"], None)
        if st.stages.get(job["id"]) in ("needs_human", "failed"):
            st.stages.pop(job["id"], None)
    prev = st.stages.get(job["id"], "")
    if not st.advance(job["id"], step, RANK, floor):
        return {"ok": True, "ignored": True}
    barred = job.get("state") == "dismissed" and step not in ("submitted", "unconfirmed")
    if step == "opened":
        if not barred:
            _log(store, job["id"], "opened", "the page was opened in your browser")
    elif step == "filled" and auto:
        if not barred:
            _log(store, job["id"], "filled", clean_note(note) or "the form was filled")
    else:
        text = clean_note(note)
        if step != "filled" and not barred:
            _log_summary(store, st, job["id"], detail)
        store.set_application(job["id"], _STATUS[step], "browser extension" + (f": {text}" if text else ""), via="extension")
        if step == "submitted":
            _log_confirmation(store, st, job["id"], proof)
        if step in ("submitted", "unconfirmed"):
            from .. import proof as _proof
            _proof.capture(store, job["id"])
        queue.remove(store, job["id"])
        with st.lock:
            st.leases.pop(job["id"], None)
        if step != "filled":
            reasons.ext_attempt(store, st, job, step, text, confirmation, detail, prev)
    return {"ok": True}


def harvest(store, body: Dict[str, Any], add_leads: Callable[..., Any], profile: Any) -> Dict[str, int]:
    hits = body.get("hits")
    if not isinstance(hits, list) or len(hits) > MAX_HITS:
        raise BadRequest(f"hits must be a list of at most {MAX_HITS}")
    urls: List[str] = []
    skipped = 0
    for h in hits:
        url = h.get("url") if isinstance(h, dict) else None
        url = url.strip() if isinstance(url, str) else ""
        if len(url) > 2000 or not re.fullmatch(r"https?://[^\s/]+[^\s]*", url) or queue.off_limits_url(url) or url in urls:
            skipped += 1
            continue
        urls.append(url)
    if not urls:
        return {"added": 0, "jobs": 0, "skipped": skipped}
    results = [r for r in (add_leads(store, profile, "\n".join(urls)) or []) if isinstance(r, dict)]
    ids = {j.get("id") for r in results for j in (r.get("jobs") or []) if isinstance(j, dict) and j.get("id") is not None}
    return {"added": sum(1 for r in results if r.get("status") == "found"), "jobs": len(ids),
            "skipped": skipped + sum(1 for r in results if r.get("status") == "off_limits")}
