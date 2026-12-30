"""Resume suggestions in the UI: answers jobwatch read from the resume but will not use until the user says so (Settings).

Only the engine's short preview of each value and an evidence snippet of at most 80 characters are shown, never the resume
text or a full value. Every box starts unticked. Form: POST /settings/resume/accept with one `keys` value per ticked item;
POST /settings/resume/auto (field resume_auto) turns "Use answers from my resume without asking me" on or off.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import button, check, csrf, empty, form_actions, hidden, link_button, notice, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

ANCHOR = "resume-suggestions"
HREF = "/settings#" + ANCHOR
RESUME_PATH_HREF = "/profile#resume_path"
HIGH = 0.85                       # the engine's own fill threshold, so "High" means what it uses without asking
LOW = 0.5                         # under this the resume barely supports the value (a place found only in a job entry)
AUTO_NOTE = ("Answers from your resume need your OK first: none is used until you accept it here, unless \"Use answers from "
             "my resume without asking me\" is on; then high-confidence ones fill required questions without asking.")
NEVER_NOTE = ("Questions about work authorisation, visas, demographics and essays are never answered from your resume, with or "
              "without your OK.")
AUTO_ACTION = "/settings/resume/auto"
AUTO_LABEL = "Use answers from my resume without asking me"
AUTO_HINT = ("Off: answers from your resume are suggestions you confirm below. On: high-confidence ones fill required "
             "questions without asking, and a resume can be misread (for example a skill you only want to learn).")


@dataclass(frozen=True)
class Suggestion:
    key: str
    label: str
    preview: str = ""
    confidence: float = 0.0
    evidence: str = ""
    needs_confirmation: bool = True


@dataclass(frozen=True)
class ResumeVM:
    available: bool = False       # the engine offers resume suggestions in this install
    has_resume: bool = False
    items: Tuple[Suggestion, ...] = ()
    auto: bool = False            # answers["resume_auto"]: resume answers fill required questions without asking


def confidence_word(c: float) -> str:
    return "High" if c >= HIGH else "Medium" if c >= LOW else "Low"


def _item(s: Suggestion, i: int, prefix: str) -> Markup:
    word = confidence_word(s.confidence)
    tone = {"High": "ok", "Medium": "stretch"}.get(word, "signal")
    conf = el("span", el("span", "Confidence ", class_="visually-hidden"), stamp(word, tone),
              " ", el("span", "%.2f" % s.confidence, class_="sugg__num"), class_="sugg__conf")
    body = el("span", el("span", s.label or s.key, class_="sugg__label"),
              el("span", s.preview, class_="sugg__value") if s.preview else None,
              el("span", tpl("From your resume: “{e}”", e=s.evidence), class_="sugg__evidence") if s.evidence else None,
              class_="sugg__body")
    box = el("input", type="checkbox", name="keys", value=s.key, id="%s-%d" % (prefix, i), class_="sugg__box")
    return el("li", el("label", box, body, conf, class_="sugg__pick"), class_="sugg")


def _list(ctx: Ctx, vm: ResumeVM, sid: str) -> Markup:
    rows = [_item(s, i, sid + "-key") for i, s in enumerate(vm.items)]
    return el("form", csrf(ctx),
              el("ul", rows, class_="sugg-list", aria_label="Suggestions waiting for your OK"),
              form_actions(button("Accept selected", "primary", type_="submit", icon_name="check"),
                           el("span", "Unticked suggestions stay here until you accept them.", class_="note")),
              method="post", action="/settings/resume/accept", class_="form settings__form")


def _auto_form(ctx: Ctx, vm: ResumeVM) -> Markup:
    return el("form", csrf(ctx), hidden("resume_auto_form", "1"),
              check("resume_auto", AUTO_LABEL, checked=vm.auto, hint=AUTO_HINT),
              form_actions(button("Save", "secondary", type_="submit")),
              method="post", action=AUTO_ACTION, class_="form settings__form")


def settings_section(ctx: Ctx, vm: ResumeVM, id: str = ANCHOR, level: int = 2, title: str = "Resume suggestions") -> Markup:
    if not vm.available:
        return section(title, notice(Markup("Resume suggestions are not available in this install."), "info"),
                       id=id, level=level)
    if not vm.has_resume:
        body = empty("No resume to read yet.",
                     "Set the full path to your resume under Profile, Answers. jobwatch reads it on this computer only.",
                     link_button(RESUME_PATH_HREF, "Set your resume path", "primary", icon_name="profile"))
        return section(title, body, id=id, level=level)
    if not vm.items:
        body = join([empty("Nothing to confirm.", "When jobwatch reads an answer from your resume, it waits here for your OK."),
                     el("p", AUTO_NOTE, class_="note"), _auto_form(ctx, vm)])
        return section(title, body, id=id, level=level)
    return section(title, _list(ctx, vm, id), el("p", NEVER_NOTE, class_="note"), _auto_form(ctx, vm), id=id, level=level,
                   lede=AUTO_NOTE)
