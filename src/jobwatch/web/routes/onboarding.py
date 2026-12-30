"""The first-run path: GET /welcome, GET/POST /onboarding, GET /start, POST /start/apply, POST /start/mode. HTTP in, HTTP out.

/api/journey stays on App (app.py). POST /start/mode is the Start page's Auto mode switch: it changes only the mode (POST
/profile would rewrite every profile field), then kicks applying exactly like a profile save does.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

from ... import counts, engine
from .. import app as webapp
from ..routing import Req, Resp, redirect
from ..views import _limits
from ..views import onboarding as onboarding_view
from ..views import start as start_view
from ..views import welcome as welcome_view
from ..views._profile_fields import answers_form, profile_form
from . import _mvp, overnight
from .dashboard import practice_now, split_practice
from .profile import NO_STORE, kick_apply, resume_state, save_profile_form

MODE_FLASH = {"off": "Applying is off. jobwatch only alerts you.",
              "review": "Review mode is on: jobwatch fills each form and you click Submit.",
              "auto": "Auto mode is on: jobwatch submits only when every required question is answered, never on a CAPTCHA."}


def welcome(app: Any, req: Req) -> Resp:
    vm = replace(welcome_view.welcome_vm(engine.load_profile(), engine.profile_exists(), app.market_registry_size()),
                 overnight=overnight.overnight_vm(app))
    return Resp(200, welcome_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def onboarding_get(app: Any, req: Req) -> Resp:
    try:
        app.store.set_setting("welcome_seen", True)   # lets engine.journey() tell "welcome" from "profile"
    except Exception:
        pass
    profile = engine.load_profile()
    answers = app._answers()
    vm = onboarding_view.OnboardingVM(form=profile_form(profile, engine.auto_mode(profile)),
                                      answers=answers_form(answers, resume_state(answers.get("resume_path"))))
    return Resp(200, onboarding_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def onboarding_post(app: Any, req: Req) -> Resp:
    return save_profile_form(app, req, "/start", onboarding=True)


def start(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    j = app.journey(engine.load_profile())
    labels = webapp.domain_taxonomy()[1]
    stats = (j.get("apply") or {}).get("stats") or app.apply_stats()
    try:
        stats = split_practice(stats, practice_now(engine.queue_sets(app.store)))
    except Exception:
        pass
    vm = replace(start_view.start_vm(j, labels, stats), overnight=overnight.overnight_vm(app))
    try:
        now = datetime.fromtimestamp(engine.clock())
        vm = replace(vm, since=_limits.since_text(counts.cap_day(app.store, now), now))   # done_today: engine.applied_today
    except Exception:
        pass
    return Resp(200, start_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def start_apply(app: Any, req: Req) -> Resp:
    fn = getattr(engine, "start_initial_apply", None)
    if fn is None:
        app.flash("Starting applications from here is not available in this install.", "warn")
        return redirect("/start")
    try:
        res = fn(app.store, engine.load_profile()) or {}
    except Exception as e:
        app.flash("Could not start applying (%s). Details are in Settings, Recent events." % type(e).__name__, "warn")
        return redirect("/start")
    queued = int(res.get("queued") or 0)
    if queued:
        how = ("Each one is submitted only when every required answer is known, never on a CAPTCHA."
               if engine.auto_mode(engine.load_profile()) == "auto"
               else "A browser window opens for each one; check it and click Submit.")
        app.flash("Applying has started: %d queued. %s" % (queued, how), "ok")
    else:
        app.flash(str(res.get("reason") or "Nothing was queued."), "warn")
    return redirect("/start")


def start_mode(app: Any, req: Req) -> Resp:
    if not engine.profile_exists():
        return redirect("/welcome")
    mode = req.f("auto_mode")
    if mode not in MODE_FLASH:
        app.flash("Pick Off, Review or Auto.", "warn")
        return redirect("/start")
    profile = engine.load_profile()
    refused = _mvp.auto_refused(app.store, profile, app._answers()) if mode == "auto" else ""
    if refused:
        app.flash(refused, "warn")
        return redirect(req.f("next", "/start"))
    engine.set_auto_mode(profile, mode)
    engine.save_profile(profile)
    app.flash(MODE_FLASH[mode] + kick_apply(app, profile, "mode changed on the start page"), "ok")
    return redirect(req.f("next", "/start"))


ROUTES = [
    ("GET", "/welcome", welcome),
    ("GET", "/onboarding", onboarding_get),
    ("POST", "/onboarding", onboarding_post),
    ("GET", "/start", start),
    ("POST", "/start/apply", start_apply),
    ("POST", "/start/mode", start_mode),
]
