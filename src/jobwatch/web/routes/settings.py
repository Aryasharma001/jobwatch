"""Settings: GET/POST /settings, POST /settings/adzuna, POST /settings/pacing, POST /settings/<action>. HTTP in, HTTP out.

The Adzuna key is only ever passed to engine.save_adzuna: never echoed, flashed or logged.
"""
from __future__ import annotations

import os
import re
from typing import Any

from ... import engine, notify, paths
from ..routing import Req, Resp, redirect, safe_next, to_float
from ..views import settings as settings_view
from .profile import NO_STORE

PACING_KEYS = ("company_cooldown_days", "apply_gap_min", "apply_gap_max", "max_apply_per_day", "apply_workers", "apply_headless",
               "strict_captcha")


def settings_get(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    try:
        events = app.store.recent_events(100)
    except Exception:
        events = []
    insecure = bool(app.store.get_setting("insecure", False))
    try:
        data_dir = str(paths.home())
    except Exception:
        data_dir = ""
    vm = settings_view.settings_vm(profile, events, insecure, app.os_alerts_on(), app.network, app.pacing(), app.adzuna(), data_dir)
    return Resp(200, settings_view.render(app._ctx(req.path), vm), headers=NO_STORE)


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


def save_adzuna(app: Any, req: Req) -> Resp:
    fn = getattr(engine, "save_adzuna", None)
    if fn is None:
        app.flash("Adzuna settings are not available in this install.", "warn")
        return redirect("/settings")
    app_id, app_key = req.f("app_id").strip()[:100], req.f("app_key").strip()[:200]
    if req.f("clear"):
        app_id = app_key = ""
    elif not (app_id and app_key):
        app.flash("Enter both the App ID and the key, or use Remove the key.", "warn")
        return redirect("/settings#adzuna")
    try:
        st = fn(app.store, app_id, app_key) or {}
    except Exception as e:
        app.flash("Could not save that (%s)." % type(e).__name__, "warn")
        return redirect("/settings#adzuna")
    app.flash("Adzuna is now on. It is used from the next market sweep." if st.get("configured") else "Adzuna key removed.", "ok")
    return redirect("/settings#adzuna")


def save_pacing(app: Any, req: Req) -> Resp:
    """The legacy four numbers plus apply_workers (1-6), apply_headless and strict_captcha (0/1). Blank keeps a value; the engine
    validates ranges and raises ValueError with a plain sentence, which is flashed (escaped by the page)."""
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
    try:
        fn(app.store, engine.load_profile(), **vals)
    except ValueError as e:
        app.flash("Not saved: %s." % (str(e)[:200].rstrip(".") or "those numbers are not allowed"), "warn")
        return redirect("/settings#pacing")
    except Exception as e:
        app.flash("Could not save pacing (%s)." % type(e).__name__, "warn")
        return redirect("/settings#pacing")
    app.flash("Pacing saved. It applies to the next applications.", "ok")
    return redirect("/settings#pacing")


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
    ("POST", "/settings", save_settings),
    ("POST", "/settings/adzuna", save_adzuna),
    ("POST", "/settings/pacing", save_pacing),
    ("POST", re.compile(r"/settings/([a-z-]+)"), settings_action),
]
