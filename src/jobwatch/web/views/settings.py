"""Settings (/settings): grouped, ruled sections with an in-page index. Checking and alerts (POST /settings), the daily summary
(POST /settings/followup), run-now tools
(POST /settings/<action>), pacing incl. the per-application time limit, the Auto-mode workers, hidden window, strict
CAPTCHA rule and applying hours and days (POST /settings/pacing), resume suggestions waiting for the user's OK (views/_resume.py, POST
/settings/resume/accept), the browser extension (views/_ext.py), web search (views/_discovery.py), certificates, the data folder,
the signed-in sites (views/_sessions.py, POST /sessions/<key>/...), LinkedIn Easy Apply (views/_linkedin.py, POST
/settings/linkedin and /settings/linkedin/sign-in), the AI answers card (views/_ai.py: a link to /settings/ai) and recent events.

Hooks: nav.index[data-spy]; [data-sound-toggle] > [data-sound-label] and [data-sound-test] (sound.js, delegated, so these work
next to the rail's copies); one-button forms are form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Mapping, Optional, Sequence, Tuple

from ... import sites as site_table
from ...apply import learned
from ...applyqueue import JOB_TIMEOUT_LIMITS, MAX_WORKERS
from ...engine import PACING_LIMITS
from ...engine import PACING_DEFAULTS
from ...engine import _PACING_LABELS
from ...models import MAX_APPLY_PER_DAY, Profile
from ..ui.components import (Choice, Column, button, choices, csrf, empty, field, form_actions, hidden, icon, ledger, link_button,
                             meta_list, check, page_head, post_form, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from . import _ai, _discovery, _ext, _limits, _linkedin, _mvp, _resume, _sessions

TITLE = "Settings"
EVENTS_SHOWN = 100            # recent events the page lists (the route reads this many)
NEXT = "/settings"
# (key, label, min, max, default, hint)
def _number(key: str, label: str, hint: str = "") -> Tuple[str, str, int, int, int, str]:
    lo, hi = PACING_LIMITS[key]
    return key, label, lo, hi, PACING_DEFAULTS[key], hint


PACING_NUMBERS: Sequence[Tuple[str, str, int, int, int, str]] = (
    _number("company_cooldown_days", "Days to wait before applying to the same company again"),
    _number("apply_gap_min", "Shortest pause between applications (seconds)"),
    _number("apply_gap_max", "Longest pause between applications (seconds)"),
    ("apply_job_timeout_s", "Longest time one application may take (seconds)", JOB_TIMEOUT_LIMITS[0], JOB_TIMEOUT_LIMITS[1],
     PACING_DEFAULTS["apply_job_timeout_s"], "A single application that does not finish in this time is stopped and marked as an error."),
    ("max_apply_per_day", "Most applications per day", 0, MAX_APPLY_PER_DAY, Profile().max_apply_per_day,
     "The same daily cap as in your profile."),
    ("apply_workers", "Applications at the same time", 1, MAX_WORKERS, PACING_DEFAULTS["apply_workers"],
     "Auto mode only, 1 to %d. Each runs in its own browser; 1 means one after another." % MAX_WORKERS))
# (key, label, default, hint)
PACING_SWITCHES: Sequence[Tuple[str, str, int, str]] = (
    ("apply_headless", "Run Auto applications in a hidden window", 1,
     "Review mode always opens a visible window, because you check the form and click Submit there."),
    ("strict_captcha", "Never auto-submit a form that embeds any CAPTCHA, even an invisible one", 0,
     "Off: only a CAPTCHA that shows a challenge stops Auto. On: any CAPTCHA on the form stops it and the job waits on Needs you."))
SWITCH_CHOICES = (("1", "On"), ("0", "Off"))
PRACTICE_LABEL = "Practice run: fill forms but never submit"
PRACTICE_HINT = ("Auto mode reads, opens and fills every form as on a real night and never clicks Submit, so nothing is sent. "
                 "Questions, CAPTCHAs and fields it cannot fill still come to Needs you. Turn it off when the forms look right: "
                 "the jobs filled for practice are then applied to for real.")
TRUST_LABEL = _PACING_LABELS["trust_seen_vendors"]


def _names(keys: Any) -> str:
    names = sorted((learned.label(k) for k in keys), key=str.lower)
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


TRUST_HINT = ("With this on, a site applies by itself only after you finished one application there yourself, with jobwatch "
              "filling the form, and jobwatch recognised the confirmation. Only %s can work this way. Every other safety check "
              "still applies. The first automatic application on a site runs alone as a test, and the site goes back to filling "
              "the form for you to submit if one ends without a confirmation." % _names(learned.PROMOTABLE))
SEEN_NOTE = ("Sites where you finished an application yourself after jobwatch filled the form. jobwatch keeps only the wording "
             "and the shape of the address of the confirmation, never what you typed.")
SEEN_EMPTY = ("No site yet.", "Finish one application yourself after jobwatch fills it, and it appears here.")
DIAGNOSTICS_HREF = "/diagnostics"
HOUR_CHOICES = tuple((str(h), "%02d:00" % h) for h in range(24))
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ALL_DAYS = 127
LEVEL_STAMP = {site_table.APPLIES: "ok", site_table.SIGNED_IN: "ok", site_table.FILLS: "", site_table.ALERT: "signal",
               site_table.ASKS: "signal", site_table.STOPS: "stretch", site_table.NEVER: "muted"}
LEVEL_VARIANT = {"error": "signal", "warn": "stretch", "warning": "stretch", "info": "muted"}
# (anchor of the <details>, title, what it holds, the section anchors inside it, in page order)
GROUPS: Sequence[Tuple[str, str, str, Tuple[str, ...]]] = (
    ("group-applying", "Applying", "Pacing, applying hours, sites, signed-in sites, skipped companies, resume suggestions, AI "
     "answers, the browser extension and LinkedIn.", ("pacing", "sites", _sessions.ANCHOR, "skipped", _resume.ANCHOR, _ai.ANCHOR,
                                                     "extension", _linkedin.ANCHOR)),
    ("group-checking", "Checking and alerts", "How often jobwatch checks, sound and alerts, the daily summary, run-now tools and "
     "web search.", ("checking", "followup", "run", "discovery")),
    ("group-computer", "This computer", "Certificates, the data folder, the recent events and the diagnostics text.",
     ("certificates", "data", "events", "diagnostics")))
TITLES = {"checking": "Checking and alerts", "followup": "Daily summary", "run": "Run now", "pacing": "Pacing",
          "sites": "Where jobwatch applies", _sessions.ANCHOR: _sessions.TITLE, "skipped": "Skipped companies", _resume.ANCHOR: "Resume suggestions",
          _ai.ANCHOR: _ai.TITLE, "extension": "Browser extension", _linkedin.ANCHOR: "LinkedIn", "discovery": "Web search",
          "certificates": "Certificates", "data": "Your data", "events": "Recent events", "diagnostics": "Copy diagnostics"}
INDEX = ((_limits.ANCHOR, "Limits"),) + tuple((a, TITLES[a]) for _g, _t, _n, anchors in GROUPS for a in anchors)


@dataclass(frozen=True)
class EventRow:
    when: str
    level: str
    message: str


@dataclass(frozen=True)
class SettingsVM:
    interval_minutes: str = "15"
    market_interval_minutes: str = "120"
    os_alerts: bool = True
    insecure: bool = False
    network: Optional[Tuple[bool, str]] = None
    pacing: Mapping[str, Any] = dc_field(default_factory=dict)
    data_dir: str = ""
    events: Tuple[EventRow, ...] = ()
    extension: _ext.ExtensionVM = _ext.ExtensionVM()
    discovery: _discovery.DiscoveryVM = _discovery.DiscoveryVM()
    resume: _resume.ResumeVM = _resume.ResumeVM()
    suppressed: Tuple[Tuple[str, str], ...] = ()      # (normalised name, display name) of companies you are not interested in
    sites: Tuple[site_table.SiteRow, ...] = ()        # sites.site_levels(): what jobwatch can do on each site
    sites_now: str = ""                               # sites.right_now: what that means with the current mode, browser and extension
    linkedin: _linkedin.LinkedInVM = _linkedin.LinkedInVM()
    daily_summary: bool = True
    limits: Optional[_limits.LimitsVM] = None         # the Limits summary; None leaves it out
    seen: Tuple[Tuple[str, str], ...] = ()            # (site, sentence) of every site whose confirmation you completed by hand
    sessions: _sessions.SessionsVM = _sessions.SessionsVM()   # the signed-in sites, one row per site
    basic: Optional["BasicVM"] = None                          # the three settings shown first; None leaves the block out


@dataclass(frozen=True)
class BasicVM:
    mode: str = "review"
    cap: int = 10
    paused: bool = False
    refused: str = ""                 # why Auto cannot be chosen yet ("" when Setup is complete)
    follow_up: bool = False           # awake.follow_up_on: the visible window for Greenhouse's emailed code
    sessions_auto: bool = False       # sessionlane.auto_on: signed-in sites search and apply by themselves


BASIC_MODES = (Choice("review", "Review", "jobwatch fills each form; you press Submit."),
               Choice("auto", "Auto", "jobwatch submits when every required answer is known."),
               Choice("off", "Off", "jobwatch only finds jobs and alerts you."))


def basic(ctx: Ctx, b: BasicVM) -> Markup:
    """Mode, daily limit and Pause: the settings most people ever change."""
    form = el("form", csrf(ctx),
              choices("How jobwatch applies", "auto_mode", BASIC_MODES, b.mode,
                      hint=b.refused or "Auto is available once Setup is complete."),
              field("max_apply_per_day", "Daily limit", str(b.cap), kind="number", min="0", max=str(MAX_APPLY_PER_DAY),
                    hint="The most applications jobwatch sends in a day.", id="basic-max-apply"),
              form_actions(button("Save", kind="primary", type_="submit")),
              method="post", action="/settings/basic", class_="settings__form")
    pause = (post_form(ctx, "/today/resume", "Resume", "/settings", kind="primary") if b.paused
             else post_form(ctx, "/today/pause", "Pause", "/settings"))
    return section("Basics", form, el("p", "Paused: nothing is sent until you resume. " if b.paused else
                                      "Pause stops applying at once; jobwatch keeps finding jobs. ", pause, class_="note"),
                   id="basic")


def optin(ctx: Ctx, b: BasicVM) -> Markup:
    """The two opt-in switches, both off until you turn them on."""
    form = el("form", csrf(ctx), hidden("optin_form", "1"),
              check("follow_up", "Open a visible window for Greenhouse's emailed code while I'm awake", b.follow_up,
                    hint="During the hours you are usually awake, an application that stops at Greenhouse's emailed code "
                         "opens in a window with a loud alert, so you can type the code. Off: it waits in Applications, "
                         "Waiting for you."),
              check("sessions_auto", "Let signed-in sites search and apply by themselves", b.sessions_auto,
                    hint="On the signed-in sites you turned on, jobwatch searches and applies by itself within each site's daily "
                         "limit. Off: their jobs are Manual, and you open them."),
              form_actions(button("Save", type_="submit")), method="post", action="/settings/optin", class_="settings__form")
    return section("Opt-in", form, id="optin")


def other_pages() -> Markup:
    from ..ui.shell import MORE_PAGES
    return el("ul", [el("li", el("a", label, href=href), " ", el("span", what, class_="note"))
                     for href, label, what in MORE_PAGES], class_="settings__pages")


def _minutes(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    return str(int(f)) if f.is_integer() else str(f)


def fmt_time(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def settings_vm(profile: Any, events: Sequence[Mapping[str, Any]], insecure: bool, os_alerts: bool, network: Any,
                pacing: Optional[Mapping[str, Any]], data_dir: str,
                extension: Optional[_ext.ExtensionVM] = None, discovery: Optional[_discovery.DiscoveryVM] = None,
                resume: Optional[_resume.ResumeVM] = None,
                suppressed: Sequence[Tuple[str, str]] = (), sites: Optional[Sequence[site_table.SiteRow]] = None,
                sites_now: str = "", linkedin: Optional[_linkedin.LinkedInVM] = None, daily_summary: bool = True,
                limits: Optional[_limits.LimitsVM] = None,
                seen: Sequence[Tuple[str, str]] = (), sessions: Optional[_sessions.SessionsVM] = None) -> SettingsVM:
    """Pure: engine values in, view-model out."""
    net = (bool(network[0]), str(network[1])) if isinstance(network, (list, tuple)) and len(network) == 2 else None
    rows = tuple(EventRow(fmt_time(e.get("time") or e.get("ts") or ""), str(e.get("level") or ""), str(e.get("message") or ""))
                 for e in (events or []) if isinstance(e, Mapping))
    return SettingsVM(interval_minutes=_minutes(getattr(profile, "interval_minutes", 15)),
                      market_interval_minutes=_minutes(getattr(profile, "market_interval_minutes", 120)),
                      os_alerts=bool(os_alerts), insecure=bool(insecure), network=net, pacing=dict(pacing or {}),
                      data_dir=str(data_dir or ""), events=rows, extension=extension or _ext.ExtensionVM(),
                      discovery=discovery or _discovery.DiscoveryVM(), resume=resume or _resume.ResumeVM(),
                      suppressed=tuple((str(n), str(d)) for n, d in suppressed),
                      sites=tuple(site_table.site_levels() if sites is None else sites), sites_now=str(sites_now or ""),
                      linkedin=linkedin or _linkedin.LinkedInVM(), daily_summary=bool(daily_summary), limits=limits,
                      seen=tuple((str(site), str(text)) for site, text in seen), sessions=sessions or _sessions.SessionsVM())


# --------------------------------------------------------------------------------------------------- sections
def _checking(ctx: Ctx, vm: SettingsVM) -> Markup:
    form = el("form", csrf(ctx),
              el("div",
                 field("interval_minutes", "Check my watchlist every (minutes)", vm.interval_minutes, kind="number", min="1",
                       max="1440", step="1"),
                 field("market_interval_minutes", "Sweep the whole market every (minutes)", vm.market_interval_minutes,
                       kind="number", min="15", max="2880", step="5"),
                 class_="settings__grid"),
              check("os_alerts", "Also make sounds and popups outside the browser (operating system alerts)", vm.os_alerts),
              form_actions(button("Save", "primary", type_="submit"),
                           el("span", "New timing applies after the next check.", class_="note")),
              method="post", action="/settings", class_="form settings__form")
    sound = el("div",
               el("button", icon("sound"), el("span", "Sound: on", class_="btn__label", data_sound_label=True), type="button",
                  class_="btn", data_sound_toggle=True, aria_pressed="true"),
               button("Play a test sound", icon_name="play", data_sound_test=True),
               post_form(ctx, "/settings/test-alert", "Send a test alert", NEXT, size="md", icon_name="bell"),
               class_="actions")
    return section("Checking and alerts", form,
                   el("h3", "Sound in this tab", class_="settings__sub"),
                   el("p", "Browsers keep a tab silent until you click it once. The test alert also shows on the dashboard.",
                      class_="note"),
                   sound, id="checking")


def _daily(ctx: Ctx, vm: SettingsVM) -> Markup:
    form = el("form", csrf(ctx),
              el("div",
                 field("daily_summary", "Daily summary", "1" if vm.daily_summary else "0", kind="select", choices=SWITCH_CHOICES,
                       hint="One quiet notification after 8:00 with the last 24 hours, only when something happened."),
                 class_="settings__grid"),
              form_actions(button("Save", "primary", type_="submit")),
              method="post", action="/settings/followup", class_="form settings__form")
    return section("Daily summary", form, id="followup", lede="At most one quiet notification a day, on this computer only.")


def _run(ctx: Ctx, vm: SettingsVM) -> Markup:
    tools = el("div",
               post_form(ctx, "/settings/check-now", "Check my watchlist now", NEXT, size="md", icon_name="refresh"),
               post_form(ctx, "/settings/market-now", "Sweep the market now", NEXT, size="md", icon_name="jobs"),
               post_form(ctx, "/settings/preflight", "Test my network connection", NEXT, size="md", icon_name="check"),
               class_="actions")
    net = None
    if vm.network:
        ok, msg = vm.network
        net = el("p", "Last network check: ", stamp("OK", "ok") if ok else stamp("PROBLEM", "signal"), " ", msg,
                 class_="settings__net")
    return section("Run now", tools, net, id="run",
                   lede="Nothing here waits for the timer. A market sweep can take several minutes; the status in the rail shows it.")


def _apply_days(p: Mapping[str, Any]) -> Sequence[str]:
    """The weekday numbers (0 Monday ... 6 Sunday) in the saved apply_days bitmask; every day when it is missing or unreadable."""
    try:
        mask = int(p.get("apply_days", ALL_DAYS))
    except (TypeError, ValueError):
        mask = ALL_DAYS
    return [str(i) for i in range(7) if mask >> i & 1]


def _pacing(ctx: Ctx, vm: SettingsVM) -> Markup:
    p = vm.pacing
    numbers = [field(k, label, p.get(k, d), kind="number", min=str(lo), max=str(hi), step="1", hint=hint)
               for k, label, lo, hi, d, hint in PACING_NUMBERS]
    switches = [field(k, label, str(p.get(k, d)), kind="select", choices=SWITCH_CHOICES, hint=hint)
                for k, label, d, hint in PACING_SWITCHES]
    form = el("form", csrf(ctx),
              el("div", numbers, class_="settings__grid"),
              el("h3", "Auto mode", class_="settings__sub"),
              el("div", switches, class_="settings__grid"),
              check("rehearsal", PRACTICE_LABEL, str(p.get("rehearsal", 0)) == "1", hint=PRACTICE_HINT, id="rehearsal"),
              hidden("rehearsal_form", "1"),
              check("trust_seen_vendors", TRUST_LABEL, str(p.get("trust_seen_vendors", 0)) == "1", hint=TRUST_HINT,
                    id="trust_seen_vendors"),
              hidden("trust_seen_vendors_form", "1"),
              el("h3", "Applying hours", class_="settings__sub"),
              el("p", "jobwatch applies on its own only between these times, by this computer's clock; leave both "
                      "the same for all day. A window that crosses midnight, such as 22:00 to 07:00, works, and it counts as the "
                      "day it started on. Applications you start yourself from a job page are not held back, but jobs you answer in "
                      "Needs you in Auto mode wait for these hours too.", class_="field__hint"),
              el("div", [field(k, label, str(p.get(k, 0)), kind="select", choices=HOUR_CHOICES)
                         for k, label in (("apply_hours_start", "Start applying at"), ("apply_hours_end", "Stop applying at"))],
                 class_="settings__grid"),
              choices("Days jobwatch applies on", "apply_days", [Choice(str(i), n) for i, n in enumerate(DAY_NAMES)],
                      current=_apply_days(p), kind="checkbox"),
              hidden("apply_days_form", "1"),
              el("h3", "When you are awake", class_="settings__sub"),
              el("p", "During these hours, when Greenhouse emails you a security code for an application jobwatch sends "
                      "by itself, it opens in a visible window (once per job and day) and stays open for 15 minutes "
                      "with a loud alert so you can type the code and press Submit application; one such window at a "
                      "time. Outside these hours the job waits for Clear checks on Needs you. The same hour twice means all "
                      "day. "
                      "jobwatch never reads your mail or types the code.",
                 class_="field__hint"),
              el("div", [field(k, label, str(p.get(k, d)), kind="select", choices=HOUR_CHOICES)
                         for k, label, d in (("awake_from", "I'm usually awake from", 8), ("awake_to", "to", 23))],
                 class_="settings__grid"),
              form_actions(button("Save pacing", "primary", type_="submit")),
              method="post", action="/settings/pacing", class_="form settings__form")
    return section("Pacing", form, id="pacing",
                   lede="Applications are spaced out so job sites are not hit in bursts: jobwatch waits a random time between "
                        "the two pauses, and applies to a company at most once per cooldown.")


def level_stamp(level: str) -> Markup:
    return stamp(level, LEVEL_STAMP.get(level, "muted"))


def _sites(vm: SettingsVM) -> Markup:
    cols = (Column("Site"), Column("What jobwatch does"), Column("How it works today"), Column("Notes"))
    rows = [(el("strong", r.label), level_stamp(r.level), r.how, r.notes) for r in vm.sites]
    table = ledger(cols, rows, "Where jobwatch applies, site by site",
                   empty=empty("No sites are listed.", "This is a bug: please report it."))
    seen = ledger((Column("Site"), Column("What jobwatch learned")), [(el("strong", site), text) for site, text in vm.seen],
                  "Sites you have completed by hand", empty=empty(*SEEN_EMPTY))
    return section("Where jobwatch applies", el("p", vm.sites_now, class_="sites__now") if vm.sites_now else None, table,
                   el("h3", "Sites you have completed by hand", class_="settings__sub"), el("p", SEEN_NOTE, class_="note"), seen,
                   id="sites",
                   lede="What jobwatch can do on each site, read from the code that does it. The line below says what that means "
                        "with your current settings.")


def _skipped(ctx: Ctx, vm: SettingsVM) -> Markup:
    cols = (Column("Company"), Column("Remove", hidden_label=True))
    rows = [(display, post_form(ctx, "/settings/suppressed/remove", "Remove " + display, NEXT + "#skipped", kind="ghost", icon_name="x",
                                fields={"company": norm}))
            for norm, display in vm.suppressed]
    table = ledger(cols, rows, "Companies jobwatch does not apply to by itself",
                   empty=empty("No company is skipped.", "Use Not interested in a company on a job, and it is listed here."))
    return section("Skipped companies", table, id="skipped",
                   lede="You said you are not interested in these companies. jobwatch never queues their jobs by itself; you can "
                        "still open and apply to one yourself. Remove a company to let it back in.")


def _certificates(ctx: Ctx, vm: SettingsVM) -> Markup:
    label = "Turn certificate checks back ON (safe)" if vm.insecure else "Skip certificate checks (not recommended)"
    toggle = el("form", csrf(ctx), hidden("enabled", "0" if vm.insecure else "1"),
                button(label, "secondary" if vm.insecure else "danger", type_="submit"),
                el("span", "Currently: ", el("strong", "checks SKIPPED" if vm.insecure else "checks on")),
                method="post", action="/settings/insecure", class_="row")
    return section("Certificates (work laptops)",
                   el("p", tpl("If your network inspects HTTPS, job boards may fail with certificate errors. First try {cmd}. "
                               "Turning the switch below on skips certificate checks for the {feeds} only.",
                               cmd=el("code", "pip install truststore"), feeds=el("em", "read-only public job feeds")),
                      class_="settings__prose"),
                   el("p", "Warning: this removes protection against someone tampering with those downloads. Leave it off unless "
                           "you need it.", class_="settings__warning"),
                   toggle, id="certificates")


def _data(vm: SettingsVM) -> Markup:
    return section("Your data",
                   meta_list([("Data folder", el("span", vm.data_dir or "unknown", class_="mono"))]),
                   el("p", "Your profile, the answers bank, the job database and the application tracker live in this folder, on "
                           "this computer only. Your personal details leave it only in the application forms you apply to. AI "
                           "answers are optional and off until you add a key; then only form questions and your profile and "
                           "resume text, with your contact details removed, go to the AI provider you chose.",
                      class_="note"),
                   id="data")


def _events(vm: SettingsVM) -> Markup:
    cols = (Column("When", mono=True), Column("Level"), Column("What happened"))
    rows = [(el("span", e.when, class_="nowrap"), stamp(e.level or "info", LEVEL_VARIANT.get(e.level.lower(), "muted")), e.message)
            for e in vm.events]
    table = ledger(cols, rows, "Recent events", empty=empty("No events yet.", "Checks, sweeps and applications are logged here "
                                                                              "as they happen."))
    return section("Recent events", table, id="events", lede="The last %d things jobwatch did. Answers and personal details are "
                                                             "never logged." % EVENTS_SHOWN)


def _diagnostics() -> Markup:
    return section("Copy diagnostics",
                   el("p", "A plain text page with jobwatch's version, settings as numbers, counts, the apply queue and the last "
                           "events, to paste into a message when something went wrong overnight. E-mail addresses, phone numbers, "
                           "file paths and your saved answers are removed first. Nothing is sent anywhere: you copy it yourself.",
                      class_="note"),
                   el("p", link_button(DIAGNOSTICS_HREF, "Open the diagnostics text", size="sm", icon_name="external"),
                      " Select all of it and copy it.", class_="settings__diag"),
                   id="diagnostics")


def needs_action(vm: SettingsVM) -> Tuple[str, ...]:
    """The sections that hold something waiting for you, shown open right under Limits instead of inside their closed group:
    resume suggestions waiting for an OK, a pairing code just made, a failed network check, certificate checks switched off, a
    signed-in site that asked you or whose window is signed out or open for you to sign in."""
    out = []
    if vm.resume.items:
        out.append(_resume.ANCHOR)
    if vm.extension.code:
        out.append("extension")
    if vm.network is not None and not vm.network[0]:
        out.append("run")
    if vm.insecure:
        out.append("certificates")
    if _sessions.waiting(vm.sessions):
        out.append(_sessions.ANCHOR)
    return tuple(out)


def index(groups: Sequence[Tuple[str, str, str, Tuple[str, ...]]] = GROUPS) -> Markup:
    """nav.index[data-spy]: Limits, then each group with the sections in it on one wrapped line."""
    def link(anchor: str, text: str, cls: str = "index__link") -> Markup:
        return el("a", text, href="#" + anchor, class_=cls)
    items = [el("li", link(_limits.ANCHOR, "Limits"))]
    items += [el("li", link(g, title), el("ul", [el("li", link(a, TITLES[a], "index__sublink")) for a in anchors],
                                          class_="index__sub"))
              for g, title, _note, anchors in groups]
    return el("nav", el("p", "On this page", class_="index__title"), el("ol", items, class_="index__list"), class_="index",
              data_spy=True, aria_label="On this page")


def _group(anchor: str, title: str, note: str, body: Sequence[Markup]) -> Markup:
    summary = el("summary", icon("chevron-right"), el("span", el("span", title, class_="settings__group-title"),
                                                      el("span", note, class_="settings__group-note"), class_="settings__group-text"),
                 class_="settings__group-summary")
    return el("details", summary, el("div", list(body), class_="settings__group-body"), class_="settings__group", id=anchor)


def render(ctx: Ctx, vm: SettingsVM) -> Markup:
    head = page_head(TITLE, eyebrow="How jobwatch runs",
                     lede="Timing, alerts, pacing and the optional extras. Every setting applies from the next check or application.")
    parts = {"checking": _checking(ctx, vm), "followup": _daily(ctx, vm), "run": _run(ctx, vm), "pacing": _pacing(ctx, vm),
             "sites": _sites(vm), _sessions.ANCHOR: _sessions.settings_section(ctx, vm.sessions), "skipped": _skipped(ctx, vm), _resume.ANCHOR: _resume.settings_section(ctx, vm.resume),
             _ai.ANCHOR: _ai.settings_card(ctx),
             "extension": _ext.settings_section(ctx, vm.extension), _linkedin.ANCHOR: _linkedin.settings_section(ctx, vm.linkedin),
             "discovery": _discovery.settings_section(ctx, vm.discovery), "certificates": _certificates(ctx, vm),
             "data": _data(vm), "events": _events(vm), "diagnostics": _diagnostics()}
    first = needs_action(vm)
    waiting = el("div", [parts[a] for a in first], class_="settings__waiting") if first else None
    groups = [_group(g, title, note, [parts[a] for a in anchors if a not in first]) for g, title, note, anchors in GROUPS]
    body = el("div", index(), el("div", _limits.summary(vm.limits), waiting, groups, class_="indexed__body"), class_="indexed")
    if vm.basic is None:
        return document(ctx, TITLE, join([head, body]), heading=False)
    more = _mvp.fold("Advanced", "Pacing, applying hours, AI answers, the extension, signed-in sites, alerts, diagnostics and "
                     "every other page.", optin(ctx, vm.basic), section("Other pages", other_pages(), id="other-pages"), body,
                     id="advanced", open_=bool(first))
    return document(ctx, TITLE, join([head, basic(ctx, vm.basic), more]), heading=False)
