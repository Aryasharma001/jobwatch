"""Jobs: GET / (the dashboard: ranked jobs, filters in the URL), GET /job/<id> (the job page), POST /job/<id>/<action> (applied,
saved, seen, dismissed), POST /job/<id>/not-interested and /not-interested/undo. HTTP in, HTTP out.

The dashboard reads one page of rows (Store.list_jobs), their count, the facet counts of the filters (Store.facet_counts) and the
two totals of its headline. Filters the store does not offer yet (ASSIST interface 4: place, dream) fall back quietly.
posted=1h|3h|6h|12h|24h|3d|7d|30d is the Posted window (the old since=1|3|7|30 days still works). web_words, web_place and
web_window fill the Search the web panel (else the profile does). told=<key> lists exactly the jobs one summary alert told
about (notify.told_key), whatever the other filters, except the ones you marked Not interested.
"""
from __future__ import annotations

import inspect
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ... import engine, notify
from ...db import norm_company
from ...discovery import boards
from ...discovery import query as site_query
from ...models import FAMILIES, LEVELS, NOT_INTERESTED_REASONS
from .. import app as webapp            # domain_taxonomy is looked up at call time (tests patch it on the module)
from .. import assist
from ..routing import Req, Resp, redirect, safe_next
from ..views import job_detail as detail_view
from ..views import jobs as view
from ..views._mvp import note_text, old_log_entry
from . import _mvp, _shared

DEFAULT_TIERS = ["strong", "stretch", "other"]
ALL_TIERS = DEFAULT_TIERS + ["excluded"]
VIEW_STATES = {"active": ["new", "seen", "saved", "applied_manually"], "saved": ["saved"], "dismissed": ["dismissed"]}
JOB_ACTIONS = ("applied", "dismissed", "saved", "seen")
MARKED_NOTE = "marked as applied by you"
NO_STORE = {"Cache-Control": "no-store"}
MAX_PICKS = 12
SINCE_DAYS = {"1": "24h", "3": "3d", "7": "7d", "30": "30d"}     # the old since=<days> addresses
WEB_WINDOW = "24h"
NEW_DREAM_HOURS = 24
NEW_DREAM_SHOWN = 5


# ---------------------------------------------------------------------------------------------------------- filters
def _many(req: Req, name: str, allowed: Optional[Sequence[str]] = None, limit: int = 60) -> Tuple[str, ...]:
    out: List[str] = []
    for v in req.query.get(name) or []:
        for part in str(v).split(","):
            part = part.strip()[:limit]
            if part and part not in out and (allowed is None or part in allowed):
                out.append(part)
    return tuple(out[:MAX_PICKS])


def parse_filters(req: Req) -> view.Filters:
    keys = list(webapp.domain_taxonomy()[0]) + [view.UNKNOWN_DOMAIN]
    sort = req.q("sort", "relevance")
    sort = "relevance" if sort in ("score", "relevance") else "newest" if sort == "newest" else "relevance"
    v = req.q("view", "active")
    return view.Filters(q=req.q("q").strip()[:100], family=_many(req, "family", FAMILIES), level=_many(req, "level", LEVELS),
                        domain=_many(req, "domain", keys), place=_many(req, "place"), location=req.q("location").strip()[:60],
                        company=req.q("company").strip()[:60], source=req.q("source").strip()[:40], remote=req.q("remote") == "1",
                        posted=_posted(req), dream=req.q("dream") == "1",
                        outside=req.q("outside") == "1", hide_applied=_hide_applied(req),
                        view=v if v in VIEW_STATES else "active", sort=sort,
                        told=req.q("told") if notify.told_time(req.q("told")) else "")


def _hide_applied(req: Req) -> bool:
    """On unless the URL turns it off: the form sends hide_applied=0 and, while the box is ticked, also hide_applied=1."""
    values = req.query.get("hide_applied") or []
    return not values or "1" in values


def _accepts(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == p.VAR_KEYWORD for p in params.values())


