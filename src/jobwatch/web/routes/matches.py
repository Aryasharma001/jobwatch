"""Matches: GET /matches, the ranked strong and stretch jobs with the checkable facts behind each and one tag (Auto apply, Needs
N answers, Manual). Not for me and Not this company post to the job's own not-interested action."""
from __future__ import annotations

from typing import Any

from ... import engine
from ..routing import Req, Resp, redirect
from ..views import jobs as jobs_view
from ..views import matches as view
from . import _mvp
from . import sessions as sessions_routes

TIERS = ["strong", "stretch"]
STATES = ["new", "seen", "saved"]


def matches_page(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/setup")
    store, profile = app.store, engine.load_profile()
    try:
        page = max(1, int(req.q("page", "1")))
    except ValueError:
        page = 1
    total = store.count_jobs(tiers=TIERS, states=STATES)
    pages = max(1, (total + view.PER_PAGE - 1) // view.PER_PAGE)
    page = min(page, pages)
    rows = store.list_jobs(tiers=TIERS, states=STATES, sort="score", limit=view.PER_PAGE, offset=(page - 1) * view.PER_PAGE)
    answers = _mvp.load_answers()
    try:
        states = sessions_routes.states(store)
    except Exception:
        states = None
    left, paused = _mvp.setup_missing(store, profile, answers), _mvp.paused(store)       # read once for every tag
    items = tuple(view.Match(job=jobs_view.job_row(r, {}), facts=tuple(_mvp.explain(r, profile)),
                             tag=_mvp.match_tag(app, r, profile, answers, states, setup_left=left, paused=paused)) for r in rows)
    vm = view.MatchesVM(items=items, total=total, page=page, pages=pages)
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


ROUTES = [("GET", "/matches", matches_page)]
