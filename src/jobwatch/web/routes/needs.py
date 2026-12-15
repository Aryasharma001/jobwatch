"""Needs you: GET /needs-you (the queue, best fit first like the engine's apply order, ten to a page, plus the strong jobs on
sites jobwatch cannot fill), POST /needs-you/<id> (save answers, optionally remember them, apply again) and POST /needs-you/next
(the next waiting job into the visible assist lane, only on that explicit click)."""
from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, List

from ... import engine, sites
from ...apply.answers import label_regex
from ...ext import reasons
from ...queuesets import QueueSets
from ..routing import Req, Resp, redirect
from ..views import needs as view
from . import _shared

PER_PAGE = 10
ALERT_LIMIT = 50


def _auto_mode() -> str:
    try:
        return engine.auto_mode(engine.load_profile())
    except Exception:
        return "off"


def _item(app: Any, job: dict, questions: list, err: Any, ext: Any) -> view.NeedItem:
    qs = tuple(view.Question(i, q["label"], q["kind"], tuple(q["options"]), bool(q["required"])) for i, q in enumerate(questions))
    return view.NeedItem(job_id=int(job["id"]), title=str(job.get("title") or ""), company=str(job.get("company") or ""),
                         location=str(job.get("location") or ""), tier=str(job.get("tier") or ""), score=job.get("score"),
                         note=str(job.get("app_note") or ""), reason=str(job.get("apply_reason") or ""),
                         url=str(job.get("url") or job.get("apply_url") or ""), questions=qs, error=str(err or ""),
                         can_apply=app.applyable(job.get("source", "")), ext=ext)


def _learned(answers: Any) -> tuple:
    out = []
    for i, c in enumerate((answers or {}).get("pending_rules") or []):
        if not isinstance(c, dict):
            continue
        a = c.get("answer")
        text = ", ".join(map(str, a)) if isinstance(a, list) else str(a)
        out.append(view.Learned(i, str(c.get("label") or ""), text, tuple(map(str, c.get("options") or ())),
                                str(c.get("company") or ""), str(c.get("learned") or "")))
    return tuple(out)


def _pct(share: Any) -> Any:
    return None if share is None else int(round(share * 100))


def _why(app: Any) -> view.Why:
    try:
        s = reasons.summarize(app.store.attempts_since(reasons.since()))
    except Exception:
        return view.Why()
    return view.Why(s["attempts"], s["completed"], _pct(s["required_avg"]), _pct(s["all_avg"]), tuple(s["reasons"]),
                    tuple(s["vendors"]), tuple(s["questions"]))


def _page_number(req: Req) -> int:
    try:
        return max(1, int(req.q("page", "1")))
    except ValueError:
        return 1


def _alert_items(app: Any) -> tuple:
    try:
        rows = app.store.alert_jobs(ALERT_LIMIT)
    except Exception:
        return ()
    return tuple(view.AlertJob(job_id=int(r["id"]), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                               location=str(r.get("location") or ""), tier=str(r.get("tier") or ""), score=r.get("score"),
                               reason=str(r.get("apply_reason") or ""), link=engine._deep_link(r)) for r in rows)