def _posted(req: Req) -> str:
    p = req.q("posted")
    return p if p in boards.WINDOW_KEYS else SINCE_DAYS.get(req.q("since"), "")


def _since(posted: str) -> Optional[str]:
    """The naive local time `posted` (a boards.WINDOW_KEYS window) reaches back to; Store compares it with jobs.sort_date."""
    secs = boards.SECONDS.get(posted) if posted in boards.WINDOW_KEYS else None
    return (datetime.now() - timedelta(seconds=secs)).isoformat(timespec="seconds") if secs else None


def store_filters(store: Any, f: view.Filters) -> Tuple[Dict[str, Any], bool]:
    """(the Store.list_jobs keywords, whether the Dream companies filter is available). By default the companies you marked
    Not this company stay out (not on the Not interested view), and a picked Role or Domain also lists the jobs left out only
    because their role is not one of your targets; Show jobs outside my filters shows everything. The jobs of one alert (told)
    leave out only the ones you marked Not interested (and their companies)."""
    if f.told:
        return dict(told=f.told, tiers=ALL_TIERS, states=list(VIEW_STATES["active"]), hide_suppressed=True), False
    kw: Dict[str, Any] = dict(tiers=ALL_TIERS if f.outside else DEFAULT_TIERS, states=list(VIEW_STATES[f.view]), q=f.q or None,
                              family=list(f.family) or None, level=list(f.level) or None, domain=list(f.domain) or None,
                              location=f.location or None, company=f.company or None, source=f.source or None,
                              remote=True if f.remote else None, since=_since(f.posted), hide_applied=f.hide_applied or None,
                              hide_suppressed=None if f.outside or f.view == "dismissed" else True,
                              role_open=None if f.outside else True)
    if f.place:
        if _accepts(store.list_jobs, "place"):
            kw["place"] = list(f.place)
        elif not f.location:
            kw["location"] = f.place[0]                 # until the store has place facets: the first place as free text
    dream_ok = _accepts(store.list_jobs, "dream")
    if f.dream and dream_ok:
        kw["dream"] = True
    return {k: v for k, v in kw.items() if v is not None}, dream_ok


def _int(v: Any) -> Optional[int]:
    try:
        return None if v is None or isinstance(v, bool) else int(v)
    except (TypeError, ValueError):
        return None


def facets(store: Any, kw: Mapping[str, Any]) -> Dict[str, Dict[str, int]]:
    fn = getattr(store, "facet_counts", None)
    if fn is None:
        return {}
    try:
        got = fn(**kw) or {}
    except Exception:
        return {}
    out: Dict[str, Dict[str, int]] = {}
    for key in ("family", "domain", "place", "level"):
        part = got.get(key) if isinstance(got, Mapping) else None
        if isinstance(part, Mapping):
            out[key] = {str(k): int(n) for k, n in part.items() if _int(n) is not None}
    return out


def coverage(store: Any) -> Optional[view.Coverage]:
    """engine.coverage (ASSIST interface 7) as a view value; None while the engine does not give that shape."""
    fn = getattr(engine, "coverage", None)
    if fn is None:
        return None
    try:
        c = fn(store)
    except Exception:
        return None
    if not isinstance(c, Mapping) or "total" not in c:
        return None
    failed = tuple((str(x.get("company") or ""), str(x.get("source") or ""), str(x.get("why") or ""))
                   for x in (c.get("failed") or ()) if isinstance(x, Mapping))
    return view.Coverage(checked=_int(c.get("checked")) or 0, total=_int(c.get("total")) or 0,
                         oldest_minutes=_int(c.get("oldest_minutes")), failed=failed,
                         dream_minutes=_int(c.get("dream_checked_minutes")), next_minutes=_int(c.get("next_scan_minutes")))


