"""Applied: GET /applications (every job you applied to, view.PER_PAGE rows to a page, filter how=confirmed|submit pressed|marked
by you) and GET /applied.csv (Store.export_applied_csv: one row per applied job, oldest first). GET /applications.csv, the old
tracker address, now downloads the same file."""
from __future__ import annotations

from typing import Any, Dict, List

from ..routing import Req, Resp, redirect
from ..views import applications as view
from ..views._mvp import note_text

APPLIED = ("SUBMITTED", "UNCONFIRMED")
MARKED_NOTE = "marked as applied by you"


def recorded_how(status: str, note: str) -> str:
    """The same three answers as the CSV's recorded_how (db.export_applied_csv)."""
    if status == "UNCONFIRMED":
        return "submit pressed"
    if status == "SUBMITTED" and not str(note or "").startswith(MARKED_NOTE):
        return "confirmed"
    return "marked by you"


def _when(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def applied_rows(store: Any) -> List[Dict[str, Any]]:
    """Jobs whose latest application row is Submitted or Unconfirmed, newest first, then jobs marked applied with no row."""
    rows = [r for r in store.list_applications() if str(r.get("status") or "") in APPLIED]
    have = {int(r["job_id"]) for r in rows}
    try:
        extra = store.list_jobs(states=["applied_manually"], tiers=["strong", "stretch", "other", "excluded"], limit=5000)
    except Exception:
        extra = []
    rows += [dict(j, job_id=int(j["id"]), status="", note="", time=j.get("first_seen"))
             for j in extra if int(j["id"]) not in have]
    return rows


def _confirmation(store: Any, job_id: int) -> str:
    try:
        events = store.application_events(job_id)
    except Exception:
        return ""
    for e in reversed(events):
        if e.get("kind") == "confirmation":
            return note_text(e.get("text"))
    return ""


def applications_page(app: Any, req: Req) -> Resp:
    store = app.store
    rows = applied_rows(store)
    for r in rows:
        r["how"] = recorded_how(str(r.get("status") or ""), str(r.get("note") or ""))
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["how"]] = counts.get(r["how"], 0) + 1
    how = req.q("how")
    how = how if how in view.HOW else ""
    shown = [r for r in rows if not how or r["how"] == how]
    pages = max(1, (len(shown) + view.PER_PAGE - 1) // view.PER_PAGE)
    try:
        page = min(max(1, int(req.q("page", "1"))), pages)
    except ValueError:
        page = 1
    part = shown[(page - 1) * view.PER_PAGE:page * view.PER_PAGE]
    try:
        store.prefetch_events([int(r["job_id"]) for r in part if r["how"] == "confirmed"])
    except Exception:
        pass
    items = tuple(view.AppliedRow(job_id=int(r["job_id"]), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                                  location=str(r.get("location") or ""), how=r["how"], when=_when(r.get("time")),
                                  url=str(r.get("url") or r.get("apply_url") or ""),
                                  confirmation=_confirmation(store, int(r["job_id"])) if r["how"] == "confirmed" else "")
                  for r in part)
    vm = view.AppliedVM(rows=items, how=how, counts=counts, page=page, pages=pages)
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def applied_csv(app: Any, req: Req) -> Resp:
    return Resp(200, app.store.export_applied_csv(), "text/csv; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="jobwatch-applied.csv"', "Cache-Control": "no-store"})


ROUTES = [
    ("GET", "/applications", applications_page),
    ("GET", "/applied.csv", applied_csv),
    ("GET", "/applications.csv", lambda app, req: redirect("/applied.csv")),
]
