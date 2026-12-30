"""Applications: GET /applications (ledger with status filters, view.PER_PAGE rows to a page) and GET /applications.csv (the
tracker export: every application, whatever page is shown)."""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ... import counts, engine, paths
from ...queuesets import QueueSets
from ..routing import Req, Resp, redirect
from ..ui.components import STATUS_LABELS
from ..views import _limits
from ..views._mvp import BUCKETS, note_text
from ..views import applications as view
from ..views import buckets as buckets_view
from ..views import proof as proof_view
from . import _mvp, _shared


def _when(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def _row(r: dict, ext_note: str = "") -> view.AppRow:
    return view.AppRow(job_id=int(r.get("job_id") or 0), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                       location=str(r.get("location") or ""), status=str(r.get("chip") or r.get("status") or ""),
                       note=ext_note or note_text(r.get("note")), when=_when(r.get("time")), url=str(r.get("url") or ""),
                       verdict=str(r.get("apply_verdict") or ""), verdict_reason=str(r.get("apply_reason") or ""),
                       tier=str(r.get("tier") or ""), score=r.get("score"))


def _page_number(req: Req) -> int:
    try:
        return max(1, int(req.q("page", "1")))
    except ValueError:
        return 1


def applications_page(app: Any, req: Req) -> Resp:
    """Applications by where they ended (views/buckets.py); with ?status= the list by status (the tracker, below)."""
    if not req.query or "bucket" in req.query:
        return buckets_page(app, req)
    return status_page(app, req)


def _item(r: dict, proof: bool = False) -> buckets_view.Item:
    return buckets_view.Item(job_id=int(r.get("job_id") or 0), title=str(r.get("title") or ""),
                             company=str(r.get("company") or ""),
                             when=_when(r.get("time")), note=note_text(r.get("note")), status=str(r.get("chip") or ""),
                             url=str(r.get("apply_url") or r.get("url") or ""), proof=proof)


def buckets_page(app: Any, req: Req) -> Resp:
    try:
        sets = engine.queue_sets(app.store)
    except Exception:
        sets = QueueSets()
    box = _mvp.inbox(app, sets)                                         # its ids are also what the badge counts with
    by = _mvp.bucket_rows(app.store, sets, _mvp.inbox_ids(box))
    counts = {k: len(v) for k, v in by.items()}
    keys = [k for k, _l in BUCKETS]
    bucket = req.q("bucket")
    if bucket not in keys:
        bucket = next((k for k in ("waiting", "applied", "sent_unconfirmed", "manual", "failed") if counts.get(k)), "waiting")
    rows = by.get(bucket, [])
    extra: dict = {}
    if bucket == "waiting":                                             # every job the chip counts, each in one list
        checks, held, rows = _mvp.waiting_parts(rows, box)
        extra = dict(groups=tuple(box.get("groups") or ()), more_groups=int(box.get("more") or 0),
                     checks=tuple((_item(r), k) for r, k in checks), held=tuple(_item(r) for r in held))
    pages = max(1, (len(rows) + buckets_view.PER_PAGE - 1) // buckets_view.PER_PAGE)
    page = min(_page_number(req), pages)
    shown = rows[(page - 1) * buckets_view.PER_PAGE:page * buckets_view.PER_PAGE]
    items = tuple(_item(r, proof=bucket == "applied" and _mvp.proof_record(app.store, int(r["job_id"])) is not None)
                  for r in shown)
    if bucket == "manual":
        extra["copy_text"] = buckets_view.answers_text(app._answers())
    code, line = _shared.queue_blocker(app.store)
    try:
        health = engine.ext_health(app.store)
    except Exception:
        health = {}
    vm = buckets_view.BucketsVM(bucket=bucket, counts=counts, items=items, page=page, pages=pages, status_code=code,
                                status_line=line, ext_health=health if health.get("banner") else None, **extra)
    return Resp(200, buckets_view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def proof_page(app: Any, req: Req, job_id: str) -> Resp:
    rec = _mvp.proof_record(app.store, int(job_id))
    if rec is None:
        return redirect("/job/%d" % int(job_id))             # no record (yet): the job's own page
    return Resp(200, proof_view.render(app._ctx(req.path), int(job_id), rec), headers={"Cache-Control": "no-store"})


SHOT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def proof_shot(app: Any, req: Req, job_id: str) -> Resp:
    """GET /applications/<id>/proof.jpg: the screenshot of the job's sent application. Only the file name of its record is used,
    and only a regular file inside paths.sent_screenshots_dir() is served (never a link, never a path out of it); else 404."""
    rec = _mvp.proof_record(app.store, int(job_id)) or {}
    name = os.path.basename(str(rec.get("screenshot") or "").replace("\\", "/"))
    ctype = SHOT_TYPES.get(os.path.splitext(name)[1].lower())
    if not ctype:
        return app.not_found()
    folder = paths.sent_screenshots_dir()
    p = folder / name
    try:
        if p.is_symlink() or not p.is_file() or p.resolve().parent != folder.resolve():
            return app.not_found()
        data = p.read_bytes()
    except OSError:
        return app.not_found()
    return Resp(200, data, ctype=ctype, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def status_page(app: Any, req: Req) -> Resp:
    """The tracker. Chips and rows come from one queuesets snapshot, so a chip's number is the length of its whole list (every
    page). A queued row that nothing works on is listed as Stalled, never as Queued. A page past the end shows the last page."""
    status = req.q("status")
    status = status if status in STATUS_LABELS else ""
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
    rows = sets.rows_for(status)
    pages = max(1, (len(rows) + view.PER_PAGE - 1) // view.PER_PAGE)
    page = min(_page_number(req), pages)
    shown = rows[(page - 1) * view.PER_PAGE:page * view.PER_PAGE]
    code, line = _shared.queue_blocker(app.store)
    vm = view.ApplicationsVM(rows=tuple(_row(r, note if r["chip"] == "QUEUED" and int(r["job_id"]) in waiting else "")
                                        for r in shown), status=status, counts=dict(sets.chips),
                             today=view.Today(since=since, applied=int(today["applied"]), cap=int(today["cap"]),
                                              buckets=dict(today["buckets"])) if today else None,
                             submitted_week=int(week["submitted"]) if week else 0,
                             ext_health=health if health["banner"] else None, next_url=view.list_url(status, page),
                             status_line=line, status_code=code, page=page, pages=pages)
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def applications_csv(app: Any, req: Req) -> Resp:
    path = app.store.export_tracker_csv()
    data = Path(path).read_bytes()
    return Resp(200, data, "text/csv; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="jobwatch-applications.csv"', "Cache-Control": "no-store"})


ROUTES = [
    ("GET", "/applications", applications_page),
    ("GET", re.compile(r"/applications/(\d+)/proof"), proof_page),
    ("GET", re.compile(r"/applications/(\d+)/proof\.jpg"), proof_shot),
    ("GET", "/applications.csv", applications_csv),
]
