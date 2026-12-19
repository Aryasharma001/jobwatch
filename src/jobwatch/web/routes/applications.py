"""Applications: GET /applications (ledger with status filter) and GET /applications.csv (the tracker export, unchanged)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, List

from ... import engine
from ...queuesets import QueueSets
from ..routing import Req, Resp, safe_next
from ..ui.components import STATUS_LABELS
from ..views import applications as view
from . import _shared


def _when(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def _row(r: dict, ext_note: str = "") -> view.AppRow:
    return view.AppRow(job_id=int(r.get("job_id") or 0), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                       location=str(r.get("location") or ""), status=str(r.get("chip") or r.get("status") or ""),
                       note=ext_note or str(r.get("note") or ""), when=_when(r.get("time")), url=str(r.get("url") or ""),
                       verdict=str(r.get("apply_verdict") or ""), verdict_reason=str(r.get("apply_reason") or ""),
                       tier=str(r.get("tier") or ""), score=r.get("score"))


def applications_page(app: Any, req: Req) -> Resp:
    """The tracker. Chips and rows come from one queuesets snapshot, so a chip's number is the length of its list. A queued row that
    nothing works on is listed as Stalled, never as Queued."""
    status = req.q("status")
    status = status if status in STATUS_LABELS else ""
    try:
        sets = engine.queue_sets(app.store)
    except Exception:
        sets = QueueSets()
    now = datetime.now()
    today, week = now.strftime("%Y-%m-%d"), (now - timedelta(days=6)).strftime("%Y-%m-%d")
    done: List[str] = [str(r.get("time") or "")[:10] for r in sets.rows if r.get("status") == "SUBMITTED"]
    health, waiting = engine.ext_health(app.store), set(engine.ext_waiting_ids(app.store))
    note = health["text"] if health["banner"] else ""
    vm = view.ApplicationsVM(rows=tuple(_row(r, note if r["chip"] == "QUEUED" and int(r["job_id"]) in waiting else "")
                                        for r in sets.rows_for(status)), status=status, counts=dict(sets.chips),
                             submitted_today=sum(1 for d in done if d == today), submitted_week=sum(1 for d in done if d >= week),
                             ext_health=health if health["banner"] else None, next_url=safe_next(req.raw_target),
                             status_line=_shared.queue_status_line(app.store))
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
