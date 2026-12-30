"""Job page (/job/<id>): title block, actions (Assisted apply first), the copy panel, why it fits, what happened with the
application, the description and more from the same company. Pure: view-model in, Markup out.

The whole job is article#job-detail, so the same markup works as the full page and as the preview pane on the Jobs page
(enhance.js takes that element out of this page and swaps it into [data-region="detail"]). The title is the page's only <h1>.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

from ..ui.components import (actions, external_link, fit_meter, post_form, reject_menu, restore_button, section, stamp,
                             status_label, status_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from .jobs import (JobRow, age, applied, assist_link, assist_panel, fact_chips, job_age, posted_phrase, relevance_label,
                   years_text)

DESC_LIMIT = 8000
NOT_STARTED = ("Not applied yet. Press Assisted apply: the application opens in a new tab with your details typed in, and you "
               "press Submit there. Or apply on the posting and press I applied.")


@dataclass(frozen=True)
class TimelineEntry:
    time: str         # ISO timestamp as stored
    status: str
    note: str = ""


@dataclass(frozen=True)
class LogEntry:
    time: str
    via: str                 # server | extension | you
    kind: str                # record.KINDS
    text: str = ""
    url: str = ""            # the confirmation page's host and path, when the entry has one


@dataclass(frozen=True)
class JobDetail:
    job: JobRow
    now: float
    description: str = ""
    timeline: Tuple[TimelineEntry, ...] = ()          # newest first
    log: Tuple[LogEntry, ...] = ()                    # the application log, oldest first
    related: Tuple[JobRow, ...] = ()                  # other openings at the same company
    copy_text: str = ""                               # the answers to paste when the extension is not there
    yoe: Optional[float] = None
    port_note: str = ""                               # this page is not on the extension's port


def _when(iso: str) -> str:
    return str(iso or "")[:16].replace("T", " ")


def _head(j: JobRow, now: float) -> Markup:
    phrase = posted_phrase(j, now)
    if phrase:
        when = [el("span", el("time", phrase, title=job_age(j, now)[1], datetime=j.posted_ts[:19]))]
    else:
        seen_short, seen_title = age(j.first_seen, now)
        when = [el("span", "posting date unknown", class_="is-missing"),
                el("span", el("time", "first seen %s ago" % seen_short, title=seen_title, datetime=j.first_seen[:19]))
                if seen_short else None]
    star = el("span", "★ ", class_="dream-star", aria_hidden="true") if j.dream else None
    company = join([star, j.company or "Company not stated"])
    meta = [el("span", company, class_="job-detail__company"),
            el("span", j.location or ("Remote" if j.remote else "Location not stated"),
               class_=None if j.location or j.remote else "is-missing"),
            el("span", "via " + j.source) if j.source else None] + when
    label, variant = relevance_label(j)
    stamps = [stamp(label, variant), stamp("Dream company", "ok") if j.dream else None,
              status_stamp(j.app_status, j.app_note) if j.app_status and j.app_status != "NOT_INTERESTED" else None,
              stamp("Not interested", "muted") if j.state == "dismissed" else None,
              stamp("Saved") if j.state == "saved" else None,
              stamp("New to you", "signal", title="You have not opened this job before") if j.state == "new" else None]
    return el("header", el("p", stamps, class_="job-detail__stamps"),
              el("h1", j.title or "Untitled job", class_="job-detail__title", id="job-detail-title"),
              el("p", meta, class_="job-detail__meta"), class_="job-detail__head")


def _actions(ctx: Ctx, j: JobRow) -> Markup:
    nxt = "/job/%d" % j.id
    saved, dismissed = j.state == "saved", j.state == "dismissed"
    return actions(
        None if applied(j) else assist_link(j, size="md"),
        external_link(j.url, "Open posting", size="md", seen_url=nxt + "/seen" if j.state == "new" else ""),
        None if applied(j) else post_form(ctx, nxt + "/applied", "I applied", nxt, icon_name="check",
                                          palette="Mark this job as applied"),
        post_form(ctx, nxt + ("/seen" if saved else "/saved"), "Unsave" if saved else "Save", nxt, kind="ghost",
                  icon_name="bookmark", extra_class="is-on" if saved else ""),
        restore_button(ctx, j.id, j.title, j.company, nxt) if dismissed else reject_menu(ctx, j.id, j.title, j.company, nxt))


def _why(j: JobRow, yoe: Optional[float]) -> Markup:
    label = relevance_label(j)[0]
    score = "%d of 100" % int(j.score + 0.5) if j.score is not None else "not scored"
    gauge = el("div", fit_meter(j.score, j.tier),
               el("p", el("span", "Relevance ", class_="visually-hidden"), score, ", ", label.lower(),
                  class_="job-detail__fitword"), class_="job-detail__gauge")
    reasons = (el("ul", [el("li", r) for r in j.reasons], class_="why") if j.reasons
               else el("p", "No reasons were recorded for this job.", class_="note"))
    facts = []
    years = years_text(j, yoe)
    if years:
        facts.append(el("li", years.capitalize() + "."))
    if j.skills:
        facts.append(el("li", "Your skills it names: %s." % ", ".join(j.skills)))
    elif j.needs_description:
        facts.append(el("li", "The description is not read yet, so your skills are not matched yet."))
    chips = fact_chips(j)
    return section("Why it fits", gauge, reasons, el("ul", facts, class_="why") if facts else None,
                   el("div", list(chips), class_="job-detail__chips") if chips else None, id="jd-why")


def headline(j: JobRow, log: Tuple[LogEntry, ...]) -> str:
    """One line on what the application came to."""
    if not j.app_status and j.state != "applied_manually":
        return "Not applied yet"
    if j.app_status == "SUBMITTED":
        return "Applied: marked by you" if status_label("SUBMITTED", j.app_note).startswith("Marked") else \
            "Applied and confirmed by the site"
    if j.app_status == "UNCONFIRMED":
        return "Submitted by you, no confirmation seen yet"
    if j.state == "applied_manually":
        return "Applied: marked by you"
    return status_label(j.app_status, j.app_note)


def _record(j: JobRow, vm: JobDetail) -> Markup:
    line = headline(j, vm.log)
    items = []
    for e in vm.log:
        items.append(el("li", el("time", _when(e.time), datetime=e.time[:19], class_="timeline__when"),
                        el("div", el("p", el("span", e.via), el("span", e.kind.replace("_", " "), class_="record__kind"),
                                     class_="record__tags"),
                           el("p", e.text, class_="timeline__note") if e.text else None,
                           el("p", e.url, class_="timeline__hint") if e.url else None, class_="timeline__body"),
                        class_="timeline__item"))
    body = (el("ol", items, class_="timeline", aria_label="What happened, oldest first") if items
            else el("p", NOT_STARTED, class_="note"))
    return section("Application", el("p", line, class_="record__headline" + (" is-ok" if applied(j) else ""), role="status"),
                   body, id="jd-app")


def _description(text: str) -> Markup:
    body = (el("div", text[:DESC_LIMIT], class_="job-detail__desc") if text.strip()
            else el("p", "The description has not been read yet. Open the posting to read it.", class_="note"))
    return section("Description", body, id="jd-desc")


def _related(j: JobRow, rel: Tuple[JobRow, ...]) -> Markup:
    if not rel:
        return Markup("")
    items = [el("li", el("a", r.title or "Untitled job", href="/job/%d" % r.id), stamp(*relevance_label(r)),
                class_="related__item") for r in rel]
    return section("More from " + (j.company or "this company"), el("ul", items, class_="related"), id="jd-related")


def article(ctx: Ctx, vm: JobDetail) -> Markup:
    j = vm.job
    return el("article", _head(j, vm.now), _actions(ctx, j), _why(j, vm.yoe), _record(j, vm), _description(vm.description),
              _related(j, vm.related), id="job-detail", class_="job-detail", aria_labelledby="job-detail-title")


def render(ctx: Ctx, vm: JobDetail) -> Markup:
    back = el("p", el("a", "All jobs", href="/", class_="job-detail__back-link"), class_="job-detail__back")
    j = vm.job
    title = (j.title or "Job") + (" at " + j.company if j.company else "")
    panel = assist_panel(ctx, vm.copy_text, job=j, next_url="/job/%d" % j.id, port_note=vm.port_note)
    return document(ctx, title, join([back, article(ctx, vm), panel]), active="/", heading=False)
