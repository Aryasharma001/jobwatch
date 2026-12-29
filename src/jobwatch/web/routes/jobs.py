"""Jobs area: GET /jobs (filters, pagination), GET /job/<id> (detail), POST /job/<id>/<action>,
POST /job/<id>/extension[/cancel] (the browser extension's queue) and POST /job/<id>/outcome (what happened after applying).
HTTP in, HTTP out.

Filter parsing, listing and the POST actions are copied from the legacy App handlers so query parameters, form fields, flashes and
redirects behave exactly as before; only the rendering moved to views/jobs.py and views/job_detail.py.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Mapping, Tuple

from ... import engine, outcomes
from ...apply import linkedin
from ...ext import queue as ext_queue
from ...db import norm_company
from ...models import FAMILIES, NOT_INTERESTED_REASONS
from .. import app as webapp            # domain_taxonomy is looked up at call time (tests patch it on the module)
from ..routing import Req, Resp, redirect, safe_next
from ..views import _again
from ..views import job_detail as detail_view
from ..views import jobs as jobs_view
from . import _shared
from . import sessions as sessions_routes

PER_PAGE = 25
TIER_SETS = {"fit": ["strong", "stretch"], "strong": ["strong"], "stretch": ["stretch"], "all": ["strong", "stretch", "other"]}
VIEW_STATES = {"active": ["new", "seen", "saved", "applied_manually"], "saved": ["saved"], "applied": ["applied_manually"],
               "dismissed": ["dismissed"], "all": None}
VERDICTS = ("auto", "assist", "alert")
JOB_ACTIONS = ("apply", "applied", "dismissed", "saved", "seen")
NO_STORE = {"Cache-Control": "no-store"}


def job_filters(req: Req) -> jobs_view.JobFilters:
    """The legacy App._job_filters: every value validated or clipped, unknown values fall back to the defaults."""
    tier, view, sort = req.q("tier", "fit"), req.q("view", "active"), req.q("sort", "score")
    keys = webapp.domain_taxonomy()[0]
    return jobs_view.JobFilters(
        q=req.q("q").strip()[:100], tier=tier if tier in TIER_SETS else "fit", location=req.q("location").strip()[:60],
        level=req.q("level").strip()[:20], family=req.q("family") if req.q("family") in FAMILIES else "",
        company=req.q("company").strip()[:60], source=req.q("source").strip()[:40], remote="1" if req.q("remote") == "1" else "",
        since=req.q("since") if req.q("since") in ("1", "3", "7", "30") else "",
        domain=req.q("domain") if req.q("domain") in keys else "", view=view if view in VIEW_STATES else "active",
        sort=sort if sort in ("score", "newest") else "score", verdict=req.q("verdict") if req.q("verdict") in VERDICTS else "")


def store_filters(f: jobs_view.JobFilters, now: datetime) -> Dict[str, Any]:
    since = (now - timedelta(days=int(f.since))).isoformat(timespec="seconds") if f.since else None
    kw: Dict[str, Any] = dict(tiers=TIER_SETS[f.tier], states=VIEW_STATES[f.view], q=f.q or None, company=f.company or None,
                              source=f.source or None, location=f.location or None, level=f.level or None,
                              family=f.family or None, remote=True if f.remote else None, since=since)
    if f.domain:
        kw["domain"] = f.domain
    return kw


def list_jobs(store: Any, f: jobs_view.JobFilters, kw: Mapping[str, Any], page: int) -> Tuple[List[dict], int]:
    """One page of rows and the total. A store without the verdict filter is filtered here (as the legacy handler did)."""
    offset = (page - 1) * PER_PAGE
    if not f.verdict:
        return store.list_jobs(sort=f.sort, limit=PER_PAGE, offset=offset, **kw), store.count_jobs(**kw)
    try:
        return (store.list_jobs(sort=f.sort, limit=PER_PAGE, offset=offset, verdict=f.verdict, **kw),
                store.count_jobs(verdict=f.verdict, **kw))
    except TypeError:
        rows = [r for r in store.list_jobs(sort=f.sort, limit=2000, **kw) if r.get("apply_verdict") == f.verdict]
        return rows[offset:offset + PER_PAGE], len(rows)


def applyable_check(app: Any) -> Callable[[str], bool]:
    """app.applyable() without asking the source registry once per row."""
    info = app.source_info()
    linkedin_on = app.applyable(linkedin.SOURCE)

    def check(source: str) -> bool:
        if source == linkedin.SOURCE:
            return linkedin_on
        entry = info.get(source)
        if entry is None:
            return False
        return bool(entry.get("applyable") if isinstance(entry, dict) else getattr(entry, "applyable", False))
    return check


def my_domains(labels: Mapping[str, str]) -> Dict[str, str]:
    try:
        keys = engine.load_profile().domains or []
    except Exception:
        keys = []
    return {k: labels[k] for k in keys if k in labels}


def _page_number(req: Req) -> int:
    try:
        return max(1, int(req.q("page", "1")))
    except ValueError:
        return 1


def jobs_page(app: Any, req: Req) -> Resp:
    f = job_filters(req)
    page = _page_number(req)
    kw = store_filters(f, datetime.now())
    labels = webapp.domain_taxonomy()[1]
    mine = my_domains(labels)
    hidden = 0
    if f.tier == "fit":
        try:
            hidden = int(app.store.count_jobs(**dict(kw, tiers=["other"])))
        except Exception:
            hidden = 0
    check = applyable_check(app)
    rows, total = list_jobs(app.store, f, kw, page)
    vm = jobs_view.JobsPage(filters=f, jobs=tuple(jobs_view.job_row(r, mine, check(str(r.get("source") or ""))) for r in rows),
                            total=int(total), page=page, per_page=PER_PAGE, now=time.time(), next_url=req.raw_target,
                            sources=tuple(sorted(app.source_info())), domain_labels=tuple(labels.items()), hidden_other=hidden)
    ctx = app._ctx(req.path)
    return Resp(200, jobs_view.render(ctx, vm), headers=NO_STORE)


def timeline(store: Any, job: Mapping[str, Any]) -> Tuple[detail_view.TimelineEntry, ...]:
    """Every application row of the job, newest first (Store.application_history); a Submit marker row a newer row followed
    is a past marker (TimelineEntry.past_marker). Falls back to the latest status that get_job() reports when the history
    cannot be read."""
    from ...applyqueue import SUBMIT_CLICKED_NOTE
    try:
        rows = store.application_history(int(job["id"]))
        return tuple(detail_view.TimelineEntry(str(r.get("time") or ""), str(r.get("status") or ""), str(r.get("note") or ""),
                                               past_marker=i > 0 and r.get("status") == "UNCONFIRMED"
                                               and r.get("note") == SUBMIT_CLICKED_NOTE)
                     for i, r in enumerate(rows))
    except Exception:
        if job.get("app_status"):
            return (detail_view.TimelineEntry(str(job.get("app_time") or ""), str(job["app_status"]), str(job.get("app_note") or "")),)
        return ()


def application_log(store: Any, job: Mapping[str, Any]) -> Tuple[Tuple[detail_view.LogEntry, ...], Tuple[detail_view.SentRow, ...]]:
    """The job's application log (oldest first) and the rows of its newest answer summary."""
    try:
        events = store.application_events(int(job["id"]))
    except Exception:
        return (), ()
    log = tuple(detail_view.LogEntry(str(e.get("time") or ""), str(e.get("via") or ""), str(e.get("kind") or ""),
                                     str(e.get("text") or ""), str((e.get("data") or {}).get("url") or "")
                                     if e.get("kind") == "confirmation" else "") for e in events)
    sent: Tuple[detail_view.SentRow, ...] = ()
    for e in reversed(events):
        if e.get("kind") == "answer_summary":
            sent = tuple(detail_view.SentRow(str(r.get("label") or ""), str(r.get("source") or ""), str(r.get("basis") or ""),
                                             str(r.get("answer") or "") if not r.get("sensitive") else "", bool(r.get("filled")),
                                             r.get("verified") if isinstance(r.get("verified"), bool) else None,
                                             bool(r.get("sensitive")))
                         for r in (e.get("data") or {}).get("rows") or [] if isinstance(r, dict))
            break
    return log, sent


