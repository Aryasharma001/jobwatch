"""Applications: the tracker as a ledger table with a status filter, an outcome filter (what the person recorded after applying,
and No reply yet), summary lines and the CSV export.

Pure functions: an ApplicationsVM in, Markup out. No hooks of its own; the filter chips are plain links (no JS needed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Mapping, Optional, Sequence, Union

from ..ui import shell
from ... import outcomes
from ..ui.components import (STATUS_LABELS, TIER_LABELS, ChipLink, Column, Row, chip_bar, empty, external_link, fig,
                             fit_label, ledger, link_button, page_head, reject_menu, restore_button, section, stamp,
                             status_stamp, verdict_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ._ext import health_banner

UNCONFIRMED_HINT = "Check the confirmation email or the employer's page."
STALLED_HINT = "Nothing is working on this. jobwatch was closed before it started; it is released and tried again."
NOT_INTERESTED = "NOT_INTERESTED"
FINAL_STATUSES = ("SUBMITTED", "UNCONFIRMED")       # no action column: nothing left to turn down
OUTCOME_VARIANT = {"interview": "ok", "offer": "ok", "rejected": "muted", "withdrawn": "muted"}
INSIGHTS_CAVEAT = "Only outcomes you record are counted. Replies you did not record show as no reply."
INSIGHT_NOTES = {"score": "Fit and fit score are as jobs are scored now. Changing your profile re-scores every stored job, so they can "
                          "differ from the score when you applied.",
                 "variant": "The resume is read from each application's log, which keeps only the newest entries, so Not recorded "
                            "leans toward older applications."}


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
    outcome: str = ""               # outcomes.OUTCOMES key the person recorded, or ""
    outcome_at: str = ""
    no_reply: bool = False          # sent at least followup_days ago and nothing recorded


@dataclass(frozen=True)
class ApplicationsVM:
    rows: Sequence[AppRow] = ()
    status: str = ""                # the active filter, "" for all
    counts: Mapping[str, int] = field(default_factory=dict)   # latest status per job -> number of jobs
    submitted_today: int = 0
    submitted_week: int = 0
    next_url: str = "/applications"                 # where the row actions return to (this exact list)
    ext_health: Optional[Mapping[str, Any]] = None     # engine.ext_health: the extension banner
    status_line: str = ""           # why the apply queue is not moving (engine.queue_blockers), "" when nothing holds it
    outcome: str = ""               # the active outcome filter (outcomes.FILTERS), "" for none
    outcome_counts: Mapping[str, int] = field(default_factory=dict)   # outcomes.counts over the tracker
    followup_days: int = 0          # 0: the follow-up is off and No reply yet is not shown
    insights: Optional[Mapping[str, Any]] = None    # outcomes.insights over the applied jobs; None or applied 0: no card


def outcome_stamp(key: str, when: str = "") -> Markup:
    """The outcome the person recorded, as a stamp ("" renders nothing)."""
    return stamp(outcomes.label(key), OUTCOME_VARIANT.get(key, "muted"), title="recorded %s" % when[:10] if when else "")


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


def _outcome(r: AppRow, days: int) -> Optional[Markup]:
    if r.outcome:
        return outcome_stamp(r.outcome, r.outcome_at)
    if r.no_reply:
        return stamp(outcomes.NO_REPLY_LABEL, "stretch", title="Sent %d or more days ago and nothing recorded yet" % days)
    return None


def _act(ctx: Ctx, r: AppRow, next_url: str) -> Optional[Markup]:
    if not r.job_id or r.status in FINAL_STATUSES:
        return None
    if r.status == NOT_INTERESTED:
        return restore_button(ctx, r.job_id, r.title, r.company, next_url)
    return reject_menu(ctx, r.job_id, r.title, r.company, next_url)


def _row(ctx: Ctx, r: AppRow, vm: ApplicationsVM) -> Row:
    return Row(cells=[r.company, _role(r), status_stamp(r.status), _outcome(r, vm.followup_days),
                      verdict_stamp(r.verdict, r.verdict_reason), _fit(r), r.when, _note(r),
                      external_link(r.url, "Posting", kind="ghost", icon_only=True), _act(ctx, r, vm.next_url)],
               attention=r.status == "NEEDS_HUMAN", muted=r.status in ("SKIPPED", NOT_INTERESTED))


COLUMNS = (Column("Company"), Column("Role"), Column("Status"), Column("Outcome"), Column("Lane"), Column("Fit", numeric=True),
           Column("When", mono=True), Column("Note"), Column("Posting", hidden_label=True), Column("Actions"))


def _filters(vm: ApplicationsVM) -> Markup:
    counts = vm.counts
    total = sum(int(n) for s, n in counts.items() if s != NOT_INTERESTED)
    items: List[ChipLink] = [ChipLink("/applications", "All", current=not vm.status and not vm.outcome, count=total)]
    for status, label in STATUS_LABELS.items():
        items.append(ChipLink("/applications?status=" + status, label, current=status == vm.status, count=int(counts.get(status, 0))))
    return chip_bar(items, "Filter by status")


def _outcome_filters(vm: ApplicationsVM) -> Markup:
    keys = outcomes.OUTCOMES + ((outcomes.NO_REPLY,) if vm.followup_days else ())
    items = [ChipLink("/applications?outcome=" + k, outcomes.label(k) or outcomes.NO_REPLY_LABEL, current=k == vm.outcome,
                      count=int(vm.outcome_counts.get(k, 0))) for k in keys]
    return chip_bar(items, "Filter by outcome")


def _summary(vm: ApplicationsVM) -> Markup:
    return tpl("{today} submitted today, {week} in the last 7 days. Only applications confirmed as submitted count here: "
               "ones marked Not confirmed are listed, not claimed.", today=fig(vm.submitted_today), week=fig(vm.submitted_week))


def _empty(vm: ApplicationsVM) -> Markup:
    if vm.outcome:
        label = outcomes.label(vm.outcome) or outcomes.NO_REPLY_LABEL
        return empty("No applications under %s." % label, "Record what happened on a job's page, or look at all applications.",
                     link_button("/applications", "Show all applications"))
    if vm.status:
        label = STATUS_LABELS.get(vm.status, vm.status)
        return empty("No applications with the status %s." % label, "Pick another status, or look at all of them.",
                     link_button("/applications", "Show all applications"))
    return empty("No applications yet.", "Use Assisted apply on a job, or Mark applied after applying by hand, and they are "
                                          "tracked here.", link_button("/jobs", "Browse jobs"))


INSIGHT_COLUMNS = (Column("Group"), Column("Applied", numeric=True), Column("Replied", numeric=True),
                   Column("Interview or offer", numeric=True), Column("Reply rate", numeric=True))


def _rate(g: Mapping[str, Any], days: int) -> Union[Markup, str]:
    if g["reply_rate"] is None:
        return el("span", "too few to say", class_="is-missing",
                  title="Fewer than %d applications sent at least %d days ago and not withdrawn" % (outcomes.MIN_GROUP, days))
    return "%d%% (%d of %d)" % (g["reply_rate"], g["replied"], g["counted"])


def _insight_row(g: Mapping[str, Any], days: int) -> Row:
    label = g["label"] + (" (%d %s)" % (g["weeks"], "week" if g["weeks"] == 1 else "weeks") if "weeks" in g else "")
    return Row(cells=[label, str(g["applied"]), str(g["replied"]), str(g["positive"]), _rate(g, days)])


def _insight_tables(ins: Mapping[str, Any]) -> Markup:
    days = int(ins["wait_days"])
    parts: List[Markup] = []
    for d in ins["dimensions"]:
        if d["groups"]:
            parts.append(ledger(INSIGHT_COLUMNS, [_insight_row(g, days) for g in d["groups"]], d["title"], caption_visible=True))
            if d["key"] in INSIGHT_NOTES:
                parts.append(el("p", INSIGHT_NOTES[d["key"]], class_="note"))
    notes = ["Reply rate counts Interview, Offer and Rejected as replies, out of the applications sent at least %d days ago "
             "that you did not withdraw. A group with fewer than %d of them shows too few to say." % (days, outcomes.MIN_GROUP)]
    overall = next(g for d in ins["dimensions"] if d["key"] == "volume" for g in d["groups"] if g["key"] == "all")
    if overall["too_new"]:
        notes.append("Applications sent less than %d days ago are left out of the rates, whatever is recorded on them: %d now, "
                     "%d of them with a reply recorded." % (days, overall["too_new"], overall["too_new_replied"]))
    notes.append("Weeks run Monday to Sunday; this week is left out of the weekly groups until it is over. These are numbers "
                 "about your own applications: they do not say why one group differs from another.")
    return join(parts + [el("p", n, class_="note") for n in notes])


def _insights(vm: ApplicationsVM) -> Optional[Markup]:
    ins = vm.insights
    if not ins or not ins.get("applied"):
        return None
    done, total = int(ins["recorded"]), int(ins["applied"])
    head = el("p", tpl("{done} of {total} {what} {has} an outcome recorded. ", done=fig(done), total=fig(total),
                       what="application" if total == 1 else "applications", has="has" if total == 1 else "have"),
              INSIGHTS_CAVEAT, class_="note")
    if total < outcomes.MIN_APPLIED:
        body = empty("Too few applications to compare yet.", "This view starts at %d applications. When you hear back, record "
                     "Interview, Offer, Rejected or Withdrawn on the job's page, under After applying." % outcomes.MIN_APPLIED)
    elif not done:
        body = empty("No outcome is recorded yet.", "When you hear back, record Interview, Offer, Rejected or Withdrawn on the "
                     "job's page, under After applying. The numbers appear here once you have.")
    else:
        body = _insight_tables(ins)
    return section("What gets replies", el("div", head, body, class_="apps__insights"), id="apps-insights", eyebrow="Your own outcomes")


def render(ctx: Ctx, vm: ApplicationsVM) -> Markup:
    csv = link_button("/applications.csv", "Download CSV", icon_name="download", palette="Download applications as CSV")
    table = ledger(COLUMNS, [_row(ctx, r, vm) for r in vm.rows], "Applications, latest activity first", empty=_empty(vm))
    status = el("p", vm.status_line, class_="note", id="apps-status") if vm.status_line else None
    line = el("p", outcomes.summary_line(vm.outcome_counts, bool(vm.followup_days)), class_="apps__outcomes")
    body = join([page_head("Applications", eyebrow="Tracker", lede=_summary(vm), actions=[csv]), health_banner(vm.ext_health),
                 status, line, _filters(vm), _outcome_filters(vm), el("div", table, class_="apps"), _insights(vm)])
    return shell.document(ctx, "Applications", body, active="/applications", heading=False)
