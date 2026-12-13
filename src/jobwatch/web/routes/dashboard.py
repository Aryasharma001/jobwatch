"""Dashboard area: GET /. HTTP in, HTTP out: gathers real numbers from the store, the engine and the scheduler status into a
DashboardVM and renders views/dashboard.py. Every source is optional: a failing call shows as zero or as a left-out block."""
from __future__ import annotations

import importlib.util
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, List, Mapping, Optional, Tuple, TypeVar
from urllib.parse import quote

from ... import engine, notify
from .. import app as webapp
from ..routing import Req, Resp, redirect
from ..ui.components import AlertItem, FunnelStep
from ..views import dashboard as view
from ..views import jobs as jobs_view
from . import _shared

NO_STORE = {"Cache-Control": "no-store"}
SPARK_DAYS = 14
ROLE_TERMS = {"backend": "backend engineer", "fullstack": "full stack engineer", "frontend": "frontend engineer",
              "fde": "forward deployed engineer", "ml": "machine learning engineer", "data": "data engineer",
              "devops": "devops engineer", "mobile": "mobile engineer", "security": "security engineer", "qa": "sdet",
              "embedded": "embedded engineer", "generic": "software engineer"}
T = TypeVar("T")


def _safe(fn: Callable[[], T], default: T) -> T:
    try:
        return fn()
    except Exception:
        return default


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def portal_links(profile: Any) -> Tuple[view.Portal, ...]:
    """Alert-only sites: deep links built from the profile. The USER opens them; jobwatch never reads those sites."""
    locs = [loc for loc in (getattr(profile, "locations", None) or []) if loc and loc.lower() != "remote"]
    loc = locs[0] if locs else "India"
    out: List[view.Portal] = []
    for fam in list(getattr(profile, "families", None) or ["backend"])[:4]:
        term = ROLE_TERMS.get(fam, "software engineer")
        q, lq = quote(term), quote(loc)
        slug_t, slug_l = term.replace(" ", "-"), loc.lower().replace(" ", "-")
        out.append(view.Portal("LinkedIn", term, f"https://www.linkedin.com/jobs/search/?keywords={q}&location={lq}&f_TPR=r3600&sortBy=DD"))
        out.append(view.Portal("Naukri", term, f"https://www.naukri.com/{quote(slug_t)}-jobs-in-{quote(slug_l)}?jobAge=1"))
        out.append(view.Portal("Indeed", term, f"https://in.indeed.com/jobs?q={q}&l={lq}&fromage=1&sort=date"))
    out.append(view.Portal("Wellfound", "startup jobs", "https://wellfound.com/jobs"))
    out.append(view.Portal("Cutshort", "tech jobs", "https://www.cutshort.io/jobs"))
    out.append(view.Portal("Instahyre", "tech jobs", "https://www.instahyre.com/search-jobs/"))
    return tuple(out)


def setup_text(j: Optional[Mapping[str, Any]]) -> str:
    """The legacy "Finish setup" banner logic: shown until the first run is done (stage ready or applying)."""
    if not j or j.get("stage") in ("ready", "applying") or j.get("profile_done") is False:
        return ""
    prog = j.get("progress")
    if j.get("sweep_running") and isinstance(prog, (list, tuple)) and len(prog) == 2:
        return "The first market sweep is running (%d of %d companies)." % (_int(prog[0]), _int(prog[1]))
    if j.get("sweep_running"):
        return "The first market sweep is running."
    return "Your first market sweep has not finished yet."


def found_per_day(store: Any, days: int = SPARK_DAYS, today: Optional[date] = None) -> Tuple[int, ...]:
    """Jobs first seen on each of the last `days` days, oldest first (Store.jobs_found_per_day); any failure gives an empty
    tuple (the sparkline is then left out)."""
    try:
        return tuple(_int(n) for n in store.jobs_found_per_day(days, today))
    except Exception:
        return ()


def submitted_since(store: Any, since: datetime) -> int:
    cut = since.isoformat(timespec="seconds")
    rows = _safe(lambda: store.list_applications(status="SUBMITTED"), [])
    return sum(1 for r in rows if str(r.get("time") or "") >= cut)


