"""Dashboard area: GET /. HTTP in, HTTP out: gathers real numbers from the store, the engine and the scheduler status into a
DashboardVM and renders views/dashboard.py. Every source is optional: a failing call shows as zero or as a left-out block."""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, Callable, List, Mapping, Optional, Tuple, TypeVar

from ... import counts, daily, engine, forecast, notify, sites, sitting
from ... import funnel as apply_funnel
from ...ai import client as ai_client
from ...discovery import boards
from ...ext import health as ext_health
from .. import app as webapp
from ..routing import Req, Resp, redirect
from ...queuesets import QueueSets
from ..ui.components import AlertItem, FunnelStep
from ..views import _limits, _tonight
from ..views._mvp import note_text
from ..views import dashboard as view
from ..views import jobs as jobs_view
from . import _shared, overnight
from . import sessions as sessions_routes

NO_STORE = {"Cache-Control": "no-store"}
PARTIAL_HEADER = "X-JW-Partial"
SPARK_DAYS = 14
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
    """One button per job board, built from the profile (first role, first place) for the past 24 hours. The USER opens them."""
    d = boards.search_defaults(profile)
    return tuple(view.Portal(b.label, d["keywords"], b.url) for b in boards.board_links(d["keywords"], d["location"], d["remote"], "24h"))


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


def week_counts(store: Any, now: datetime) -> Tuple[int, int]:
    """(submitted, of them sent and confirmed by the site) in the last 7 days, as counts.night_counts counts a period."""
    c = counts.night_counts(store, now - timedelta(days=7), None)
    return _int(c["submitted"]), _int(c["buckets"]["sent_confirmed"])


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
    return engine.browser_missing()


def runner_notice(store: Any) -> str:
    """"" when something here can fill forms (jobwatch's own browser, or a paired extension with routing on heard from lately),
    else "playwright" (the package is missing) or "browser" (it is there, but no Chrome or Chromium was found)."""
    if not browser_missing():
        return ""
    if _safe(lambda: ext_health.paired(store) and ext_health.routing_on(store) and ext_health.alive(store, engine.clock()), False):
        return ""
    return "browser" if engine.playwright_installed() else "playwright"


def _last_kick(store: Any) -> str:
    """The plain sentence of the latest queueing pass (engine.LAST_KICK_KEY), "" when there is none."""
    last = _safe(lambda: store.get_setting(engine.LAST_KICK_KEY), None)
    return str(last.get("reason") or "")[:300] if isinstance(last, dict) else ""


def queue_line(store: Any) -> view.QueueLine:
    q = _shared.queue_counts(store)
    pending, fetched = _shared.unusual_counts(store)
    code, line = _shared.queue_blocker(store)
    return view.QueueLine(auto_waiting=q["auto_queued"], auto_running=q["auto_running"], lane_waiting=q["lane_queued"],
                          lane_running=q["lane_running"],
                          needs=max(0, q["needs"] - len(_safe(lambda: sitting.ai_pending(store), set()))),
                          desc_pending=pending, desc_fetched=fetched, auto_cap=q["auto_cap"], needs_cap=q["needs_cap"],
                          stalled=q["stalled"], status_line=line, status_code=code)


def last_day(store: Any) -> view.DayView:
    t = engine.clock()
    d = daily.last_24h(store, t)
    cov = d.get("coverage") or {}
    return view.DayView(buckets=tuple((b, _int(d.get(b))) for b in counts.BUCKETS),
                        until=datetime.fromtimestamp(t).strftime("%H:%M"),
                        coverage="" if cov.get("complete", True) else str(cov.get("headline") or ""),
                        skip_reasons=tuple((str(w), _int(n)) for w, n in d["skip_reasons"]))


# engine.coverage keys that are a counts bucket: their label is the bucket's (counts.LABELS), as on every other page
COVERAGE_BUCKETS = {"auto_submitted": "sent_confirmed", "by_you": "marked_by_you", "unconfirmed": "sent_unconfirmed",
                    "queued": "queued", "filled": "filled_waiting", "skipped": "skipped"}


