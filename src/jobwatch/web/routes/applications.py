"""Applications: GET /applications (ledger with status filter) and GET /applications.csv (the tracker export, unchanged)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, List

from ...models import APP_STATUSES
from ..routing import Req, Resp
from ..views import applications as view


def _when(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def _row(app: Any, r: dict) -> view.AppRow:
    jid = r.get("job_id") or r.get("id")
    try:
        job = (app.store.get_job(int(jid)) or {}) if jid is not None else {}
    except Exception:
        job = {}
    return view.AppRow(job_id=int(jid) if jid is not None else 0, title=str(r.get("title") or ""),
                       company=str(r.get("company") or ""), location=str(r.get("location") or ""),
                       status=str(r.get("status") or ""), note=str(r.get("note") or ""),
                       when=_when(r.get("time") or r.get("updated") or r.get("ts")), url=str(r.get("url") or ""),
                       verdict=str(job.get("apply_verdict") or ""), verdict_reason=str(job.get("apply_reason") or ""),
                       tier=str(r.get("tier") or ""), score=r.get("score"))


def applications_page(app: Any, req: Req) -> Resp:
    status = req.q("status")
    status = status if status in APP_STATUSES else ""
    try:
        rows = app.store.list_applications(status=status or None)
    except Exception:
        rows = []
    counts = app.stats().get("applications_by_status") or {}
    try:
        everything = rows if not status else app.store.list_applications()
    except Exception:
        everything = rows
    now = datetime.now()
    today, week = now.strftime("%Y-%m-%d"), (now - timedelta(days=6)).strftime("%Y-%m-%d")
    done: List[str] = [str(r.get("time") or "")[:10] for r in everything if r.get("status") == "SUBMITTED"]
    vm = view.ApplicationsVM(rows=tuple(_row(app, r) for r in rows), status=status, counts=dict(counts),
                             submitted_today=sum(1 for d in done if d == today), submitted_week=sum(1 for d in done if d >= week))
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
