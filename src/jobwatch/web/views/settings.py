"""Settings (/settings): grouped, ruled sections with an in-page index. Checking and alerts (POST /settings), run-now tools
(POST /settings/<action>), pacing incl. the per-application time limit, the Auto-mode workers, hidden window and strict
CAPTCHA rule (POST /settings/pacing), resume suggestions waiting for the user's OK (views/_resume.py, POST
/settings/resume/accept), the Adzuna key (POST /settings/adzuna; the key is a password field and is never echoed, only a masked
App ID is shown), the browser extension (views/_ext.py), discovery (views/_discovery.py), certificates, the data folder and
recent events.

Hooks: nav.index[data-spy]; [data-sound-toggle] > [data-sound-label] and [data-sound-test] (sound.js, delegated, so these work
next to the rail's copies); one-button forms are form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Any, Mapping, Optional, Sequence, Tuple

from ..ui.components import (Column, button, csrf, empty, field, form_actions, hidden, icon, ledger, meta_list, check, page_head,
                             page_index, post_form, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from . import _discovery, _ext, _resume

TITLE = "Settings"
NEXT = "/settings"
# (key, label, min, max, default, hint)
PACING_NUMBERS: Sequence[Tuple[str, str, int, int, int, str]] = (
    ("company_cooldown_days", "Days to wait before applying to the same company again", 0, 60, 7, ""),
    ("apply_gap_min", "Shortest pause between applications (seconds)", 0, 600, 20, ""),
    ("apply_gap_max", "Longest pause between applications (seconds)", 0, 600, 60, ""),
    ("apply_job_timeout_s", "Longest time one application may take (seconds)", 30, 3600, 300,
     "A single application that does not finish in this time is stopped and marked as an error."),
    ("max_apply_per_day", "Most applications per day", 0, 100, 10, "The same daily cap as in your profile."),
    ("apply_workers", "Applications at the same time", 1, 6, 3,
     "Auto mode only, 1 to 6. Each runs in its own browser; 1 means one after another."))
# (key, label, default, hint)
PACING_SWITCHES: Sequence[Tuple[str, str, int, str]] = (
    ("apply_headless", "Run Auto applications in a hidden window", 1,
     "Review mode always opens a visible window, because you check the form and click Submit there."),
    ("strict_captcha", "Never auto-submit a form that embeds any CAPTCHA, even an invisible one", 0,
     "Off: only a CAPTCHA that shows a challenge stops Auto. On: any CAPTCHA on the form stops it and the job waits on Needs you."))
SWITCH_CHOICES = (("1", "On"), ("0", "Off"))
LEVEL_VARIANT = {"error": "signal", "warn": "stretch", "warning": "stretch", "info": "muted"}
INDEX = (("checking", "Checking and alerts"), ("run", "Run now"), ("pacing", "Pacing"),
         (_resume.ANCHOR, "Resume suggestions"), ("extension", "Browser extension"), ("discovery", "Discovery"),
         ("adzuna", "Adzuna"), ("certificates", "Certificates"), ("data", "Your data"), ("events", "Recent events"))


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
    adzuna_configured: bool = False
    adzuna_id_masked: str = ""
    data_dir: str = ""
    events: Tuple[EventRow, ...] = ()
    extension: _ext.ExtensionVM = _ext.ExtensionVM()
    discovery: _discovery.DiscoveryVM = _discovery.DiscoveryVM()
    resume: _resume.ResumeVM = _resume.ResumeVM()


def _minutes(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    return str(int(f)) if f.is_integer() else str(f)


def fmt_time(s: Any) -> str:
    return str(s or "")[:16].replace("T", " ")


def settings_vm(profile: Any, events: Sequence[Mapping[str, Any]], insecure: bool, os_alerts: bool, network: Any,
                pacing: Optional[Mapping[str, Any]], adzuna: Optional[Mapping[str, Any]], data_dir: str,
                extension: Optional[_ext.ExtensionVM] = None, discovery: Optional[_discovery.DiscoveryVM] = None,
                resume: Optional[_resume.ResumeVM] = None) -> SettingsVM:
    """Pure: engine values in, view-model out. The Adzuna status dict only ever contributes `configured` and the masked id."""
    az = adzuna or {}
    net = (bool(network[0]), str(network[1])) if isinstance(network, (list, tuple)) and len(network) == 2 else None
    rows = tuple(EventRow(fmt_time(e.get("time") or e.get("ts") or ""), str(e.get("level") or ""), str(e.get("message") or ""))
                 for e in (events or []) if isinstance(e, Mapping))
    return SettingsVM(interval_minutes=_minutes(getattr(profile, "interval_minutes", 15)),
                      market_interval_minutes=_minutes(getattr(profile, "market_interval_minutes", 120)),
                      os_alerts=bool(os_alerts), insecure=bool(insecure), network=net, pacing=dict(pacing or {}),
                      adzuna_configured=bool(az.get("configured")), adzuna_id_masked=str(az.get("app_id_masked") or ""),
                      data_dir=str(data_dir or ""), events=rows, extension=extension or _ext.ExtensionVM(),
                      discovery=discovery or _discovery.DiscoveryVM(), resume=resume or _resume.ResumeVM())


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
              form_actions(button("Save pacing", "primary", type_="submit")),
              method="post", action="/settings/pacing", class_="form settings__form")
    return section("Pacing", form, id="pacing",
                   lede="Applying slowly and unevenly is kinder to employers and looks like a person. jobwatch waits a random "
                        "time between the two pauses, and applies to a company at most once per cooldown.")


def _adzuna(ctx: Ctx, vm: SettingsVM) -> Markup:
    if vm.adzuna_configured:
        now = join([el("p", "Currently ", el("strong", "set"), " (App ID ", el("span", vm.adzuna_id_masked, class_="mono"),
                       "). The key is never shown again."),
                    post_form(ctx, "/settings/adzuna", "Remove the key", kind="ghost", size="md", icon_name="x",
                              fields={"clear": "1"}, confirm="Remove the Adzuna key?")])
    else:
        now = el("p", "Currently ", el("strong", "not set"), ". That is fine: jobwatch works without it.")
    form = el("form", csrf(ctx),
              el("div",
                 field("app_id", "App ID", "", maxlength="100", autocomplete="off", spellcheck="false"),
                 field("app_key", "App key", "", kind="password", maxlength="200", autocomplete="new-password"),
                 class_="settings__grid"),
              form_actions(button("Save", "primary", type_="submit")),
              method="post", action="/settings/adzuna", autocomplete="off", class_="form settings__form")
    return section("Adzuna job listings for India", now, form, id="adzuna", eyebrow="Optional",
                   lede="Adds more Indian listings. Get a free App ID and key from Adzuna's developer site. They are stored only "
                        "on this computer and sent only to Adzuna when jobwatch sweeps its listings. They are not shown again "
                        "after you save.")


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
                           "this computer only. Your personal details leave it only in the application forms you apply to.",
                      class_="note"),
                   id="data")


def _events(vm: SettingsVM) -> Markup:
    cols = (Column("When", mono=True), Column("Level"), Column("What happened"))
    rows = [(el("span", e.when, class_="nowrap"), stamp(e.level or "info", LEVEL_VARIANT.get(e.level.lower(), "muted")), e.message)
            for e in vm.events]
    table = ledger(cols, rows, "Recent events", empty=empty("No events yet.", "Checks, sweeps and applications are logged here "
                                                                              "as they happen."))
    return section("Recent events", table, id="events", lede="The last 100 things jobwatch did. Answers and personal details are "
                                                             "never logged.")


def render(ctx: Ctx, vm: SettingsVM) -> Markup:
    head = page_head(TITLE, eyebrow="How jobwatch runs",
                     lede="Timing, alerts, pacing and the optional extras. Every setting applies from the next check or application.")
    body = el("div", page_index(INDEX),
              el("div", _checking(ctx, vm), _run(ctx, vm), _pacing(ctx, vm), _resume.settings_section(ctx, vm.resume),
                 _ext.settings_section(ctx, vm.extension),
                 _discovery.settings_section(ctx, vm.discovery), _adzuna(ctx, vm), _certificates(ctx, vm), _data(vm), _events(vm),
                 class_="indexed__body"),
              class_="indexed")
    return document(ctx, TITLE, join([head, body]), heading=False)
