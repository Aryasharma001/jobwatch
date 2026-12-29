"""AI answers (GET /ai-answers): every answer jobwatch kept for a question jobs waited on, what it rests on, when it was
made and how many jobs used it, with Remove for one and Remove all (POST forms with the CSRF token). No hooks
besides the buttons' confirm dialog."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import Column, empty, ledger, link_button, page_head, post_form, prose, section
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document

SETTINGS_AI = "/settings#ai"


@dataclass(frozen=True)
class AiAnswer:
    scope: str              # "bank": an answer for every job asking the same thing; else the id of the one job it is for
    index: int
    match: str
    question: str
    answer: str
    quote: str
    when: str
    jobs: int               # jobs whose application log used it
    job: str = ""           # "Company: title" of the one job it is for
    current: bool = True    # made from the profile and resume as they are now
    model: str = ""


@dataclass(frozen=True)
class AiAnswersVM:
    items: Tuple[AiAnswer, ...] = ()


def _used(a: AiAnswer) -> str:
    if a.jobs == 0:
        return "not used yet"
    return "1 job" if a.jobs == 1 else "%d jobs" % a.jobs


def _for(a: AiAnswer) -> Markup:
    if a.scope == "bank":
        line = "every job that asks this"
    else:
        line = "only %s" % (a.job or "one job")
    note = None if a.current else el("p", "Not used: your profile or resume changed since. jobwatch asks again when a job needs "
                                          "it.", class_="is-missing")
    return join([el("p", line), note])


def _row(ctx: Ctx, a: AiAnswer) -> list:
    remove = post_form(ctx, "/ai-answers/%s/%d/remove" % (a.scope, a.index), "Remove", kind="ghost",
                       fields={"match": a.match}, confirm="Remove this AI answer? The question then waits for you.")
    when = a.when + (" (%s)" % a.model if a.model else "")
    return [a.question, a.answer, el("q", a.quote) if a.quote else "-", _for(a), _used(a), when, remove]


def render(ctx: Ctx, vm: AiAnswersVM) -> Markup:
    settings = link_button(SETTINGS_AI, "AI settings", icon_name="settings")
    head_actions = [settings]
    if vm.items:
        head_actions.append(post_form(ctx, "/ai-answers/remove-all", "Remove all AI answers", kind="danger", size="md",
                                      confirm="Remove every AI answer? Their questions then wait for you."))
    head = page_head("AI answers", eyebrow="Answers",
                     lede="Answers to questions jobs waited on: jobwatch's own from your years with each skill and your "
                          "saved answers, a plain sentence for \"tell us about yourself\", and your AI model's for the other "
                          "questions, each with the words of your texts it rests on. They are used without asking you. "
                          "Remove any answer you do not want used: its question then waits for you in Needs you.",
                     actions=head_actions)
    table = ledger([Column("Question"), Column("Answer"), Column("Rests on"), Column("Used for"), Column("Used by", numeric=True),
                    Column("When", mono=True), Column("Remove", hidden_label=True)],
                   [_row(ctx, a) for a in vm.items], "Answers jobwatch kept",
                   empty=empty("No AI answers yet.",
                               "Add a key in Settings and turn on Auto mode: jobwatch then answers the questions jobs wait on "
                               "from your own data, and lists every answer here.", settings))
    about = prose("Your AI model gets the question, the job's title and company, your facts and own texts, and your resume "
                  "and LinkedIn profile text without your name, contact details or private lines. Questions about pay, "
                  "work authorisation, sponsorship, citizenship, demographics, criminal matters, consent, an employer you "
                  "know or your contact details are never sent and never answered here: those come only from your own "
                  "answers, or wait for you.")
    body = join([head, section("Every AI answer", table, id="ai-answers"), about])
    return document(ctx, "AI answers", body, heading=False)