def related(store: Any, job: Mapping[str, Any], mine: Mapping[str, str]) -> Tuple[jobs_view.JobRow, ...]:
    if not job.get("company"):
        return ()
    try:
        rows = store.list_jobs(company=str(job["company"]), tiers=["strong", "stretch", "other"], sort="score", limit=6)
    except Exception:
        return ()
    return tuple(jobs_view.job_row(r, mine) for r in rows if r.get("id") != job.get("id"))[:5]


def job_page(app: Any, req: Req, jid: str) -> Resp:
    j = app.store.get_job(int(jid))
    if not j:
        return app.not_found()
    mine = my_domains(webapp.domain_taxonomy()[1])
    row = jobs_view.job_row(j, mine, app.applyable(str(j.get("source") or "")))
    paired = bool(_shared.ext_status(app.store).get("paired"))
    log, sent = application_log(app.store, j)
    site, session = sessions_routes.job_site(app.store, j)
    apply_site = sessions_routes.apply_site(app.store, j)
    vm = detail_view.JobDetail(job=row, now=time.time(), description=str(j.get("description") or "").strip(),
                               timeline=timeline(app.store, j), related=related(app.store, j, mine),
                               ext=_shared.ext_state(j, paired, _shared.ext_queued(app.store)), log=log, sent=sent,
                               outcome=detail_view.OutcomeState(can_set=applied(j), key=str(j.get("outcome") or ""),
                                                                when=str(j.get("outcome_at") or "")),
                               clicked=engine.submit_clicked(app.store, int(jid)), site=site, session=session,
                               apply_site=apply_site)
    ctx = app._ctx(req.path)
    return Resp(200, detail_view.render(ctx, vm), headers=NO_STORE)


