"""Settings: GET/POST /settings, GET /diagnostics (text to copy), POST /settings/followup (the daily summary),
POST /settings/pacing, POST /settings/discovery, POST /settings/resume/accept|auto, POST /settings/extension/pair|revoke|routing,
POST /settings/linkedin, POST /settings/linkedin/sign-in, POST /settings/<action>. HTTP in, HTTP out.

The extension pairing code is shown on the next settings page only (it is single use and lives 10 minutes); the bearer token
never reaches this module.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import replace
from datetime import datetime
from typing import Any

from ... import (applyqueue, awake, counts, daily, diagnostics, engine, forecast, funnel, linkedinlane, notify, paths, perf,
                sessionlane, sessions, sites)
from ...apply import linkedin
from ...models import MAX_APPLY_PER_DAY
from ...ext import health as ext_health
from ...ext import pairing
from ..routing import Req, Resp, redirect, safe_next, to_float
from ..views import _discovery, _limits, _linkedin, _resume
from ..views import settings as settings_view
from . import _mvp, _shared
from . import sessions as sessions_routes
from .profile import NO_STORE

PAIR_CODE = "ext_pair_code"

PACING_KEYS = ("company_cooldown_days", "apply_gap_min", "apply_gap_max", "apply_job_timeout_s", "max_apply_per_day",
               "apply_workers", "apply_headless", "strict_captcha", "apply_hours_start", "apply_hours_end")


def _try(fn: Any, default: Any) -> Any:
    try:
        return fn()
    except Exception:
        return default


def limits_vm(store: Any, profile: Any, pacing: Any) -> Any:
    """The Limits summary from the engine's own getters; None when the pacing values cannot be read."""
    if not isinstance(pacing, dict) or "apply_workers" not in pacing:
        return None
    def num(k: str) -> int:
        return int(pacing.get(k) or 0)
    now = datetime.fromtimestamp(engine.clock())
    plan = _try(lambda: forecast.tonight(store, profile), {})
    win, cap = plan.get("window") or {}, plan.get("cap") or {}
    return _limits.LimitsVM(
        mode=_try(lambda: engine.auto_mode(profile), "off"), cap=_try(lambda: int(profile.max_apply_per_day), 0),
        cooldown_days=num("company_cooldown_days"), hours_start=num("apply_hours_start"), hours_end=num("apply_hours_end"),
        days=num("apply_days") or _limits.ALL_DAYS, workers=num("apply_workers") or 1, vendor_limit=applyqueue.VENDOR_LIMIT,
        max_age=_try(lambda: engine.max_posting_age(profile), 0),
        done=_try(lambda: int(counts.today_counts(store, now, profile)["applied"]), None),
        night=_try(lambda: engine.cap_day_start(store) is not None, False),
        window_text=_try(lambda: engine.apply_window_text(store), ""),
        since=_try(lambda: _limits.since_text(counts.cap_day(store, now), now), ""),
        practice=_try(lambda: engine.practice_on(store), False), left=cap.get("left") if plan else None,
        open_now=bool(win.get("open_now")), begin=str(win.get("begin") or "")[11:16], end=str(win.get("end") or "")[11:16],
        sites=_try(lambda: tuple((sessions.label_of(k), sessions.cap(store, k)) for k in sessions.on_keys(store)), ()),
        sites_at_once=int(getattr(sessionlane, "SITES_AT_ONCE", 0) or 0))


def seen_vm(store: Any) -> tuple:
    """(site, sentence) of every site whose confirmation you completed by hand, from engine.seen_vendors."""
    return tuple((str(r.get("label") or ""), str(r.get("text") or "")) for r in _try(lambda: engine.seen_vendors(store), [])
                 if isinstance(r, dict))


