"""Onboarding (/onboarding): the profile wizard. POST /onboarding saves and redirects to /start.

Hooks (forms.js): form[data-wizard] with one [data-wizard-step] per section and [data-wizard-back] / [data-wizard-next] /
[data-wizard-finish]; Back and Next are hidden until the script takes over, so without JS every step shows and the form is one
long page that submits as a whole. nav.index[data-spy] is the sticky section index (hidden by CSS while the wizard runs, when
"Step N of 4" takes its place). Resume path check: input[data-check-path] + [data-check-path-status].
"""
from __future__ import annotations

from dataclasses import dataclass

from ..ui.components import button, csrf, page_head, page_index
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from ._profile_fields import AnswersForm, ProfileForm, about_fields, answers_fields, applying_fields, looking_fields

TITLE = "Welcome: let's set you up"
STEPS = (("ob-about", "About you"), ("ob-looking", "What you look for"), ("ob-details", "Your details"), ("ob-applying", "Applying"))


@dataclass(frozen=True)
class OnboardingVM:
    form: ProfileForm
    answers: AnswersForm


def _step(anchor: str, content: Markup) -> Markup:
    return el("div", content, id=anchor, class_="wizard__step", data_wizard_step=True)


def render(ctx: Ctx, vm: OnboardingVM) -> Markup:
    head = page_head(TITLE, eyebrow="Set up, four short steps",
                     lede="So jobwatch knows what to look for and how to fill applications. You can change everything later. "
                          "When you finish, it starts its first sweep of the market and shows you the progress.")
    nav = el("div",
             button("Back", icon_name=None, data_wizard_back=True, hidden=True),
             button("Next", "primary", data_wizard_next=True, hidden=True),
             button("Save and start the first sweep", "primary", type_="submit", data_wizard_finish=True),
             el("p", "Everything stays on this computer, unless you later add a key for the optional AI answers.",
                class_="note"),
             class_="wizard__nav form-actions")
    form = el("form", csrf(ctx),
              _step(STEPS[0][0], about_fields(vm.form)),
              _step(STEPS[1][0], looking_fields(vm.form)),
              _step(STEPS[2][0], answers_fields(vm.answers, essentials_only=True, legend="Your details for application forms",
                                                lede="Stored only on this computer, in your jobwatch folder. The rest of the "
                                                     "answers bank is under Profile and answers.")),
              _step(STEPS[3][0], applying_fields(vm.form)),
              nav,
              method="post", action="/onboarding", class_="form profile-form wizard", data_wizard=True)
    body = el("div", page_index(STEPS, label="Steps"), el("div", form, class_="indexed__body"), class_="indexed onboarding")
    return document(ctx, TITLE, join([head, body]), heading=False)
