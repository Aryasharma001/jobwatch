"""AI answers: GET /ai-answers (every answer the owner's AI model gave), POST /ai-answers/<scope>/<i>/remove (one; scope
"bank" or the id of the job it is for, `match` = the pattern shown) and POST /ai-answers/remove-all."""
from __future__ import annotations

import re
from typing import Any

from ...ai import answer as ai_answer
from ..routing import Req, Resp, redirect
from ..views import ai_answers as view


def _job_name(app: Any, jid: Any) -> str:
    try:
        j = app.store.get_job(int(jid)) or {}
    except Exception:
        j = {}
    return "%s: %s" % (j.get("company") or "job %s" % jid, j.get("title") or "untitled")


def ai_answers_page(app: Any, req: Req) -> Resp:
    items = tuple(view.AiAnswer(scope=e["scope"], index=int(e["index"]), match=e["match"], question=e["question"],
                                answer=e["answer"], quote=e["quote"], when=e["at"][:16].replace("T", " "), jobs=int(e["jobs"]),
                                job=_job_name(app, e["job_id"]) if e["job_id"] is not None else "", current=bool(e["current"]),
                                model=e["model"])
                  for e in ai_answer.entries(app.store))
    return Resp(200, view.render(app._ctx(req.path), view.AiAnswersVM(items=items)), headers={"Cache-Control": "no-store"})


def remove_one(app: Any, req: Req, scope: str, index: str) -> Resp:
    if ai_answer.remove(scope, int(index), req.f("match")):
        app.plan_cache.clear()
        app.flash("Removed. When a job asks that question again, it waits for you in Needs you.", "ok")
    else:
        app.flash("That AI answer has changed or is gone. Nothing was removed.", "info")
    return redirect("/ai-answers")


def remove_all(app: Any, req: Req) -> Resp:
    n = ai_answer.remove_all()
    app.plan_cache.clear()
    if n:
        app.flash("Removed %d AI answer(s). Their questions wait for you in Needs you when a job asks them." % n, "ok")
    else:
        app.flash("There were no AI answers to remove.", "info")
    return redirect("/ai-answers")


ROUTES = [
    ("GET", "/ai-answers", ai_answers_page),
    ("POST", "/ai-answers/remove-all", remove_all),
    ("POST", re.compile(r"/ai-answers/(bank|\d+)/(\d+)/remove"), remove_one),
]
