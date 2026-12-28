"""What I can tell jobwatch once: the years per skill (answers `skill_years`) and the fixed part of the current pay
(`current_fixed_ctc`). One form, POST /profile/once (fields skill_years, current_fixed_ctc, next), shown on Before tonight and on
Profile & answers. Pure: view-model in, Markup out. No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import button, csrf, field, form_actions, hidden, section
from ..ui.context import Ctx
from ..ui.html import Markup, el

ACTION = "/profile/once"
ANCHOR = "once"
TITLE = "What I can tell jobwatch once"
SKILL_HINT = ("One skill per line, or separated by semicolons, written as skill: years, such as Python: 4. Years from 0 to 60. "
              "jobwatch answers \"How many years of experience do you have with Python?\" from this, only for a skill you list "
              "here, and never from your total years.")
CTC_HINT = ("The fixed (base) part of your current yearly pay, without variable pay, bonus or equity, in your own country's "
            "currency, digits only: 1800000 for 18 lakh rupees a year. jobwatch puts it only into questions that ask for the fixed "
            "or base part of your current pay; a question about any other part is left for you.")
LEDE = ("Two answers that forms often ask for and jobwatch never guesses. Empty means jobwatch leaves those questions for you on "
        "Needs you.")


@dataclass(frozen=True)
class OnceVM:
    skill_years: str = ""                             # as saved in the answers bank
    current_fixed_ctc: str = ""
    rejected: Tuple[Tuple[str, str], ...] = ()        # (line as typed, why it was not saved) from the last save
    ctc_error: str = ""                               # why the pay of the last save was not saved


def _rejected(rows: Tuple[Tuple[str, str], ...]) -> str:
    if not rows:
        return ""
    return "Not saved, fix and save again: " + "; ".join('"%s" (%s)' % (line, why) for line, why in rows) + "."


def once_form(ctx: Ctx, vm: OnceVM, next_url: str) -> Markup:
    return el("form", csrf(ctx), hidden("next", next_url),
              field("skill_years", "Years with each skill", vm.skill_years, kind="textarea", rows=4, wide=True,
                    placeholder="Python: 4\nAWS: 3", hint=SKILL_HINT, error=_rejected(vm.rejected), maxlength="2000",
                    spellcheck="false"),
              field("current_fixed_ctc", "Current fixed pay per year (digits only)", vm.current_fixed_ctc, placeholder="1800000",
                    hint=CTC_HINT, error=vm.ctc_error, inputmode="numeric", pattern="[0-9]*", maxlength="12", autocomplete="off"),
              form_actions(button("Save these answers", "primary", type_="submit")),
              method="post", action=ACTION, class_="form once")


def once_section(ctx: Ctx, vm: OnceVM, next_url: str, level: int = 2) -> Markup:
    return section(TITLE, once_form(ctx, vm, next_url), id=ANCHOR, lede=LEDE, level=level)