def applied(job: Mapping[str, Any]) -> bool:
    """The job was applied to: latest application row SUBMITTED or UNCONFIRMED, or marked applied by hand."""
    return job.get("state") == "applied_manually" or job.get("app_status") in outcomes.APPLIED_STATUSES


def set_outcome(app: Any, req: Req, jid_s: str) -> Resp:
    """POST /job/<id>/outcome: outcome (interview, offer, rejected, withdrawn, or clear). Refused with a plain message for a job
    that was not applied to. Nothing is sent anywhere: it is a note for the person's own tracker."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/job/%d" % jid))
    job = app.store.get_job(jid)
    if not job:
        return app.not_found()
    key = req.f("outcome")
    if key not in outcomes.OUTCOMES and key != "clear":
        app.flash("Pick Interview, Offer, Rejected or Withdrawn.", "warn")
        return redirect(nxt)
    if not applied(job) or not app.store.set_outcome(jid, "" if key == "clear" else key):
        app.flash(outcomes.NOT_APPLIED + " Mark it applied first if you applied on the posting.", "warn")
        return redirect(nxt)
    if key == "clear":
        app.flash("Cleared what happened for this application.", "ok")
    else:
        app.flash("Recorded: %s. Only you see this; nothing was sent to anyone." % outcomes.LABELS[key], "ok")
    return redirect(nxt)


def job_action(app: Any, req: Req, jid_s: str, action: str) -> Resp:
    """The legacy App.job_action, unchanged in behaviour: state changes, mark applied, assisted apply; redirect to next."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/"))
    j = app.store.get_job(jid)
    if not j:
        return app.not_found()
    if action == "dismissed":
        return not_interested(app, req, jid_s)
    if action in ("seen", "saved"):
        was_dismissed = j.get("state") == "dismissed"
        if was_dismissed:
            app.store.restore_job(jid)
        app.store.set_job_state(jid, action)
        app.flash({"seen": "Restored.", "saved": "Saved."}[action])
        if was_dismissed:
            engine.APPLY.request_refill(app.store)
    elif action == "applied":
        app.store.set_job_state(jid, "applied_manually")
        app.store.set_application(jid, "SUBMITTED", "marked as applied by you", via="you")
        app.flash("Marked as applied. It is in your Applications tracker.")
        engine.APPLY.request_refill(app.store)
    elif action == "apply":
        if j.get("state") == "dismissed":
            app.flash("You marked this job not interested. Restore it first if you want to apply.", "warn")
        elif not app.applyable(j.get("source", "")):
            app.flash("jobwatch cannot fill applications on this site. Use Open posting and apply there.", "warn")
        elif not req.f(_again.FIELD) and engine.submit_clicked(app.store, jid):
            app.flash(_again.CLICKED_TEXT + ". Nothing was started: tick %s on the job's page to apply again." % _again.LABEL,
                      "warn")
        elif engine.APPLY.submit(app.store, jid, auto_submit=False, origin="ui"):
            app.flash("Starting the application. A browser window will open; watch the status at the top of the page.", "ok")
        else:
            app.flash("That application is already running or queued.", "info")
    return redirect(nxt)


