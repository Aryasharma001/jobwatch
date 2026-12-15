"""Needs you: the two apply queues and the queue's status line at the top, then the jobs waiting for the human, ten to a page, grouped
by category (in the order the route gives, best fit first; nothing here re-sorts), with inline answer forms and Send to extension. A job
waiting on a resume suggestion links to Settings, Resume suggestions. Below them "Apply yourself": strong jobs on sites jobwatch
cannot fill, each with a link to the posting (they are not counted in the queues).

Pure functions: a NeedsVM in, Markup out. Hooks used: form[data-enhance] (answers update in place), [data-needs-count] comes
from the shell. Field names are the legacy ones: n, label_i, kind_i, q_i, remember_i, skip_i (POST /needs-you/<id>); the Next
button is POST /needs-you/next.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..ui import shell
from urllib.parse import urlencode

from ..ui.components import (ChipLink, Column, Tally, button, check, chip_bar, csrf, empty, external_link, field, fig, hidden,
                             ledger, link_button, notice, page_head, post_form, reject_menu, section, tally, tier_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ._ext import ExtState, health_banner, send_control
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


@dataclass(frozen=True)
class Question:
    index: int
    label: str
    kind: str = "text"
    options: Tuple[str, ...] = ()
    required: bool = True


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
    sites_summary: str = ""     # sites.summary: how many sites apply by themselves, hand off or are alert only


def needs_category(note: object, reason: object = "") -> str:
    """Group key for a NEEDS_HUMAN job from the runner's note and the stored preflight reason."""
    t = "%s %s" % (note or "", reason or "")
    t = t.lower()
    if "captcha" in t or ("human" in t and "verify" in t):
        return "captcha"
    if re.search(r"security code|verification code|emailed code|code step", t):
        return "code"
    if "essay" in t or "free text" in t or "free-text" in t:
        return "essay"
    if "missing:" in t or "question" in t or "unknown" in t or "answer" in t:
        return "question"
    return "other"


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
    reason = el("p", "Why: %s" % it.reason, class_="need__reason") if it.reason and it.reason not in (it.note or "") else None
    return join([line, reason])


def _control(it: NeedItem, q: Question) -> Markup:
    fid = "q-%d-%d" % (it.job_id, q.index)
    name = "q_%d" % q.index
    hint = "Required." if q.required else "Optional."
    if q.kind in ("select", "multiselect") and q.options:
        multi = q.kind == "multiselect"
        pairs = [(o, o) for o in q.options]
        return field(name, q.label, "", kind="select", choices=pairs if multi else [("", "choose...")] + pairs,
                     multiple=multi, id=fid, hint=hint)
    if q.kind in ("bool", "checkbox"):
        return field(name, q.label, "", kind="select", choices=[("", "choose..."), ("yes", "Yes"), ("no", "No")], id=fid, hint=hint)
    if q.kind == "textarea":
        return field(name, q.label, "", kind="textarea", rows=3, id=fid, hint=hint)
    if q.kind == "file":
        return field(name, q.label, "", id=fid, hint=hint, placeholder="full path to the file on this computer")
    return field(name, q.label, "", id=fid, hint=hint)


def _question(it: NeedItem, q: Question) -> Markup:
    i = q.index
    return el("div", _control(it, q), hidden("label_%d" % i, q.label), hidden("kind_%d" % i, q.kind),
              el("div", check("remember_%d" % i, "remember this answer", checked=True, id="remember-%d-%d" % (it.job_id, i)),
                 check("skip_%d" % i, "skip: leave blank (does not apply to me)", id="skip-%d-%d" % (it.job_id, i)),
                 class_="need__opts"),
              class_="need__q")


def _form(ctx: Ctx, it: NeedItem, cat: str) -> Markup:
    if it.error:
        return notice(tpl("Could not read the form right now: {err}. Open the posting and apply by hand, or try again.",
                          err=it.error), "warn")
    if it.questions:
        body: List[Markup] = [_question(it, q) for q in it.questions]
        label = "Save answers and apply now"
    elif cat in ("captcha", "code"):
        body = [el("p", "This step needs you in the browser window. Press the button to reopen it, finish the step there, "
                        "then click Submit.", class_="need__text")]
        label = "Reopen and apply"
    else:
        body = [el("p", "All questions are answered now.", class_="need__text")]
        label = "Apply now"
    return el("form", csrf(ctx), hidden("n", len(it.questions)), body,
              el("div", button(label, kind="primary", type_="submit"), class_="need__submit"),
              method="post", action="/needs-you/%d" % it.job_id, class_="need__form", data_enhance=True)


