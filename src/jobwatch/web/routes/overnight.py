"""Overnight pages: GET /last-night (report.last_night for the latest applying period) and GET /before-tonight
(unblockers: forecast.unblockers' list from the grouping Needs you shows, the "told once" answers and forecast.tonight). HTTP in, HTTP out; also the builders the dashboard's
"Last night" and "Tonight" cards use. Every read degrades to an empty or None view-model instead of raising."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from ... import engine, forecast, report
from ..routing import Req, Resp, redirect
from ..views import _overnight, _tonight
from ..views import before_tonight as before_view
from ..views import last_night as night_view
from . import _shared
from . import needs as needs_route
from .profile import NO_STORE, once_vm


def _hours(app: Any) -> tuple:
    p = app.pacing()
    try:
        return int(p.get("apply_hours_start", 0)), int(p.get("apply_hours_end", 0))
    except (TypeError, ValueError):
        return 0, 0


def unblockers(app: Any, limit: int = 20) -> list:
    """forecast.unblockers' list, built from the grouping Needs you shows (_shared.question_groups, with the form plans read in
    the last two minutes), so Before tonight counts the same questions and jobs as Needs you."""
    out = []
    try:
        groups = _shared.question_groups(app)
    except Exception:
        return out
    for g in groups[:max(0, int(limit))]:
        n = len(g.job_ids)
        out.append({"key": g.key, "label": g.label, "kind": g.kind, "options": list(g.options), "jobs": n,
                    "job_ids": list(g.job_ids), "category": forecast._category(g.label, g.options),
                    "sensitive": bool(g.sensitive), "href": "%s?ask=%s#asked-q-%s" % (forecast.NEEDS_HREF, g.key, g.key),
                    "text": "\"%s\" holds %d %s: answer it once in Needs you and %s out again."
                            % (g.label, n, "job" if n == 1 else "jobs", "it goes" if n == 1 else "they go")})
    return out


def _open_hrefs(app: Any) -> Dict[str, str]:
    return {str(u["label"]).lower(): str(u["href"]) for u in unblockers(app, limit=200)}


def night(app: Any) -> night_view.NightVM:
    store = app.store
    start, end = _hours(app)
    now = datetime.fromtimestamp(engine.clock())
    since, until = report.period_for_night(now, start, end)
    running = until >= now          # the period runs up to now: read it to the end, so a row written this second counts
    try:
        r = report.last_night(store, since, None if running else until)
    except Exception:
        return night_view.NightVM(headline="The report could not be read right now.")
    r = dict(r, until=until.isoformat(timespec="seconds"))
    return night_view.night_vm(r, _open_hrefs(app), all_day=start == end, open_now=start != end and running)


def tonight(app: Any) -> Optional[_tonight.Tonight]:
    try:
        return _tonight.tonight_vm(forecast.tonight(app.store))
    except Exception:
        return None


def overnight_vm(app: Any) -> _overnight.OvernightVM:
    start, end = _hours(app)
    try:
        practice = engine.practice_on(app.store)
    except Exception:
        practice = False
    from .dashboard import runner_notice          # dashboard imports this module
    has = engine.profile_exists()
    try:
        mode = engine.auto_mode(engine.load_profile()) if has else "off"
    except Exception:
        mode = "off"
    try:
        missing = runner_notice(app.store) == "playwright"
    except Exception:
        missing = False
    return _overnight.OvernightVM(hours_start=start, hours_end=end, practice=practice,
                                  questions=len(unblockers(app, limit=200)), has_profile=has, mode=mode,
                                  playwright_missing=missing)


def last_night(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    return Resp(200, night_view.render(app._ctx(req.path), night(app)), headers=NO_STORE)


def before_tonight(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    needs_route.plan_first_page(app, app._answers())       # the questions Needs you shows come from these plans
    vm = before_view.BeforeVM(blockers=before_view.blockers_from(unblockers(app)), once=once_vm(app, app._answers()),
                              tonight=tonight(app))
    return Resp(200, before_view.render(app._ctx(req.path), vm), headers=NO_STORE)


ROUTES = [
    ("GET", "/last-night", last_night),
    ("GET", "/before-tonight", before_tonight),
]