def _withdraw(app: Any, ids: List[int]) -> None:
    """Take jobs out of every queue they may sit in: the extension's list, both apply lanes (a running one is stopped before
    its Submit click), then ask for a refill so the next best fit starts."""
    for i in ids:
        try:
            ext_queue.remove(app.store, i)
        except Exception:
            pass
        engine.APPLY.cancel(i)
    engine.APPLY.request_refill(app.store)


def not_interested(app: Any, req: Req, jid_s: str) -> Resp:
    """POST /job/<id>/not-interested (also the legacy /dismissed): reason (optional, one of models.NOT_INTERESTED_REASONS) and
    company=1 (also stop applying to that company by itself, and drop its other waiting applications). The flash carries an Undo."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/"))
    job = app.store.get_job(jid)
    if not job:
        return app.not_found()
    reason = req.f("reason") if req.f("reason") in dict(NOT_INTERESTED_REASONS) else ""
    company = str(job.get("company") or "")
    others: List[int] = []
    added = False
    if req.f("company") == "1" and norm_company(company):
        res = app.store.reject_company(jid, reason)
        others, added, changed = list(res["others"]), bool(res["added"]), bool(res["changed"])
    else:
        changed = app.store.reject_job(jid, reason)
    _withdraw(app, [jid] + others)
    title = str(job.get("title") or "the job")
    if not changed and not added:
        app.flash("You already marked this job not interested.", "info")
        return redirect(nxt)
    fields = [("next", nxt)] + ([("unsuppress", norm_company(company))] if added else [])
    if added:
        more = (" and %d other waiting application%s cancelled" % (len(others), "" if len(others) == 1 else "s")) if others else ""
        msg = "Not interested in %s%s. jobwatch will not apply there by itself." % (company, more)
    else:
        msg = "Not interested: %s. It is under Status: Not interested if you change your mind." % title
    app.flash(msg, "ok", undo=("/job/%d/not-interested/undo" % jid, tuple(fields)))
    return redirect(nxt)


def undo_not_interested(app: Any, req: Req, jid_s: str) -> Resp:
    """POST /job/<id>/not-interested/undo: only this job comes back (state, and its application row). unsuppress=<company> lifts
    the suppression the undone click added."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/"))
    if not app.store.get_job(jid):
        return app.not_found()
    restored = app.store.restore_job(jid)
    back = req.f("unsuppress")
    if back:
        app.store.unsuppress_company(back)
    app.flash("Restored." if restored else "That job was not marked not interested.", "ok" if restored else "info")
    engine.APPLY.request_refill(app.store)
    return redirect(nxt)


def send_to_extension(app: Any, req: Req, jid_s: str) -> Resp:
    """Queue the job for the paired extension (it picks it up from /api/ext/next). Off-limits sites are refused by ext.queue."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/job/%d" % jid))
    job = app.store.get_job(jid)
    if not job:
        return app.not_found()
    if job.get("state") == "dismissed":
        app.flash("You marked this job not interested. Restore it first if you want to send it to the extension.", "warn")
    elif not _shared.ext_status(app.store).get("paired"):
        app.flash("Pair the browser extension in Settings first.", "warn")
    elif ext_queue.add(app.store, jid):
        app.flash("Sent. Waiting for the extension: open its popup in Chrome or Edge.", "ok")
    elif ext_queue.off_limits(dict(job)):
        app.flash("The extension cannot take this job: its site is one jobwatch never automates. Open the posting and apply "
                  "there.", "warn")
    else:
        app.flash("The extension cannot take this job: its posting address is not a plain https site address. Open the "
                  "posting and apply there.", "warn")
    return redirect(nxt)


def cancel_extension(app: Any, req: Req, jid_s: str) -> Resp:
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/job/%d" % jid))
    if not app.store.get_job(jid):
        return app.not_found()
    ext_queue.remove(app.store, jid)
    app.flash("Taken back from the extension.", "ok")
    return redirect(nxt)


ROUTES = [
    ("GET", "/jobs", jobs_page),
    ("POST", re.compile(r"/job/(\d+)/extension"), send_to_extension),
    ("POST", re.compile(r"/job/(\d+)/extension/cancel"), cancel_extension),
    ("POST", re.compile(r"/job/(\d+)/not-interested"), not_interested),
    ("POST", re.compile(r"/job/(\d+)/not-interested/undo"), undo_not_interested),
    ("POST", re.compile(r"/job/(\d+)/outcome"), set_outcome),
    ("GET", re.compile(r"/job/(\d+)"), job_page),
    ("POST", re.compile(r"/job/(\d+)/(" + "|".join(JOB_ACTIONS) + ")"), job_action),
]
