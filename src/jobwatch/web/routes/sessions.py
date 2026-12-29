"""Signed-in sites (docs/SESSIONS.md): POST /sessions/<key>/accept, /dismiss, /off, /signin, /signed-in, /search (Search now)
and /cap. HTTP in, HTTP out: each validates the key (sessions.valid_key, else 404), calls the core and flashes its plain
sentence, then goes back to a safe `next`. Nothing here changes state on a GET. Also the view-models the Settings section, the notification card and the job page
read (state_vm, pending_vm, states, job_site), each degrading to an empty value instead of raising.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import unquote

from ... import sessionlane, sessions, sites
from ..routing import Req, Resp, redirect, safe_next
from ..views import _sessions as view

ACTIONS = ("accept", "dismiss", "off", "signin", "signed-in", "search", "cap")


def _int(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _clock(epoch: Any) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(float(epoch))) if float(epoch or 0) > 0 else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def site_state(r: Mapping[str, Any]) -> view.SiteState:
    """One sessionlane.status_rows dict -> SiteState."""
    signed = r.get("signed_in")
    return view.SiteState(key=str(r.get("key") or ""), label=str(r.get("label") or ""), state=str(r.get("state") or "off"),
                          signed_in=None if signed is None else bool(signed),
                          paused_until=_clock(r.get("paused_until")) if r.get("paused") else "", today=_int(r.get("today")),
                          cap=_int(r.get("cap")), last_search=str(r.get("last_search_at") or "")[:16].replace("T", " "),
                          search=bool(r.get("search")), terms_note=str(r.get("terms_note") or ""),
                          signing_in=bool(r.get("signing_in")), running=_int(r.get("running")), queued=_int(r.get("queued")),
                          hold=str(r.get("hold") or ""), waiting=_int(r.get("waiting")), stuck=bool(r.get("stuck")),
                          state_text=str(r.get("state_text") or ""))


def state_vm(store: Any) -> view.SessionsVM:
    try:
        rows = sessionlane.status_rows(store, waiting=True)
    except Exception:
        rows = []
    return view.SessionsVM(tuple(site_state(r) for r in rows if isinstance(r, Mapping) and sessions.valid_key(r.get("key"))))


def pending_vm(store: Any) -> Tuple[view.Pending, ...]:
    try:
        items = sessions.pending(store, asked=True)
    except Exception:
        items = []
    return tuple(view.Pending(str(p["key"]), str(p.get("label") or ""), _int(p.get("jobs")), str(p.get("terms_note") or ""),
                              on=_on(store, str(p["key"])))
                 for p in items if isinstance(p, Mapping) and sessions.valid_key(p.get("key")))


def _on(store: Any, key: str) -> bool:
    try:
        return sessions.is_on(store, key)
    except Exception:
        return False


def states(store: Any) -> Dict[str, str]:
    """sessions.states, {} when it cannot be read (sites then reads every signed-in site as off)."""
    try:
        return dict(sessions.states(store))
    except Exception:
        return {}


def job_site(store: Any, job: Mapping[str, Any]) -> Tuple[Optional[sites.SiteRow], Optional[view.SiteState]]:
    """(sites.for_job with the owner's choices, the site's state row when it is a signed-in site) for one stored job."""
    try:
        row = sites.for_job(dict(job), sessions=states(store))
    except Exception:
        return None, None
    if row.level not in (sites.SIGNED_IN, sites.ASKS):
        return row, None
    return row, next((r for r in state_vm(store).rows if r.key == row.key), None)


def apply_site(store: Any, job: Mapping[str, Any]) -> str:
    """The name of the signed-in site the job's apply address is on while that site is not on ("" when it is on, or none)."""
    try:
        key = sessions.site_for_job(dict(job))
        return sessions.label_of(key) if key and key != "linkedin" and sessions.get(store, key)["state"] != "on" else ""
    except Exception:
        return ""


# ------------------------------------------------------------------------------------------------------- the actions
def _accept(app: Any, key: str, label: str) -> None:
    sessions.accept(app.store, key)
    why = sessionlane.LANES.sign_in(app.store, key)
    if why:
        app.flash("Applying on %s is on, but its window did not open: %s" % (label, why), "warn")
    else:
        app.flash("Applying on %s is on. jobwatch's %s window is opening: sign in there yourself, then press I'm signed in. "
                  "jobwatch never types or stores your password." % (label, label), "ok")


def _sign_in(app: Any, key: str, label: str, done: bool) -> None:
    if not sessions.is_on(app.store, key):
        app.flash("Applying on %s is off. Press Turn on first." % label, "warn")
        return
    why = (sessionlane.LANES.signed_in if done else sessionlane.LANES.sign_in)(app.store, key)
    if why:
        app.flash(why, "warn")
    elif done:
        app.flash("jobwatch checks its %s window now; the %s jobs that wait start once it is signed in." % (label, label), "ok")
    else:
        app.flash("jobwatch's %s window is opening. Sign in there yourself, then press I'm signed in. jobwatch never types or "
                  "stores your password." % label, "ok")


def _search(app: Any, key: str, label: str) -> None:
    if not sessions.is_on(app.store, key):
        app.flash("Applying on %s is off. Press Turn on first." % label, "warn")
        return
    why = sessionlane.search_now(app.store, key)
    if why:
        app.flash(why, "warn")
    else:
        app.flash("jobwatch is searching %s now in its own %s window, for at most %d minutes. The jobs it finds are added to "
                  "your jobs; Auto mode applies to those that pass your filters. Recent events, further down Settings, say "
                  "what it found." % (label, label, sessionlane.SEARCH_MAX_S // 60), "ok")


def _cap(app: Any, key: str, label: str, raw: str) -> None:
    try:
        n = sessions.set_cap(app.store, key, raw)
    except ValueError as e:
        app.flash("Not saved: %s" % (str(e)[:200] or "that number is not allowed."), "warn")
        return
    app.flash("Saved: jobwatch applies to at most %d %s %s a day." % (n, label, "job" if n == 1 else "jobs"), "ok")


def session_action(app: Any, req: Req, raw_key: str, action: str) -> Resp:
    key = unquote(raw_key)
    if not sessions.valid_key(key) or action not in ACTIONS:
        return app.not_found()
    label = sessions.label_of(key)
    back = redirect(safe_next(req.f("next", view.HREF)))
    try:
        if action == "accept":
            _accept(app, key, label)
        elif action == "dismiss":
            sessions.dismiss(app.store, key)
            app.flash("Not this site: jobwatch does not ask about %s again, and jobs there are alert only. Turn it on any time "
                      "under Settings, Signed-in sites." % label, "ok")
        elif action == "off":
            was = sessions.get(app.store, key)["state"]
            sessions.turn_off(app.store, key)
            app.flash("jobwatch may ask you about %s again, no sooner than a day from now." % label if was == "dismissed" else
                      "Applying on %s is off: the %s jobs that waited were skipped, and jobs there are alert only again."
                      % (label, label), "ok")
        elif action in ("signin", "signed-in"):
            _sign_in(app, key, label, action == "signed-in")
        elif action == "search":
            _search(app, key, label)
        else:
            _cap(app, key, label, req.f("cap"))
    except ValueError as e:
        app.flash(str(e)[:200] or "That is not a site jobwatch knows.", "warn")
    except Exception as e:
        app.flash("Could not change %s (%s)." % (label, type(e).__name__), "warn")
    return back


ROUTES: List[tuple] = [
    ("POST", re.compile(r"/sessions/([^/]+)/(%s)" % "|".join(re.escape(a) for a in ACTIONS)), session_action),
]
