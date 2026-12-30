"""Applied (/applications): every job you applied to, newest first, each with how it was recorded (Confirmed by the site,
Submitted by you, Marked applied by you), and the CSV download (/applied.csv). Pure: view-model in, Markup out. No hooks of its
own; the filter chips and the pager are plain links.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from ..ui import shell
from ..ui.components import (ChipLink, Column, chip_bar, empty, external_link, ledger, link_button, page_head, pager, stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join

PER_PAGE = 100
# recorded_how (db.export_applied_csv) -> (label, stamp variant, what it means)
HOW = {"confirmed": ("Confirmed by the site", "ok", "The site's confirmation page was seen."),
       "submit pressed": ("Submitted by you", "stretch",
                          "Your Submit press was seen; no confirmation page yet. Check your email."),
       "marked by you": ("Marked applied by you", "", "You pressed I applied.")}
FILTERS = (("", "All"), ("confirmed", "Confirmed"), ("submit pressed", "Submitted by you"), ("marked by you", "Marked by you"))


@dataclass(frozen=True)
class AppliedRow:
    job_id: int
    title: str
    company: str = ""
    location: str = ""
    how: str = "marked by you"      # a HOW key
    when: str = ""                  # "2026-12-13 14:05", already formatted
    url: str = ""
    confirmation: str = ""          # the confirmation page's words, when one was seen


@dataclass(frozen=True)
class AppliedVM:
    rows: Sequence[AppliedRow] = ()      # this page only
    how: str = ""                        # the active filter, "" for all
    counts: Mapping[str, int] = field(default_factory=dict)
    page: int = 1
    pages: int = 1


def list_url(how: str = "", page: int = 1) -> str:
    q = []
    if how:
        q.append("how=" + how.replace(" ", "+"))
    if page > 1:
        q.append("page=%d" % page)
    return "/applications" + ("?" + "&".join(q) if q else "")


def _title(r: AppliedRow) -> Markup:
    return el("div", el("a", r.title or "Untitled job", href="/job/%d" % r.job_id, class_="applied__title"),
              el("span", " · ".join(x for x in (r.company, r.location) if x), class_="applied__meta"))


def _how(r: AppliedRow) -> Markup:
    label, variant, what = HOW.get(r.how, HOW["marked by you"])
    note = el("p", "“%s”" % r.confirmation[:200], class_="applied__confirm") if r.confirmation else None
    return el("div", stamp(label, variant, title=what), note)


def render(ctx: Ctx, vm: AppliedVM) -> Markup:
    total = sum(vm.counts.values())
    head = page_head("Applied", eyebrow="Your applications",
                     lede="Every job you applied to. A filled form never counts: only your Submit press, the site's "
                          "confirmation or your I applied.",
                     actions=[link_button("/applied.csv", "Download CSV", icon_name="download", download="jobwatch-applied.csv")])
    chips = chip_bar([ChipLink(list_url(k), label, k == vm.how, vm.counts.get(k, 0) if k else total) for k, label in FILTERS],
                     "Show")
    cols = (Column("When", mono=True), Column("Job"), Column("Recorded as"), Column("Posting", hidden_label=True))
    rows = [(el("span", r.when, class_="nowrap"), _title(r), _how(r), external_link(r.url, "Open posting", icon_only=True))
            for r in vm.rows]
    table = ledger(cols, rows, "Jobs you applied to",
                   empty=empty("Nothing applied yet." if not vm.how else "None recorded this way.",
                               "Press Assisted apply on a job and submit the form, or press I applied after applying yourself.",
                               link_button("/", "See your jobs", "primary")))
    nav = pager(vm.page, vm.pages, lambda n: list_url(vm.how, n))
    return shell.document(ctx, "Applied", join([head, chips, table, nav]), heading=False)