def practice_now(sets: QueueSets) -> int:
    """Jobs whose latest application row is a practice fill (engine.is_practice): apply_stats counts them in filled_waiting."""
    return sum(1 for r in sets.rows_for("FILLED") if engine.is_practice(r))


def split_practice(stats: Optional[Mapping[str, Any]], practice: int) -> Optional[dict]:
    """apply_stats with the practice fills taken out of filled_waiting into their own "practice" key."""
    if not isinstance(stats, Mapping):
        return None
    out = dict(stats)
    if "filled_waiting" in out:
        p = min(_int(practice), _int(out["filled_waiting"]))
        out["filled_waiting"], out["practice"] = _int(out["filled_waiting"]) - p, p
    return out


def coverage_rows(store: Any, profile: Any, stats: Optional[Mapping[str, Any]] = None,
                  ready: Optional[int] = None) -> Tuple[view.CoverageRow, ...]:
    """engine.coverage, with the rows that share a label with "Where your applications stand" carrying its numbers
    (counts.shared_counts, `ready` from forecast.tonight), so the two panels and the Tonight card never say two numbers under the
    same words. The practice fills (stats["practice"]) get their own row after the filled ones, so the rows still add up."""
    rows = counts.shared_counts(stats, engine.coverage(store, profile), ready=ready) or []
    out = []
    for r in rows:
        key = str(r["key"])
        label = counts.LABELS[COVERAGE_BUCKETS[key]] if key in COVERAGE_BUCKETS else str(r["label"])
        out.append(view.CoverageRow(key, label, _int(r.get("count")), str(r.get("href") or ""),
                                    tuple((str(s), _int(n)) for s, n in (r.get("extra") or ()))))
        if key == "filled" and isinstance(stats, Mapping) and _int(stats.get("practice")):
            out.append(view.CoverageRow("practice", counts.LABELS["practice"], _int(stats.get("practice")),
                                        "/applications?status=FILLED"))
    return tuple(out)


def site_level(job: Mapping[str, Any], states: Optional[Mapping[str, str]] = None) -> str:
    """sites.for_job(job, sessions=states).level: how jobwatch handles the job's site, "" when it cannot be read."""
    return _safe(lambda: sites.for_job(job, sessions=states).level, "")


