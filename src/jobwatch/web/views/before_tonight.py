"""Before tonight (/before-tonight): the questions that hold the most jobs (forecast.unblockers), each linked to its answer on
Needs you and marked when only the person may answer it, then "What I can tell jobwatch once" (views/_once.py, POST
/profile/once) and tonight's forecast. Pure: view-model in, Markup out. No hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence, Tuple

from ..ui.components import empty, link_button, page_head, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _once, _tonight

TITLE = "Before tonight"
HREF = "/before-tonight"
NEEDS = "/needs-you"


@dataclass(frozen=True)
class Blocker:
    key: str
    label: str
    jobs: int = 0
    category: str = "question"
    sensitive: bool = False
    href: str = NEEDS


@dataclass(frozen=True)
class BeforeVM:
    blockers: Tuple[Blocker, ...] = ()
    once: _once.OnceVM = _once.OnceVM()
    tonight: Optional[_tonight.Tonight] = None


def _local(href: Any) -> str:
    h = str(href or "")
    return h if h.startswith(NEEDS) and "\\" not in h else NEEDS


def blockers_from(rows: Sequence[Any]) -> Tuple[Blocker, ...]:
    """forecast.unblockers -> view rows (only a Needs you link survives as the link)."""
    out = []
    for r in rows or ():
        if not isinstance(r, Mapping) or not str(r.get("key") or ""):
            continue
        try:
            jobs = max(0, int(r.get("jobs") or 0))
        except (TypeError, ValueError):
            jobs = 0
        out.append(Blocker(str(r["key"]), str(r.get("label") or ""), jobs, str(r.get("category") or "question"),
                           bool(r.get("sensitive")), _local(r.get("href"))))
    return tuple(out)


def _row(b: Blocker) -> Markup:
    frees = "frees %d job%s" % (b.jobs, "" if b.jobs == 1 else "s")
    who = (el("p", stamp("Only you", "signal"), " ", "A %s question: answer it yourself; jobwatch never guesses it." % b.category,
              class_="before__who") if b.sensitive else None)
    return el("li", el("div", el("a", b.label or "Unnamed question", href=b.href, class_="before__label"),
                       el("span", frees, class_="before__frees"), class_="before__head"),
              who, class_="before__item")


def _blockers(vm: BeforeVM) -> Markup:
    if not vm.blockers:
        body = empty("No question is holding a job right now.", "When a form asks something jobwatch does not know, the job waits "
                     "on Needs you and the question is listed here, the one that holds the most jobs first.",
                     link_button(NEEDS, "Open Needs you"))
    else:
        body = el("ol", [_row(b) for b in vm.blockers], class_="before")
    return section("Questions that hold the most jobs", body, id="before-questions",
                   lede="Each one links to its answer on Needs you. Answer it once and every job it holds can go out again.")


def render(ctx: Ctx, vm: BeforeVM) -> Markup:
    head = page_head(TITLE, eyebrow="Get ready",
                     lede="A few answers now mean fewer jobs waiting for you in the morning.",
                     actions=[link_button("/last-night", "Last night", "ghost", icon_name="clock")])
    card = _tonight.card(vm.tonight, with_before=False, id="before-tonight-card", ctx=ctx, next_url=HREF)
    body = join([head, card, _blockers(vm),
                 _once.once_section(ctx, vm.once, HREF + "#" + _once.ANCHOR)])
    return document(ctx, TITLE, body, heading=False)
