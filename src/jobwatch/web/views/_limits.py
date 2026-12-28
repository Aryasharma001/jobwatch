"""Settings, Limits: what jobwatch enforces right now, one plain sentence per limit, built from the values the engine's getters
return (engine.get_pacing, engine.max_posting_age, engine.auto_mode, engine.cap_day_start, engine.apply_window_text), the
apply queue's VENDOR_LIMIT, the signed-in sites that are on with their daily limits (sessions.on_keys, sessions.cap), counts.today_counts ("applied" so far this cap day) and forecast.tonight (what the daily limit
leaves for the coming window: the same figure the Tonight card is limited by). Pure: values in, sentences out. No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Tuple

from ..ui.components import section
from ..ui.html import Markup, el

ANCHOR = "limits"
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ALL_DAYS = 127
PACING = "#pacing"
PROFILE = "/profile#applying"
SESSIONS = "#sessions"


@dataclass(frozen=True)
class LimitsVM:
    mode: str = "off"                 # engine.auto_mode: off | review | auto
    cap: int = 0                      # Applications per day (the profile's max_apply_per_day)
    cooldown_days: int = 0
    hours_start: int = 0
    hours_end: int = 0
    days: int = ALL_DAYS              # weekday bitmask, bit 0 Monday
    workers: int = 1                  # apply_workers: Auto mode applications at the same time
    vendor_limit: int = 0             # applyqueue.VENDOR_LIMIT
    max_age: int = 0                  # engine.max_posting_age (0 = no limit)
    done: Optional[int] = None        # counts.today_counts' applied, None when it could not be read
    night: bool = False               # engine.cap_day_start is not None: the cap day starts at the start hour
    window_text: str = ""             # engine.apply_window_text: "" while Auto mode may apply now
    since: str = ""                   # since_text of the cap day ("since 22:00 on Sunday"); "" falls back to the hours
    practice: bool = False            # practice mode: nothing is sent, the daily limit is not used
    left: Optional[int] = None        # forecast.tonight cap.left: what the limit leaves for the coming window
    open_now: bool = False            # forecast.tonight window.open_now
    begin: str = ""                   # forecast.tonight window: "22:00"
    end: str = ""                     # ... "07:00"
    sites: Tuple[Tuple[str, int], ...] = ()   # the signed-in sites that are on: (label, its daily limit)
    sites_at_once: int = 0            # sessionlane.SITES_AT_ONCE: signed-in sites (LinkedIn apart) applying at the same time


def since_text(start: Optional[datetime], now: datetime) -> str:
    """The start of the cap day in words (counts.cap_day): "today" from midnight, else "since 22:00" (that day) or "since 22:00
    on Sunday"."""
    if start is None:
        return "today"
    if start == now.replace(hour=0, minute=0, second=0, microsecond=0):
        return "today"
    return "since %s" % start.strftime("%H:%M") + ("" if start.date() == now.date() else " on %s" % start.strftime("%A"))


def _plural(n: int, one: str, many: str) -> str:
    return "%d %s" % (n, one if n == 1 else many)


def _days(mask: int) -> str:
    if mask & ALL_DAYS == ALL_DAYS:
        return "every day"
    return "on " + ", ".join(d for i, d in enumerate(DAY_SHORT) if mask >> i & 1)