def build(app: Any, profile: Any) -> view.DashboardVM:
    store = app.store
    now = time.time()
    st = _safe(app.status, {})                  # a broken engine or scheduler degrades the page instead of failing it
    st_counts = st.get("counts") or {}
    stats = _safe(app.stats, {})
    by_tier = stats.get("by_tier") or {}
    sets = _safe(lambda: engine.queue_sets(store), QueueSets())      # the one Needs you / queued set every page uses
    jr = _safe(lambda: app.journey(profile), {})
    ja = jr.get("apply") if isinstance(jr.get("apply"), dict) else {}
    did = split_practice(ja.get("stats") or _safe(app.apply_stats, None), practice_now(sets))
    plan = _safe(lambda: forecast.tonight(store), None)
    today = _safe(lambda: counts.today_counts(store), None)
    now_dt = datetime.fromtimestamp(engine.clock())
    week = _safe(lambda: week_counts(store, now_dt), (0, 0))
    ap = st.get("applying") if isinstance(st.get("applying"), dict) else {}
    cur = ap.get("current") if isinstance(ap.get("current"), dict) else {}
    sched = st.get("scheduler") if isinstance(st.get("scheduler"), dict) else {}
    labels = webapp.domain_taxonomy()[1]
    mine = {k: labels[k] for k in (getattr(profile, "domains", None) or []) if k in labels}
    found = sum(_int(by_tier.get(t)) for t in ("strong", "stretch", "other"))
    ai = _safe(lambda: sitting.ai_pending(store), set())          # the AI model answers these: not counted as needing you
    needs_rows = sorted((r for r in sets.rows_for("NEEDS_HUMAN") if _int(r.get("job_id")) not in ai), key=engine.apply_order_key)
    top = _safe(lambda: store.list_jobs(tiers=["strong", "stretch"], states=["new", "seen", "saved"], sort="score", limit=5), [])
    runner = runner_notice(store)
    states = sessions_routes.states(store)
    apply = view.ApplyState(
        mode=_safe(lambda: engine.auto_mode(profile), "off"),
        applying_now=_int(ja.get("applying_now", ap.get("running"))), waiting=_int(ja.get("waiting", ap.get("queued"))),
        parallel=_int(ja.get("parallel")),
        done_today=_int(today["applied"] if today else st_counts.get("applied_today")),
        cap=_int(today["cap"] if today else st_counts.get("cap")),
        since=_safe(lambda: _limits.since_text(counts.cap_day(store), now_dt), "today"),
        current=str(cur.get("label") or ""), browser_missing=bool(runner), playwright_found=runner == "browser",
        no_browser=_int(sets.chips.get("NO_BROWSER")), hold=str(ap.get("hold") or ""), idle=_last_kick(store),
        scope=_safe(lambda: engine.auto_scope(profile), ""),
        max_age=_safe(lambda: engine.max_posting_age(profile), 0))
    return view.DashboardVM(
        now=now,
        unseen_strong=_safe(lambda: int(store.count_jobs(tiers=["strong"], states=["new"])), 0),
        needs_you=len([i for i in sets.needs_you_ids if i not in ai]),
        checks=_safe(lambda: len(sitting.human_jobs(store, app.applyable, ai=ai)["open"]), 0) if sets.needs_you_ids else 0,
        checks_on=_safe(lambda: (sitting.state(store) or {}).get("current") is not None, False),
        needs=tuple(view.NeedItem(_int(r.get("job_id")), str(r.get("title") or ""), str(r.get("company") or ""),
                                  note_text(r.get("note"))) for r in needs_rows[:3]),
        new_strong_today=_int((stats.get("new_today_by_tier") or {}).get("strong")),
        submitted_week=week[0], confirmed_week=week[1],
        found_per_day=found_per_day(store),
        funnel=(FunnelStep("Found", found, "/jobs?tier=all&view=all"),
                FunnelStep("Strong", _int(by_tier.get("strong")), "/jobs?tier=strong&view=all"),
                FunnelStep("Queued", sets.in_pipeline, "/applications"),
                FunnelStep("Submitted", _int(sets.chips.get("SUBMITTED")), "/applications?status=SUBMITTED")),
        did=tuple((str(k), _int(v)) for k, v in did.items()) if isinstance(did, dict) else None,
        top=tuple(replace(jobs_view.job_row(r, mine), site_level=site_level(r, states)) for r in top),
        alerts=alert_items(_safe(lambda: notify.alerts_since(0)[-15:], [])),
        apply=apply,
        setup=setup_text(jr),
        network_problem=str(app.network[1]) if app.network and not app.network[0] else "",
        ai_out=ai_client.out_sentence(store),
        total_jobs=found,
        sweep_running=bool(jr.get("sweep_running")) or sched.get("state") == "checking",
        last_check=last_check(sched),
        portals=portal_links(profile),
        queues=queue_line(store), ext_health=_shared.ext_banner(store),
        day=_safe(lambda: last_day(store), None),
        coverage=_safe(lambda: coverage_rows(store, profile, did, plan["ready"] if plan else None), None),
        night=_safe(lambda: overnight.night(app), None), tonight=_safe(lambda: _tonight.tonight_vm(plan), None),
        practice=bool((st.get("practice") or {}).get("on")), sessions=sessions_routes.pending_vm(store),
        funnel_line=_safe(lambda: apply_funnel.dashboard_line(apply_funnel.last_24h(store), apply_funnel.held_by_limit(plan)),
                          ""))


def dashboard(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    vm = build(app, engine.load_profile())
    ctx = app._ctx(req.path, keep_flash=bool(req.header(PARTIAL_HEADER)))
    return Resp(200, view.render(ctx, vm), headers=NO_STORE)


ROUTES = [("GET", "/dashboard", dashboard)]        # the full dashboard; Today (/) folds it
