"""The "Before you leave it running overnight" checklist on /welcome and /start, built from the settings in force
(the applying mode, applying hours, practice mode, the questions that hold jobs, whether Playwright is missing). Pure:
view-model in, Markup out. No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List

from ..ui.components import section
from ..ui.html import Markup, el, join

ANCHOR = "overnight"
TITLE = "Before you leave it running overnight"
PACING = "/settings#pacing"
MODE = "/profile#applying"
PLAYWRIGHT_CMD = "pip install playwright"
SIGN_IN_TEXT = ("jobwatch does not start by itself when you sign in to Windows: after a restart (a Windows Update at night, for "
                "example) start it again with python run.py, or nothing runs until you do.")


@dataclass(frozen=True)
class OvernightVM:
    hours_start: int = 0
    hours_end: int = 0              # equal to hours_start: all day
    practice: bool = False          # practice mode is on now
    questions: int = 0              # questions that hold jobs in Needs you (routes/overnight.unblockers)
    has_profile: bool = True        # False on /welcome before the profile exists: links that need one are plain text
    mode: str = "auto"              # engine.auto_mode: off | review | auto
    playwright_missing: bool = False    # the runner check (routes/dashboard.runner_notice) says the Playwright package is missing


def _hours(vm: OvernightVM) -> Markup:
    if vm.hours_start == vm.hours_end:
        return join([Markup("Set your applying hours in "), el("a", "Settings, Pacing", href=PACING),
                     Markup(". Right now jobwatch applies at any hour of the day.")])
    return join([Markup("Your applying hours are %02d:00 to %02d:00 by this computer's clock. Change them in "
                        % (vm.hours_start, vm.hours_end)), el("a", "Settings, Pacing", href=PACING), Markup(".")])


def _mode(vm: OvernightVM) -> Markup:
    if vm.mode == "auto":
        return join([Markup("Auto mode is on: jobwatch sends a form by itself only when every required answer is known. Change "
                            "it in "), el("a", "Profile, Applying", href=MODE), Markup(".")])
    now = "Review mode, so every form waits for your Submit click" if vm.mode == "review" else "off, so nothing is applied to"
    return join([Markup("Choose Auto mode in "), el("a", "Profile, Applying", href=MODE),
                 Markup(". Right now applying is %s and nothing goes out while you are away." % now)])


def _playwright() -> Markup:
    return join([Markup("Install Playwright so jobwatch can fill forms in your Chrome: run "), el("code", PLAYWRIGHT_CMD),
                 Markup(" in a terminal, then start jobwatch again. Without it every job waits for you.")])


def items(vm: OvernightVM) -> List[Markup]:
    practice = (join([Markup("Practice is on now: forms are filled and nothing is sent. Turn it off in "),
                      el("a", "Settings, Pacing", href=PACING), Markup(" when the forms look right.")]) if vm.practice else
                join([Markup("Do a practice run first: tick Practice run in "), el("a", "Settings, Pacing", href=PACING),
                      Markup(", and jobwatch fills the forms but never submits one.")]))
    waiting = (" %d question%s hold%s jobs right now." % (vm.questions, "" if vm.questions == 1 else "s",
                                                          "s" if vm.questions == 1 else "") if vm.questions else "")
    return [Markup("Keep the laptop plugged in and awake. jobwatch asks Windows to stay awake while it applies, but closing the "
                   "lid or pressing the power button still puts it to sleep."),
            Markup(SIGN_IN_TEXT), _playwright() if vm.playwright_missing else None, _mode(vm), _hours(vm), practice,
            join([Markup("Answer the questions that hold the most jobs on "), el("a", "Before tonight", href="/before-tonight"),
                  Markup("." + waiting)]),
            join([Markup("In the morning, read "), el("a", "Last night", href="/last-night"),
                  Markup(": what was sent, what was not confirmed and what needs you.")])]


def checklist(vm: OvernightVM, eyebrow: str = "") -> Markup:
    rows = items(vm) if vm.has_profile else items(vm)[:3] + [
        Markup("Once your profile is saved: choose Auto mode, set applying hours, do a practice run, answer the questions that "
               "hold the most jobs, and read Last night in the morning.")]
    return section(TITLE, el("ul", [el("li", r, class_="overnight__item") for r in rows if r is not None], class_="overnight"),
                   id=ANCHOR, eyebrow=eyebrow)
