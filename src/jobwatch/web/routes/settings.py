"""Settings: GET/POST /settings, GET /diagnostics (text to copy), POST /settings/resume/accept|auto, POST
/settings/extension/pair|revoke, POST /settings/suppressed/remove, POST /settings/<action>. HTTP in, HTTP out.

Pairing: POST /settings/extension/pair answers JSON ({"ok", "code", "until"}) when asked with `Accept: application/json`, for the
one-click Connect (assist.js hands the code to the extension); otherwise the code is shown on the next page only (it is single
use and lives 10 minutes). The bearer token never reaches this module.
"""
from __future__ import annotations

import os
import re
from typing import Any

from ... import diagnostics, engine, notify, paths, perf, scheduler
from ...ext import pairing
from ..routing import Req, Resp, json_resp, redirect, safe_next
from ..views import _resume
from ..views import settings as settings_view
from . import _shared

PAIR_CODE = "ext_pair_code"
NO_STORE = {"Cache-Control": "no-store"}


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
    ext = _shared.extension_vm(app.store, _shared.take(app, PAIR_CODE), _shared.port_note(req))
    vm = settings_view.settings_vm(profile, events, insecure, app.os_alerts_on(), app.network, data_dir, extension=ext,
                                   resume=_shared.resume_vm(app.store), suppressed=_shared.suppressed_vm(app.store),
                                   market_minutes=scheduler.market_minutes(app.store),
                                   scan_bytes=scheduler.scan_bytes_today(app.store), notify_min=engine.notify_min(app.store))
    return Resp(200, settings_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def save_settings(app: Any, req: Req) -> Resp:
    """market_every_minutes: 15, 30 or 60 (anything else keeps the old choice); the market lane is planned again from its last
    start. notify_min_score: a whole number from 50 to 100 (anything else keeps the old one); a lower one tells at once about
    the jobs it now reaches (engine.alert_due). os_alerts: the box."""
    raw = req.f("market_every_minutes").strip()
    minutes = int(raw) if raw.isdigit() and int(raw) in scheduler.MARKET_CHOICES else None
    if minutes is not None:
        app.store.set_setting(scheduler.MARKET_SETTING, minutes)
        if app.scheduler is not None and hasattr(app.scheduler, "reschedule"):
            app.scheduler.reschedule("market")
    on = bool(req.f("os_alerts"))
    app.store.set_setting("os_alerts", on)
    notify.OS_ENABLED = on and not os.environ.get("JOBWATCH_NO_OS_NOTIFY")
    raw = req.f("notify_min_score").strip()
    lo, hi = engine.NOTIFY_MIN_LIMITS
    old = engine.notify_min(app.store)
    if raw.isdigit() and lo <= int(raw) <= hi:
        app.store.set_setting(engine.NOTIFY_MIN_KEY, int(raw))
        if int(raw) < old:
            engine.alert_due(app.store)
    app.flash("Settings saved. The whole market is searched every %d minutes. Jobs scoring %d or more alert you once."
              % (scheduler.market_minutes(app.store), engine.notify_min(app.store)), "ok")
    return redirect("/settings")


def diagnostics_text(app: Any, req: Req) -> Resp:
    """GET /diagnostics: diagnostics.bundle as plain text (scrubbed there) for the person to copy, then the slow pages and the
    database speed (perf.py: route and query names, times and thread names only). Nothing is sent anywhere."""
    text = diagnostics.bundle(app.store).rstrip("\n")
    extra = []
    slow = getattr(app, "slow", None)
    extra += ["", "== slow pages"] + slow.text() if slow is not None else []
    extra += ["", "== database speed"] + perf.speed_text(app.store)
    return Resp(200, text + "\n" + "\n".join(extra) + "\n", "text/plain; charset=utf-8", headers=NO_STORE)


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
    app.flash(str(msg or "")[:300] or "Saved. Assisted apply uses these answers from the next form.", "ok")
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
    app.flash("Answers from your resume now fill required questions without asking." if on else
              "Answers from your resume now wait for your OK.", "ok")
    return redirect(_resume.HREF)


def _wants_json(req: Req) -> bool:
    return "application/json" in req.header("Accept").lower()


def pair_extension(app: Any, req: Req) -> Resp:
    back = safe_next(req.f("next", "/settings#extension"))
    try:
        code, until = _shared.mint_pair_code(app.store)
    except Exception as e:
        if _wants_json(req):
            return json_resp({"ok": False, "reason": "Could not make a connection code (%s)." % type(e).__name__}, 500)
        app.flash("Could not make a connection code (%s)." % type(e).__name__, "warn")
        return redirect(back)
    if _wants_json(req):
        return json_resp({"ok": True, "code": code, "until": until})
    _shared.stash(app, PAIR_CODE, (code, until))
    app.flash("Connection code ready. Type it into the extension's popup within %d minutes." % (pairing.CODE_TTL_S // 60), "ok")
    return redirect(back if back.startswith(("/settings", "/setup")) else "/settings#extension")


def revoke_extension(app: Any, req: Req) -> Resp:
    try:
        pairing.revoke(app.store)
    except Exception as e:
        app.flash("Could not disconnect the extension (%s)." % type(e).__name__, "warn")
        return redirect("/settings#extension")
    _shared.take(app, PAIR_CODE)
    app.flash("Extension disconnected. It can no longer reach jobwatch until you connect it again.", "ok")
    return redirect("/settings#extension")


def unsuppress_company(app: Any, req: Req) -> Resp:
    """company: the normalised name from the list in Settings. Its jobs show on the Jobs page again."""
    name = req.f("company")
    if name and app.store.unsuppress_company(name):
        app.flash("%s is back in: you no longer skip it." % _shared.suppressed_label(app.store, name), "ok")
    else:
        app.flash("That company was not on the list.", "info")
    return redirect("/settings#skipped")


def settings_action(app: Any, req: Req, action: str) -> Resp:
    nxt = safe_next(req.f("next", "/settings"))
    if action == "test-alert":
        notify.notify("jobwatch test alert", "If you can hear this and see it, alerts work.", True, "This is a test alert.",
                      link="/settings", kind="test")
        app.flash("Test alert sent. You should see it and hear it.", "ok")
    elif action == "check-now":
        if app.scheduler:
            app.scheduler.run_now("watch")
            app.flash("Checking now. Watch the status at the bottom of the menu.", "ok")
        else:
            app.flash("Scheduled checking is not running in this session.", "warn")
    elif action == "market-now":
        if app.scheduler:
            app.scheduler.run_now("market")
            app.flash("Searching the whole market now. It can take several minutes.", "ok")
        else:
            app.flash("Scheduled checking is not running in this session.", "warn")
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
    ("POST", "/settings/resume/accept", accept_resume),
    ("POST", "/settings/resume/auto", save_resume_auto),
    ("POST", "/settings/extension/pair", pair_extension),
    ("POST", "/settings/extension/revoke", revoke_extension),
    ("POST", "/settings/suppressed/remove", unsuppress_company),
    ("POST", re.compile(r"/settings/(test-alert|check-now|market-now|preflight|insecure)"), settings_action),
]
