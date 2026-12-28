"""LinkedIn Easy Apply in Settings: the opt-in switch, the LinkedIn-only daily cap, the warning, the Sign in to LinkedIn action and
what jobwatch's LinkedIn window is doing now. Forms: POST /settings/linkedin (linkedin_apply 0/1, linkedin_max_per_day) and POST
/settings/linkedin/sign-in.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..ui.components import button, csrf, field, form_actions, notice, post_form, section
from ..ui.context import Ctx
from ..ui.html import Markup, el

ANCHOR = "linkedin"
WARNING = ("LinkedIn's terms restrict automation, so LinkedIn may limit your account if you switch this on. jobwatch never types "
           "or stores your password and never creates accounts: you sign in yourself in jobwatch's own browser window.")
HOW = ("Off by default. When on, jobwatch opens the LinkedIn job links you add (Jobs, Add leads) and, in Auto mode during your "
       "applying hours, your own LinkedIn job searches for your roles, one job at a time, in its own visible browser window "
       "where you signed in yourself. It never reads your feed, profiles or messages. It fills Easy Apply only, from your saved "
       "answers, and submits only when every required question is answered; anything else waits for you on Needs you. A "
       "security check pauses LinkedIn for 6 hours.")
SWITCH_CHOICES = (("1", "On"), ("0", "Off"))


@dataclass(frozen=True)
class LinkedInVM:
    on: bool = False
    max_per_day: int = 15
    status: str = ""             # one plain sentence: what jobwatch's LinkedIn window is doing now


def status_line(on: bool, lane: dict, paused_until_text: str = "") -> str:
    if not on:
        return "LinkedIn applying is off: LinkedIn links are alert only."
    if lane.get("signing_in"):
        return "jobwatch's LinkedIn window is open for you to sign in. Close it when you are done."
    if paused_until_text:
        return "LinkedIn showed a security check, so LinkedIn applying is paused until %s." % paused_until_text
    running, queued = int(lane.get("running") or 0), int(lane.get("queued") or 0)
    if running:
        return "Applying to a LinkedIn job now; %d more waiting." % queued
    if queued:
        return "%d LinkedIn job(s) waiting. %s" % (queued, str(lane.get("hold") or "")).strip()
    return "Nothing waiting for LinkedIn right now."


def settings_section(ctx: Ctx, vm: LinkedInVM) -> Markup:
    form = el("form", csrf(ctx),
              el("div",
                 field("linkedin_apply", "Apply with LinkedIn Easy Apply", "1" if vm.on else "0", kind="select",
                       choices=SWITCH_CHOICES, hint=WARNING),
                 field("linkedin_max_per_day", "Most LinkedIn applications per day", vm.max_per_day, kind="number", min="0",
                       max="50", step="1", hint="Also counted in your daily cap."),
                 class_="settings__grid"),
              form_actions(button("Save LinkedIn", "primary", type_="submit")),
              method="post", action="/settings/linkedin", autocomplete="off", class_="form settings__form")
    sign_in = el("div", post_form(ctx, "/settings/linkedin/sign-in", "Sign in to LinkedIn", "/settings#" + ANCHOR, size="md",
                                  icon_name="check"),
                 el("span", "Opens jobwatch's LinkedIn window on LinkedIn's sign-in page. Sign in there yourself, then close it.",
                    class_="note"),
                 class_="actions")
    return section("LinkedIn", notice(Markup(WARNING), "warn"), form, sign_in,
                   el("p", vm.status, class_="note") if vm.status else None, id=ANCHOR, eyebrow="Optional", lede=HOW)