class Dreams:
    """Which rows are at one of your Dream companies: one read of the list per page (Store.dream_companies), matched by board and
    by name; Store.is_dream per row when only that exists."""

    def __init__(self, store: Any):
        self.store, self.names, self.boards, self.each = store, set(), set(), None
        fn = getattr(store, "dream_companies", None)
        if fn is not None:
            try:
                for d in fn() or []:
                    d = d if isinstance(d, Mapping) else vars(d)
                    if d.get("name") or d.get("company"):
                        self.names.add(norm_company(str(d.get("name") or d.get("company"))))
                    if d.get("token"):
                        self.boards.add((str(d.get("source") or d.get("ats") or ""), str(d.get("token")).lower()))
                return
            except Exception:
                pass
        self.each = getattr(store, "is_dream", None)

    def __call__(self, row: Mapping[str, Any]) -> bool:
        if isinstance(row.get("dream"), (bool, int)):
            return bool(row["dream"])
        if self.each is not None:
            try:
                return bool(self.each(company=str(row.get("company") or ""), source=str(row.get("source") or ""),
                                      token=str(row.get("token") or "")))
            except Exception:
                return False
        return ((str(row.get("source") or ""), str(row.get("token") or "").lower()) in self.boards
                or norm_company(str(row.get("company") or "")) in self.names)


def new_at_dreams(store: Any, kw: Mapping[str, Any], f: view.Filters, page: int) -> Tuple[List[Dict[str, Any]], bool]:
    """(the dream-company roles first seen in the last NEW_DREAM_HOURS that pass the dashboard's filters, newest first, at most
    NEW_DREAM_SHOWN; whether there are more), for the first page of active jobs only (Store.new_dream_jobs)."""
    fn = getattr(store, "new_dream_jobs", None)
    if fn is None or f.view != "active" or page != 1:
        return [], False
    since = (datetime.now() - timedelta(hours=NEW_DREAM_HOURS)).isoformat(timespec="seconds")
    try:
        rows = list(fn(since, limit=NEW_DREAM_SHOWN + 1, **{k: v for k, v in kw.items() if k != "dream"}) or [])
    except Exception:
        return [], False
    return rows[:NEW_DREAM_SHOWN], len(rows) > NEW_DREAM_SHOWN


def my_words(store: Any, profile: Any) -> List[str]:
    """Your core stack words, then every other skill from your resume (once each)."""
    out: List[str] = []
    for w in _mvp.stack_words(store, profile) + _mvp.skills(store, profile):
        if w.lower() not in {x.lower() for x in out}:
            out.append(w)
    return out


def matched_skills(row: Mapping[str, Any], words: Sequence[str]) -> List[str]:
    if not words:
        return []
    from ... import matching
    text = "%s\n%s" % (row.get("title") or "", row.get("description") or "")
    try:
        return list(matching.stack_hits(text, list(words)))[:view.SKILLS_SHOWN]
    except Exception:
        return []


def web_search(req: Req, profile: Any, f: view.Filters) -> view.WebSearch:
    """The Search the web panel: each of the words and place from the URL, else from the profile; the window from the URL,
    else the Posted filter's, else the past day. jobwatch only builds the links; the person's browser opens them."""
    d = boards.search_defaults(profile)
    asked = any(k in req.query for k in ("web_words", "web_place", "web_window"))
    words = boards.clean(req.q("web_words")) if "web_words" in req.query else d["keywords"]
    place = (boards.clean(req.q("web_place")) if "web_place" in req.query else
             d["location"] or ("Remote" if d["remote"] else ""))
    window = req.q("web_window") if req.q("web_window") in boards.WINDOW_KEYS else f.posted or WEB_WINDOW
    careers = tuple(boards.google_link("careers", label, q, window) for label, q in site_query.careers_queries(words, place))
    groups = [("Careers pages", careers)] + [(label, tuple(links)) for label, links in boards.web_links(words, place, window)]
    return view.WebSearch(words=words, place=place, window=window, groups=tuple(g for g in groups if g[1]), open=asked)


def _page_number(req: Req) -> int:
    try:
        return max(1, int(req.q("page", "1")))
    except ValueError:
        return 1


