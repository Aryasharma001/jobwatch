"""Needs you: the two apply queues and the queue's status line at the top, then the jobs waiting for the human, ten to a page, grouped
by category (in the order the route gives, best fit first; nothing here re-sorts), with inline answer forms and Send to extension. A job
waiting on a resume suggestion links to Settings, Resume suggestions. Below them "Apply yourself": strong jobs on sites jobwatch
cannot fill, each with a link to the posting (they are not counted in the queues).

Pure functions: a NeedsVM in, Markup out. Hooks used: form[data-enhance] (answers update in place), [data-needs-count] comes
from the shell. Field names are the legacy ones: n, label_i, kind_i, q_i, remember_i, skip_i (POST /needs-you/<id>; its Save
answers button adds save_only=1); the Next button is POST /needs-you/next. "Questions blocking N jobs" shows its questions a
page at a time (qpage) and posts g, a_<key>, rem_<key>, skip_<key>, next to POST /needs-you/questions from a Save answers button
under every question or the one at the end. Clear checks at the top posts to POST /needs-you/checks/start (apply_again, next),
.../skip and .../stop.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..ui import shell
from urllib.parse import urlencode

from ..ui.components import (ChipLink, Column, Tally, button, check, chip_bar, csrf, empty, external_link, field, fig, flash,
                             hidden, ledger, link_button, notice, page_head, post_form, reject_menu, section, tally, tier_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ... import sites as site_table
from ...apply.resolver import follow_up
from ...applyqueue import OPENED_NOTE
from ...ext import reasons as reason_codes
from ...ext.questions import category
from . import _again, _ai, _sessions, _status
from ._ext import ExtState, send_control
from ._resume import HREF as RESUME_HREF

NEEDS_CATEGORIES = (
    ("captcha", "CAPTCHA", "A CAPTCHA only you can solve. jobwatch never solves or bypasses one."),
    ("code", "Emailed or security code", "The employer sent a code to your email. Enter it in the browser window."),
    ("essay", "Essay or free-text question", "jobwatch never invents free-text answers."),
    ("question", "Question jobwatch could not answer", "Answer once, tick remember, and it will not ask again."),
    ("other", "Other", "Something else needs you. The reason is shown on each job."),
)
MODE_HINTS = {
    "off": "Auto-apply is off: jobwatch only alerts you, and you start applications yourself.",
    "review": "Review mode: jobwatch fills each form in your browser and stops. You read it and click Submit.",
    "auto": "Auto mode: jobwatch submits on its own when every required answer is known, and brings the rest here.",
}
PARALLEL_NOTE = ("Applications that need you no longer hold up the others: jobwatch keeps applying to the rest while "
                 "these wait.")
REASON_TEXT = {
    "captcha": "A CAPTCHA only you can solve", "emailed_code": "The site emailed you a code to enter",
    "review_mode": "Review mode: you check the form and click Submit",
    "unconfirmed_fill": "A field did not keep the value jobwatch typed",
    "no_matching_option": "No choice on the form matched your saved answer",
    "file_missing": "A required file upload (resume or cover letter) was not available",
    "off_limits_site": "A site jobwatch never automates", "site_not_automated": "A site jobwatch cannot finish on its own",
    "no_form_found": "No application form was found", "no_submit_button": "No Submit button was found",
    "no_confirmation": "Submitted, but the page showed no confirmation", "timeout": "The page did not finish in time",
    "no_browser": "No browser was available", "other": "Something else",
}
UNKNOWN_QUESTION = "unknown question"
_MISSING = re.compile(r"^\s*missing:\s*(.*?)\s*(?:\[([^\]]*)\])?\s*$", re.I | re.S)
RESUME_REASON = "confirm resume suggestion"
_RESUME_KEY = re.compile(re.escape(RESUME_REASON) + r":\s*[\w:.+#-]+", re.I)
SAVE_ONLY = "save_only"     # the per-job form's Save answers button: save, open nothing
ASKED_ID = "needs-asked"


@dataclass(frozen=True)
class Question:
    index: int
    label: str
    kind: str = "text"
    options: Tuple[str, ...] = ()
    required: bool = True
    consent: bool = False       # a consent or declaration: never remembered, answered for this job only


@dataclass(frozen=True)
class Park:
    """A job that waits on one of the signed-in sites, not on an answer: its site's window was signed out (kind "signin") or
    showed a security check and is paused (kind "pause"). key/label name the site; `state` is its sessions state (off | asked |
    on | dismissed), `signing_in` that its sign-in window is open now, `until` the clock time its pause ends."""
    kind: str
    key: str
    label: str
    state: str = "on"
    signing_in: bool = False
    until: str = ""


@dataclass(frozen=True)
class NeedItem:
    job_id: int
    title: str
    company: str = ""
    location: str = ""
    tier: str = ""
    score: Optional[float] = None
    note: str = ""              # the runner's note, "missing: <labels> [<categories>]" or free text
    reason: str = ""            # stored preflight reason
    url: str = ""
    questions: Tuple[Question, ...] = ()
    error: str = ""             # why the form could not be read (an exception type name, never details)
    can_apply: bool = False     # jobwatch can fill forms on this job's site
    ext: ExtState = ExtState()
    resend: bool = False        # the extension ran this job: answering sends it back to the extension
    verdict: str = ""           # stored preflight verdict (auto | assist | alert): what jobwatch expected before the form opened
    clicked: bool = False       # engine.submit_clicked: applying again needs the Apply again anyway tick
    park: Optional[Park] = None     # the job waits on its site's sign-in or pause, not on an answer


@dataclass(frozen=True)
class AlertJob:
    """A strong job on a site jobwatch cannot fill: the user opens the link and applies there."""
    job_id: int
    title: str
    company: str = ""
    location: str = ""
    tier: str = ""
    score: Optional[float] = None
    reason: str = ""
    link: str = ""              # the posting's apply link ("" when it is not a web address)


@dataclass(frozen=True)
class Queues:
    auto_waiting: int = 0
    auto_running: int = 0
    lane_waiting: int = 0       # the signed-in sites' lanes: they do not share the Auto queue's limit
    lane_running: int = 0
    needs: int = 0
    next_job_id: Optional[int] = None
    auto_cap: int = 50
    needs_cap: int = 50
    stalled: int = 0


@dataclass(frozen=True)
class Learned:
    index: int                  # position in the pending list, the POST target
    label: str
    answer: str
    options: Tuple[str, ...] = ()
    company: str = ""
    learned: str = ""


@dataclass(frozen=True)
class Why:
    """The last 30 days of apply attempts: reason codes (ext/reasons.py) with counts, vendors, unrecognised questions."""
    attempts: int = 0
    completed: int = 0
    required_pct: Optional[int] = None      # average share of required fields answered, 0..100
    fill_pct: Optional[int] = None          # average share of all fields answered
    reasons: Tuple[Tuple[str, int], ...] = ()
    vendors: Tuple[Tuple[str, int, int, str], ...] = ()     # (vendor, tried, finished without you, most common reason code)
    questions: Tuple[Tuple[str, int], ...] = ()


@dataclass(frozen=True)
class AskedJob:
    job_id: int
    company: str = ""
    title: str = ""


@dataclass(frozen=True)
class AskedGroup:
    """One question several jobs in Needs you wait on (ext.questions.Group): answered once for all of them."""
    key: str
    label: str
    kind: str = ""
    options: Tuple[str, ...] = ()
    sensitive: bool = False     # remembered only when ticked, and only for its exact wording
    consent: bool = False       # never remembered: the answer is used for the jobs listed only
    jobs: Tuple[AskedJob, ...] = ()


@dataclass(frozen=True)
class Checks:
    """Clear checks (jobwatch.sitting): the jobs that wait only for the person at the form, opened one after another."""
    ready: int = 0              # jobs a sitting opens now (its Submit not clicked yet)
    clicked: int = 0            # waiting jobs whose Submit was already clicked once: opened only with Apply again anyway
    asked: int = 0              # LinkedIn and signed-in-site jobs a question still holds: answered on their card first
    opened: int = 0             # jobs opened for you that closed without a confirmation: Mark applied or Reopen on their card
    on: bool = False            # a sitting is on (or its last open job is still open after Stop)
    current: Optional[AskedJob] = None     # the job open in jobwatch's window now
    stopped: bool = False       # Stop was pressed: nothing more opens
    tally: Tuple[Tuple[str, int], ...] = ()     # (sitting outcome, jobs) of this sitting
    last: str = ""              # what happened to the job that ended last, in words


@dataclass(frozen=True)
class NeedsVM:
    items: Tuple[NeedItem, ...] = ()        # the rows of this page only
    mode: str = "off"           # off | review | auto
    queues: Queues = Queues()
    learned: Tuple[Learned, ...] = ()
    why: Why = Why()
    page: int = 1
    pages: int = 1
    total: int = 0              # jobs matching the category filter, over all pages
    category: str = ""          # the active category filter, "" for all
    categories: Tuple[Tuple[str, int], ...] = ()   # (category key, jobs waiting) over all pages
    all_total: int = 0          # every job waiting for you
    alerts: Tuple[AlertJob, ...] = ()
    status_line: str = ""       # why the queue is not moving (engine.queue_blockers), "" when nothing holds it
    next_url: str = "/needs-you"
    ext_health: Optional[Mapping[str, Any]] = None     # engine.ext_health: the extension banner
    sites_summary: str = ""     # sites_summary(): how many sites apply by themselves, in your session, hand off, ...
    asked: Tuple[AskedGroup, ...] = ()      # this questions page of the ones blocking jobs in Needs you, blocking most jobs first
    status_code: str = ""       # its engine.queue_blockers code
    sessions: Tuple[_sessions.Pending, ...] = ()   # sessions.pending: sites where jobs wait for you to sign in
    asked_page: int = 1
    asked_pages: int = 1
    asked_total: int = 0        # questions blocking jobs, over every questions page
    asked_jobs: int = 0         # jobs those questions block
    asked_flash: str = ""       # the flash of a save on the questions form: shown at the top of that section instead
    checks: Optional[Checks] = None     # the Clear checks panel; None leaves it out
    ai_jobs: Tuple[AskedJob, ...] = ()  # jobs the AI model is still answering (not listed as needing you), the first ones
    ai_total: int = 0           # all of them
    ai_out: str = ""            # ai.client.out_sentence: every AI key ran out or stopped


def needs_category(note: object, reason: object = "") -> str:
    """Group key for a NEEDS_HUMAN job from the runner's note and the stored preflight reason (ext.questions.category)."""
    return category(note, reason)


