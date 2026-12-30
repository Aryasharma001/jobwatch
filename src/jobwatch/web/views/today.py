"""Today (/): the morning line, three counts, today's top matches, the one control that matters now (Pause or Resume, Switch to
Auto), the daily limit and the funnel link. Everything the dashboard used to show stays one click away, folded at the end."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, Tuple

from ..ui.components import empty, link_button, page_head, post_form, section, stat, stats
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _mvp
from . import dashboard as dash_view
from .jobs import JobRow

MODE_LINE = {"off": "Applying is off: jobwatch finds jobs and alerts you.",
             "review": "Review mode: jobwatch fills each form and you press Submit.",
             "auto": "Auto mode: jobwatch submits when every required answer is known, never on a CAPTCHA."}


@dataclass(frozen=True)
class TodayVM:
    now: float
    sent: int = 0                     # applied with proof, last 24 hours
    need: int = 0                     # waiting for you now
    ready: int = 0                    # filled, waiting for your Submit click
    mode: str = "review"
    paused: bool = False
    refused: str = ""                 # why Auto cannot be switched on ("" when Setup is complete)
    missing: Tuple[str, ...] = ()     # what Setup still needs
    cap: int = 0
    done: int = 0
    since: str = "today"
    funnel_line: str = ""
    top: Tuple[JobRow, ...] = ()
    tags: Dict[int, Tuple[str, str]] = field(default_factory=dict)
    dash: Optional[dash_view.DashboardVM] = None


def morning_line(vm: TodayVM) -> str:
    return "Sent %d (proof) · %d need you · %d ready to finish" % (vm.sent, vm.need, vm.ready)


def _controls(ctx: Ctx, vm: TodayVM) -> Markup:
    if vm.paused:
        primary = post_form(ctx, "/today/resume", "Resume", "/", kind="primary", size="md")
        line = "Paused: jobwatch applies to nothing until you resume."
    else:
        line = "Auto mode, waiting for Setup." if vm.mode == "auto" and vm.missing else MODE_LINE.get(vm.mode, MODE_LINE["off"])
        if vm.mode == "auto":
            primary = post_form(ctx, "/start/mode", "Switch to Review", "/", size="md", fields={"auto_mode": "review"})
        elif vm.refused:
            primary = el("span", link_button("/setup", "Finish Setup to use Auto", "primary", "md"), class_="today__primary")
        else:
            primary = post_form(ctx, "/start/mode", "Switch to Auto", "/", kind="primary", size="md",
                                fields={"auto_mode": "auto"},
                                confirm="jobwatch will submit applications by itself when every required answer is known. "
                                        "Switch to Auto?")
    pause = None if vm.paused else post_form(ctx, "/today/pause", "Pause", "/", size="md")
    limit = el("p", "Daily limit: %d of %d used %s. " % (vm.done, vm.cap, vm.since), el("a", "Change", href="/settings#basic"),
               class_="today__limit")
    return el("div", el("p", line, class_="today__mode"), el("div", primary, pause, class_="today__actions"), limit,
              class_="today__controls")


def _matches(ctx: Ctx, vm: TodayVM) -> Markup:
    if not vm.top:
        body = empty("No strong or stretch matches yet.", "They appear here as soon as a check finds one.")
    else:
        body = el("ul", [el("li", el("a", j.title or "(untitled job)", href="/job/%d" % j.id, class_="today__job"),
                            el("span", j.company, class_="today__company"),
                            _mvp.tag(*vm.tags.get(j.id, ("", ""))) if vm.tags.get(j.id) else None, class_="today__match")
                         for j in vm.top], class_="today__matches")
    return section("Today's top matches", body, id="today-matches",
                   actions=[link_button("/matches", "All matches", "ghost", "sm", icon_name="chevron-right")])


def render(ctx: Ctx, vm: TodayVM) -> Markup:
    date = datetime.fromtimestamp(vm.now).strftime("%A %d %B")
    head = page_head("Today", eyebrow=date, lede=morning_line(vm))
    counts = stats(stat("Sent with proof", vm.sent, "last 24 hours", href="/applications?bucket=applied"),
                   stat("Need you", vm.need, "questions and checks", href="/applications?bucket=waiting", signal=vm.need > 0),
                   stat("Ready to finish", vm.ready, "filled, waiting for your Submit", href="/applications?bucket=waiting"))
    funnel = (el("p", vm.funnel_line, " ", el("a", "How the last 24 hours went", href="/diagnostics"), class_="today__funnel")
              if vm.funnel_line else None)
    more = (_mvp.fold("Everything else", "Alerts, last night, tonight, the pipeline and every other number.",
                      dash_view.body(ctx, vm.dash, heading=False), id="today-more") if vm.dash is not None else None)
    body = join([head, _mvp.setup_needed(vm.missing, vm.mode), counts, _controls(ctx, vm), _matches(ctx, vm), funnel, more])
    return document(ctx, "Today", body, active="/", heading=False)
