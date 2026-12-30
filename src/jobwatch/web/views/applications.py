"""Applications: the tracker as a ledger table with a status filter, summary lines, PER_PAGE rows to a page and the CSV export.

Pure functions: an ApplicationsVM in, Markup out. No hooks of its own; the filter chips and the pager are plain links (no JS
needed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Mapping, Optional, Sequence, Union
from urllib.parse import urlencode

from ..ui import shell
from ..ui.components import (PRACTICE_LABEL, STATUS_LABELS, TIER_LABELS, ChipLink, Column, Row, chip_bar, empty, external_link,
                             fig, fit_label, ledger, link_button, page_head, pager, reject_menu, restore_button, status_label,
                             status_stamp, verdict_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from . import _status

UNCONFIRMED_HINT = "Check the confirmation email or the employer's page."
STALLED_HINT = "Nothing is working on this. jobwatch was closed before it started; it is released and tried again."
PRACTICE_HINT = "Practice fill: nothing was sent."
MARKED_HINT = "Marked applied by you: jobwatch did not see a confirmation from the site."
NOT_INTERESTED = "NOT_INTERESTED"
FINAL_STATUSES = ("SUBMITTED", "UNCONFIRMED")       # no action column: nothing left to turn down
PER_PAGE = 100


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
class Today:
    """counts.today_counts: the cap day so far (the day the daily limit counts), labelled with its start."""
    since: str = "today"            # _limits.since_text: "since 22:00 on Sunday"
    applied: int = 0                # as the daily limit counts them (practice fills never)
    cap: int = 0
    buckets: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ApplicationsVM:
    rows: Sequence[AppRow] = ()     # the rows of this page only
    status: str = ""                # the active filter, "" for all
    counts: Mapping[str, int] = field(default_factory=dict)   # latest status per job -> number of jobs (every page)
    today: Optional[Today] = None   # None: the counts could not be read, the sentence is left out
    submitted_week: int = 0         # counts.night_counts of the last 7 days: submitted (confirmed plus marked by you)
    next_url: str = "/applications"                 # where the row actions return to (this exact list and page)
    ext_health: Optional[Mapping[str, Any]] = None     # engine.ext_health: the extension banner
    status_line: str = ""           # why the apply queue is not moving (engine.queue_blockers), "" when nothing holds it
    status_code: str = ""           # its engine.queue_blockers code
    page: int = 1
    pages: int = 1


def list_url(status: str = "", page: int = 1) -> str:
    """/applications?status=<filter> with the page (page 1 left out): always with status=, so the list by status stays the list
    by status (a bare /applications shows the buckets)."""
    q = {"status": status}
    if page > 1:
        q["page"] = page
    return "/applications?" + urlencode(q)


def _fit(r: AppRow) -> Union[Markup, str]:
    if r.tier not in ("strong", "stretch", "other") or not isinstance(r.score, (int, float)) or isinstance(r.score, bool):
        return el("span", "-", class_="is-missing", title=TIER_LABELS.get(r.tier, "Not scored"))
    return el("span", "%d" % int(r.score), title=fit_label(r.tier, r.score))


def _company(r: AppRow) -> Markup:
    """The company, with the posting link under it."""
    link = external_link(r.url, "Posting", kind="ghost")
    return join([el("span", r.company, class_="apps__company") if r.company else None,
                 el("span", link, class_="apps__posting") if link else None])


def _role(r: AppRow) -> Markup:
    """The role link, its location, and the note as a second line. A practice fill says nothing was sent and links to what was
    filled (the job page's record); a job you marked as applied says so, never "confirmed"."""
    title = el("a", r.title, href="/job/%d" % r.job_id) if r.job_id else el("span", r.title)
    label = status_label(r.status, r.note)
    if label == PRACTICE_LABEL:
        return join([title, el("span", r.location, class_="apps__loc") if r.location else None,
                     el("em", PRACTICE_HINT, " ", el("a", "See what was filled", href="/job/%d#jd-log" % r.job_id)
                        if r.job_id else None, class_="apps__hint")])
    return join([title, el("span", r.location, class_="apps__loc") if r.location else None,
                 el("span", r.note, class_="apps__note") if r.note else None,
                 el("em", MARKED_HINT, class_="apps__hint") if r.status == "SUBMITTED" and label != STATUS_LABELS["SUBMITTED"]
                 else None,
                 el("em", UNCONFIRMED_HINT, class_="apps__hint") if r.status == "UNCONFIRMED" else None,
                 el("em", STALLED_HINT, class_="apps__hint") if r.status == "STALLED" else None])


def _act(ctx: Ctx, r: AppRow, next_url: str) -> Optional[Markup]:
    if not r.job_id or r.status in FINAL_STATUSES:
        return None
    if r.status == NOT_INTERESTED:
        return restore_button(ctx, r.job_id, r.title, r.company, next_url)
    return reject_menu(ctx, r.job_id, r.title, r.company, next_url)


def _row(ctx: Ctx, r: AppRow, vm: ApplicationsVM) -> Row:
    return Row(cells=[_company(r), _role(r), status_stamp(r.status, r.note), verdict_stamp(r.verdict, r.verdict_reason), _fit(r),
                      r.when, _act(ctx, r, vm.next_url)],
               attention=r.status == "NEEDS_HUMAN", muted=r.status in ("SKIPPED", NOT_INTERESTED))


# the columns people act on; the note is the Role cell's second line and the posting link sits under the company
COLUMNS = (Column("Company"), Column("Role"), Column("Status"), Column("Lane"), Column("Fit", numeric=True),
           Column("When", mono=True), Column("Actions"))


def _filters(vm: ApplicationsVM) -> Markup:
    counts = vm.counts
    total = sum(int(n) for s, n in counts.items() if s != NOT_INTERESTED)
    items: List[ChipLink] = [ChipLink("/applications?status=", "All", current=not vm.status, count=total)]
    for status, label in STATUS_LABELS.items():
        items.append(ChipLink("/applications?status=" + status, label, current=status == vm.status, count=int(counts.get(status, 0))))
    return chip_bar(items, "Filter by status")


def _summary(vm: ApplicationsVM) -> Markup:
    week = tpl("{week} submitted in the last 7 days. Ones marked Not confirmed are listed, not claimed; practice fills never count.",
               week=fig(vm.submitted_week))
    t = vm.today
    if t is None:
        return week
    b = {k: int(v or 0) for k, v in t.buckets.items()}
    head = tpl("{since}: {n} applied, as the daily limit of {cap} counts them ({c} sent and confirmed by the site, {m} marked as "
               "applied by you, {u} sent but not confirmed). ", since=t.since[:1].upper() + t.since[1:], n=fig(t.applied),
               cap=str(t.cap), c=fig(b.get("sent_confirmed", 0)), m=fig(b.get("marked_by_you", 0)),
               u=fig(b.get("sent_unconfirmed", 0)))
    return head + week


def _empty(vm: ApplicationsVM) -> Markup:
    if vm.status:
        label = STATUS_LABELS.get(vm.status, vm.status)
        return empty("No applications with the status %s." % label, "Pick another status, or look at all of them.",
                     link_button("/applications?status=", "Show all applications"))
    return empty("No applications yet.", "Use Assisted apply on a job, or Mark applied after applying by hand, and they are "
                                          "tracked here.", link_button("/jobs", "Browse jobs"))


def render(ctx: Ctx, vm: ApplicationsVM) -> Markup:
    csv = link_button("/applications.csv", "Download CSV", icon_name="download", palette="Download applications as CSV")
    table = ledger(COLUMNS, [_row(ctx, r, vm) for r in vm.rows], "Applications, latest activity first", empty=_empty(vm))
    status = _status.card(_status.RunStatus(vm.status_code, vm.status_line, vm.ext_health), "/applications", "apps-status")
    pages = pager(vm.page, vm.pages, lambda n: list_url(vm.status, n))
    body = join([page_head("Applications", eyebrow="Tracker", lede=_summary(vm), actions=[csv]), status, _filters(vm),
                 el("div", table, pages, class_="apps")])
    return shell.document(ctx, "Applications", body, active="/applications", heading=False)
