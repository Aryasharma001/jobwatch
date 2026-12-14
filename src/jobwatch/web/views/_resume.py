"""Resume suggestions in the UI: answers jobwatch read from the resume but will not use until the user says so (Settings).

Only the engine's short preview of each value and an evidence snippet of at most 80 characters are shown, never the resume
text or a full value. Every box starts unticked. Form: POST /settings/resume/accept with one `keys` value per ticked item.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import button, csrf, empty, form_actions, link_button, notice, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

ANCHOR = "resume-suggestions"
HREF = "/settings#" + ANCHOR
RESUME_PATH_HREF = "/profile#resume_path"
HIGH = 0.85                       # the engine's own fill threshold, so "High" means what it uses without asking
LOW = 0.5                         # under this the resume barely supports the value (a place found only in a job entry)
AUTO_NOTE = ("High-confidence answers from your resume are used automatically for required questions; the ones below need "
             "your OK first.")
NEVER_NOTE = "Questions about work authorisation, visas, demographics and essays are never answered from your resume."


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
        body = join([empty("Nothing to confirm.", "When jobwatch reads an answer from your resume that it is not sure of, it "
                                                  "waits here for your OK."),
                     el("p", AUTO_NOTE, class_="note")])
        return section(title, body, id=id, level=level)
    return section(title, _list(ctx, vm, id), el("p", NEVER_NOTE, class_="note"), id=id, level=level,
                   lede=AUTO_NOTE)