def asks_resume_ok(note: object, reason: object = "") -> bool:
    """A reason (the stored one, or one of the bracketed categories of a `missing:` note) that starts with "confirm resume
    suggestion": the answer is in the resume and waits for the user's OK in Settings."""
    reasons = [str(reason or ""), str(note or "")]
    m = _MISSING.match(str(note or ""))
    if m and m.group(2):
        reasons.extend(m.group(2).split(","))
    return any(r.strip().lower().startswith(RESUME_REASON) for r in reasons)


def _why(it: NeedItem) -> Markup:
    """The runner's note: a `missing: <what> [<kinds>]` note is split into what and why, anything else is shown as is."""
    m = _MISSING.match(it.note or "") if (it.note or "").lower().lstrip().startswith("missing:") else None
    if m:
        what, kinds = m.group(1), _RESUME_KEY.sub(RESUME_REASON, m.group(2) or "")
        line = el("p", el("span", "Missing", class_="need__tag"), " ", el("strong", what), " ",
                  el("span", kinds, class_="need__kinds") if kinds else None, class_="need__note")
    else:
        line = el("p", it.note, class_="need__note") if it.note else None
    codes = [c for c in stop_codes(it.note) if not c.startswith(reason_codes.MISSING)]
    if codes:
        reason = el("p", "Why it stopped: %s." % "; ".join(reason_text(c) for c in codes), class_="need__reason")
    elif m is None and it.verdict != "auto" and it.reason and it.reason not in (it.note or ""):
        reason = el("p", "Why: %s" % it.reason, class_="need__reason")
    else:
        reason = None
    return join([line, reason])


