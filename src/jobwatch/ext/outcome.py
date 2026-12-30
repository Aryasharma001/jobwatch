"""POST /api/ext/result (stage -> application status, forward only) and POST /api/ext/harvest (search hits -> jobs).

The extension only fills; the person presses Submit. Stages: opened, filled, needs_human and failed report the helper's work;
submitted_by_you (it saw your Submit press in a tab it filled) is UNCONFIRMED, via "you"; confirmed (the page then confirmed it)
is SUBMITTED; closed (the tab was closed with no Submit seen) only logs a "closed_unsent" event. Filling alone never counts as
applied."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .. import record as app_record
from ..sources import web_finds
from . import queue, reasons
from .guard import State

STAGES = ("opened", "filled", "needs_human", "failed", "submitted_by_you", "confirmed", "closed")
RANK = {"opened": 0, "filled": 1, "needs_human": 2, "failed": 2, "submitted_by_you": 3, "confirmed": 4}
_STATUS = {"filled": "FILLED", "needs_human": "NEEDS_HUMAN", "failed": "ERROR", "submitted_by_you": "UNCONFIRMED",
           "confirmed": "SUBMITTED"}
_FLOOR = {"UNCONFIRMED": RANK["submitted_by_you"], "SUBMITTED": RANK["confirmed"]}
_YOURS = ("submitted_by_you", "confirmed")
CLOSED_KIND = "closed_unsent"
PRESSED_NOTE = "you pressed Submit in the tab jobwatch filled"
CONFIRMED_NOTE = "the site confirmed your application"
CLOSED_TEXT = "the tab jobwatch filled was closed with no Submit seen"
MAX_NOTE = 500
MAX_HITS = 100
MAX_HIT_TEXT = 300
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
    _log(store, jid, "answer_summary", app_record.summary_text(rows), app_record.summary_data(rows))


def _log_confirmation(store, st: State, jid: int, proof: Any) -> None:
    proof = proof if isinstance(proof, dict) else {}
    obs = st.observed.get(jid)
    url = app_record.safe_url(proof.get("url")) or app_record.safe_url(obs.url if obs else "")
    _log(store, jid, "confirmation", app_record.confirmation_text(proof.get("text")) or "the page confirmed the application",
         {"url": url} if url else {})


def record(store, st: State, job: Dict[str, Any], stage: Any, note: Any, detail: Any = None, proof: Any = None) -> Dict[str, Any]:
    if stage not in STAGES:
        raise BadRequest(f"stage must be one of {', '.join(STAGES)}")
    jid = job["id"]
    if stage == "closed":
        if st.stages.get(jid) in _YOURS:
            return {"ok": True, "ignored": True}
        _log(store, jid, CLOSED_KIND, CLOSED_TEXT)
        return {"ok": True}
    floor = _FLOOR.get(str(job.get("app_status") or ""), -1)
    if stage == "opened":
        st.observed.pop(jid, None)
        if st.stages.get(jid) not in _YOURS:
            st.stages.pop(jid, None)
    prev = st.stages.get(jid, "")
    if not st.advance(jid, stage, RANK, floor):
        return {"ok": True, "ignored": True}
    barred = job.get("state") == "dismissed" and stage not in _YOURS
    if stage == "opened":
        if not barred:
            _log(store, jid, "opened", "the application was opened in a new tab next to jobwatch")
        return {"ok": True}
    text = clean_note(note) or {"submitted_by_you": PRESSED_NOTE, "confirmed": CONFIRMED_NOTE}.get(stage, "")
    if not barred:
        _log_summary(store, st, jid, detail)
    store.set_application(jid, _STATUS[stage], "browser extension" + (f": {text}" if text else ""),
                          via="you" if stage == "submitted_by_you" else "extension")
    if stage == "confirmed":
        _log_confirmation(store, st, jid, proof)
    if stage in ("needs_human", "failed"):
        reasons.ext_attempt(store, st, job, stage, text, False, detail, prev)
    return {"ok": True}


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def harvest_message(pages: int, web: int, sites: List[str], known: int, skipped: int) -> str:
    """The plain answer to Send this page: what was added and from where, what jobwatch had already, what was skipped."""
    where = (sites[0] if len(sites) == 1 else ", ".join(sites[:-1]) + " and " + sites[-1]) if sites else "the web"
    found = f"found on {where} (open {'it' if web == 1 else 'them'} there)"
    if pages and web:
        text = f"Added {_count(pages + web, 'job')}: {pages} from careers pages, {web} {found}."
    elif pages or web:
        text = f"Added {_count(pages + web, 'job')} " + ("from careers pages." if pages else f"{found}.")
    elif known:
        text = "No new jobs."
    else:
        text = "No jobs found on this page."
    if known:
        text += f" {known} {'more ' if pages or web else ''}{'was' if known == 1 else 'were'} already in jobwatch."
    if skipped:
        text += f" Skipped {_count(skipped, 'link')} that did not lead to a job."
    return text


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")     # Store's first_seen format: a job first seen since then is new


def _hit_text(v: Any) -> str:
    return _CTRL_RE.sub(" ", v[:MAX_HIT_TEXT]) if isinstance(v, str) else ""


def harvest(store, body: Dict[str, Any], add_leads: Callable[..., Any], profile: Any,
            add_web_finds: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """The results page the person sent: links to employers' pages and job boards go through add_leads (read there, robots.txt
    respected); a link to one posting on a site jobwatch never reads (LinkedIn, Naukri, ...) becomes a job built from the
    result's own title and snippet only (sources/web_finds), stored by add_web_finds and never fetched. Every other link of
    those sites (search pages, profiles) is skipped."""
    hits = body.get("hits")
    if not isinstance(hits, list) or len(hits) > MAX_HITS:
        raise BadRequest(f"hits must be a list of at most {MAX_HITS}")
    urls: List[str] = []
    finds: List[Any] = []
    seen: set = set()
    skipped = 0
    for h in hits:
        url = h.get("url") if isinstance(h, dict) else None
        url = url.strip() if isinstance(url, str) else ""
        if len(url) > 2000 or not re.fullmatch(r"https?://[^\s/]+[^\s]*", url) or url in seen:
            skipped += 1
            continue
        seen.add(url)
        if queue.off_limits_url(url):
            job = web_finds.to_job(url, _hit_text(h.get("title")), _hit_text(h.get("snippet"))) if add_web_finds else None
            if job is None:
                skipped += 1
            else:
                finds.append(job)
            continue
        urls.append(url)
    started = _now()
    page_ids: List[int] = []
    if urls:
        results = [r for r in (add_leads(store, profile, "\n".join(urls)) or []) if isinstance(r, dict)]
        skipped += sum(1 for r in results if r.get("status") != "found")
        for j in (j for r in results for j in (r.get("jobs") or []) if isinstance(j, dict)):
            if isinstance(j.get("id"), int) and j["id"] not in page_ids:
                page_ids.append(j["id"])
    web = [r for r in (add_web_finds(store, profile, finds) or []) if isinstance(r, dict)] if finds else []
    web = [r for r in web if isinstance(r.get("id"), int) and r["id"] not in page_ids]
    new_pages = sum(1 for i in page_ids if str((store.get_job(i) or {}).get("first_seen") or "") >= started)
    new_web = [r for r in web if r.get("new")]
    sites = list(dict.fromkeys(str(r.get("site") or "") for r in new_web if r.get("site")))
    known = len(page_ids) - new_pages + len(web) - len(new_web)
    return {"added": new_pages + len(new_web), "jobs": len(page_ids) + len(web), "pages": new_pages, "web": len(new_web),
            "known": known, "skipped": skipped, "sites": sites,
            "message": harvest_message(new_pages, len(new_web), sites, known, skipped)}