def _item(ctx: Ctx, it: NeedItem, cat: str, next_url: str = "/needs-you") -> Markup:
    where = " · ".join(x for x in (it.company, it.location) if x)
    head = el("div", el("div", el("h3", el("a", it.title or "Untitled job", href="/job/%d" % it.job_id), class_="need__title"),
                        el("p", where, class_="need__meta") if where else None, class_="need__id"),
              tier_stamp(it.tier, it.score), class_="need__head")
    assist = (post_form(ctx, "/job/%d/apply" % it.job_id, "Open the form", next_url=next_url)
              if it.can_apply and cat not in ("captcha", "code") else None)
    review = (link_button(RESUME_HREF, "Review suggestions", "primary", "sm", icon_name="check")
              if asks_resume_ok(it.note, it.reason) else None)
    tools = el("div", review, external_link(it.url, "Open posting"), assist, send_control(ctx, it.job_id, it.ext, next_url),
               reject_menu(ctx, it.job_id, it.title, it.company, next_url),
               class_="actions need__tools")
    return el("article", head, _why(it), _form(ctx, it, cat), tools, class_="need", id="need-%d" % it.job_id,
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


def queues(ctx: Ctx, q: Queues, status_line: str = "") -> Markup:
    auto = tpl("{w} waiting, {r} running, {n} of {c}", w=fig(q.auto_waiting), r=fig(q.auto_running),
               n=fig(q.auto_waiting + q.auto_running), c=str(q.auto_cap))
    needs = tpl("{n} of {c}", n=fig(q.needs, q.needs > 0), c=str(q.needs_cap))
    items = [Tally("Auto queue", auto), Tally("Needs you", needs, signal=q.needs > 0)]
    if q.stalled:
        items.append(Tally("Stalled", fig(q.stalled), "/applications?status=STALLED"))
    line = tally(items, "Apply queues", id="needs-queues")
    nxt = (post_form(ctx, "/needs-you/next", "Next", size="md", kind="primary", icon_name="chevron-right",
                     palette="Open the next job that needs you")
           if q.needs and q.next_job_id is not None else None)
    hint = (el("p", "Next opens the best-fitting waiting job in a visible browser window, one at a time. Nothing starts until you "
                    "press it.", class_="note") if nxt else None)
    status = el("p", status_line, class_="note needs__status", id="needs-status") if status_line else None
    return el("div", line, status, el("div", nxt, hint, class_="needs__next") if nxt else None, class_="needs__queues")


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
                   lede="The browser helper saw you answer these questions yourself. Nothing is used until you approve it, "
                        "and then only for a question with the same wording and the same choices. Questions about "
                        "demographics, work authorisation, pay, consent or the employer are never learned.")


def reason_text(code: str) -> str:
    if code.startswith("missing_required:"):
        what = code.split(":", 1)[1].strip()
        return "Required question jobwatch did not recognise" if what == UNKNOWN_QUESTION else "Required question: " + what
    return REASON_TEXT.get(code, code)


def _pct(v: Optional[int]) -> str:
    return "none yet" if v is None else "%d%%" % v


def why_section(why: Why) -> Markup:
    lede = ("What kept applications from finishing without you in the last 30 days, most common first. Fix the top reasons "
            "to raise the share jobwatch completes on its own.")
    if not why.attempts:
        return section("Why forms need you", empty("No applications tried in the last 30 days.",
                                                   "Once jobwatch has tried some, the reasons they needed you are counted here."),
                       id="needs-why", lede=lede)
    summary = tally([Tally("Tried", str(why.attempts)), Tally("Finished without you", str(why.completed)),
                     Tally("Required fields answered", _pct(why.required_pct)), Tally("All fields answered", _pct(why.fill_pct))],
                    "Application attempts in the last 30 days")
    parts: List[object] = [summary]
    if why.reasons:
        parts.append(ledger([Column("Reason"), Column("Applications", numeric=True)],
                            [(reason_text(code), str(n)) for code, n in why.reasons], "Top reasons", caption_visible=True))
        parts.append(ledger([Column("Site"), Column("Tried", numeric=True), Column("Finished without you", numeric=True),
                             Column("Most common reason")],
                            [(vendor, str(n), str(ok), reason_text(top) if top else "None") for vendor, n, ok, top in why.vendors],
                            "By site", caption_visible=True))
    else:
        parts.append(el("p", "Every application in the last 30 days finished without you.", class_="note"))
    if why.questions:
        parts.append(ledger([Column("Question jobwatch did not recognise"), Column("Times", numeric=True)],
                            [(q, str(n)) for q, n in why.questions], "Questions to turn into saved rules", caption_visible=True))
        parts.append(el("p", "Answer one of these when it comes up on a job and tick remember: it will not ask again.", class_="note"))
    return section("Why forms need you", el("div", parts, class_="needs__why"), id="needs-why", lede=lede)