_NOTE_CATEGORY_CODES = {"captcha": reason_codes.CAPTCHA, "code": reason_codes.EMAILED_CODE}


def stop_codes(note: object) -> List[str]:
    """The ext/reasons codes of why this run stopped, read from the runner's or the extension's note only (never from the
    prediction made before the form was opened): the run's own codes (reasons.run_reasons), the extension's note patterns, and
    a CAPTCHA or code the note names. "other" is left out; [] when the note says nothing jobwatch recognises."""
    text = str(note or "")
    if not text.strip():
        return []
    codes = reason_codes.run_reasons({}, "NEEDS_HUMAN", text)
    codes += reason_codes.note_codes(text)
    extra = _NOTE_CATEGORY_CODES.get(category(text, ""))
    codes += [extra] if extra else []
    return [c for c in dict.fromkeys(codes) if c != reason_codes.OTHER]


def _answer_field(name: str, fid: str, label: str, kind: str, options: Sequence[str], hint: str) -> Markup:
    if kind in ("select", "multiselect") and options:
        multi = kind == "multiselect"
        pairs = [(o, o) for o in options]
        return field(name, label, "", kind="select", choices=pairs if multi else [("", "choose...")] + pairs,
                     multiple=multi, id=fid, hint=hint)
    if kind in ("bool", "checkbox"):
        return field(name, label, "", kind="select", choices=[("", "choose..."), ("yes", "Yes"), ("no", "No")], id=fid, hint=hint)
    if kind == "textarea":
        return field(name, label, "", kind="textarea", rows=3, id=fid, hint=hint)
    if kind == "file":
        return field(name, label, "", id=fid, hint=hint, placeholder="full path to the file on this computer")
    return field(name, label, "", id=fid, hint=hint)


def _control(it: NeedItem, q: Question) -> Markup:
    return _answer_field("q_%d" % q.index, "q-%d-%d" % (it.job_id, q.index), q.label, q.kind, q.options,
                         "Required." if q.required else "Optional.")


def _question(it: NeedItem, q: Question) -> Markup:
    i = q.index
    return el("div", _control(it, q), hidden("label_%d" % i, q.label), hidden("kind_%d" % i, q.kind),
              el("div", None if follow_up(q.label) or q.consent else check("remember_%d" % i, "remember this answer",
                                                                              checked=True, id="remember-%d-%d" % (it.job_id, i)),
                 check("skip_%d" % i, "skip: leave blank (does not apply to me)", id="skip-%d-%d" % (it.job_id, i)),
                 class_="need__opts"),
              class_="need__q")


NO_REOPEN = ("jobwatch cannot reopen this step. Press Open posting above and finish it on the site yourself, then open "
             "{job} and press Mark applied.")


def _parked(ctx: Ctx, it: NeedItem, p: Park, next_url: str) -> Markup:
    """What moves a job that waits on its site: the site's own sign-in action, or the end of its pause."""
    if p.kind == "pause":
        if p.until:
            text = ("Paused until %s. In Auto mode jobwatch applies to this job by itself once the pause ends." % p.until)
        else:
            text = "The pause is over. In Auto mode jobwatch applies to this job by itself at its next pass."
        return el("div", el("p", text, class_="need__text"), class_="need__form")
    if p.state != "on":
        text = "Turn %s on and sign in there yourself. In Auto mode jobwatch then applies to this job by itself." % p.label
        act = post_form(ctx, _sessions.path(p.key, "accept"), "Sign in and let jobwatch apply", next_url, kind="primary")
    elif p.signing_in:
        text = ("Sign in in the %s window that is open, then press I'm signed in. In Auto mode jobwatch then applies to this "
                "job by itself." % p.label)
        act = post_form(ctx, _sessions.path(p.key, "signed-in"), "I'm signed in", next_url, kind="primary")
    else:
        text = "Sign in to %s again. In Auto mode jobwatch then applies to this job by itself." % p.label
        act = post_form(ctx, _sessions.path(p.key, "signin"), "Sign in", next_url, kind="primary")
    return el("div", el("p", text, class_="need__text"), el("div", act, class_="need__submit"), class_="need__form")


