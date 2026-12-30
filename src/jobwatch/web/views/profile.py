"""Profile and answers (/profile): ruled sections with an in-page index; the profile form (POST /profile), the resume variants
(POST /profile/resume-variants), the industry tools (POST /profile/domains) and the remembered answers.

Hooks: nav.index[data-spy] (forms.js marks the section in view), resume path check (input[data-check-path]), domain forms are
form[data-enhance].
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

from ...apply.answers import MAX_VARIANT_LABEL, MAX_VARIANTS, rule_label
from ...models import FAMILIES
from ..ui.components import (Choice, button, choices, csrf, field, form_actions, hidden, page_head, page_index, path_check,
                             post_form, section, stamp)
from ..ui.components.forms import PATH_STATES
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _once
from ._profile_fields import (FAMILY_LABELS, AnswersForm, DomainsForm, ProfileForm, about_fields, answers_fields,
                              domain_mode_form, domain_tools, facts_fields, looking_fields, no_rules)

TITLE = "Profile"
MAX_RULES = 50


@dataclass(frozen=True)
class Rule:
    match: str
    answer: str
    index: int = -1             # position in the answers file, the POST target of Forget
    label: str = ""             # the question in words ("" for a hand-written pattern)
    source: str = ""            # where it was learned, for answers learned from the user's own typing


@dataclass(frozen=True)
class Place:
    host: str
    query: str
    option: str
    index: int = -1             # position in place_choices, the POST target of Forget


@dataclass(frozen=True)
class Variant:
    label: str
    path: str
    families: Tuple[str, ...] = ()
    keywords: Tuple[str, ...] = ()
    state: str = "empty"        # ok | missing | empty, as the resume path check
    index: int = -1             # position in resume_variants, the POST target of Remove


@dataclass(frozen=True)
class ProfileVM:
    form: ProfileForm
    answers: AnswersForm
    domains: Optional[DomainsForm] = None
    rules: Tuple[Rule, ...] = ()
    rules_total: int = 0
    places: Tuple[Place, ...] = ()
    variants: Tuple[Variant, ...] = ()
    once: Optional[_once.OnceVM] = None     # skill years and fixed pay (POST /profile/once); None leaves the section out
    learned: Tuple["Learned", ...] = ()     # answers the extension saw you type, waiting for your OK


@dataclass(frozen=True)
class Learned:
    index: int                  # position in the pending list, the POST target
    label: str
    answer: str
    options: Tuple[str, ...] = ()
    company: str = ""
    learned: str = ""


def learned_from(raw: Sequence[Any]) -> Tuple[Learned, ...]:
    out = []
    for i, c in enumerate(list(raw or [])[:MAX_RULES]):
        if not isinstance(c, dict):
            continue
        a = c.get("answer")
        out.append(Learned(i, str(c.get("label") or c.get("match") or ""), ", ".join(map(str, a)) if isinstance(a, list)
                           else _answer_text(a), tuple(map(str, c.get("options") or ())), str(c.get("company") or ""),
                           str(c.get("learned") or "")))
    return tuple(out)


def _learned(ctx: Ctx, items: Tuple[Learned, ...]) -> Optional[Markup]:
    if not items:
        return None
    rows = []
    for c in items:
        src = " · ".join(x for x in (("from %s" % c.company) if c.company else "", c.learned) if x)
        rows.append(el("li", el("span", c.label, class_="rules__match"), el("span", "becomes", class_="rules__arrow"),
                       el("span", c.answer, el("span", " (%s)" % src, class_="note") if src else None, " ",
                          post_form(ctx, "/answers/learned/%d/approve" % c.index, "Use this answer", kind="primary"), " ",
                          post_form(ctx, "/answers/learned/%d/discard" % c.index, "Discard", kind="ghost"),
                          class_="rules__answer"), class_="rules__item"))
    return section("Learned from your answers (%d)" % len(items), el("ol", rows, class_="rules"), id="learned",
                   lede="The extension saw you type these, and each would change an answer jobwatch already keeps. Nothing "
                        "changes until you approve it. Questions about demographics, work authorisation, pay, consent or the "
                        "employer are never learned.")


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
    for i, r in enumerate(list(raw or [])[:MAX_RULES]):
        if isinstance(r, dict):
            where = " ".join(x for x in ("at " + str(r["company"]) if r.get("company") else "", str(r.get("learned") or "")) if x)
            out.append(Rule(str(r.get("match") or ""), _answer_text(r.get("answer")), i, rule_label(r),
                            ("learned from your typing " + where).strip() if r.get("learned") else ""))
    return tuple(out)


def _rule_row(ctx: Ctx, r: Rule) -> Markup:
    question = el("span", r.label, class_="rules__match") if r.label else el("code", r.match, class_="rules__match")
    forget = (post_form(ctx, "/answers/rules/%d/delete" % r.index, "Forget", "/profile#rules", kind="ghost",
                        fields={"match": r.match}) if r.index >= 0 else None)
    return el("li", question, el("span", "becomes", class_="rules__arrow"),
              el("span", r.answer, el("span", " (%s)" % r.source, class_="note") if r.source else None, " ", forget,
                 class_="rules__answer"), class_="rules__item")


def places_from(raw: Sequence[Any]) -> Tuple[Place, ...]:
    """The remembered location suggestions (answers place_choices: dicts with host, query and option), at most MAX_RULES."""
    return tuple(Place(str(c.get("host") or ""), str(c.get("query") or ""), str(c.get("option") or ""), i)
                 for i, c in enumerate(list(raw or [])[:MAX_RULES]) if isinstance(c, dict))


def _places(ctx: Ctx, places: Tuple[Place, ...]) -> Optional[Markup]:
    if not places:
        return None
    rows = [el("li", el("span", '"%s" on %s' % (p.query, p.host), class_="rules__match"),
               el("span", "becomes", class_="rules__arrow"),
               el("span", p.option, " ", post_form(ctx, "/answers/places/%d/delete" % p.index, "Forget", "/profile#rules",
                                                   kind="ghost", fields={"host": p.host, "query": p.query}),
                  class_="rules__answer"), class_="rules__item") for p in places]
    return section("Location picks (%d)" % len(places), el("ol", rows, class_="rules"), id="places", level=3, quiet=True,
                   lede="The suggestion you picked for your city on a site's location box. Forget one to be asked again.")


def _variant_row(ctx: Ctx, v: Variant) -> Markup:
    used = [FAMILY_LABELS.get(f, f) for f in v.families] + ['"%s" in the title' % k for k in v.keywords]
    remove = post_form(ctx, "/profile/resume-variants", "Remove", "/profile#resume-variants", kind="ghost",
                       fields={"action": "remove", "index": v.index, "label": v.label})
    return el("li", el("span", v.label, class_="rules__match"), el("span", "for", class_="rules__arrow"),
              el("span", ", ".join(used), " ", el("span", "(%s)" % v.path, class_="note"), " ",
                 stamp(*PATH_STATES.get(v.state, PATH_STATES["empty"])), " ", remove,
                 class_="rules__answer"), class_="rules__item")


def _variant_add(ctx: Ctx) -> Markup:
    fams = [Choice(f, FAMILY_LABELS.get(f, f)) for f in FAMILIES]
    return el("form", csrf(ctx), hidden("action", "add"),
              field("variant_label", "Name", "", placeholder="e.g. Backend", maxlength=str(MAX_VARIANT_LABEL), required=True),
              field("variant_path", "Full path to this resume (PDF)", "", placeholder="/Users/you/resume-backend.pdf", wide=True,
                    describedby="variant-path-status", data_check_path=True, autocomplete="off", spellcheck="false"),
              path_check("empty", id="variant-path-status"),
              choices("Use it for these kinds of work", "variant_families", fams, kind="checkbox"),
              field("variant_keywords", "Or when the job title has these words (optional, comma separated)", "",
                    placeholder="e.g. data, machine learning", wide=True, maxlength="400"),
              form_actions(button("Add resume", "primary", type_="submit")),
              method="post", action="/profile/resume-variants", class_="form")


def _variants(ctx: Ctx, vm: ProfileVM) -> Markup:
    rows = el("ol", [_variant_row(ctx, v) for v in vm.variants], class_="rules") if vm.variants else None
    more = (_variant_add(ctx) if len(vm.variants) < MAX_VARIANTS else
            el("p", "You have %d resume variants, the most jobwatch keeps. Remove one to add another." % MAX_VARIANTS,
               class_="note"))
    lede = ("Keep up to %d other resumes, each for some kinds of work or for job titles with some words. For each job jobwatch "
            "sends the first one in this list that fits, otherwise your resume above. Nothing in your resumes is changed, and the "
            "application log says which one was sent." % MAX_VARIANTS)
    return section("Resume variants" + (" (%d)" % len(vm.variants) if vm.variants else ""), rows, more, id="resume-variants",
                   lede=lede)


def _rules(ctx: Ctx, vm: ProfileVM) -> Markup:
    if not vm.rules and not vm.places:
        return section("Remembered answers", no_rules(), id="rules")
    if not vm.rules:
        return section("Remembered answers", _places(ctx, vm.places), id="rules")
    rows = [_rule_row(ctx, r) for r in vm.rules]
    more = None
    if vm.rules_total > len(vm.rules):
        more = el("p", "Showing the first %d of %d." % (len(vm.rules), vm.rules_total), class_="note")
    return section("Remembered answers (%d)" % vm.rules_total, el("ol", rows, class_="rules"), more, _places(ctx, vm.places),
                   id="rules",
                   lede="Answers you typed once in a form Assisted apply filled. jobwatch uses each one for the same "
                        "question on any site, also in other words for plain questions; legal, pay, consent and demographic "
                        "questions only in the same words. Forget one to be asked again.")


def _background(ctx: Ctx, d: DomainsForm) -> Markup:
    return section("Your background", domain_tools(ctx, d), domain_mode_form(ctx, d), id="background",
                   lede="jobwatch guesses your industries from where you have worked, your title and the jobs you save or apply "
                        "to. It ranks matches and stays on this computer.")


def render(ctx: Ctx, vm: ProfileVM) -> Markup:
    index = [("about", "About you"), ("looking", "What you look for"), ("facts", "Facts about me"), ("answers", "Answers")]
    if vm.once is not None:
        index.append((_once.ANCHOR, "Skill years and pay"))
    index.append(("resume-variants", "Resume variants"))
    if vm.domains is not None:
        index.append(("background", "Your background"))
    if vm.learned:
        index.append(("learned", "Learned from your answers"))
    index.append(("rules", "Remembered answers"))
    head = page_head(TITLE, eyebrow="Your profile",
                     lede="What jobwatch looks for and the answers Assisted apply types into application forms. "
                          "Everything here stays on this computer, except what the forms you fill ask for.")
    form = el("form", csrf(ctx),
              about_fields(vm.form, id="about"), looking_fields(vm.form, id="looking"),
              facts_fields(vm.answers, id="facts"), answers_fields(vm.answers, id="answers", facts_apart=True),
              form_actions(button("Save", "primary", type_="submit"),
                           el("span", "Changes to what you look for re-rank every stored job.", class_="note")),
              method="post", action="/profile", class_="form profile-form")
    body = el("div", page_index(index),
              el("div", form, _once.once_section(ctx, vm.once, "/profile#" + _once.ANCHOR) if vm.once is not None else None,
                 _variants(ctx, vm), _background(ctx, vm.domains) if vm.domains is not None else None,
                 _learned(ctx, vm.learned), _rules(ctx, vm), class_="indexed__body"),
              class_="indexed")
    return document(ctx, TITLE, join([head, body]), heading=False)