def needs_url(category: str = "", page: int = 1) -> str:
    q = {k: v for k, v in (("category", category), ("page", page if page > 1 else "")) if v}
    return "/needs-you?" + urlencode(q) if q else "/needs-you"


def _filters(vm: NeedsVM) -> Optional[Markup]:
    """Category filter chips (counts over all pages). Hidden when everything waiting is of one category."""
    if len(vm.categories) < 2 and not vm.category:
        return None
    titles = {key: title for key, title, _b in NEEDS_CATEGORIES}
    items = [ChipLink(needs_url(), "All", current=not vm.category, count=vm.all_total)]
    items += [ChipLink(needs_url(key), titles.get(key, key), current=key == vm.category, count=n) for key, n in vm.categories]
    return chip_bar(items, "Show one category")


def _pager(vm: NeedsVM) -> Optional[Markup]:
    if vm.pages <= 1:
        return None
    prev = link_button(needs_url(vm.category, vm.page - 1), "Previous page", "ghost", "sm") if vm.page > 1 else None
    nxt = (link_button(needs_url(vm.category, vm.page + 1), "Next page", size="sm", icon_name="chevron-right")
           if vm.page < vm.pages else None)
    return el("nav", prev, el("span", "page %d of %d" % (vm.page, vm.pages), class_="pager__where"), nxt, class_="pager",
              aria_label="Pages")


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


def sites_line(vm: NeedsVM) -> Optional[Markup]:
    if not vm.sites_summary:
        return None
    return el("p", vm.sites_summary, " ", el("a", "See the full list of sites", href="/settings#sites"), class_="note needs__sites")


def render(ctx: Ctx, vm: NeedsVM) -> Markup:
    mode = vm.mode if vm.mode in MODE_HINTS else "off"
    learned = learned_section(ctx, vm.learned)
    yourself = alerts_section(ctx, vm)
    if not vm.items:
        body = join([page_head("Needs you", eyebrow="Queue"), health_banner(vm.ext_health), sites_line(vm), queues(ctx, vm.queues, vm.status_line), learned,
                     empty("Nothing needs you.", "jobwatch will tell you when something does."), yourself, why_section(vm.why),
                     el("p", MODE_HINTS[mode], class_="note needs__mode")])
        return shell.document(ctx, "Needs you", body, active="/needs-you", heading=False)
    groups = _groups(vm.items)
    totals = dict(vm.categories)
    shown = [(key, title, blurb) for key, title, blurb in NEEDS_CATEGORIES if key in groups]
    parts: List[object] = [page_head("Needs you", eyebrow="Queue", lede=_lede(vm.all_total or len(vm.items))),
                           health_banner(vm.ext_health), sites_line(vm), queues(ctx, vm.queues, vm.status_line), learned,
                           notice(el("span", PARALLEL_NOTE), "info") if mode == "auto" else None, _filters(vm)]
    for key, title, blurb in shown:
        rows = groups[key]
        count = el("span", "%d waiting" % totals.get(key, len(rows)), class_="needs__count")
        parts.append(section(title, el("div", [_item(ctx, it, key, vm.next_url) for it in rows], class_="needs__list"),
                             id="needs-" + key, lede=blurb, actions=[count]))
    parts += [_pager(vm), yourself, why_section(vm.why), el("p", MODE_HINTS[mode], class_="note needs__mode")]
    return shell.document(ctx, "Needs you", join(parts), active="/needs-you", heading=False)
