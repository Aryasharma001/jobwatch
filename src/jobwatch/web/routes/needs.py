"""Needs you: GET /needs-you (the queue) and POST /needs-you/<id> (save answers, optionally remember them, apply again)."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, List

from ... import engine
from ..routing import Req, Resp, redirect
from ..views import needs as view


def label_regex(label: str) -> str:
    return re.escape(re.sub(r"\s+", " ", re.sub(r"[*:]", "", str(label).lower())).strip())


def _auto_mode() -> str:
    try:
        return engine.auto_mode(engine.load_profile())
    except Exception:
        return "off"


def _waiting_jobs(app: Any) -> List[dict]:
    try:
        rows = app.store.list_applications(status="NEEDS_HUMAN")
    except Exception:
        rows = []
    jobs: List[dict] = []
    for r in rows:
        jid = r.get("job_id") or r.get("id")
        j = app.store.get_job(int(jid)) if jid is not None else None
        if j and j.get("state") != "dismissed" and all(x["id"] != j["id"] for x in jobs):
            jobs.append(j)
    return jobs


def _item(app: Any, job: dict, questions: list, err: Any) -> view.NeedItem:
    qs = tuple(view.Question(i, q["label"], q["kind"], tuple(q["options"]), bool(q["required"])) for i, q in enumerate(questions))
    return view.NeedItem(job_id=int(job["id"]), title=str(job.get("title") or ""), company=str(job.get("company") or ""),
                         location=str(job.get("location") or ""), tier=str(job.get("tier") or ""), score=job.get("score"),
                         note=str(job.get("app_note") or ""), reason=str(job.get("apply_reason") or ""),
                         url=str(job.get("url") or job.get("apply_url") or ""), questions=qs, error=str(err or ""),
                         can_apply=app.applyable(job.get("source", "")))


def needs_page(app: Any, req: Req) -> Resp:
    jobs = _waiting_jobs(app)
    answers = app._answers()
    items: List[view.NeedItem] = []
    if jobs:
        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
            for j, (qs, err) in zip(jobs, ex.map(lambda j: app._plan_for(j, answers), jobs)):
                items.append(_item(app, j, qs or [], err))
    ctx = app._ctx(req.path)
    return Resp(200, view.render(ctx, view.NeedsVM(tuple(items), _auto_mode())), headers={"Cache-Control": "no-store"})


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
    if engine.APPLY.submit(app.store, jid_n, auto_submit=False, extra_rules=ephemeral, origin="ui"):
        app.flash("Thanks. Trying the application again now; watch the status at the top.", "ok")
    else:
        app.flash("That application is already running.", "info")
    return redirect("/needs-you")


ROUTES = [
    ("GET", "/needs-you", needs_page),
    ("POST", re.compile(r"/needs-you/(\d+)"), needs_submit),
]
