"""Job detail (/job/<id>): title block, why this fit, how applying works, actions, application timeline, what happened after
applying (the person's own record: POST /job/<id>/outcome), description, more from the same company. Pure: view-model in, Markup
out.

The whole job is article#job-detail, so the same markup works as the full page and as the master-detail pane on /jobs (enhance.js
takes that element out of this page and swaps it into [data-region="detail"]). The title is the page's only <h1>.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional, Tuple

from ... import counts as _counts
from ... import outcomes, sites
from ..ui.components import (PRACTICE_LABEL, Column, actions, button, csrf, external_link, fit_meter, hidden,
                             ledger, post_form, reject_menu, restore_button, section, stamp, state_stamp, status_label,
                             status_stamp, tier_stamp, verdict_note, verdict_stamp)
from ..ui.components.fit import fit_word
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _again, _sessions
from ._ext import ExtState, send_control
from .applications import outcome_stamp
from .jobs import APPLIED_STATUSES, JobRow, age, apply_form, fact_chips, job_age, posted_phrase
from .settings import level_stamp

UNCONFIRMED_HINT = "Check the confirmation email or the employer's page."
STATUS_HINTS = {"UNCONFIRMED": UNCONFIRMED_HINT,
                "NO_BROWSER": "jobwatch could not open a browser on this computer, so nothing was sent. See the note for what to "
                              "install.",
                "NEEDS_HUMAN": "An answer, a CAPTCHA or a code only you can give. Open Needs you."}
PRACTICE_HINT = "Filled for practice; nothing was sent."
PRACTICE_SHOWN = " What jobwatch filled is under What happened below."
# a FILLED row that is not practice: the run ended with the form filled and not sent (Review mode, or the window you were
# given closed); no browser window is waiting for a Submit click any more
FILLED_HINT = ("The form was filled and not sent, and its browser window is closed now. Press Assisted apply to fill it again in a "
               "window you can see and click Submit there, or open the posting, apply there and press Mark applied.")
FILLED_HINT_NO_ASSIST = ("The form was filled and not sent, and its browser window is closed now. Open the posting, apply there "
                         "and press Mark applied.")


def status_hint(status: str, note: str = "", applyable: bool = True, filled_shown: bool = False) -> str:
    """The plain next step under one application row, following what really happened (a practice fill sent nothing; a filled
    form whose run ended has no window left to click Submit in)."""
    if status == "FILLED":
        if status_label(status, note) == PRACTICE_LABEL:
            return PRACTICE_HINT + (PRACTICE_SHOWN if filled_shown else "")
        return FILLED_HINT if applyable else FILLED_HINT_NO_ASSIST
    return STATUS_HINTS.get(status, "")
DESC_LIMIT = 8000


@dataclass(frozen=True)
class TimelineEntry:
    time: str         # ISO timestamp as stored
    status: str
    note: str = ""
    past_marker: bool = False   # a "Submit was clicked" marker row a newer row of the job followed (routes.jobs.timeline)


# A marker row (written right before jobwatch pressed a control that could send the application) once a newer row followed it:
# that newer row says how the run ended, so the marker's own "stopped before the result was seen" no longer holds.
PAST_MARKER_LABEL = "Press noted"
PAST_MARKER_NOTE = ("jobwatch noted this right before it pressed a control that could send the application; the newer row above "
                    "says how that run ended")


@dataclass(frozen=True)
class LogEntry:
    time: str
    via: str                 # server | extension | you
    kind: str                # record.KINDS
    text: str = ""
    url: str = ""            # the confirmation page's host and path, when the entry has one


@dataclass(frozen=True)
class SentRow:
    label: str
    source: str = ""
    basis: str = ""
    answer: str = ""         # empty for a sensitive question: its value is never stored
    filled: bool = False
    verified: Optional[bool] = None
    sensitive: bool = False


@dataclass(frozen=True)
class OutcomeState:
    can_set: bool = False    # the job was applied to, so the person may record what happened
    key: str = ""            # outcomes.OUTCOMES key or ""
    when: str = ""           # ISO time it was recorded


@dataclass(frozen=True)
class JobDetail:
    job: JobRow
    now: float
    description: str = ""
    timeline: Tuple[TimelineEntry, ...] = ()          # newest first
    related: Tuple[JobRow, ...] = ()                  # other openings at the same company
    ext: ExtState = ExtState()                        # the browser extension's view of this job
    log: Tuple[LogEntry, ...] = ()                    # the application log, oldest first
    sent: Tuple[SentRow, ...] = ()                    # "what was sent": the rows of the newest answer summary
    outcome: OutcomeState = OutcomeState()
    clicked: bool = False                             # engine.submit_clicked: Assisted apply needs the Apply again anyway tick
    site: Optional[sites.SiteRow] = None              # sites.for_job with the owner's signed-in sites; None reads it here
    session: Optional[_sessions.SiteState] = None     # that site's row of Settings, Signed-in sites, when it is one
    apply_site: str = ""                              # name of the site the job's apply address is on, when it is a signed-in site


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
    meta = [el("span", j.company or "Company not stated", class_="job-detail__company"),
            el("span", j.location or "Location not stated", class_=None if j.location else "is-missing"),
            el("span", "via " + j.source) if j.source else None] + when
    stamps = [tier_stamp(j.tier, j.score), verdict_stamp(j.verdict, j.verdict_reason), status_stamp(j.app_status, j.app_note),
              state_stamp(j.state), stamp("New to you", "signal", title="You have not opened this job before") if j.state == "new"
              else None]
    return el("header", el("p", stamps, class_="job-detail__stamps"),
              el("h1", j.title or "Untitled job", class_="job-detail__title", id="job-detail-title"),
              el("p", meta, class_="job-detail__meta"), class_="job-detail__head")


def _actions(ctx: Ctx, j: JobRow, clicked: bool = False) -> Markup:
    nxt = "/job/%d" % j.id
    saved, dismissed = j.state == "saved", j.state == "dismissed"
    return actions(
        external_link(j.url, "Open posting", kind="primary", size="md", seen_url=nxt + "/seen" if j.state == "new" else ""),
        None if clicked else apply_form(ctx, j, nxt),
        post_form(ctx, nxt + "/applied", "Mark applied", nxt, icon_name="check", palette="Mark this job as applied"),
        post_form(ctx, nxt + ("/seen" if saved else "/saved"), "Unsave" if saved else "Save", nxt, kind="ghost",
                  icon_name="bookmark", extra_class="is-on" if saved else ""),
        restore_button(ctx, j.id, j.title, j.company, nxt) if dismissed else reject_menu(ctx, j.id, j.title, j.company, nxt))


def site_row(vm: JobDetail) -> sites.SiteRow:
    j = vm.job
    return vm.site or sites.for_job({"source": j.source, "url": j.url}, linkedin=j.source == "linkedin" and j.applyable)


def _site(ctx: Ctx, vm: JobDetail, row: sites.SiteRow) -> Markup:
    j = vm.job
    line = el("p", "How jobwatch handles this site: ", level_stamp(row.level), " ", el("a", "See all sites", href="/settings#sites"),
              class_="job-detail__site")
    bucket = _counts.bucket_of({"status": j.app_status, "note": j.app_note}) if j.app_status else ""
    return join([line, _alert_why(row, vm.apply_site), _sessions.job_line(ctx, row, vm.session, j.id, bucket)])


def _alert_why(row: sites.SiteRow, apply_site: str) -> Markup:
    """Why an alert-only job is alert only, and which signed-in site it belongs to when its apply address is on one."""
    if row.level != sites.ALERT:
        return Markup("")
    why = row.notes.replace(sites.ALERT_NOTES, "").strip()
    belongs = ("This job's application is on %s. Turn %s on under Settings, Signed-in sites and jobwatch applies there for you."
               % (apply_site, apply_site)) if apply_site else ""
    text = " ".join(x for x in (why, belongs) if x)
    return el("p", text, class_="job-detail__site") if text else Markup("")


def _extension(ctx: Ctx, j: JobRow, st: ExtState) -> Markup:
    """Offered where manual help is: a job that is not applied, submitted or not interested (unpaired: only one that needs you, so
    every other job does not carry a disabled button). A queued job always shows its state."""
    done = j.app_status in APPLIED_STATUSES or j.state in ("dismissed", "applied_manually")
    if not st.queued and (done or (not st.paired and j.app_status != "NEEDS_HUMAN")):
        return Markup("")
    return el("div", el("p", "Browser extension", class_="job-detail__label"), send_control(ctx, j.id, st, "/job/%d" % j.id),
              class_="job-detail__ext")


def _why(j: JobRow) -> Markup:
    word = fit_word(j.tier, j.score)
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


def not_started(j: JobRow, level: str = "") -> str:
    """What to do on a job with no application yet, naming only the buttons this page shows (see _actions). `level`: the job's
    sites.for_job level, which says what a signed-in site does with the job itself."""
    if level == sites.SIGNED_IN and j.state != "dismissed":
        return ("Not started. In Auto mode jobwatch applies to this job by itself in its own window when it passes your filters; "
                "or press Open posting, apply there, then press Mark applied, and it is tracked here.")
    if level == sites.ASKS and j.state != "dismissed":
        return ("Not started. Sign in to the site above and jobwatch applies in its own window in Auto mode; or press Open "
                "posting, apply there, then press Mark applied, and it is tracked here.")
    if j.applyable and j.state != "dismissed":
        return "Not started. Press Assisted apply, or press Mark applied after applying on the posting, and it is tracked here."
    return ("Not started. jobwatch cannot fill this site: press Open posting, apply there, then press Mark applied, and it is "
            "tracked here.")


def _timeline(j: JobRow, t: Tuple[TimelineEntry, ...], filled_shown: bool = False, level: str = "") -> Markup:
    if not t:
        return section("Application", el("p", not_started(j, level), class_="note"), id="jd-app")
    rows = []
    for e in t:
        hint = "" if e.past_marker else status_hint(e.status, e.note, j.applyable and j.state != "dismissed",
                                                    filled_shown and e is t[0])
        mark, note = (stamp(PAST_MARKER_LABEL, "muted"), PAST_MARKER_NOTE) if e.past_marker else (status_stamp(e.status, e.note),
                                                                                                   e.note)
        rows.append(el("li", el("time", _when(e.time), datetime=e.time[:19], class_="timeline__when"),
                       el("div", mark, el("p", note, class_="timeline__note") if note else None,
                          el("p", hint, class_="timeline__hint") if hint else None, class_="timeline__body"),
                       class_="timeline__item"))
    return section("Application", el("ol", rows, class_="timeline", aria_label="Application history, newest first"), id="jd-app")


def _outcome(ctx: Ctx, j: JobRow, o: OutcomeState) -> Markup:
    if not o.can_set:
        return Markup("")
    nxt = "/job/%d" % j.id
    now = (el("p", "Recorded: ", outcome_stamp(o.key), " on ", el("time", o.when[:10], datetime=o.when[:19]),
              class_="outcome__now") if o.key
           else el("p", "Nothing recorded yet.", class_="outcome__now"))
    picks = [button(outcomes.LABELS[k], "primary" if k == o.key else "secondary", "sm", type_="submit", name="outcome", value=k,
                    aria_pressed="true" if k == o.key else "false") for k in outcomes.OUTCOMES]
    if o.key:
        picks.append(button("Clear", "ghost", "sm", type_="submit", name="outcome", value="clear"))
    form = el("form", csrf(ctx), hidden("next", nxt),
              el("fieldset", el("legend", "What happened?", class_="field__label"), el("div", picks, class_="actions"),
                 class_="outcome__picks"),
              method="post", action=nxt + "/outcome", class_="form outcome", data_enhance=True)
    return section("After applying", now, form,
                   el("p", "Only you record this. jobwatch never reads your email and never contacts anyone.", class_="note"),
                   id="jd-outcome")


def headline(status: str, log: Tuple[LogEntry, ...], note: str = "") -> str:
    """One line on what the application came to, in the words of the status stamps (status_label: the row's note decides a
    practice fill)."""
    if not status:
        return "Not applied yet"
    kinds = [e.kind for e in log]
    if status == "SUBMITTED":
        if "submitted" not in kinds:
            return "Submitted. No log was kept for this one."
        last = len(kinds) - 1 - kinds[::-1].index("submitted")
        return "Submitted and confirmed" if "confirmation" in kinds[last:] else "Submitted, no confirmation seen"
    if status == "UNCONFIRMED":
        return "Submitted, no confirmation seen"
    if status == "NEEDS_HUMAN":
        return "Not submitted: needs you"
    if status == "FILLED" and status_label(status, note) == PRACTICE_LABEL:
        return "Filled for practice; nothing was sent"
    why = status_label(status, note).lower()
    return "Not submitted: " + why + (" (%s)" % note[:120] if note and status in ("ERROR", "SKIPPED", "NO_BROWSER") else "")


def _kind(kind: str) -> str:
    return kind.replace("_", " ")


def _verified(r: SentRow) -> str:
    if not r.filled:
        return "-"
    return "not checked" if r.verified is None else ("yes" if r.verified else "no")


def _sent(rows: Tuple[SentRow, ...], practice: bool = False) -> Markup:
    if not rows:
        return Markup("")
    head = "What was filled (nothing was sent)" if practice else "What was sent"
    table = [[r.label,
              el("span", "not stored", class_="is-missing", title="Sensitive answers are never kept") if r.sensitive
              else (r.answer or el("span", "-", class_="is-missing")),
              r.source, r.basis, "yes" if r.filled else "no",
              _verified(r)] for r in rows]
    return el("div", el("h3", head, class_="record__sub"),
              ledger([Column("Question"), Column("Answer"), Column("Source"), Column("Basis"), Column("Filled"), Column("Verified")],
                     table, "What was sent in the newest answer summary"), class_="record__sent")


def _record(vm: JobDetail) -> Markup:
    note = vm.timeline[0].note if vm.timeline else ""
    line = headline(vm.job.app_status, vm.log, note)
    ok = line == "Submitted and confirmed"
    items = []
    for e in vm.log:
        items.append(el("li", el("time", _when(e.time), datetime=e.time[:19], class_="timeline__when"),
                        el("div", el("p", el("span", e.via), el("span", _kind(e.kind), class_="record__kind"),
                                     class_="record__tags"),
                           el("p", e.text, class_="timeline__note") if e.text else None,
                           el("p", e.url, class_="timeline__hint") if e.url else None, class_="timeline__body"),
                        class_="timeline__item"))
    body = el("ol", items, class_="timeline", aria_label="What happened, oldest first") if items else el(
        "p", "Nothing has been logged for this job yet.", class_="note")
    return section("What happened", el("p", line, class_="record__headline" + (" is-ok" if ok else ""), role="status"), body,
                   _sent(vm.sent, line == "Filled for practice; nothing was sent"), id="jd-log")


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
    row = site_row(vm)
    j = vm.job
    if row.level == sites.SIGNED_IN and j.verdict == "alert":       # its signed-in session applies: not "apply yourself"
        j = replace(j, verdict="", verdict_reason="")
    again = (_again.job_form(ctx, j.id, "/job/%d" % j.id) if vm.clicked and j.applyable and j.state != "dismissed" else
             el("div", _again.warning(), class_="again") if vm.clicked else None)
    return el("article", _head(j, vm.now), _actions(ctx, j, vm.clicked), again, _site(ctx, vm, row), _extension(ctx, j, vm.ext), _why(j),
              _timeline(j, vm.timeline, bool(vm.sent), row.level),
              _outcome(ctx, j, vm.outcome), _record(vm),
              _description(vm.description),
              _related(j, vm.related), id="job-detail", class_="job-detail", aria_labelledby="job-detail-title")


def render(ctx: Ctx, vm: JobDetail) -> Markup:
    back = el("p", el("a", "All jobs", href="/jobs", class_="job-detail__back-link"), class_="job-detail__back")
    j = vm.job
    title = (j.title or "Job") + (" at " + j.company if j.company else "")
    return document(ctx, title, join([back, article(ctx, vm)]), active="/jobs", heading=False)