def _form(ctx: Ctx, it: NeedItem, cat: str, next_url: str = "/needs-you") -> Markup:
    if it.park is not None and not it.clicked:
        return _parked(ctx, it, it.park, next_url)
    if it.error:
        return notice(tpl("Could not read the form right now: {err}. Open the posting and apply by hand, or try again.",
                          err=it.error), "warn")
    save = None
    if it.questions:
        body: List[Markup] = [_question(it, q) for q in it.questions]
        label = "Save answers and send to the extension" if it.resend else "Save answers and apply now"
        save = button("Save answers", type_="submit", name=SAVE_ONLY, value="1")
    elif cat in ("captcha", "code") and not it.can_apply:
        return el("div", el("p", tpl(NO_REOPEN, job=el("a", "the job's page", href="/job/%d" % it.job_id)), class_="need__text"),
                  class_="need__form")
    elif cat in ("captcha", "code"):
        body = [el("p", "This step needs you in the browser window. Press the button to reopen it, finish the step there, "
                        "then click Submit.", class_="need__text")]
        label = "Reopen and apply"
    elif it.note == OPENED_NOTE:
        body = [el("p", "jobwatch saw no confirmation, so it never opens this job again by itself. Press Reopen to open it in "
                        "the window again.", class_="need__text")]
        label = "Reopen"
    else:
        body = [el("p", "All questions are answered now.", class_="need__text")]
        label = "Send to the extension again" if it.resend else "Apply now"
    if it.clicked:
        body.insert(0, _again.warning())
        label, save = ("Save answers" if it.questions else "Apply again"), None
    return el("form", csrf(ctx), hidden("n", len(it.questions)), body,
              el("div", _again.tick(it.job_id, "need") if it.clicked else None, button(label, kind="primary", type_="submit"),
                 save, class_="need__submit"),
              method="post", action="/needs-you/%d" % it.job_id, class_="need__form", data_enhance=True)


def _item(ctx: Ctx, it: NeedItem, cat: str, next_url: str = "/needs-you") -> Markup:
    where = " · ".join(x for x in (it.company, it.location) if x)
    head = el("div", el("div", el("h3", el("a", it.title or "Untitled job", href="/job/%d" % it.job_id), class_="need__title"),
                        el("p", where, class_="need__meta") if where else None, class_="need__id"),
              tier_stamp(it.tier, it.score), class_="need__head")
    opened = it.note == OPENED_NOTE
    assist = (post_form(ctx, "/job/%d/apply" % it.job_id, "Open the form", next_url=next_url)
              if it.can_apply and cat not in ("captcha", "code") and not it.clicked and not opened else None)
    applied = post_form(ctx, "/job/%d/applied" % it.job_id, "Mark applied", next_url=next_url) if opened else None
    review = (link_button(RESUME_HREF, "Review suggestions", "primary", "sm", icon_name="check")
              if asks_resume_ok(it.note, it.reason) else None)
    tools = el("div", review, external_link(it.url, "Open posting"), assist, applied,
               send_control(ctx, it.job_id, it.ext, next_url),
               reject_menu(ctx, it.job_id, it.title, it.company, next_url),
               class_="actions need__tools")
    return el("article", head, _why(it), _form(ctx, it, cat, next_url), tools, class_="need", id="need-%d" % it.job_id,
              aria_label="%s at %s" % (it.title, it.company) if it.company else it.title)


def _groups(items: Sequence[NeedItem]) -> Dict[str, List[NeedItem]]:
    groups: Dict[str, List[NeedItem]] = {}
    for it in items:
        groups.setdefault(needs_category(it.note, it.reason), []).append(it)
    return groups


def _lede(n: int) -> Markup:
    """n = every job waiting for you, over all pages."""
    if n == 1:
        return tpl("{n} application is waiting for you. jobwatch never guesses and never submits with a required question "
                   "unanswered.", n=fig(n, signal=True))
    return tpl("{n} applications are waiting for you. jobwatch never guesses and never submits with a required question "
               "unanswered.", n=fig(n, signal=True))