def settings_get(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    try:
        events = app.store.recent_events(settings_view.EVENTS_SHOWN)
    except Exception:
        events = []
    insecure = bool(app.store.get_setting("insecure", False))
    try:
        data_dir = str(paths.home())
    except Exception:
        data_dir = ""
    pacing = app.pacing()
    if isinstance(pacing, dict):
        pacing = dict(pacing, **dict(zip((awake.FROM_KEY, awake.TO_KEY), awake.hours(app.store))))
    vm = settings_view.settings_vm(profile, events, insecure, app.os_alerts_on(), app.network, pacing, data_dir,
                                   extension=_shared.extension_vm(app.store, _shared.take(app, PAIR_CODE)),
                                   discovery=_shared.discovery_vm(app.store), resume=_shared.resume_vm(app.store),
                                   suppressed=_shared.suppressed_vm(app.store),
                                   sites=sites.site_levels(linkedin=linkedin.enabled(app.store),
                                                           sessions=sessions_routes.states(app.store)),
                                   sites_now=sites.right_now(engine.auto_mode(profile), engine.browser_missing(),
                                                             engine.ext_health(app.store)),
                                   linkedin=linkedin_vm(app.store), daily_summary=daily.enabled(app.store),
                                   limits=limits_vm(app.store, profile, pacing), seen=seen_vm(app.store),
                                   sessions=sessions_routes.state_vm(app.store))
    vm = replace(vm, basic=settings_view.BasicVM(mode=engine.auto_mode(profile), cap=int(profile.max_apply_per_day),
                                                 paused=_mvp.paused(app.store),
                                                 refused=_mvp.auto_refused(app.store, profile, app._answers()),
                                                 follow_up=_try(lambda: awake.follow_up_on(app.store), False),
                                                 sessions_auto=_try(lambda: sessionlane.auto_on(app.store), False)))
    return Resp(200, settings_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def save_optin(app: Any, req: Req) -> Resp:
    """POST /settings/optin: the two opt-in switches of Settings, Advanced (each off unless its box is ticked)."""
    try:
        awake.set_follow_up(app.store, bool(req.f("follow_up")))
        sessionlane.set_auto(app.store, bool(req.f("sessions_auto")))
        engine.APPLY.poke()
        app.flash("Saved.", "ok")
    except Exception as e:
        app.flash("Could not save (%s)." % type(e).__name__, "warn")
    return redirect("/settings#optin")


def save_basic(app: Any, req: Req) -> Resp:
    """POST /settings/basic: the mode (Auto only once Setup is complete) and the daily limit."""
    profile = engine.load_profile()
    mode = req.f("auto_mode", engine.auto_mode(profile))
    refused = _mvp.auto_refused(app.store, profile, app._answers()) if mode == "auto" else ""
    if mode in ("off", "review", "auto") and not refused:
        engine.set_auto_mode(profile, mode)
    profile.max_apply_per_day = int(to_float(req.f("max_apply_per_day", str(profile.max_apply_per_day)),
                                             profile.max_apply_per_day, 0, MAX_APPLY_PER_DAY))
    engine.save_profile(profile)
    engine.APPLY.poke()
    app.flash(refused or "Saved.", "warn" if refused else "ok")
    return redirect("/settings#basic")


def save_settings(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    profile.interval_minutes = to_float(req.f("interval_minutes"), profile.interval_minutes, 1, 1440)
    profile.market_interval_minutes = to_float(req.f("market_interval_minutes"), profile.market_interval_minutes, 15, 2880)
    engine.save_profile(profile)
    on = bool(req.f("os_alerts"))
    app.store.set_setting("os_alerts", on)
    notify.OS_ENABLED = on and not os.environ.get("JOBWATCH_NO_OS_NOTIFY")
    app.flash("Settings saved. New timing applies after the next check.", "ok")
    return redirect("/settings")


def save_daily_summary(app: Any, req: Req) -> Resp:
    """daily_summary (1 or 0, anything but 0 is on)."""
    on = req.f("daily_summary", "1") != "0"
    app.store.set_setting(daily.SETTING, on)
    app.flash("Saved. The daily summary is %s." % ("on" if on else "off"), "ok")
    return redirect("/settings#followup")


def save_pacing(app: Any, req: Req) -> Resp:
    """The legacy four numbers plus apply_job_timeout_s (30-3600), apply_workers (1-10), apply_headless and strict_captcha (0/1),
    and the applying hours (apply_hours_start, apply_hours_end: 0-23) and days (the apply_days checkboxes, 0 Monday ... 6 Sunday,
    read only when the form says it carried them: apply_days_form; likewise rehearsal and trust_seen_vendors, each with its
    _form marker). Blank keeps a value; the engine validates ranges and raises ValueError with a plain sentence, which is flashed
    (escaped by the page)."""
    fn = getattr(engine, "save_pacing", None)
    if fn is None:
        app.flash("Pacing settings are not available in this install.", "warn")
        return redirect("/settings")
    vals = {}
    for k in PACING_KEYS:
        raw = req.f(k).strip()
        if not raw:
            continue
        try:
            vals[k] = int(float(raw))
        except (ValueError, OverflowError):
            app.flash("Pacing values must be whole numbers.", "warn")
            return redirect("/settings#pacing")
    if req.f("apply_days_form"):
        vals["apply_days"] = sum(1 << int(d) for d in set(req.fl("apply_days")) if d in tuple("0123456"))
    if req.f("rehearsal_form"):
        vals["rehearsal"] = 1 if req.f("rehearsal") else 0
    if req.f("trust_seen_vendors_form"):
        vals["trust_seen_vendors"] = 1 if req.f("trust_seen_vendors") else 0
    if bool(req.f(awake.FROM_KEY)) != bool(req.f(awake.TO_KEY)):
        app.flash("Not saved: choose both awake hours, from and to (the same hour twice means all day).", "warn")
        return redirect("/settings#pacing")
    if req.f(awake.FROM_KEY) and req.f(awake.TO_KEY):
        try:
            awake.save(app.store, req.f(awake.FROM_KEY), req.f(awake.TO_KEY))
        except ValueError as e:
            app.flash("Not saved: %s" % e, "warn")
            return redirect("/settings#pacing")
    try:
        saved = fn(app.store, engine.load_profile(), **vals)
    except ValueError as e:
        app.flash("Not saved: %s." % (str(e)[:200].rstrip(".") or "those numbers are not allowed"), "warn")
        return redirect("/settings#pacing")
    except Exception as e:
        app.flash("Could not save pacing (%s)." % type(e).__name__, "warn")
        return redirect("/settings#pacing")
    practice = isinstance(saved, dict) and int(saved.get("rehearsal") or 0) == 1
    app.flash("Pacing saved. It applies to the next applications." + (" Practice is on: forms are filled and nothing is sent."
                                                                      if practice else ""), "ok")
    return redirect("/settings#pacing")


def diagnostics_text(app: Any, req: Req) -> Resp:
    """GET /diagnostics: diagnostics.bundle as plain text (scrubbed there) for the person to copy, then the apply funnel of the
    last 24 hours (funnel.py: counts and question labels only), the slow pages and the database speed (perf.py: route and query
    names, times and thread names only). Nothing is sent anywhere."""
    text = diagnostics.bundle(app.store).rstrip("\n")
    extra = ["", "== funnel, last 24 hours"] + funnel_lines(app)
    slow = getattr(app, "slow", None)
    extra += ["", "== slow pages"] + slow.text() if slow is not None else []
    extra += ["", "== database speed"] + perf.speed_text(app.store)
    return Resp(200, text + "\n" + "\n".join(extra) + "\n", "text/plain; charset=utf-8", headers=NO_STORE)


def funnel_lines(app: Any) -> list:
    try:
        f = funnel.last_24h(app.store)
        waiting = funnel.waiting_now(app.store)
    except Exception as e:
        return ["(could not be read: %s)" % type(e).__name__]
    plan = _try(lambda: forecast.tonight(app.store), None)
    return funnel.text(f, _try(lambda: counts.today_counts(app.store), None), waiting,
                       _try(lambda: _shared.question_groups(app), []), funnel.held_by_limit(plan))


def linkedin_vm(store: Any) -> _linkedin.LinkedInVM:
    on = linkedin.enabled(store)
    until = linkedin.paused_until(store)
    when = time.strftime("%H:%M", time.localtime(until)) if until > time.time() else ""
    try:
        lane = linkedinlane.LANE.status()
    except Exception:
        lane = {}
    return _linkedin.LinkedInVM(on=on, max_per_day=linkedin.max_per_day(store), status=_linkedin.status_line(on, lane, when))


def save_linkedin(app: Any, req: Req) -> Resp:
    """linkedin_apply (0/1) and linkedin_max_per_day (0-50); blank keeps a value. A plain ValueError sentence is flashed."""
    back = redirect("/settings#" + _linkedin.ANCHOR)
    try:
        new = linkedin.save_settings(app.store, linkedin_apply=req.f("linkedin_apply"),
                                     linkedin_max_per_day=req.f("linkedin_max_per_day"))
    except ValueError as e:
        app.flash("Not saved: %s." % (str(e)[:200].rstrip(".") or "those values are not allowed"), "warn")
        return back
    except Exception as e:
        app.flash("Could not save the LinkedIn settings (%s)." % type(e).__name__, "warn")
        return back
    if new[linkedin.SETTING_ON]:
        app.flash("LinkedIn applying is on. Add LinkedIn job links under Add leads; sign in to LinkedIn in jobwatch's window "
                  "first.", "ok")
    else:
        linkedinlane.LANE.skip_waiting()
        app.flash("LinkedIn applying is off. LinkedIn links are alert only again.", "ok")
    return back


def linkedin_sign_in(app: Any, req: Req) -> Resp:
    """Open jobwatch's LinkedIn window on LinkedIn's sign-in page; refused while LinkedIn applying is off or a LinkedIn job runs."""
    if not linkedin.enabled(app.store):
        app.flash("LinkedIn applying is off. Switch it on first (above), then press Sign in to LinkedIn.", "warn")
        return redirect("/settings#" + _linkedin.ANCHOR)
    why = linkedinlane.LANE.sign_in(app.store)
    if why:
        app.flash(why, "warn")
    else:
        app.flash("jobwatch's LinkedIn window is opening. Sign in to LinkedIn there yourself, then close the window. jobwatch "
                  "does not see or keep your password.", "ok")
    return redirect("/settings#" + _linkedin.ANCHOR)


def accept_resume(app: Any, req: Req) -> Resp:
    """keys: one per ticked suggestion. Only keys the engine offers right now reach it, so a forged key cannot accept an answer
    it never suggested (or one from a category it excludes)."""
    back = redirect(_resume.HREF)
    fn = getattr(engine, "accept_resume_suggestions", None)
    if fn is None:
        app.flash("Resume suggestions are not available in this install.", "warn")
        return back
    offered = {s.key for s in _shared.resume_vm(app.store).items}
    keys = [k for k in dict.fromkeys(req.fl("keys")) if k in offered]
    if not keys:
        app.flash("Tick at least one suggestion to accept it.", "info")
        return back
    try:
        msg = fn(app.store, keys)
    except Exception as e:
        app.flash("Could not save those answers (%s)." % type(e).__name__, "warn")
        return back
    app.flash(str(msg or "")[:300] or "Saved. jobwatch uses these answers from the next application.", "ok")
    return back


def save_resume_auto(app: Any, req: Req) -> Resp:
    """resume_auto: "1" when "Use answers from my resume without asking me" is ticked; saved under the answers-file lock."""
    from ...apply import answers as answers_mod
    api = engine.apply_api()
    on = req.f("resume_auto") == "1"
    try:
        with answers_mod.LOCK:
            a = api.load_answers() or {}
            a["resume_auto"] = on
            api.save_answers(a)
    except Exception as e:
        app.flash("Could not save that setting (%s)." % type(e).__name__, "warn")
        return redirect(_resume.HREF)
    app.plan_cache.clear()
    app.flash("Answers from your resume now fill required questions by themselves." if on else
              "Answers from your resume now wait for your OK.", "ok")
    return redirect(_resume.HREF)


def pair_extension(app: Any, req: Req) -> Resp:
    try:
        _shared.stash(app, PAIR_CODE, _shared.mint_pair_code(app.store))
    except Exception as e:
        app.flash("Could not make a pairing code (%s)." % type(e).__name__, "warn")
        return redirect("/settings#extension")
    app.flash("Pairing code ready. Enter it in the extension's popup within %d minutes." % (pairing.CODE_TTL_S // 60), "ok")
    return redirect("/settings#extension")


def revoke_extension(app: Any, req: Req) -> Resp:
    try:
        pairing.revoke(app.store)
        engine.reroute_ext_jobs(app.store)
    except Exception as e:
        app.flash("Could not revoke the extension (%s)." % type(e).__name__, "warn")
        return redirect("/settings#extension")
    _shared.take(app, PAIR_CODE)
    app.flash("Extension revoked. It can no longer reach jobwatch until you pair it again.", "ok")
    return redirect("/settings#extension")


def set_ext_routing(app: Any, req: Req) -> Resp:
    on = req.f("enabled") == "1"
    app.store.set_setting(ext_health.ROUTING_KEY, on)
    if on:
        app.flash("Routing is on. Jobs jobwatch applies to by itself go to the extension while it is connected.", "ok")
    else:
        engine.reroute_ext_jobs(app.store)
        app.flash("Routing is off. Jobs jobwatch applies to by itself use this computer's own browser.", "ok")
    return redirect("/settings#extension")


def save_discovery(app: Any, req: Req) -> Resp:
    """window, ats (one value per ticked job board): the search the Search page opens in your own browser."""
    fn = getattr(engine, "save_discovery", None)
    if fn is None:
        app.flash("Search settings are not available in this install.", "warn")
        return redirect("/settings")
    window = req.f("window") if req.f("window") in _discovery.WINDOW_KEYS else "week"
    allowed = {o.key for o in _shared.ats_options()}
    ats = [a for a in dict.fromkeys(req.fl("ats")) if a in allowed]
    try:
        msg = fn(app.store, window=window, ats=ats)
    except ValueError as e:
        app.flash("Not saved: %s." % (str(e)[:200].rstrip(".") or "those values are not allowed"), "warn")
        return redirect("/settings#discovery")
    except Exception as e:
        app.flash("Could not save the search settings (%s)." % type(e).__name__, "warn")
        return redirect("/settings#discovery")
    app.flash(str(msg or "")[:300] or "Search settings saved.", "ok")
    return redirect("/settings#discovery")


def unsuppress_company(app: Any, req: Req) -> Resp:
    """company: the normalised name from the list in Settings. jobwatch may apply to that company by itself again."""
    name = req.f("company")
    if name and app.store.unsuppress_company(name):
        app.flash("jobwatch may apply to %s by itself again." % _shared.suppressed_label(app.store, name), "ok")
        engine.APPLY.request_refill(app.store)
    else:
        app.flash("That company was not on the list.", "info")
    return redirect("/settings#skipped")


def settings_action(app: Any, req: Req, action: str) -> Resp:
    nxt = safe_next(req.f("next", "/settings"))
    if action == "test-alert":
        notify.notify("jobwatch test alert", "If you can hear this and see it, alerts work.", True, "This is a test alert.",
                      link="/settings", kind="test")
        app.flash("Test alert sent. You should see it on the dashboard and hear it.", "ok")
    elif action == "check-now":
        if app.scheduler:
            app.scheduler.run_now("watch")
            app.flash("Checking now. Watch the status at the top.", "ok")
        else:
            app.flash("Automatic checking is not running in this session.", "warn")
    elif action == "market-now":
        if app.scheduler:
            app.scheduler.run_now("market")
            app.flash("Sweeping the whole market now. The first sweep can take several minutes.", "ok")
        else:
            app.flash("Automatic checking is not running in this session.", "warn")
    elif action == "preflight":
        from ... import net
        app.network = net.preflight()
        app.flash(app.network[1], "ok" if app.network[0] else "warn")
    elif action == "insecure":
        from ... import net
        on = req.f("enabled") == "1"
        net.set_insecure(on)
        app.store.set_setting("insecure", on)
        app.flash("Certificate checks are now SKIPPED for job feeds." if on else "Certificate checks are back on.", "warn" if on else "ok")
    else:
        return app.not_found()
    return redirect(nxt)


ROUTES = [
    ("GET", "/settings", settings_get),
    ("GET", "/diagnostics", diagnostics_text),
    ("POST", "/settings", save_settings),
    ("POST", "/settings/basic", save_basic),
    ("POST", "/settings/optin", save_optin),
    ("POST", "/settings/followup", save_daily_summary),
    ("POST", "/settings/pacing", save_pacing),
    ("POST", "/settings/discovery", save_discovery),
    ("POST", "/settings/resume/accept", accept_resume),
    ("POST", "/settings/resume/auto", save_resume_auto),
    ("POST", "/settings/extension/pair", pair_extension),
    ("POST", "/settings/extension/revoke", revoke_extension),
    ("POST", "/settings/extension/routing", set_ext_routing),
    ("POST", "/settings/suppressed/remove", unsuppress_company),
    ("POST", "/settings/linkedin", save_linkedin),
    ("POST", "/settings/linkedin/sign-in", linkedin_sign_in),
    ("POST", re.compile(r"/settings/([a-z-]+)"), settings_action),
]
