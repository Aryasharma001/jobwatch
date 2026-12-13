"""Web search in the UI: the time window and job-board choices (Settings and Search share them) and the Settings section.

Nothing here needs an account or a key: the Search page opens the searches in the user's own browser. Form: POST
/settings/discovery with window and ats (one value per ticked board).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, Tuple

from ..ui.components import Choice, button, choices, csrf, field, form_actions, notice, section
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


@dataclass(frozen=True)
class AtsOption:
    key: str
    label: str
    hint: str = ""                # the domains it searches


@dataclass(frozen=True)
class DiscoveryVM:
    available: bool = False       # the engine offers discovery in this install
    window: str = "week"
    ats: Tuple[str, ...] = ()
    options: Tuple[AtsOption, ...] = ()


def ats_label(key: str) -> str:
    return ATS_LABELS.get(key, key.replace("_", " ").title())


def window_label(key: str) -> str:
    return dict(WINDOWS).get(key, key)


def window_field(current: str, id: str, hint: str = "") -> Markup:
    return field("window", "Time window", current if current in WINDOW_KEYS else "week", kind="select", choices=WINDOWS, id=id,
                 hint=hint)


def ats_field(options: Sequence[AtsOption], current: Sequence[str], legend: str = "Job boards to search") -> Markup:
    return choices(legend, "ats", [Choice(o.key, o.label, o.hint) for o in options], list(current), kind="checkbox")


def settings_section(ctx: Ctx, vm: DiscoveryVM) -> Markup:
    if not vm.available:
        return section("Web search", notice(Markup("Web search is not available in this install."), "info"), id="discovery")
    form = el("form", csrf(ctx),
              el("div", window_field(vm.window, "disc-window", "The default on the Search page too."), class_="settings__grid"),
              ats_field(vm.options, vm.ats),
              form_actions(button("Save web search", "primary", type_="submit")),
              method="post", action="/settings/discovery", autocomplete="off", class_="form settings__form")
    return section("Web search", form, id="discovery", eyebrow="Optional",
                   lede="Search engines know about postings that job boards do not list. The Search page opens these searches in "
                        "your own browser; you paste the results back or let the browser extension send the links. jobwatch then "
                        "checks every job on the company's own board before it shows it to you. No account or key is needed.")