def _ts(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def alert_items(raw: List[Mapping[str, Any]]) -> Tuple[AlertItem, ...]:
    """Newest first (by time, then id), as the feed shows them."""
    out = []
    for a in sorted(raw, key=lambda a: (_ts(a.get("ts")), _int(a.get("id"))), reverse=True):
        try:
            when = datetime.fromtimestamp(_ts(a.get("ts"))).strftime("%H:%M")
        except (TypeError, ValueError, OverflowError, OSError):
            when = ""
        out.append(AlertItem(id=_int(a.get("id")), when=when, title=str(a.get("title") or ""), message=str(a.get("message") or ""),
                             link=str(a.get("link") or ""), loud=bool(a.get("loud"))))
    return tuple(out)


def last_check(sched: Mapping[str, Any]) -> str:
    done = [_ts(x.get("finished")) for x in (sched.get("last_watch"), sched.get("last_market")) if isinstance(x, dict)]
    done = [t for t in done if t > 0]
    if not done:
        return ""
    try:
        return datetime.fromtimestamp(max(done)).strftime("%H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def browser_missing() -> bool:
    try:
        return importlib.util.find_spec("playwright") is None
    except (ImportError, ValueError):
        return True


def discovery_line(st: Optional[Mapping[str, Any]]) -> str:
    if st is None:
        return ""
    if not st.get("enabled"):
        return "off"
    last = str(st.get("last_run") or "")[:16].replace("T", " ")
    return "last run %s, %d added" % (last, _int(st.get("last_added"))) if last else "on, not run yet"


def queue_line(store: Any) -> view.QueueLine:
    q = _shared.queue_counts(store)
    pending, fetched = _shared.unusual_counts(store)
    return view.QueueLine(auto_waiting=q["auto_queued"], auto_running=q["auto_running"], needs=q["needs"],
                          discovery=discovery_line(_shared.discovery_status(store)), desc_pending=pending, desc_fetched=fetched)


def build(app: Any, profile: Any) -> view.DashboardVM:
    store = app.store
    now = time.time()
    st = _safe(app.status, {})                  # a broken engine or scheduler degrades the page instead of failing it
    counts = st.get("counts") or {}
    stats = _safe(app.stats, {})
    by_tier = stats.get("by_tier") or {}
    by_app = stats.get("applications_by_status") or {}
    jr = _safe(lambda: app.journey(profile), {})
    ja = jr.get("apply") if isinstance(jr.get("apply"), dict) else {}
    did = ja.get("stats") or _safe(app.apply_stats, None)
    ap = st.get("applying") if isinstance(st.get("applying"), dict) else {}
    cur = ap.get("current") if isinstance(ap.get("current"), dict) else {}
    sched = st.get("scheduler") if isinstance(st.get("scheduler"), dict) else {}
    labels = webapp.domain_taxonomy()[1]
    mine = {k: labels[k] for k in (getattr(profile, "domains", None) or []) if k in labels}
    found = sum(_int(by_tier.get(t)) for t in ("strong", "stretch", "other"))
    needs_rows = _safe(lambda: store.list_applications(status="NEEDS_HUMAN"), [])
    top = _safe(lambda: store.list_jobs(tiers=["strong", "stretch"], states=["new", "seen", "saved"], sort="score", limit=5), [])
    apply = view.ApplyState(
        mode=_safe(lambda: engine.auto_mode(profile), "off"),
        applying_now=_int(ja.get("applying_now", ap.get("running"))), waiting=_int(ja.get("waiting", ap.get("queued"))),
        parallel=_int(ja.get("parallel")), done_today=_int(counts.get("applied_today")), cap=_int(counts.get("cap")),
        current=str(cur.get("label") or ""), browser_missing=browser_missing(), no_browser=_int(by_app.get("NO_BROWSER")))
    return view.DashboardVM(
        now=now,
        unseen_strong=_safe(lambda: int(store.count_jobs(tiers=["strong"], states=["new"])), 0),
        needs_you=_int(counts.get("needs_you")),
        needs=tuple(view.NeedItem(_int(r.get("job_id")), str(r.get("title") or ""), str(r.get("company") or ""),
                                  str(r.get("note") or "")) for r in needs_rows[:3]),
        new_strong_today=_int((stats.get("new_today_by_tier") or {}).get("strong")),
        submitted_week=submitted_since(store, datetime.now() - timedelta(days=7)),
        found_per_day=found_per_day(store),
        funnel=(FunnelStep("Found", found, "/jobs?tier=all&view=all"),
                FunnelStep("Strong", _int(by_tier.get("strong")), "/jobs?tier=strong&view=all"),
                FunnelStep("Queued", sum(_int(v) for v in by_app.values()), "/applications"),
                FunnelStep("Submitted", _int(by_app.get("SUBMITTED")), "/applications?status=SUBMITTED")),
        did=tuple((str(k), _int(v)) for k, v in did.items()) if isinstance(did, dict) else None,
        top=tuple(jobs_view.job_row(r, mine) for r in top),
        alerts=alert_items(_safe(lambda: notify.alerts_since(0)[-15:], [])),
        apply=apply,
        setup=setup_text(jr),
        network_problem=str(app.network[1]) if app.network and not app.network[0] else "",
        total_jobs=found,
        sweep_running=bool(jr.get("sweep_running")) or sched.get("state") == "checking",
        last_check=last_check(sched),
        portals=portal_links(profile),
        queues=queue_line(store))


def dashboard(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    vm = build(app, engine.load_profile())
    ctx = app._ctx(req.path)
    return Resp(200, view.render(ctx, vm), headers=NO_STORE)


ROUTES = [("GET", "/", dashboard)]
