"""Discovery in the UI: the time window and job-board choices (Settings and Search share them) and the Settings section.

The Brave key is a password field that is never filled in: has_key only shows "key saved". Form: POST /settings/discovery with
enabled, brave_api_key (blank keeps the saved key), clear_key (the key is removed), window, ats (one value per ticked board).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, Tuple

from ..ui.components import (Choice, button, check, choices, csrf, field, form_actions, meta_list, meter, notice, section, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join

WINDOWS: Tuple[Tuple[str, str], ...] = (
    ("1h", "Past hour"), ("4h", "Past 4 hours"), ("8h", "Past 8 hours"), ("12h", "Past 12 hours"), ("24h", "Past 24 hours"),
    ("48h", "Past 2 days"), ("72h", "Past 3 days"), ("week", "Past week"), ("month", "Past month"))
WINDOW_KEYS = tuple(k for k, _l in WINDOWS)
ATS_LABELS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable",
              "smartrecruiters": "SmartRecruiters", "recruitee": "Recruitee", "workday": "Workday", "rippling": "Rippling",
              "teamtailor": "Teamtailor", "personio": "Personio", "breezy": "Breezy HR", "gem": "Gem", "bamboohr": "BambooHR",
              "careers": "Company careers pages", "jobs": "Company jobs sites"}
NO_KEY_NOTE = ("Without a key discovery still works: the Search page opens the same searches in your own browser, and you paste "
               "the results back.")


@dataclass(frozen=True)
class AtsOption:
    key: str
    label: str
    hint: str = ""                # the domains it searches


@dataclass(frozen=True)
class DiscoveryVM:
    available: bool = False       # the engine offers discovery in this install
    enabled: bool = False
    provider: str = ""            # "brave" when a key is saved
    has_key: bool = False
    window: str = "week"
    ats: Tuple[str, ...] = ()
    options: Tuple[AtsOption, ...] = ()
    per_day: int = 0
    used_today: int = 0
    last_run: str = ""
    last_added: int = 0
    notes: Tuple[str, ...] = ()


def ats_label(key: str) -> str:
    return ATS_LABELS.get(key, key.replace("_", " ").title())


def window_label(key: str) -> str:
    return dict(WINDOWS).get(key, key)


def window_field(current: str, id: str, hint: str = "") -> Markup:
    return field("window", "Time window", current if current in WINDOW_KEYS else "week", kind="select", choices=WINDOWS, id=id,
                 hint=hint)


def ats_field(options: Sequence[AtsOption], current: Sequence[str], legend: str = "Job boards to search") -> Markup:
    return choices(legend, "ats", [Choice(o.key, o.label, o.hint) for o in options], list(current), kind="checkbox")


def _when(iso: str) -> str:
    return str(iso or "")[:16].replace("T", " ")


def _status(vm: DiscoveryVM) -> Markup:
    key = stamp("Key saved", "ok") if vm.has_key else stamp("No key", "muted")
    rows = [("Status", stamp("On", "ok") if vm.enabled else stamp("Off", "muted")),
            ("Search API", join([Markup("Brave Search "), key]))]
    if vm.per_day:
        used = min(vm.used_today, vm.per_day)
        rows.append(("Today", join([meter("Searches used today", used, vm.per_day, high=vm.per_day * 0.8),
                                    el("span", " %d of %d searches" % (vm.used_today, vm.per_day), class_="mono")])))
    if vm.last_run:
        rows.append(("Last run", el("span", "%s, %d added" % (_when(vm.last_run), vm.last_added), class_="mono")))
    else:
        rows.append(("Last run", el("span", "not run yet", class_="muted")))
    notes = el("ul", [el("li", n) for n in vm.notes], class_="disc-notes", aria_label="Notes from the last run") if vm.notes else None
    return join([meta_list(rows), notes])


def settings_section(ctx: Ctx, vm: DiscoveryVM) -> Markup:
    if not vm.available:
        return section("Discovery", notice(Markup("Discovery is not available in this install."), "info"), id="discovery")
    key_hint = ("A key is saved. Leave this blank to keep it." if vm.has_key else
                "Optional. Stored only on this computer and sent only to Brave Search.")
    form = el("form", csrf(ctx),
              check("enabled", "Look for new jobs through search engines", vm.enabled, id="disc-enabled"),
              el("div",
                 field("brave_api_key", "Brave Search API key", "", kind="password", maxlength="200", autocomplete="new-password",
                       spellcheck="false", hint=key_hint, id="disc-key"),
                 window_field(vm.window, "disc-window", "The default on the Search page too."),
                 class_="settings__grid"),
              check("clear_key", "Remove the saved key", False, id="disc-clear") if vm.has_key else None,
              ats_field(vm.options, vm.ats),
              form_actions(button("Save discovery", "primary", type_="submit")),
              method="post", action="/settings/discovery", autocomplete="off", class_="form settings__form")
    return section("Discovery", _status(vm), form, el("p", NO_KEY_NOTE, class_="note"), id="discovery", eyebrow="Optional",
                   lede="Search engines know about postings that job boards do not list. jobwatch reads only the result links, "
                        "then checks every job on the company's own board before it shows it to you.")
