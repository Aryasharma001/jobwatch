"""Job detail (/job/<id>): title block, why this fit, how applying works, actions, application timeline, description, more from
the same company. Pure: view-model in, Markup out.

The whole job is article#job-detail, so the same markup works as the full page and as the master-detail pane on /jobs (enhance.js
takes that element out of this page and swaps it into [data-region="detail"]). The title is the page's only <h1>.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import (actions, external_link, fit_meter, post_form, section, stamp, state_stamp, status_stamp,
                             tier_stamp, verdict_note, verdict_stamp)
from ..ui.components.fit import TIER_WORDS
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from ._ext import ExtState, send_control
from .jobs import APPLIED_STATUSES, JobRow, age, apply_form, fact_chips

UNCONFIRMED_HINT = "Check the confirmation email or the employer's page."
STATUS_HINTS = {"UNCONFIRMED": UNCONFIRMED_HINT,
                "NO_BROWSER": "jobwatch could not open a browser on this computer, so nothing was sent. See the note for what to "
                              "install.",
                "FILLED": "The form is filled in your browser window. Read it and click Submit there.",
                "NEEDS_HUMAN": "An answer, a CAPTCHA or a code only you can give. Open Needs you."}
DESC_LIMIT = 8000


@dataclass(frozen=True)
class TimelineEntry:
    time: str         # ISO timestamp as stored
    status: str
    note: str = ""


@dataclass(frozen=True)
class JobDetail:
    job: JobRow
    now: float
    description: str = ""
    timeline: Tuple[TimelineEntry, ...] = ()          # newest first
    related: Tuple[JobRow, ...] = ()                  # other openings at the same company
    ext: ExtState = ExtState()                        # the browser extension's view of this job


def _when(iso: str) -> str:
    return str(iso or "")[:16].replace("T", " ")


def _head(j: JobRow, now: float) -> Markup:
    seen_short, seen_title = age(j.first_seen, now)
    meta = [el("span", j.company or "Company not stated", class_="job-detail__company"),
            el("span", j.location or "Location not stated", class_=None if j.location else "is-missing"),
            el("span", "via " + j.source) if j.source else None,
            el("span", "posted " + (j.posted[:10] or "date unknown")),
            el("span", el("time", "first seen %s ago" % seen_short, title=seen_title, datetime=j.first_seen[:19])) if seen_short else None]
    stamps = [tier_stamp(j.tier, j.score), verdict_stamp(j.verdict, j.verdict_reason), status_stamp(j.app_status),
              state_stamp(j.state), stamp("New", "signal") if j.state == "new" else None]
    return el("header", el("p", stamps, class_="job-detail__stamps"),
              el("h1", j.title or "Untitled job", class_="job-detail__title", id="job-detail-title"),
              el("p", meta, class_="job-detail__meta"), class_="job-detail__head")


def _actions(ctx: Ctx, j: JobRow) -> Markup:
    nxt = "/job/%d" % j.id
    saved, dismissed = j.state == "saved", j.state == "dismissed"
    return actions(
        external_link(j.url, "Open posting", kind="primary", size="md", seen_url=nxt + "/seen" if j.state == "new" else ""),
        apply_form(ctx, j, nxt),
        post_form(ctx, nxt + "/applied", "Mark applied", nxt, icon_name="check", palette="Mark this job as applied"),
        post_form(ctx, nxt + ("/seen" if saved else "/saved"), "Unsave" if saved else "Save", nxt, kind="ghost",
                  icon_name="bookmark", extra_class="is-on" if saved else ""),
        post_form(ctx, nxt + ("/seen" if dismissed else "/dismissed"), "Restore" if dismissed else "Dismiss", nxt, kind="ghost",
                  icon_name="refresh" if dismissed else "dismiss"))


def _extension(ctx: Ctx, j: JobRow, st: ExtState) -> Markup:
    """Offered where manual help is: a job that is not applied, submitted or dismissed (unpaired: only one that needs you, so
    every other job does not carry a disabled button). A queued job always shows its state."""
    done = j.app_status in APPLIED_STATUSES or j.state in ("dismissed", "applied_manually")
    if not st.queued and (done or (not st.paired and j.app_status != "NEEDS_HUMAN")):
        return Markup("")
    return el("div", el("p", "Browser extension", class_="job-detail__label"), send_control(ctx, j.id, st, "/job/%d" % j.id),
              class_="job-detail__ext")


def _why(j: JobRow) -> Markup:
    word = TIER_WORDS.get(j.tier, j.tier or "other")
    score = "%d of 100" % int(j.score + 0.5) if j.score is not None else "not scored"
    gauge = el("div", fit_meter(j.score, j.tier),
               el("p", el("span", "Fit ", class_="visually-hidden"), score, ", ", word, class_="job-detail__fitword"),
               class_="job-detail__gauge")
    reasons = (el("ul", [el("li", r) for r in j.reasons], class_="why") if j.reasons
               else el("p", "No reasons were recorded for this job.", class_="note"))
    chips = fact_chips(j, families=True)
    facts = el("div", list(chips), class_="job-detail__chips") if chips else None
    how = verdict_note(j.verdict, j.verdict_reason)
    return section("Why this fit", gauge, reasons, facts, how, id="jd-why")


def _timeline(t: Tuple[TimelineEntry, ...]) -> Markup:
    if not t:
        return section("Application", el("p", "Not started. Use Assisted apply, or Mark applied after applying on the posting, and "
                                              "it is tracked here.", class_="note"), id="jd-app")
    rows = []
    for e in t:
        hint = STATUS_HINTS.get(e.status, "")
        rows.append(el("li", el("time", _when(e.time), datetime=e.time[:19], class_="timeline__when"),
                       el("div", status_stamp(e.status), el("p", e.note, class_="timeline__note") if e.note else None,
                          el("p", hint, class_="timeline__hint") if hint else None, class_="timeline__body"),
                       class_="timeline__item"))
    return section("Application", el("ol", rows, class_="timeline", aria_label="Application history, newest first"), id="jd-app")


def _description(text: str) -> Markup:
    body = (el("div", text[:DESC_LIMIT], class_="job-detail__desc") if text.strip()
            else el("p", "The description has not been fetched yet. Open the posting to read it.", class_="note"))
    return section("Description", body, id="jd-desc")


def _related(j: JobRow, rel: Tuple[JobRow, ...]) -> Markup:
    if not rel:
        return Markup("")
    items = [el("li", el("a", r.title or "Untitled job", href="/job/%d" % r.id), tier_stamp(r.tier, r.score), class_="related__item")
             for r in rel]
    return section("More from " + (j.company or "this company"), el("ul", items, class_="related"), id="jd-related")


def article(ctx: Ctx, vm: JobDetail) -> Markup:
    j = vm.job
    return el("article", _head(j, vm.now), _actions(ctx, j), _extension(ctx, j, vm.ext), _why(j), _timeline(vm.timeline), _description(vm.description),
              _related(j, vm.related), id="job-detail", class_="job-detail", aria_labelledby="job-detail-title")


def render(ctx: Ctx, vm: JobDetail) -> Markup:
    back = el("p", el("a", "All jobs", href="/jobs", class_="job-detail__back-link"), class_="job-detail__back")
    return document(ctx, vm.job.title or "Job", join([back, article(ctx, vm)]), active="/jobs", heading=False)
