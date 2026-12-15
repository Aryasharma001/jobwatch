"""Applications: the tracker as a ledger table with a status filter, a summary line and the CSV export.

Pure functions: an ApplicationsVM in, Markup out. No hooks of its own; the filter chips are plain links (no JS needed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Mapping, Optional, Sequence, Union

from ..ui import shell
from ..ui.components import (STATUS_LABELS, TIER_LABELS, ChipLink, Column, Row, chip_bar, empty, external_link, fig,
                             fit_label, ledger, link_button, page_head, status_stamp, verdict_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

UNCONFIRMED_HINT = "Check the confirmation email or the employer's page."
STALLED_HINT = "Nothing is working on this. jobwatch was closed before it started; it is released and tried again."


@dataclass(frozen=True)
class AppRow:
    job_id: int
    title: str
    company: str = ""
    location: str = ""
    status: str = ""
    note: str = ""
    when: str = ""                  # "2026-12-13 14:05", already formatted
    url: str = ""
    verdict: str = ""               # auto | assist | alert | ""
    verdict_reason: str = ""
    tier: str = ""
    score: Optional[float] = None


@dataclass(frozen=True)
class ApplicationsVM:
    rows: Sequence[AppRow] = ()
    status: str = ""                # the active filter, "" for all
    counts: Mapping[str, int] = field(default_factory=dict)   # latest status per job -> number of jobs
    submitted_today: int = 0
    submitted_week: int = 0


def _fit(r: AppRow) -> Union[Markup, str]:
    if r.tier not in ("strong", "stretch", "other") or not isinstance(r.score, (int, float)) or isinstance(r.score, bool):
        return el("span", "-", class_="is-missing", title=TIER_LABELS.get(r.tier, "Not scored"))
    return el("span", "%d" % int(r.score), title=fit_label(r.tier, r.score))


def _role(r: AppRow) -> Markup:
    title = el("a", r.title, href="/job/%d" % r.job_id) if r.job_id else el("span", r.title)
    return join([title, el("span", r.location, class_="apps__loc") if r.location else None])


def _note(r: AppRow) -> Markup:
    return join([el("span", r.note) if r.note else None,
                 el("em", UNCONFIRMED_HINT, class_="apps__hint") if r.status == "UNCONFIRMED" else None,
                 el("em", STALLED_HINT, class_="apps__hint") if r.status == "STALLED" else None])


def _row(r: AppRow) -> Row:
    return Row(cells=[r.company, _role(r), status_stamp(r.status), verdict_stamp(r.verdict, r.verdict_reason), _fit(r), r.when,
                      _note(r), external_link(r.url, "Posting", kind="ghost", icon_only=True)],
               attention=r.status == "NEEDS_HUMAN", muted=r.status == "SKIPPED")


COLUMNS = (Column("Company"), Column("Role"), Column("Status"), Column("Lane"), Column("Fit", numeric=True),
           Column("When", mono=True), Column("Note"), Column("Posting", hidden_label=True))


def _filters(vm: ApplicationsVM) -> Markup:
    counts = vm.counts
    items: List[ChipLink] = [ChipLink("/applications", "All", current=not vm.status, count=sum(int(n) for n in counts.values()))]
    for status, label in STATUS_LABELS.items():
        items.append(ChipLink("/applications?status=" + status, label, current=status == vm.status, count=int(counts.get(status, 0))))
    return chip_bar(items, "Filter by status")


def _summary(vm: ApplicationsVM) -> Markup:
    return tpl("{today} submitted today, {week} in the last 7 days. Only applications confirmed as submitted count here: "
               "ones marked Not confirmed are listed, not claimed.", today=fig(vm.submitted_today), week=fig(vm.submitted_week))


def _empty(vm: ApplicationsVM) -> Markup:
    if vm.status:
        label = STATUS_LABELS.get(vm.status, vm.status)
        return empty("No applications with the status %s." % label, "Pick another status, or look at all of them.",
                     link_button("/applications", "Show all applications"))
    return empty("No applications yet.", "Use Assisted apply on a job, or Mark applied after applying by hand, and they are "
                                          "tracked here.", link_button("/jobs", "Browse jobs"))


def render(ctx: Ctx, vm: ApplicationsVM) -> Markup:
    csv = link_button("/applications.csv", "Download CSV", icon_name="download", palette="Download applications as CSV")
    table = ledger(COLUMNS, [_row(r) for r in vm.rows], "Applications, latest activity first", empty=_empty(vm))
    body = join([page_head("Applications", eyebrow="Tracker", lede=_summary(vm), actions=[csv]),
                 _filters(vm), el("div", table, class_="apps")])
    return shell.document(ctx, "Applications", body, active="/applications", heading=False)