def queues(ctx: Ctx, q: Queues) -> Markup:
    auto = tpl("{w} waiting, {r} running, {n} of {c}", w=fig(q.auto_waiting), r=fig(q.auto_running),
               n=fig(q.auto_waiting + q.auto_running), c=str(q.auto_cap))
    needs = tpl("{n} of {c}", n=fig(q.needs, q.needs > 0), c=str(q.needs_cap))
    items = [Tally("Auto queue", auto)]
    if q.lane_waiting or q.lane_running:
        items.append(Tally("Signed-in sites", tpl("{w} waiting, {r} running", w=fig(q.lane_waiting), r=fig(q.lane_running))))
    items.append(Tally("Needs you", needs, signal=q.needs > 0))
    if q.stalled:
        items.append(Tally("Stalled", fig(q.stalled), "/applications?status=STALLED"))
    line = tally(items, "Apply queues", id="needs-queues")
    nxt = (post_form(ctx, "/needs-you/next", "Next", size="md", kind="primary", icon_name="chevron-right",
                     palette="Open the next job that needs you")
           if q.needs and q.next_job_id is not None else None)
    hint = (el("p", "Next opens the best-fitting waiting job in a visible browser window, one at a time. Nothing starts until you "
                    "press it.", class_="note") if nxt else None)
    return el("div", line, el("div", nxt, hint, class_="needs__next") if nxt else None, class_="needs__queues")


ASKED_LEDE = ("Answer any of these and press Save answers under any question: everything you typed on this page is saved, every "
              "job whose questions are all answered then goes back to applying, and the jobs that still miss something keep "
              "what you answered for them. Remembered answers go to your saved answers (Profile, Remembered answers) and are "
              "used on every job that asks the same; questions about work authorisation, sponsorship, pay, demographics or "
              "the law only for the same wording. Untick remember to keep an answer for the jobs listed only. A consent or "
              "declaration is never remembered.")


def _asked_jobs(g: AskedGroup) -> Markup:
    names = list(dict.fromkeys(j.company or j.title or "a job" for j in g.jobs))
    shown = ", ".join(names[:4]) + (" and %d more" % (len(names) - 4) if len(names) > 4 else "")
    return el("p", tpl("Blocks {n}: {who}", n=el("strong", "%d job%s" % (len(g.jobs), "" if len(g.jobs) == 1 else "s")), who=shown),
              class_="need__meta")


def _asked_item(g: AskedGroup) -> Markup:
    hint = ("Consent or declaration: used for the jobs listed here only, never remembered." if g.consent else
            "Remembered for this exact wording, for every job that asks it; untick remember to keep it for these jobs only."
            if g.sensitive else "")
    remember = (None if g.consent else
                check("rem_" + g.key, "remember this answer for later jobs", checked=True, id="asked-rem-" + g.key))
    skips = [check("skip_" + g.key, "skip this job: %s" % " · ".join(x for x in (j.title, j.company) if x), value=str(j.job_id),
                   id="asked-skip-%s-%d" % (g.key, j.job_id)) for j in g.jobs]
    return el("div", hidden("g", g.key), _answer_field("a_" + g.key, "asked-" + g.key, g.label, g.kind, g.options, hint),
              _asked_jobs(g), el("div", remember, skips, class_="need__opts"),
              el("div", button("Save answers", type_="submit", size="sm"), class_="need__submit"),
              class_="need__q", id="asked-q-" + g.key)


