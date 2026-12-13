"""Needs you: the queue of applications waiting for the human, grouped by category, with inline answer forms.

Pure functions: a NeedsVM in, Markup out. Hooks used: form[data-enhance] (answers update in place), [data-needs-count] comes
from the shell. Field names are the legacy ones: n, label_i, kind_i, q_i, remember_i, skip_i (POST /needs-you/<id>).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..ui import shell
from ..ui.components import (ChipLink, button, check, chip_bar, csrf, empty, external_link, field, fig, hidden,
                             notice, page_head, post_form, section, tier_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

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
_MISSING = re.compile(r"^\s*missing:\s*(.*?)\s*(?:\[([^\]]*)\])?\s*$", re.I | re.S)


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


@dataclass(frozen=True)
class NeedsVM:
    items: Tuple[NeedItem, ...] = ()
    mode: str = "off"           # off | review | auto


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


def _why(it: NeedItem) -> Markup:
    """The runner's note: a `missing: <what> [<kinds>]` note is split into what and why, anything else is shown as is."""
    m = _MISSING.match(it.note or "") if (it.note or "").lower().lstrip().startswith("missing:") else None
    if m:
        what, kinds = m.group(1), m.group(2) or ""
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


def _item(ctx: Ctx, it: NeedItem, cat: str) -> Markup:
    where = " · ".join(x for x in (it.company, it.location) if x)
    head = el("div", el("div", el("h3", el("a", it.title or "Untitled job", href="/job/%d" % it.job_id), class_="need__title"),
                        el("p", where, class_="need__meta") if where else None, class_="need__id"),
              tier_stamp(it.tier, it.score), class_="need__head")
    assist = (post_form(ctx, "/job/%d/apply" % it.job_id, "Open the form", next_url="/needs-you")
              if it.can_apply and cat not in ("captcha", "code") else None)
    tools = el("div", external_link(it.url, "Open posting"), assist,
               post_form(ctx, "/job/%d/dismissed" % it.job_id, "Dismiss this job", next_url="/needs-you", kind="ghost"),
               class_="actions need__tools")
    return el("article", head, _why(it), _form(ctx, it, cat), tools, class_="need", id="need-%d" % it.job_id,
              aria_label="%s at %s" % (it.title, it.company) if it.company else it.title)


def _groups(items: Sequence[NeedItem]) -> Dict[str, List[NeedItem]]:
    groups: Dict[str, List[NeedItem]] = {}
    for it in items:
        groups.setdefault(needs_category(it.note, it.reason), []).append(it)
    return groups


def _lede(n: int) -> Markup:
    if n == 1:
        return tpl("{n} application is waiting for you. jobwatch never guesses and never submits with a required question "
                   "unanswered.", n=fig(n, signal=True))
    return tpl("{n} applications are waiting for you. jobwatch never guesses and never submits with a required question "
               "unanswered.", n=fig(n, signal=True))


def render(ctx: Ctx, vm: NeedsVM) -> Markup:
    mode = vm.mode if vm.mode in MODE_HINTS else "off"
    if not vm.items:
        body = join([page_head("Needs you", eyebrow="Queue"),
                     empty("Nothing needs you.", "jobwatch will tell you when something does."),
                     el("p", MODE_HINTS[mode], class_="note needs__mode")])
        return shell.document(ctx, "Needs you", body, active="/needs-you", heading=False)
    groups = _groups(vm.items)
    shown = [(key, title, blurb) for key, title, blurb in NEEDS_CATEGORIES if key in groups]
    jump = (chip_bar([ChipLink("#needs-" + key, title, count=len(groups[key])) for key, title, _b in shown],
                     "Jump to a category") if len(shown) > 1 else None)
    parts: List[object] = [page_head("Needs you", eyebrow="Queue", lede=_lede(len(vm.items))),
                           notice(el("span", PARALLEL_NOTE), "info") if mode == "auto" else None, jump]
    for key, title, blurb in shown:
        rows = groups[key]
        count = el("span", "%d waiting" % len(rows), class_="needs__count")
        parts.append(section(title, el("div", [_item(ctx, it, key) for it in rows], class_="needs__list"),
                             id="needs-" + key, lede=blurb, actions=[count]))
    parts.append(el("p", MODE_HINTS[mode], class_="note needs__mode"))
    return shell.document(ctx, "Needs you", join(parts), active="/needs-you", heading=False)
