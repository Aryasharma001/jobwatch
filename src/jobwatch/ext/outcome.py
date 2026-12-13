"""POST /api/ext/result (stage -> application status, forward only) and POST /api/ext/harvest (search hits -> leads)."""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List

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


def record(store, st: State, job: Dict[str, Any], stage: Any, note: Any, confirmation: Any, detail: Any = None) -> Dict[str, Any]:
    if stage not in STAGES:
        raise BadRequest(f"stage must be one of {', '.join(STAGES)}")
    step = "unconfirmed" if stage == "submitted" and confirmation is not True else stage
    floor = _FLOOR.get(str(job.get("app_status") or ""), -1)
    if step == "opened":
        st.observed.pop(job["id"], None)
    prev = st.stages.get(job["id"], "")
    if not st.advance(job["id"], step, RANK, floor):
        return {"ok": True, "ignored": True}
    if step != "opened":
        text = clean_note(note)
        store.set_application(job["id"], _STATUS[step], "browser extension" + (f": {text}" if text else ""))
        queue.remove(store, job["id"])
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