def needs_page(app: Any, req: Req) -> Resp:
    """The jobs waiting for you (queuesets.needs_you_ids, best fit first), ten to a page, optionally one category. Form plans
    are built only for the rows on the page. Below them, the strong jobs on sites jobwatch cannot fill: apply yourself."""
    try:
        sets = engine.queue_sets(app.store)
    except Exception:
        sets = QueueSets()
    cat_of = {int(r["job_id"]): view.needs_category(r.get("note"), r.get("apply_reason")) for r in sets.rows
              if r["chip"] == "NEEDS_HUMAN"}
    counts = Counter(cat_of.values())
    category = req.q("category")
    category = category if counts.get(category) else ""
    ids = [i for i in sets.needs_you_ids if not category or cat_of.get(i) == category]
    pages = max(1, -(-len(ids) // PER_PAGE))
    page = min(_page_number(req), pages)
    jobs = [j for j in (app.store.get_job(i) for i in ids[(page - 1) * PER_PAGE:page * PER_PAGE]) if j]
    answers = app._answers()
    items: List[view.NeedItem] = []
    paired, queued = bool(_shared.ext_status(app.store).get("paired")), _shared.ext_queued(app.store)
    if jobs:
        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
            for j, (qs, err) in zip(jobs, ex.map(lambda j: app._plan_for(j, answers), jobs)):
                items.append(_item(app, j, qs or [], err, _shared.ext_state(j, paired, queued)))
    q = _shared.queue_counts(app.store)
    queues = view.Queues(auto_waiting=q["auto_queued"], auto_running=q["auto_running"], needs=q["needs"],
                         next_job_id=q["next_job_id"], auto_cap=q["auto_cap"], needs_cap=q["needs_cap"], stalled=q["stalled"])
    vm = view.NeedsVM(tuple(items), _auto_mode(), queues, _learned(answers), _why(app), page=page, pages=pages, total=len(ids),
                      category=category, categories=tuple((k, counts[k]) for k, _t, _b in view.NEEDS_CATEGORIES if counts.get(k)),
                      all_total=len(sets.needs_you_ids), alerts=_alert_items(app), status_line=_shared.queue_status_line(app.store),
                      next_url=req.raw_target, ext_health=_shared.ext_banner(app.store),
                      sites_summary=sites.summary(sites.site_levels()))
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def needs_next(app: Any, req: Req) -> Resp:
    jid = _shared.queue_counts(app.store)["next_job_id"]
    j = app.store.get_job(jid) if jid is not None else None
    if not j:
        app.flash("Nothing is waiting for you right now.", "info")
    elif not app.applyable(j.get("source", "")):
        app.flash("jobwatch cannot fill applications on %s's site. Use Open posting and apply there."
                  % (j.get("company") or "this job"), "warn")
    elif engine.APPLY.submit(app.store, int(j["id"]), origin="ui"):
        app.flash("Opening %s in the browser window. Finish it there and click Submit." % (j.get("title") or "the next job"), "ok")
    else:
        app.flash("That application is already open or queued.", "info")
    return redirect("/needs-you")


def needs_submit(app: Any, req: Req, jid: str) -> Resp:
    jid_n = int(jid)
    j = app.store.get_job(jid_n)
    if not j:
        return app.not_found()
    api = engine.apply_api()
    ephemeral = []
    try:
        n = min(200, int(req.f("n", "0")))
    except ValueError:
        n = 0
    for i in range(n):
        label, kind = req.f(f"label_{i}"), req.f(f"kind_{i}", "text")
        if not label:
            continue
        if req.f(f"skip_{i}"):
            answer: Any = "__skip__"
        else:
            raw = [x for x in req.fl(f"q_{i}") if x != ""]
            if not raw:
                continue
            if kind in ("bool", "checkbox"):
                answer = raw[0].lower().startswith("y")
            elif kind == "multiselect":
                answer = raw
            else:
                answer = raw[0].strip()
        rule = {"match": label_regex(label), "answer": answer, "kind": kind}
        if req.f(f"remember_{i}"):
            try:
                api.add_rule(rule["match"], answer, kind)
            except Exception:
                ephemeral.append(rule)
        else:
            ephemeral.append(rule)
    app.plan_cache.clear()
    if j.get("state") == "dismissed":
        app.flash("You marked this job not interested. Restore it first if you want to apply.", "warn")
    elif engine.APPLY.submit(app.store, jid_n, auto_submit=False, extra_rules=ephemeral, origin="ui"):
        app.flash("Thanks. Trying the application again now; watch the status at the top.", "ok")
    else:
        app.flash("That application is already running.", "info")
    return redirect("/needs-you")


def needs_learned(app: Any, req: Req, index: str, action: str) -> Resp:
    done = engine.apply_api().resolve_pending(int(index), action == "approve")
    if not done:
        app.flash("That learned answer is no longer waiting.", "info")
    elif action == "approve":
        app.plan_cache.clear()
        app.flash("Saved. It will be used for questions with the same wording and the same choices.", "ok")
    else:
        app.flash("Discarded.", "info")
    return redirect("/needs-you")


ROUTES = [
    ("POST", re.compile(r"/needs-you/learned/(\d+)/(approve|discard)"), needs_learned),
    ("GET", "/needs-you", needs_page),
    ("POST", "/needs-you/next", needs_next),
    ("POST", re.compile(r"/needs-you/(\d+)"), needs_submit),
]
