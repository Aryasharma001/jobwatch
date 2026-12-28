"""Applications: GET /applications (ledger with status and outcome filters) and GET /applications.csv (the tracker export: the
outcome columns come last, after the earlier ones)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ... import counts, engine, outcomes
from ...queuesets import QueueSets
from ..routing import Req, Resp, safe_next
from ..ui.components import STATUS_LABELS
from ..views import _limits
from ..views import applications as view
from . import _shared


def _when(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def _row(r: dict, ext_note: str = "", cut: str = "") -> view.AppRow:
    return view.AppRow(job_id=int(r.get("job_id") or 0), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                       location=str(r.get("location") or ""), status=str(r.get("chip") or r.get("status") or ""),
                       note=ext_note or str(r.get("note") or ""), when=_when(r.get("time")), url=str(r.get("url") or ""),
                       verdict=str(r.get("apply_verdict") or ""), verdict_reason=str(r.get("apply_reason") or ""),
                       tier=str(r.get("tier") or ""), score=r.get("score"), outcome=str(r.get("outcome") or ""),
                       outcome_at=str(r.get("outcome_at") or ""), no_reply=outcomes.is_no_reply(r, cut))


def _insights(app: Any, days: int) -> Any:
    try:
        return outcomes.insights(app.store.applied_for_insights(), engine.clock(), days)
    except Exception:
        return None


def applications_page(app: Any, req: Req) -> Resp:
    """The tracker. Chips and rows come from one queuesets snapshot, so a chip's number is the length of its list. A queued row that
    nothing works on is listed as Stalled, never as Queued."""
    status = req.q("status")
    status = status if status in STATUS_LABELS else ""
    days = outcomes.followup_days(app.store)
    cut = outcomes.cutoff(days, engine.clock())
    outcome = req.q("outcome")
    outcome = outcome if outcome in outcomes.OUTCOMES or (outcome == outcomes.NO_REPLY and days) else ""
    try:
        sets = engine.queue_sets(app.store)
    except Exception:
        sets = QueueSets()
    now = datetime.fromtimestamp(engine.clock())
    try:
        today = counts.today_counts(app.store, now)
        week = counts.night_counts(app.store, now - timedelta(days=7), None)
        since = _limits.since_text(counts.cap_day(app.store, now), now)
    except Exception:
        today, week, since = None, None, "today"
    health, waiting = engine.ext_health(app.store), set(engine.ext_waiting_ids(app.store))
    note = health["text"] if health["banner"] else ""
    rows = [r for r in sets.rows_for(status) if not outcome or outcomes.matches(r, outcome, cut)]
    code, line = _shared.queue_blocker(app.store)
    vm = view.ApplicationsVM(rows=tuple(_row(r, note if r["chip"] == "QUEUED" and int(r["job_id"]) in waiting else "", cut)
                                        for r in rows), status=status, counts=dict(sets.chips),
                             today=view.Today(since=since, applied=int(today["applied"]), cap=int(today["cap"]),
                                              buckets=dict(today["buckets"])) if today else None,
                             submitted_week=int(week["submitted"]) if week else 0,
                             ext_health=health if health["banner"] else None, next_url=safe_next(req.raw_target),
                             status_line=line, status_code=code, outcome=outcome,
                             outcome_counts=outcomes.counts(sets.rows_for(), cut), followup_days=days,
                             insights=_insights(app, days))
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def applications_csv(app: Any, req: Req) -> Resp:
    path = app.store.export_tracker_csv()
    data = Path(path).read_bytes()
    return Resp(200, data, "text/csv; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="jobwatch-applications.csv"', "Cache-Control": "no-store"})


ROUTES = [
    ("GET", "/applications", applications_page),
    ("GET", "/applications.csv", applications_csv),
]
