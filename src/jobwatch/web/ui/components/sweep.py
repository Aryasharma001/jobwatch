"""The live sweep status block (rail footer and start/dashboard panel), first painted from ctx.status.

Hooks (spec section 7 plus the live.js additions): [data-live] block with data-state and class sweep--<state>
(waiting | checking | applying | paused | error), [data-live-dot], [data-live-text], [data-countdown], [data-live-big],
[data-live-detail]. Pass hooks=False for static copies (the gallery) so only one live block exists per page.
The wording mirrors deriveView() in static/js/modules/live.js so the first paint and the live updates agree.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from ..html import Markup, classes, el

STATES = ("waiting", "checking", "applying", "paused", "error")


@dataclass(frozen=True)
class SweepView:
    state: str
    text: str
    big: str
    count: str
    detail: str
    last: str


def mmss(seconds: float) -> str:
    total = max(0, int(round(float(seconds or 0))))
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


def _clock(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _last_line(sc: dict) -> str:
    for key, what in (("last_market", "Last market sweep"), ("last_watch", "Last check")):
        last = sc.get(key)
        if isinstance(last, dict) and last.get("summary"):
            return "%s: %s" % (what, last.get("summary"))
    return "No check has finished yet."


def derive(status: Optional[dict], now: Optional[float] = None) -> SweepView:
    """Map an /api/status payload to what the block shows. Pure."""
    if not isinstance(status, dict):
        return SweepView("paused", "Paused", "Automatic checking is paused", "", "Press Check now on the dashboard.",
                         "No check has finished yet.")
    sc = status.get("scheduler") if isinstance(status.get("scheduler"), dict) else {}
    ap = status.get("applying") if isinstance(status.get("applying"), dict) else {}
    net = status.get("network") if isinstance(status.get("network"), dict) else {}
    t = float(now if now is not None else status.get("server_time") or time.time())
    last = _last_line(sc)
    offline = net.get("ok") is False
    net_big = "No connection: %s" % (net.get("message") or "network problem")
    cur = ap.get("current")
    if isinstance(cur, dict):
        detail = str(ap.get("detail") or "working in your browser")
        if ap.get("queued"):
            detail += " (%s more waiting)" % ap.get("queued")
        return SweepView("applying", "Applying...", "Applying: %s" % (cur.get("label") or ""), "", detail, last)
    if sc.get("state") == "checking":
        prog = sc.get("progress")
        count = "%s / %s" % (prog[0], prog[1]) if isinstance(prog, (list, tuple)) and len(prog) == 2 else ""
        big = ("Checking %s now..." % (sc.get("what") or "")).replace("  ", " ")
        return SweepView("checking", "Checking " + count if count else "Checking", big, count,
                         "Looking for new jobs. You will be alerted if something fits.", last)
    if sc.get("running") and sc.get("next_watch_at"):
        count = mmss(float(sc["next_watch_at"]) - t)
        detail = "Next check at %s" % _clock(sc["next_watch_at"])
        if sc.get("next_market_at"):
            detail += ". Whole-market sweep in %s" % mmss(float(sc["next_market_at"]) - t)
        if offline:
            return SweepView("error", "No connection", net_big, "", detail, last)
        return SweepView("waiting", "Next check in " + count, "Waiting for the next check", count, detail, last)
    if offline:
        return SweepView("error", "No connection", net_big, "", "", last)
    return SweepView("paused", "Paused", "Automatic checking is paused", "", "Press Check now on the dashboard.", last)


def sweep(status: Optional[dict], variant: str = "rail", hooks: bool = True, now: Optional[float] = None,
          view: Optional[SweepView] = None) -> Markup:
    """variant "rail" (compact, in the rail footer) or "panel" (start page / dashboard). view overrides derivation (gallery)."""
    v = view or derive(status, now)
    h = hooks or None
    dot = el("span", class_="sweep__dot", aria_hidden="true", data_live_dot=h)
    count = el("span", v.count, class_="sweep__count", data_countdown=h, hidden=not v.count)
    if variant == "panel":
        body = [el("p", "Status", class_="sweep__eyebrow"),
                el("div", dot, el("p", v.big, class_="sweep__big", data_live_big=h), class_="sweep__line"),
                count,
                el("p", v.text, class_="visually-hidden", data_live_text=h),
                el("p", v.detail, class_="sweep__detail", data_live_detail=h),
                el("p", v.last, class_="sweep__last")]
    else:
        body = [el("div", dot, el("span", v.text, class_="sweep__text", data_live_text=h), class_="sweep__line"),
                count,
                el("p", v.detail, class_="sweep__detail", data_live_detail=h)]
    return el("div", body, class_=classes("sweep", "sweep--" + v.state, "sweep--" + ("panel" if variant == "panel" else "rail")),
              data_live=h, data_state=v.state if hooks else None, aria_label="What jobwatch is doing", role="group")