def _count(store: Any, **kw: Any) -> int:
    try:
        return int(store.count_jobs(**kw))
    except Exception:
        return 0


def dashboard(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/setup")
    store, profile = app.store, engine.load_profile()
    f = parse_filters(req)
    kw, dream_ok = store_filters(store, f)
    labels = webapp.domain_taxonomy()[1]
    total = _count(store, **kw)
    pages = max(1, (total + view.PER_PAGE - 1) // view.PER_PAGE)
    page = min(_page_number(req), pages)
    rows = store.list_jobs(sort="score" if f.sort == "relevance" else "newest", limit=view.PER_PAGE,
                           offset=(page - 1) * view.PER_PAGE, **kw)
    dreams, words = Dreams(store), my_words(store, profile)
    jobs = tuple(view.job_row(r, labels, dream=dreams(r), skills=matched_skills(r, words)) for r in rows)
    got = {} if f.told else facets(store, kw)
    every = view.Filters(hide_applied=False)                # the jobs that fit you, the ones you applied to too
    fit_total = total if f == every else _count(store, **store_filters(store, every)[0])
    pinned, more = ([], False) if f.told else new_at_dreams(store, kw, f, page)
    told_hidden = _count(store, told=f.told, tiers=ALL_TIERS) - total if f.told else 0
    answers = _mvp.load_answers()
    yoe = getattr(profile, "yoe", None)
    vm = view.DashVM(filters=f, jobs=jobs, total=total, fit_total=fit_total, found_total=int(app.stats().get("total") or 0),
                     page=page, now=time.time(), next_url=req.raw_target,
                     yoe=float(yoe) if isinstance(yoe, (int, float)) else None,
                     facets=got, counts_known=bool(got), domain_labels=tuple(labels.items()), coverage=coverage(store),
                     copy_text=assist.answers_text(answers), missing=tuple(_mvp.setup_missing(store, profile, answers)),
                     dream_known=dream_ok, dream_new=tuple(view.job_row(r, labels, dream=True) for r in pinned),
                     dream_more=more, port_note=_shared.port_note(req), web=web_search(req, profile, f), told_hidden=told_hidden)
    return Resp(200, view.render(app._ctx(req.path), vm), headers=NO_STORE)


# ---------------------------------------------------------------------------------------------------------- job page
def timeline(store: Any, job: Mapping[str, Any]) -> Tuple[detail_view.TimelineEntry, ...]:
    """Every application row of the job, newest first (Store.application_history); the latest status get_job() reports when
    the history cannot be read."""
    try:
        rows = store.application_history(int(job["id"]))
        return tuple(detail_view.TimelineEntry(str(r.get("time") or ""), str(r.get("status") or ""), note_text(r.get("note")))
                     for r in rows)
    except Exception:
        if job.get("app_status"):
            return (detail_view.TimelineEntry(str(job.get("app_time") or ""), str(job["app_status"]),
                                              note_text(job.get("app_note"))),)
        return ()


def application_log(store: Any, job: Mapping[str, Any]) -> Tuple[detail_view.LogEntry, ...]:
    """The job's application log, oldest first, without the entries of lanes jobwatch no longer has (old_log_entry)."""
    try:
        events = store.application_events(int(job["id"]))
    except Exception:
        return ()
    return tuple(detail_view.LogEntry(str(e.get("time") or ""), str(e.get("via") or ""), str(e.get("kind") or ""),
                                      note_text(e.get("text")), str((e.get("data") or {}).get("url") or "")
                                      if e.get("kind") == "confirmation" else "") for e in events
                 if not old_log_entry(e.get("kind"), e.get("text")))


def related(store: Any, job: Mapping[str, Any], labels: Mapping[str, str]) -> Tuple[view.JobRow, ...]:
    if not job.get("company"):
        return ()
    try:
        rows = store.list_jobs(company=str(job["company"]), tiers=DEFAULT_TIERS, sort="score", limit=6)
    except Exception:
        return ()
    return tuple(view.job_row(r, labels) for r in rows if r.get("id") != job.get("id"))[:5]


def job_page(app: Any, req: Req, jid: str) -> Resp:
    j = app.store.get_job(int(jid))
    if not j:
        return app.not_found()
    labels = webapp.domain_taxonomy()[1]
    profile = engine.load_profile()
    row = view.job_row(j, labels, dream=Dreams(app.store)(j), skills=matched_skills(j, my_words(app.store, profile)))
    yoe = getattr(profile, "yoe", None)
    vm = detail_view.JobDetail(job=row, now=time.time(), description=str(j.get("description") or "").strip(),
                               timeline=timeline(app.store, j), log=application_log(app.store, j),
                               related=related(app.store, j, labels), copy_text=assist.answers_text(_mvp.load_answers()),
                               yoe=float(yoe) if isinstance(yoe, (int, float)) else None, port_note=_shared.port_note(req))
    return Resp(200, detail_view.render(app._ctx(req.path), vm), headers=NO_STORE)


# ------------------------------------------------------------------------------------------------------------ actions
def job_action(app: Any, req: Req, jid_s: str, action: str) -> Resp:
    """State changes and I applied; redirect to next."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/"))
    j = app.store.get_job(jid)
    if not j:
        return app.not_found()
    if action == "dismissed":
        return not_interested(app, req, jid_s)
    if action in ("seen", "saved"):
        was = str(j.get("state") or "")
        if was == "dismissed":
            app.store.restore_job(jid)
        app.store.set_job_state(jid, action)
        text = "Saved." if action == "saved" else {"dismissed": "Restored.", "saved": "Unsaved."}.get(was, "")
        if text:
            app.flash(text)
    elif action == "applied":
        if j.get("state") == "dismissed":
            app.store.restore_job(jid)
        app.store.set_job_state(jid, "applied_manually")
        if str(j.get("app_status") or "") not in ("SUBMITTED", "UNCONFIRMED"):
            app.store.set_application(jid, "SUBMITTED", MARKED_NOTE, via="you")
        app.flash("Marked as applied. It is on your Applied list.", "ok")
    return redirect(nxt)


def not_interested(app: Any, req: Req, jid_s: str) -> Resp:
    """POST /job/<id>/not-interested (also the legacy /dismissed): reason (optional, one of models.NOT_INTERESTED_REASONS) and
    company=1 (also hide every job at that company). The flash carries an Undo."""
    jid = int(jid_s)
    nxt = safe_next(req.f("next", "/"))
    job = app.store.get_job(jid)
    if not job:
        return app.not_found()
    reason = req.f("reason") if req.f("reason") in dict(NOT_INTERESTED_REASONS) else ""
    company = str(job.get("company") or "")
    added = False
    if req.f("company") == "1" and norm_company(company):
        res = app.store.reject_company(jid, reason)
        added, changed = bool(res["added"]), bool(res["changed"])
    else:
        changed = app.store.reject_job(jid, reason)
    title = str(job.get("title") or "the job")
    if not changed and not added:
        app.flash("You already marked this job not interested.", "info")
        return redirect(nxt)
    fields = [("next", nxt)] + ([("unsuppress", norm_company(company))] if added else [])
    if added:
        msg = "Not interested in %s. You can let it back in under Settings, Companies you skip." % company
    else:
        msg = "Not interested: %s. Show Not interested on the Jobs page if you change your mind." % title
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
    return redirect(nxt)


ROUTES = [
    ("GET", "/", dashboard),
    ("POST", re.compile(r"/job/(\d+)/not-interested"), not_interested),
    ("POST", re.compile(r"/job/(\d+)/not-interested/undo"), undo_not_interested),
    ("GET", re.compile(r"/job/(\d+)"), job_page),
    ("POST", re.compile(r"/job/(\d+)/(" + "|".join(JOB_ACTIONS) + ")"), job_action),
]
