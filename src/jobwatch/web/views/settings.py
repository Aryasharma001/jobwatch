"""Settings (/settings): ruled sections with an in-page index. Checking and alerts (POST /settings), run-now tools (POST
/settings/<action>), the jobwatch extension (views/_ext.py), resume suggestions waiting for your OK (views/_resume.py, POST
/settings/resume/accept), companies you are not interested in (POST /settings/suppressed/remove), certificates, the data folder,
recent events and the diagnostics text.

Hooks: nav.index[data-spy]; [data-sound-toggle] > [data-sound-label] and [data-sound-test] (sound.js, delegated, so these work
next to the rail's copies); one-button forms are form[data-enhance]; [data-browser-alerts-box] with input[data-browser-alerts]
and [data-browser-alerts-note] (notifications.js: the Chrome notifications switch).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence, Tuple

from ...scheduler import DREAM_EVERY_S, MARKET_CHOICES
from ..ui.components import (Column, button, check, csrf, empty, field, form_actions, hidden, icon, ledger, link_button,
                             meta_list, page_head, post_form, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from . import _ext, _resume
from ._mvp import old_event

TITLE = "Settings"
EVENTS_SHOWN = 100            # recent events the page lists (the route reads this many)
NEXT = "/settings"
DIAGNOSTICS_HREF = "/diagnostics"
LEVEL_VARIANT = {"error": "signal", "warn": "stretch", "warning": "stretch", "info": "muted"}
SECTIONS: Sequence[Tuple[str, str]] = (("checking", "Checking and alerts"), ("run", "Run now"),
                                       ("extension", "jobwatch extension"), (_resume.ANCHOR, "Resume suggestions"),
                                       ("skipped", "Companies you skip"), ("setup", "Setup"),
                                       ("certificates", "Certificates"), ("data", "Your data"),
                                       ("events", "Recent events"), ("diagnostics", "Copy diagnostics"))


@dataclass(frozen=True)
class EventRow:
    when: str
    level: str
    message: str


DREAM_MINUTES = int(DREAM_EVERY_S // 60)            # fixed


@dataclass(frozen=True)
class SettingsVM:
    market_minutes: int = 15
    scan_bytes: int = 0                             # what today's whole-market searches used (scheduler.scan_bytes_today)
    os_alerts: bool = True
    insecure: bool = False
    network: Optional[Tuple[bool, str]] = None
    data_dir: str = ""
    events: Tuple[EventRow, ...] = ()
    extension: _ext.ExtensionVM = _ext.ExtensionVM()
    resume: _resume.ResumeVM = _resume.ResumeVM()
    suppressed: Tuple[Tuple[str, str], ...] = ()      # (normalised name, display name) of companies you are not interested in
    notify_min: int = 80                            # a job scoring at least this alerts once (engine.notify_min)


def fmt_time(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def megabytes(n: int) -> str:
    """"65.8 MB" (decimal megabytes), "0 MB" when nothing was used."""
    return "%.1f MB" % (n / 1e6) if n > 0 else "0 MB"


def settings_vm(profile: Any, events: Sequence[Mapping[str, Any]], insecure: bool, os_alerts: bool, network: Any, data_dir: str,
                extension: Optional[_ext.ExtensionVM] = None, resume: Optional[_resume.ResumeVM] = None,
                suppressed: Sequence[Tuple[str, str]] = (), market_minutes: int = 15, scan_bytes: int = 0,
                notify_min: int = 80) -> SettingsVM:
    """Pure: engine values in, view-model out. Events in the wording of lanes jobwatch no longer has are left out (they stay in
    the data folder)."""
    try:
        notify_min = max(50, min(100, int(notify_min)))
    except (TypeError, ValueError):
        notify_min = 80
    net = (bool(network[0]), str(network[1])) if isinstance(network, (list, tuple)) and len(network) == 2 else None
    rows = tuple(EventRow(fmt_time(e.get("time") or e.get("ts") or ""), str(e.get("level") or ""), str(e.get("message") or ""))
                 for e in (events or []) if isinstance(e, Mapping) and not old_event(e.get("message")))
    return SettingsVM(market_minutes=market_minutes if market_minutes in MARKET_CHOICES else MARKET_CHOICES[0],
                      scan_bytes=max(0, int(scan_bytes or 0)),
                      os_alerts=bool(os_alerts), insecure=bool(insecure), network=net, data_dir=str(data_dir or ""), events=rows,
                      extension=extension or _ext.ExtensionVM(), resume=resume or _resume.ResumeVM(),
                      suppressed=tuple((str(n), str(d)) for n, d in suppressed), notify_min=notify_min)


# --------------------------------------------------------------------------------------------------- sections
def _checking(ctx: Ctx, vm: SettingsVM) -> Markup:
    every = [(m, "%d minutes%s" % (m, " (default)" if m == MARKET_CHOICES[0] else "")) for m in MARKET_CHOICES]
    form = el("form", csrf(ctx),
              el("p", "Dream companies are read every %d minutes." % DREAM_MINUTES, class_="settings__prose"),
              el("div",
                 field("market_every_minutes", "Search the whole market every", vm.market_minutes, kind="select", choices=every,
                       hint="Fewer searches use less data; a new role is then found a little later."),
                 field("notify_min_score", "Notify me about jobs scoring at least", vm.notify_min, kind="number", min="50",
                       max="100", step="1", hint="Each job at this score alerts you once, with a sound and a popup. 80 is the "
                                                 "default; from 50 to 100."),
                 class_="settings__grid"),
              el("p", "Data used by scans today: %s, counted from the whole-market searches." % megabytes(vm.scan_bytes),
                 class_="note settings__data"),
              check("os_alerts", "Also make sounds and popups outside the browser (operating system alerts)", vm.os_alerts),
              form_actions(button("Save", "primary", type_="submit"),
                           el("span", "A new interval counts from the start of the last search.", class_="note")),
              method="post", action="/settings", class_="form settings__form")
    sound = el("div",
               el("button", icon("sound"), el("span", "Sound: on", class_="btn__label", data_sound_label=True), type="button",
                  class_="btn", data_sound_toggle=True, aria_pressed="true"),
               button("Play a test sound", icon_name="play", data_sound_test=True),
               post_form(ctx, "/settings/test-alert", "Send a test alert", NEXT, size="md", icon_name="bell"),
               class_="actions")
    chrome = el("div", el("h3", "Chrome notifications", class_="settings__sub"),
                el("p", "While a jobwatch tab is open, each new strong match shows as a Chrome notification. Click it to open "
                        "the jobs it names in that tab. The popup outside the browser is then left out; the sound stays.",
                   class_="note"),
                el("label", el("input", type="checkbox", role="switch", data_browser_alerts=True),
                   el("span", "Show alerts as Chrome notifications", class_="check__label"), class_="check"),
                el("p", "", class_="note", data_browser_alerts_note=True, aria_live="polite"),
                data_browser_alerts_box=True, hidden=True)
    return section("Checking and alerts", form,
                   el("h3", "Sound in this tab", class_="settings__sub"),
                   el("p", "Browsers keep a tab silent until you click it once. The test alert also shows as a message here.",
                      class_="note"),
                   sound, chrome, id="checking")


def _run(ctx: Ctx, vm: SettingsVM) -> Markup:
    tools = el("div",
               post_form(ctx, "/settings/check-now", "Check my companies now", NEXT, size="md", icon_name="refresh"),
               post_form(ctx, "/settings/market-now", "Search the whole market now", NEXT, size="md", icon_name="jobs"),
               post_form(ctx, "/settings/preflight", "Test my network connection", NEXT, size="md", icon_name="check"),
               class_="actions")
    net = None
    if vm.network:
        ok, msg = vm.network
        net = el("p", "Last network check: ", stamp("OK", "ok") if ok else stamp("PROBLEM", "signal"), " ", msg,
                 class_="settings__net")
    return section("Run now", tools, net, id="run",
                   lede="Nothing here waits for the timer. A whole-market search takes several minutes; the status in the rail "
                        "shows it.")


def _skipped(ctx: Ctx, vm: SettingsVM) -> Markup:
    cols = (Column("Company"), Column("Remove", hidden_label=True))
    rows = [(display, post_form(ctx, "/settings/suppressed/remove", "Remove " + display, NEXT + "#skipped", kind="ghost",
                                icon_name="x", fields={"company": norm}))
            for norm, display in vm.suppressed]
    table = ledger(cols, rows, "Companies you are not interested in",
                   empty=empty("No company is skipped.", "Use Not interested in a company on a job, and it is listed here."))
    return section("Companies you skip", table, id="skipped",
                   lede="You said you are not interested in these companies. Remove a company to let it back in.")


def _setup() -> Markup:
    return section("Setup", el("p", "Your resume, what you look for and the facts forms ask, all on one page.", class_="note"),
                   el("p", link_button("/setup", "Open Setup", size="sm", icon_name="profile")), id="setup")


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
                   el("p", "Your profile, your saved answers, the job database and the list of jobs you applied to live in this "
                           "folder, on this computer only. Your personal details leave it only in the application forms you "
                           "fill with Assisted apply.", class_="note"),
                   id="data")


def _events(vm: SettingsVM) -> Markup:
    cols = (Column("When", mono=True), Column("Level"), Column("What happened"))
    rows = [(el("span", e.when, class_="nowrap"), stamp(e.level or "info", LEVEL_VARIANT.get(e.level.lower(), "muted")),
             e.message) for e in vm.events]
    table = ledger(cols, rows, "Recent events", empty=empty("No events yet.", "Checks and searches are logged here as they "
                                                                              "happen."))
    return section("Recent events", table, id="events", lede="The last %d things jobwatch did. Answers and personal details are "
                                                             "never logged." % EVENTS_SHOWN)


def _diagnostics() -> Markup:
    return section("Copy diagnostics",
                   el("p", "A plain text page with jobwatch's version, settings as numbers, counts and the last events, to paste "
                           "into a message when something went wrong. E-mail addresses, phone numbers, file paths and your saved "
                           "answers are removed first. Nothing is sent anywhere: you copy it yourself.", class_="note"),
                   el("p", link_button(DIAGNOSTICS_HREF, "Open the diagnostics text", size="sm", icon_name="external"),
                      " Select all of it and copy it.", class_="settings__diag"),
                   id="diagnostics")


def index() -> Markup:
    items = [el("li", el("a", text, href="#" + anchor, class_="index__link")) for anchor, text in SECTIONS]
    return el("nav", el("p", "On this page", class_="index__title"), el("ol", items, class_="index__list"), class_="index",
              data_spy=True, aria_label="On this page")


def render(ctx: Ctx, vm: SettingsVM) -> Markup:
    head = page_head(TITLE, eyebrow="How jobwatch runs",
                     lede="How often jobwatch looks, alerts, the extension and this computer. Every setting applies from the "
                          "next check.")
    parts = [_checking(ctx, vm), _run(ctx, vm), _ext.settings_section(ctx, vm.extension),
             _resume.settings_section(ctx, vm.resume), _skipped(ctx, vm), _setup(), _certificates(ctx, vm), _data(vm),
             _events(vm), _diagnostics()]
    body = el("div", index(), el("div", parts, class_="indexed__body"), class_="indexed")
    return document(ctx, TITLE, join([head, body]), heading=False)
