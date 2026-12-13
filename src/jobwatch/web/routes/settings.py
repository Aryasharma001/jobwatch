"""Settings: GET/POST /settings, POST /settings/adzuna, POST /settings/pacing, POST /settings/discovery,
POST /settings/resume/accept, POST /settings/extension/pair|revoke, POST /settings/<action>. HTTP in, HTTP out.

The Adzuna and Brave keys are only ever passed to the engine: never echoed, flashed or logged. The extension pairing code is
shown on the next settings page only (it is single use and lives 10 minutes); the bearer token never reaches this module.
"""
from __future__ import annotations

import os
import re
from typing import Any

from ... import engine, notify, paths
from ...ext import pairing
from ..routing import Req, Resp, redirect, safe_next, to_float
from ..views import _discovery, _resume
from ..views import settings as settings_view
from . import _shared
from .profile import NO_STORE

PAIR_CODE = "ext_pair_code"

PACING_KEYS = ("company_cooldown_days", "apply_gap_min", "apply_gap_max", "apply_job_timeout_s", "max_apply_per_day",
               "apply_workers", "apply_headless", "strict_captcha")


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
    vm = settings_view.settings_vm(profile, events, insecure, app.os_alerts_on(), app.network, app.pacing(), app.adzuna(), data_dir,
                                   extension=_shared.extension_vm(app.store, _shared.take(app, PAIR_CODE)),
                                   discovery=_shared.discovery_vm(app.store), resume=_shared.resume_vm(app.store))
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
    """The legacy four numbers plus apply_job_timeout_s (30-3600), apply_workers (1-6), apply_headless and strict_captcha (0/1).
    Blank keeps a value; the engine validates ranges and raises ValueError with a plain sentence, which is flashed (escaped by
    the page)."""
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


def pair_extension(app: Any, req: Req) -> Resp:
    try:
        _shared.stash(app, PAIR_CODE, _shared.mint_pair_code(app.store))
    except Exception as e:
        app.flash("Could not make a pairing code (%s)." % type(e).__name__, "warn")
        return redirect("/settings#extension")
    app.flash("Pairing code ready. Enter it in the extension's popup within 10 minutes.", "ok")
    return redirect("/settings#extension")


def revoke_extension(app: Any, req: Req) -> Resp:
    try:
        pairing.revoke(app.store)
    except Exception as e:
        app.flash("Could not revoke the extension (%s)." % type(e).__name__, "warn")
        return redirect("/settings#extension")
    _shared.take(app, PAIR_CODE)
    app.flash("Extension revoked. It can no longer reach jobwatch until you pair it again.", "ok")
    return redirect("/settings#extension")


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, "(hidden)") if secret and secret != "-" else text


def save_discovery(app: Any, req: Req) -> Resp:
    """enabled, brave_api_key (blank keeps the key), clear_key ('-' removes it), window, ats. The flash never carries the key."""
    fn = getattr(engine, "save_discovery", None)
    if fn is None:
        app.flash("Discovery settings are not available in this install.", "warn")
        return redirect("/settings")
    key = req.f("brave_api_key").strip()[:200]
    if req.f("clear_key"):
        key = "-"
    window = req.f("window") if req.f("window") in _discovery.WINDOW_KEYS else "week"
    allowed = {o.key for o in _shared.ats_options()}
    ats = [a for a in dict.fromkeys(req.fl("ats")) if a in allowed]
    try:
        msg = fn(app.store, enabled=bool(req.f("enabled")), brave_api_key=key or None, window=window, ats=ats)
    except ValueError as e:
        app.flash("Not saved: %s." % (_scrub(str(e), key)[:200].rstrip(".") or "those values are not allowed"), "warn")
        return redirect("/settings#discovery")
    except Exception as e:
        app.flash("Could not save discovery (%s)." % type(e).__name__, "warn")
        return redirect("/settings#discovery")
    app.flash(_scrub(str(msg or ""), key)[:300] or "Discovery settings saved.", "ok")
    return redirect("/settings#discovery")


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
    ("POST", "/settings/discovery", save_discovery),
    ("POST", "/settings/resume/accept", accept_resume),
    ("POST", "/settings/extension/pair", pair_extension),
    ("POST", "/settings/extension/revoke", revoke_extension),
    ("POST", re.compile(r"/settings/([a-z-]+)"), settings_action),
]
