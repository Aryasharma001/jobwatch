"""The apply funnel of the last 24 hours, for Copy diagnostics ("Funnel, last 24 hours") and one line on the dashboard: runs
started, what went out, what stopped in Needs you and why, per application site, the daily limit, and what waits in Needs you
now. Counts only: no job titles or companies (the question labels of the top groups are the employers' own words).

A job counts once in the period, by its last application row in it (Store.report_rows, as counts.night_counts); the reasons are
Needs you's own groups (ext.questions.category) plus "sign-in" (a site's window was signed out) and "opened, not confirmed"
(opened for you and closed without a confirmation)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from . import counts

WINDOW = timedelta(hours=24)
SITES = ("greenhouse", "lever", "ashby", "workday", "linkedin", "signed-in sites", "other")
REASONS = ("question", "essay", "captcha", "code", "sign-in", "opened", "other")
REASON_WORDS = {"question": "question", "essay": "essay", "captcha": "CAPTCHA", "code": "emailed code", "sign-in": "sign-in",
                "opened": "opened, not confirmed", "other": "other"}
_SIGN_IN = re.compile(r"\bnot signed in\b|\bsigned out\b|\bsign in to\b|\bsign-in\b", re.I)
TOP_GROUPS = 20


def reason_of(note: Any, apply_reason: Any = "") -> str:
    """The REASONS key of a NEEDS_HUMAN row."""
    from .applyqueue import OPENED_NOTE
    from .ext.questions import category
    text = str(note or "")
    if text == OPENED_NOTE:
        return "opened"
    if _SIGN_IN.search(text):
        return "sign-in"
    return category(note, apply_reason)


def site_of(row: Dict[str, Any]) -> str:
    """The SITES group of a job row ({source, url, apply_url})."""
    from . import sessions
    from .ext.reasons import vendor_of
    vendor = vendor_of(row)
    if vendor in SITES:
        return vendor
    try:
        if sessions.site_for_job(row):
            return "signed-in sites"
    except Exception:
        pass
    return "other"


def _blank() -> Dict[str, Any]:
    return {"attempts": 0, "submitted": 0, "confirmed": 0, "unconfirmed": 0, "by_you": 0, "needs": 0,
            "reasons": {k: 0 for k in REASONS}, "skipped": 0, "errors": 0, "no_browser": 0}


def last_24h(store, now: Optional[datetime] = None) -> Dict[str, Any]:
    """{since, until, total: {...}, sites: {group: {...}}} with the counts of _blank() for the 24 hours up to `now`."""
    until = now or datetime.now()
    since = until - WINDOW
    lo, hi = since.isoformat(timespec="seconds"), (until + timedelta(seconds=1)).isoformat(timespec="seconds")
    total, sites = _blank(), {g: _blank() for g in SITES}
    for r in store.started_since(lo):
        total["attempts"] += 1
        sites[site_of(r)]["attempts"] += 1
    for r in store.report_rows(lo, hi):
        b = counts.bucket_of(r)
        for c in (total, sites[site_of(r)]):
            if b in ("sent_confirmed", "sent_unconfirmed", "marked_by_you"):
                c["submitted"] += 1
                c[{"sent_confirmed": "confirmed", "sent_unconfirmed": "unconfirmed", "marked_by_you": "by_you"}[b]] += 1
            elif b == "needs_you":
                c["needs"] += 1
                c["reasons"][reason_of(r.get("note"))] += 1
            elif b in ("skipped", "error", "no_browser"):
                c[{"skipped": "skipped", "error": "errors", "no_browser": "no_browser"}[b]] += 1
    return {"since": lo, "until": until.isoformat(timespec="seconds"), "total": total, "sites": sites}


def waiting_now(store, sets: Any = None) -> Dict[str, Any]:
    """Needs you now: {total, reasons: {REASONS key: jobs}, after_run (a browser run reached the form), without_run}."""
    from . import engine
    sets = sets if sets is not None else engine.queue_sets(store)
    rows = sets.rows_for("NEEDS_HUMAN")
    reasons = {k: 0 for k in REASONS}
    for r in rows:
        reasons[reason_of(r.get("note"), r.get("apply_reason"))] += 1
    ids = [int(r["job_id"]) for r in rows]
    ran = store.jobs_with_events(ids, ("started", "opened")) if ids else set()
    return {"total": len(ids), "reasons": reasons, "after_run": len(ran), "without_run": len(ids) - len(ran)}


def top_reason(reasons: Dict[str, int]) -> str:
    best = max(REASONS, key=lambda k: (reasons.get(k, 0), -REASONS.index(k)))
    return REASON_WORDS[best] if reasons.get(best) else ""


def _reasons_text(reasons: Dict[str, int]) -> str:
    parts = ["%s %d" % (REASON_WORDS[k], n) for k, n in reasons.items() if n]
    return " (" + ", ".join(parts) + ")" if parts else ""


def _site_line(name: str, c: Dict[str, Any]) -> str:
    values = (name, c["attempts"], c["submitted"], c["confirmed"], c["unconfirmed"], c["by_you"], c["needs"],
              _reasons_text(c["reasons"]), c["skipped"], c["errors"], c["no_browser"])
    return ("%s: %d runs started, %d submitted (confirmed %d, not confirmed %d, marked by you %d), %d parked in Needs you%s, "
            "%d skipped, %d errors, %d without a browser" % values)


def text(f: Dict[str, Any], limit: Optional[Dict[str, Any]], waiting: Dict[str, Any], groups: Iterable[Any],
         held: Optional[int] = None) -> List[str]:
    """The Diagnostics section. `limit`: counts.today_counts; `held`: jobs ready to go that the daily limit holds back."""
    t = f["total"]
    lines = ["From %s to %s." % (f["since"].replace("T", " ")[:16], f["until"].replace("T", " ")[:16]),
             _site_line("All sites", t)]
    lines += ["  " + _site_line(name, f["sites"][name]) for name in SITES
              if any(f["sites"][name][k] for k in ("attempts", "submitted", "needs", "skipped", "errors", "no_browser"))]
    if limit:
        stops = limit["cap"] > 0 and limit["left"] <= 0
        lines.append("Daily limit: %d a day. This cap day (since %s) %d %s counted toward it, %d left; %s." % (
            limit["cap"], str(limit.get("since") or "")[11:16] or "midnight", limit["applied"],
            "application" if limit["applied"] == 1 else "applications", limit["left"],
            "it stops new applications until the next cap day" if stops else "it is not stopping the queue"))
    if held is not None:
        lines.append("Ready to go but held back by the daily limit: %d." % held)
    lines.append("Needs you now: %d%s. %d of them were parked after a browser run reached the form, %d without one (jobwatch "
                 "saw what was missing before opening it)." % (waiting["total"], _reasons_text(waiting["reasons"]),
                                                              waiting["after_run"], waiting["without_run"]))
    groups = list(groups or [])[:TOP_GROUPS]
    if groups:
        lines.append("The questions holding the most jobs (top %d):" % len(groups))
        for g in groups:
            label = " ".join(str(g.label).split())
            shown = label[:60] + ("..." if len(label) > 60 else "")
            lines.append('  %d %s  "%s"%s' % (len(g.job_ids), "job" if len(g.job_ids) == 1 else "jobs", shown,
                                              ", sensitive" if g.sensitive else ""))
    return lines


def dashboard_line(f: Dict[str, Any], held: int) -> str:
    t = f["total"]
    why = top_reason(t["reasons"])
    return "Last 24 hours: %d submitted, %d parked in Needs you%s, %d waiting for the daily limit." % (
        t["submitted"], t["needs"], " (top reason: %s)" % why if why else "", held)


def held_by_limit(plan: Optional[Dict[str, Any]]) -> int:
    """Jobs ready to go that the daily limit holds back now (forecast.tonight: its ready and retry jobs once nothing is left)."""
    if not isinstance(plan, dict):
        return 0
    left = (plan.get("cap") or {}).get("left")
    return int(plan.get("ready") or 0) + int(plan.get("retries") or 0) if left is not None and int(left) <= 0 else 0