def _plural(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def asked_section(ctx: Ctx, vm: NeedsVM) -> Optional[Markup]:
    """The questions blocking jobs in Needs you, one answer each, a page of them at a time (POST /needs-you/questions: g,
    a_<key>, rem_<key>, skip_<key>, next = this page). The heading and count are over every page. `vm.asked_flash`: the
    flash of the save that led here, shown at the top of the section."""
    if not vm.asked:
        return None
    jobs = vm.asked_jobs or len({j.job_id for g in vm.asked for j in g.jobs})
    total = vm.asked_total or len(vm.asked)
    form = el("form", csrf(ctx), hidden("next", needs_url(vm.category, vm.page, vm.asked_page)),
              [_asked_item(g) for g in vm.asked],
              el("div", button("Save answers and apply again", kind="primary", type_="submit"), class_="need__submit"),
              method="post", action="/needs-you/questions", class_="need__form")
    pager = _pages(vm.asked_page, vm.asked_pages, lambda p: needs_url(vm.category, vm.page, p) + "#" + ASKED_ID,
                   "Question pages")
    saved = flash(vm.asked_flash, ctx.flash_kind) if vm.asked_flash else None
    return section("Questions blocking %s" % _plural(jobs, "job"), saved, form, pager, id=ASKED_ID, lede=ASKED_LEDE,
                   actions=[el("span", _plural(total, "question"), class_="needs__count")])


def _learned_row(ctx: Ctx, c: Learned) -> Markup:
    src = " · ".join(x for x in (("from %s" % c.company) if c.company else "", c.learned) if x)
    choices = el("p", "Choices: " + ", ".join(c.options), class_="note") if c.options else None
    return el("li", el("div", el("strong", c.label), el("p", tpl("You answered: {a}", a=el("em", c.answer)), class_="need__text"),
                       choices, el("p", src, class_="need__meta") if src else None, class_="need__id"),
              el("div", post_form(ctx, "/needs-you/learned/%d/approve" % c.index, "Use this answer", kind="primary"),
                 post_form(ctx, "/needs-you/learned/%d/discard" % c.index, "Discard", kind="ghost"), class_="actions need__tools"),
              class_="need__learned")


def learned_section(ctx: Ctx, learned: Sequence[Learned]) -> Optional[Markup]:
    if not learned:
        return None
    return section("Learned from your answers",
                   el("ul", [_learned_row(ctx, c) for c in learned], class_="needs__list"), id="needs-learned",
                   lede="The browser helper saw you type these answers, and they would change an answer jobwatch already "
                        "remembers. Nothing changes until you approve it. Questions about "
                        "demographics, work authorisation, pay, consent or the employer are never learned.")


def reason_text(code: str) -> str:
    if code.startswith("missing_required:"):
        what = code.split(":", 1)[1].strip()
        return "Required question jobwatch did not recognise" if what == UNKNOWN_QUESTION else "Required question: " + what
    return REASON_TEXT.get(code, code)


def _pct(v: Optional[int]) -> str:
    return "none yet" if v is None else "%d%%" % v


def why_section(why: Why) -> Markup:
    lede = ("What kept applications from finishing without you in the last %d days, most common first. Fix the top reasons "
            "to raise the share jobwatch completes on its own." % reason_codes.WINDOW_DAYS)
    if not why.attempts:
        return section("Why forms need you", empty("No applications tried in the last %d days." % reason_codes.WINDOW_DAYS,
                                                   "Once jobwatch has tried some, the reasons they needed you are counted here."),
                       id="needs-why", lede=lede)
    summary = tally([Tally("Tried", str(why.attempts)), Tally("Finished without you", str(why.completed)),
                     Tally("Required fields answered", _pct(why.required_pct)), Tally("All fields answered", _pct(why.fill_pct))],
                    "Application attempts in the last %d days" % reason_codes.WINDOW_DAYS)
    parts: List[object] = [summary]
    if why.reasons:
        parts.append(ledger([Column("Reason"), Column("Applications", numeric=True)],
                            [(reason_text(code), str(n)) for code, n in why.reasons], "Top reasons", caption_visible=True))
        parts.append(ledger([Column("Site"), Column("Tried", numeric=True), Column("Finished without you", numeric=True),
                             Column("Most common reason")],
                            [(vendor, str(n), str(ok), reason_text(top) if top else "None") for vendor, n, ok, top in why.vendors],
                            "By site", caption_visible=True))
    else:
        parts.append(el("p", "Every application in the last %d days finished without you." % reason_codes.WINDOW_DAYS, class_="note"))
    if why.questions:
        parts.append(ledger([Column("Question jobwatch did not recognise"), Column("Times", numeric=True)],
                            [(q, str(n)) for q, n in why.questions], "Questions to turn into saved rules", caption_visible=True))
        parts.append(el("p", "Answer one of these when it comes up on a job and tick remember: it will not ask again.", class_="note"))
    return section("Why forms need you", el("div", parts, class_="needs__why"), id="needs-why", lede=lede)


def needs_url(category: str = "", page: int = 1, qpage: int = 1) -> str:
    """qpage: the page of "Questions blocking N jobs"."""
    q = {k: v for k, v in (("category", category), ("page", page if page > 1 else ""),
                           ("qpage", qpage if qpage > 1 else "")) if v}
    return "/needs-you?" + urlencode(q) if q else "/needs-you"


def _filters(vm: NeedsVM) -> Optional[Markup]:
    """Category filter chips (counts over all pages). Hidden when everything waiting is of one category."""
    if len(vm.categories) < 2 and not vm.category:
        return None
    titles = {key: title for key, title, _b in NEEDS_CATEGORIES}
    items = [ChipLink(needs_url(), "All", current=not vm.category, count=vm.all_total)]
    items += [ChipLink(needs_url(key), titles.get(key, key), current=key == vm.category, count=n) for key, n in vm.categories]
    return chip_bar(items, "Show one category")


def _pages(page: int, pages: int, url: Any, label: str = "Pages") -> Optional[Markup]:
    """Previous / "page N of M" / Next; url(n) is page n's address."""
    if pages <= 1:
        return None
    prev = link_button(url(page - 1), "Previous page", "ghost", "sm") if page > 1 else None
    nxt = link_button(url(page + 1), "Next page", size="sm", icon_name="chevron-right") if page < pages else None
    return el("nav", prev, el("span", "page %d of %d" % (page, pages), class_="pager__where"), nxt, class_="pager",
              aria_label=label)


def _pager(vm: NeedsVM) -> Optional[Markup]:
    return _pages(vm.page, vm.pages, lambda p: needs_url(vm.category, p, vm.asked_page))


def _alert_row(ctx: Ctx, a: AlertJob, next_url: str) -> Markup:
    where = " · ".join(x for x in (a.company, a.location) if x)
    head = el("div", el("div", el("h3", el("a", a.title or "Untitled job", href="/job/%d" % a.job_id), class_="need__title"),
                        el("p", where, class_="need__meta") if where else None, class_="need__id"),
              tier_stamp(a.tier, a.score), class_="need__head")
    tools = el("div", external_link(a.link, "Open and apply", kind="primary"),
               post_form(ctx, "/job/%d/applied" % a.job_id, "I applied", next_url=next_url),
               reject_menu(ctx, a.job_id, a.title, a.company, next_url),
               class_="actions need__tools")
    return el("article", head, el("p", a.reason, class_="need__reason") if a.reason else None, tools, class_="need",
              id="alert-%d" % a.job_id, aria_label="%s at %s" % (a.title, a.company) if a.company else a.title)


def alerts_section(ctx: Ctx, vm: NeedsVM) -> Optional[Markup]:
    """Strong jobs on sites jobwatch cannot fill. Nothing is queued or written for them and they are not counted above."""
    if not vm.alerts:
        return None
    lede = ("Strong fits on sites jobwatch cannot fill: open the posting and apply there yourself. They are not part of the "
            "queues above. Mark one not interested, or press I applied after you did, and it leaves this list.")
    return section("Apply yourself", el("div", [_alert_row(ctx, a, vm.next_url) for a in vm.alerts], class_="needs__list"),
                   id="needs-apply-yourself", lede=lede, actions=[el("span", "%d to apply" % len(vm.alerts), class_="needs__count")])


def sites_summary(rows: Sequence[Any]) -> str:
    """One sentence from the Where jobwatch applies rows (sites.site_levels): how many sites apply by themselves, apply in your
    signed-in session, fill and hand off, are alert only and ask you to sign in (a signed-in row names several sites)."""
    c: Dict[str, int] = {}
    for r in rows:
        c[r.level] = c.get(r.level, 0) + (max(1, len(r.sources)) if r.level in (site_table.SIGNED_IN, site_table.ASKS) else 1)
    parts = [(c.get(site_table.APPLIES, 0), "site applies by itself", "sites apply by themselves", True),
             (c.get(site_table.SIGNED_IN, 0), "applies in your signed-in session", "apply in your signed-in session", False),
             (c.get(site_table.FILLS, 0), "fills the form and hands off", "fill the form and hand off", True),
             (c.get(site_table.ALERT, 0), "is alert only", "are alert only", True),
             (c.get(site_table.ASKS, 0), "asks you to sign in", "ask you to sign in", False)]
    words = ["%d %s" % (n, one if n == 1 else many) for n, one, many, always in parts if n or always]
    return ", ".join(words[:-1]) + " and " + words[-1] + "."


def sites_line(vm: NeedsVM) -> Optional[Markup]:
    if not vm.sites_summary:
        return None
    return el("p", vm.sites_summary, " ", el("a", "See the full list of sites", href="/settings#sites"), class_="note needs__sites")


def status_card(vm: NeedsVM) -> Optional[Markup]:
    return _status.card(_status.RunStatus(vm.status_code, vm.status_line, vm.ext_health), "/needs-you", "needs-status")


CHECKS_ID = "needs-checks"
CHECKS_ACTION = "/needs-you/checks/"     # + start | skip | stop
CHECKS_LEDE = ("Opens every job that waits for you, one after another, in jobwatch's window with every known answer filled: a "
               "CAPTCHA, an emailed or SMS code, a box only you may tick, a question only you can answer. You do that step and "
               "press Submit on the site; jobwatch records it and opens the next job. It never solves a check and never presses "
               "anything for you.")
CHECKS_HOW = ("Solve the check, fill anything left empty, tick a box only if you accept it, then press Submit on the site. Skip "
              "closes this form without sending it and opens the next; if you already pressed Submit there, wait for jobwatch to "
              "notice instead.")
TALLY_TEXT = (("submitted", "sent"), ("unconfirmed", "sent without a confirmation page"), ("left", "still need you"),
              ("opened", "closed without a confirmation"), ("skipped", "skipped"), ("other", "ended another way (see each job)"),
              ("not_opened", "could not be opened"))


def _tally(tally: Sequence[Tuple[str, int]]) -> str:
    got = dict(tally)
    return ", ".join("%d %s" % (got[k], words) for k, words in TALLY_TEXT if got.get(k))


def _checks_start(ctx: Ctx, c: Checks, next_url: str) -> Markup:
    label = "Clear checks (%d)" % c.ready if c.ready else "Clear checks"
    again = (el("div", el("p", "%s already had a Submit click: they open only if you tick %s." %
                          (_plural(c.clicked, "job"), _again.LABEL), class_="again__warn"),
                check(_again.FIELD, _again.LABEL, id="checks-again"), class_="again__row") if c.clicked else None)
    return el("form", csrf(ctx), hidden("next", next_url), again,
              button(label, kind="primary", type_="submit", icon_name="chevron-right"),
              method="post", action=CHECKS_ACTION + "start", class_="needs__checks-start")


def checks_section(ctx: Ctx, c: Optional[Checks], next_url: str = "/needs-you") -> Optional[Markup]:
    """The Clear checks panel: Start (POST /needs-you/checks/start, apply_again, next) while no sitting is on; the open job,
    how many are left, Skip and Stop (POST .../skip, .../stop) while one is."""
    if c is None:
        return None
    done = _tally(c.tally)
    last = el("p", c.last, class_="note") if c.last else None
    if c.on and c.current is not None:
        job = el("a", c.current.title or "Untitled job", href="/job/%d" % c.current.job_id)
        where = tpl("Open now in jobwatch's window: {job}{at}.", job=job,
                    at=" at " + c.current.company if c.current.company else "")
        if c.stopped:
            text = el("p", "Stopped: nothing more opens. ", where, " It stays open until you finish it or close it.",
                      class_="need__text")
            return section("Clear checks", text, last, id=CHECKS_ID)
        left = el("p", "%s after this one." % ("1 job" if c.ready == 1 else "%d jobs" % c.ready) if c.ready else
                  "This is the last one.", class_="need__meta")
        tools = el("div", post_form(ctx, CHECKS_ACTION + "skip", "Skip", next_url, kind="secondary", size="md"),
                   post_form(ctx, CHECKS_ACTION + "stop", "Stop", next_url, kind="ghost", size="md"), class_="actions")
        return section("Clear checks", el("p", where, class_="need__text"), left, el("p", CHECKS_HOW, class_="note"), tools,
                       last, el("p", "So far: %s." % done, class_="note") if done else None, id=CHECKS_ID)
    asked = (el("p", "%s on LinkedIn or a signed-in site %s for an answer only you can give: answer %s below first, its "
                     "own window stops at such a question." % ("1 job" if c.asked == 1 else "%d jobs" % c.asked,
                                                               "waits" if c.asked == 1 else "wait",
                                                               "it" if c.asked == 1 else "them"),
                class_="note") if c.asked else None)
    summary = el("p", "Last Clear checks: %s." % done, class_="need__text") if done else None
    opened = (el("p", "%s opened for you and closed without a confirmation: on %s card press Mark applied if you sent it, "
                      "otherwise Reopen. Clear checks never opens %s again by itself." %
                 ("1 job was" if c.opened == 1 else "%d jobs were" % c.opened, "its" if c.opened == 1 else "each",
                  "it" if c.opened == 1 else "them"), class_="note") if c.opened else None)
    if not c.ready and not c.clicked:
        body = el("p", "No job is waiting for you in Clear checks right now.", class_="note")
        return section("Clear checks", summary, body, asked, opened, id=CHECKS_ID, lede=CHECKS_LEDE)
    return section("Clear checks", summary, _checks_start(ctx, c, next_url), asked, opened, id=CHECKS_ID, lede=CHECKS_LEDE)


def ai_line(vm: NeedsVM) -> Optional[Markup]:
    """The jobs the AI model is still answering, one collapsed line: they do not need you."""
    if not vm.ai_total:
        return None
    head = ("1 job is being answered by your AI model" if vm.ai_total == 1 else
            "%d jobs are being answered by your AI model" % vm.ai_total)
    items = [el("li", el("a", j.title or "Untitled job", href="/job/%d" % j.job_id),
                el("span", j.company, class_="need__meta") if j.company else None) for j in vm.ai_jobs]
    more = vm.ai_total - len(vm.ai_jobs)
    return el("details", el("summary", head, class_="needs__ai-summary"),
              el("p", "They wait only for questions your AI model may still answer from your profile and resume, so they are "
                      "not listed as needing you. Once answered they go out by themselves; a question it cannot answer brings "
                      "the job back here.", class_="note"),
              el("ul", items, class_="needs__ai-list"), el("p", "and %d more" % more, class_="note") if more > 0 else None,
              class_="needs__ai")


def render(ctx: Ctx, vm: NeedsVM) -> Markup:
    mode = vm.mode if vm.mode in MODE_HINTS else "off"
    moved = bool(vm.asked and vm.asked_flash and ctx.flash == vm.asked_flash)
    vm = replace(vm, asked_flash=vm.asked_flash if moved else "")
    asked = asked_section(ctx, vm)
    ctx = replace(ctx, flash="", flash_undo=None) if moved else ctx
    learned = learned_section(ctx, vm.learned)
    yourself = alerts_section(ctx, vm)
    checks = checks_section(ctx, vm.checks, vm.next_url)
    if not vm.items:
        body = join([page_head("Needs you", eyebrow="Queue"), _ai.out_banner(vm.ai_out), checks, status_card(vm),
                     _sessions.card(ctx, vm.sessions, vm.next_url), sites_line(vm), queues(ctx, vm.queues), ai_line(vm),
                     asked, learned,
                     empty("Nothing needs you.", "jobwatch will tell you when something does.", link_button("/jobs", "Browse jobs")), yourself, why_section(vm.why),
                     el("p", MODE_HINTS[mode], class_="note needs__mode")])
        return shell.document(ctx, "Needs you", body, active="/needs-you", heading=False)
    groups = _groups(vm.items)
    totals = dict(vm.categories)
    shown = [(key, title, blurb) for key, title, blurb in NEEDS_CATEGORIES if key in groups]
    parts: List[object] = [page_head("Needs you", eyebrow="Queue", lede=_lede(vm.all_total or len(vm.items))),
                           _ai.out_banner(vm.ai_out), checks,
                           status_card(vm), _sessions.card(ctx, vm.sessions, vm.next_url), sites_line(vm),
                           queues(ctx, vm.queues), ai_line(vm),
                           asked, learned,
                           notice(el("span", PARALLEL_NOTE), "info") if mode == "auto" else None, _filters(vm)]
    for key, title, blurb in shown:
        rows = groups[key]
        count = el("span", "%d waiting" % totals.get(key, len(rows)), class_="needs__count")
        parts.append(section(title, el("div", [_item(ctx, it, key, vm.next_url) for it in rows], class_="needs__list"),
                             id="needs-" + key, lede=blurb, actions=[count]))
    parts += [_pager(vm), yourself, why_section(vm.why), el("p", MODE_HINTS[mode], class_="note needs__mode")]
    return shell.document(ctx, "Needs you", join(parts), active="/needs-you", heading=False)