def lines(vm: LimitsVM) -> List[Tuple[str, str, str]]:
    """[(label, sentence, href of the setting)] in the order of the summary."""
    out: List[Tuple[str, str, str]] = []
    counted = ("applications that went out (submitted, or sent but not confirmed)" if vm.mode == "auto" else
               "forms filled for you and applications that went out")
    if vm.cap <= 0:
        cap = "Applications per day is 0, so jobwatch starts no application by itself."
    else:
        per = ("per night, counted from %02d:00" % vm.hours_start) if vm.night else "per day, counted from midnight"
        cap = "At most %s %s. It counts %s." % (_plural(vm.cap, "application", "applications"), per, counted)
    out.append(("Applications per day", cap, PACING))
    if vm.cooldown_days > 0:
        cool = ("One application per company every %s: once a job at a company is queued, waiting for you, filled or sent, "
                "the other jobs there wait." % _plural(vm.cooldown_days, "day", "days"))
    else:
        cool = "No company cooldown: jobwatch may apply to several jobs at the same company on the same day."
    out.append(("Per company", cool, PACING))
    if vm.hours_start == vm.hours_end:
        hours = "Auto mode applies at any hour, %s." % _days(vm.days)
    else:
        hours = "Auto mode applies only between %02d:00 and %02d:00 by this computer's clock, %s." % (
            vm.hours_start, vm.hours_end, _days(vm.days))
        if vm.hours_start > vm.hours_end:
            hours += " The hours after midnight belong to the evening they started on."
    out.append(("Applying hours", hours, PACING))
    out.append(("At the same time",
                "Auto mode runs up to %s at the same time, each in its own browser. Review mode opens one form at a time."
                % _plural(vm.workers, "application", "applications"), PACING))
    if vm.vendor_limit > 0:
        out.append(("Per application site",
                    "At most %s on the same application site (such as Greenhouse or Lever) run at once; the others wait their "
                    "turn." % _plural(vm.vendor_limit, "application", "applications"), ""))
    if vm.max_age > 0:
        age = ("Auto mode applies only to jobs posted in the last %s; a job without a posting date counts from the day "
               "jobwatch first saw it." % _plural(vm.max_age, "day", "days"))
    else:
        age = "No posting-age limit: Auto mode applies to jobs however long ago they were posted."
    out.append(("Posting age", age, PROFILE))
    if vm.sites:
        each = ", ".join("%s %d" % (label, n) for label, n in vm.sites)
        signed = ("On the signed-in sites you turned on, at most this many a day each: %s. They count in your daily limit "
                  "too. Each site applies to one job at a time%s." % (
                      each, ", and at most %d sites (LinkedIn apart) at the same time" % vm.sites_at_once
                      if vm.sites_at_once else ""))
    else:
        signed = "No signed-in site is on, so jobwatch applies on none of them."
    out.append(("Signed-in sites", signed, SESSIONS))
    return out


def now_line(vm: LimitsVM) -> str:
    """What the limits mean right now: how many went out this cap day (counts.today_counts) and what the limit leaves for the
    coming window (forecast.tonight, the figure the Tonight card uses), so the two never read as a contradiction; then
    apply_window_text. Practice never uses the limit, and says so. "" when nothing could be read."""
    parts = []
    span = vm.since or ("since %02d:00" % vm.hours_start if vm.night else "today")
    if vm.practice:
        parts.append("Practice is on: forms are filled and nothing is sent, so practice fills never count against the daily "
                     "limit.")
    if vm.done is not None and vm.cap > 0:
        line = "%d applied %s." % (vm.done, span)
        if vm.left is not None and not vm.practice:
            if vm.open_now:
                line += " The limit leaves %d of %d until %s." % (vm.left, vm.cap, vm.end) if vm.end else \
                    " The limit leaves %d of %d now." % (vm.left, vm.cap)
            elif vm.begin:
                again = "The count starts again at %s, so the limit" % vm.begin if vm.left == vm.cap and vm.done else "The limit"
                line += " %s leaves %d of %d for %s to %s." % (again, vm.left, vm.cap, vm.begin, vm.end)
        parts.append(line)
    if vm.mode == "auto" and vm.window_text:
        parts.append(vm.window_text)
    if vm.mode == "off":
        parts.append("Applying is off, so none of this starts anything until you choose Review or Auto.")
    return " ".join(parts)


def summary(vm: Optional[LimitsVM]) -> Markup:
    if vm is None:
        return Markup("")
    rows = [el("li", el("span", label, class_="limits__label"),
               el("span", text, " ", el("a", "Change", href=href, class_="limits__change") if href else None,
                  class_="limits__text"), class_="limits__row")
            for label, text, href in lines(vm)]
    now = now_line(vm)
    return section("Limits", el("ul", rows, class_="limits"),
                   el("p", el("strong", "Right now: "), now, class_="limits__now") if now else None, id=ANCHOR,
                   lede="What jobwatch enforces with your current settings. The sections below change them.")
