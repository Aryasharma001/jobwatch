"""Today: GET / (views/today.py; the dashboard's numbers folded at the end), POST /today/pause and /today/resume. A first run
(no profile yet) goes to Setup."""
from __future__ import annotations

from typing import Any

from ... import engine, funnel
from ..routing import Req, Resp, redirect
from ..views import today as view
from . import _mvp
from . import dashboard as dashboard_route

NO_STORE = {"Cache-Control": "no-store"}


def today_vm(app: Any, profile: Any) -> view.TodayVM:
    store = app.store
    dash = dashboard_route.build(app, profile)
    sets = engine.queue_sets(store)
    try:
        sent = funnel.last_24h(store)["total"]["confirmed"]
    except Exception:
        sent = 0
    answers = _mvp.load_answers()
    missing = tuple(_mvp.setup_missing(store, profile, answers))
    try:
        states = dashboard_route.sessions_routes.states(store)
    except Exception:
        states = None
    tags = {}
    paused = _mvp.paused(store)
    for j in dash.top:
        job = store.get_job(j.id)
        if job:
            tags[j.id] = _mvp.match_tag(app, job, profile, answers, states, setup_left=missing, paused=paused)
    box = _mvp.inbox(app, sets)                                         # the same inbox as Applications and the badge
    ids = _mvp.inbox_ids(box)
    checks, held, ready = _mvp.waiting_parts([r for r in sets.rows if _mvp.bucket_of(r, ids) == "waiting"], box)
    return view.TodayVM(now=dash.now, sent=sent, need=len(checks) + len(held), ready=len(ready),
                        mode=engine.auto_mode(profile), paused=paused,
                        refused=_mvp.auto_refused(store, profile, answers),
                        missing=missing, cap=dash.apply.cap, done=dash.apply.done_today, since=dash.apply.since,
                        funnel_line=dash.funnel_line, top=tuple(dash.top), tags=tags, dash=dash)


def today(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/setup")
    vm = today_vm(app, engine.load_profile())
    ctx = app._ctx(req.path, keep_flash=bool(req.header(dashboard_route.PARTIAL_HEADER)))
    return Resp(200, view.render(ctx, vm), headers=NO_STORE)


def pause(app: Any, req: Req) -> Resp:
    try:
        _mvp.set_paused(app.store, True)
        app.flash("Paused. jobwatch keeps finding jobs and applies to nothing until you resume.", "ok")
    except Exception as e:
        app.flash("Could not pause (%s)." % type(e).__name__, "warn")
    return redirect(req.f("next", "/"))


def resume(app: Any, req: Req) -> Resp:
    try:
        _mvp.set_paused(app.store, False)
        app.flash("Resumed: " + view.MODE_LINE.get(engine.auto_mode(engine.load_profile()), ""), "ok")
    except Exception as e:
        app.flash("Could not resume (%s)." % type(e).__name__, "warn")
    return redirect(req.f("next", "/"))


ROUTES = [
    ("GET", "/", today),
    ("POST", "/today/pause", pause),
    ("POST", "/today/resume", resume),
]
