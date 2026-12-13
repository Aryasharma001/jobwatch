"""Profile and answers (/profile): ruled sections with an in-page index; the profile form (POST /profile), the industry tools
(POST /profile/domains) and the remembered answers.

Hooks: nav.index[data-spy] (forms.js marks the section in view), resume path check (input[data-check-path]), domain forms are
form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

from ..ui.components import button, csrf, form_actions, page_head, page_index, section
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from ._profile_fields import (AnswersForm, DomainsForm, ProfileForm, about_fields, answers_fields, applying_fields, domain_mode_form,
                              domain_tools, looking_fields, no_rules)

TITLE = "Profile & answers"
MAX_RULES = 50


@dataclass(frozen=True)
class Rule:
    match: str
    answer: str


@dataclass(frozen=True)
class ProfileVM:
    form: ProfileForm
    answers: AnswersForm
    domains: Optional[DomainsForm] = None
    rules: Tuple[Rule, ...] = ()
    rules_total: int = 0


def _answer_text(v: Any) -> str:
    if v == "__skip__":
        return "(skip)"
    if v is True:
        return "Yes"
    if v is False:
        return "No"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return "" if v is None else str(v)


def rules_from(raw: Sequence[Any]) -> Tuple[Rule, ...]:
    """The learned rules of the answers bank (dicts with match and answer), newest storage order, at most MAX_RULES."""
    out = []
    for r in list(raw or [])[:MAX_RULES]:
        if isinstance(r, dict):
            out.append(Rule(str(r.get("match") or ""), _answer_text(r.get("answer"))))
    return tuple(out)


def _rules(vm: ProfileVM) -> Markup:
    if not vm.rules:
        return section("Remembered answers", no_rules(), id="rules")
    rows = [el("li", el("code", r.match, class_="rules__match"), el("span", "becomes", class_="rules__arrow"),
               el("span", r.answer, class_="rules__answer"), class_="rules__item") for r in vm.rules]
    more = None
    if vm.rules_total > len(vm.rules):
        more = el("p", "Showing the first %d of %d." % (len(vm.rules), vm.rules_total), class_="note")
    return section("Remembered answers (%d)" % vm.rules_total, el("ol", rows, class_="rules"), more, id="rules",
                   lede="Answers you gave once on Needs you. jobwatch matches a form question against the pattern on the left.")


def _background(ctx: Ctx, d: DomainsForm) -> Markup:
    return section("Your background", domain_tools(ctx, d), domain_mode_form(ctx, d), id="background",
                   lede="jobwatch guesses your industries from where you have worked, your title and the jobs you save or apply "
                        "to. It is only used to rank matches; it stays on this computer.")


def render(ctx: Ctx, vm: ProfileVM) -> Markup:
    index = [("about", "About you"), ("looking", "What you look for"), ("applying", "Applying"), ("answers", "Answers")]
    if vm.domains is not None:
        index.append(("background", "Your background"))
    index.append(("rules", "Remembered answers"))
    head = page_head(TITLE, eyebrow="Your profile",
                     lede="What jobwatch looks for, how it applies, and the answers it puts into application forms. "
                          "Everything here stays on this computer.")
    form = el("form", csrf(ctx),
              about_fields(vm.form, id="about"), looking_fields(vm.form, id="looking"), applying_fields(vm.form, id="applying"),
              answers_fields(vm.answers, id="answers"),
              form_actions(button("Save", "primary", type_="submit"),
                           el("span", "Changes to what you look for re-rank every stored job.", class_="note")),
              method="post", action="/profile", class_="form profile-form")
    body = el("div", page_index(index),
              el("div", form, _background(ctx, vm.domains) if vm.domains is not None else None, _rules(vm),
                 class_="indexed__body"),
              class_="indexed")
    return document(ctx, TITLE, join([head, body]), heading=False)
