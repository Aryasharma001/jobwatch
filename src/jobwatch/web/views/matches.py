"""Matches (/matches): best first, each with the facts it was ranked on, one tag, and the two ways to say no."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from ..ui.components import empty, link_button, page_head, pager, post_form, tier_stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document
from . import _mvp
from .jobs import JobRow

PER_PAGE = 20
TAG_HELP = ("Auto apply: jobwatch applies by itself. Needs N answers: answer them once in Applications, Waiting for you. "
            "Checking: jobwatch reads the description first, then decides. Waiting for Setup: finish Setup and Auto takes it. "
            "Manual: jobwatch cannot apply to it by itself (the tag says why); you apply, jobwatch keeps the link.")


@dataclass(frozen=True)
class Match:
    job: JobRow
    facts: Tuple[str, ...] = ()
    tag: Tuple[str, str] = ("", "")


@dataclass(frozen=True)
class MatchesVM:
    items: Tuple[Match, ...] = ()
    total: int = 0
    page: int = 1
    pages: int = 1


def _item(ctx: Ctx, m: Match, back: str) -> Markup:
    j = m.job
    no = post_form(ctx, "/job/%d/not-interested" % j.id, "Not for me", back, kind="ghost")
    company = (post_form(ctx, "/job/%d/not-interested" % j.id, "Not this company", back, kind="ghost",
                         fields={"company": "1", "reason": "company"},
                         confirm="Stop applying to %s, and cancel its other waiting applications?" % j.company)
               if j.company else None)
    return el("li",
              el("div", el("a", j.title or "(untitled job)", href="/job/%d" % j.id, class_="match__title"),
                 tier_stamp(j.tier, j.score), _mvp.tag(*m.tag) if m.tag[0] else None, class_="match__head"),
              el("p", " · ".join(x for x in (j.company, j.location) if x), class_="match__where"),
              el("p", " · ".join(m.facts), class_="match__facts") if m.facts else None,
              el("div", no, company, class_="match__actions"),
              class_="match")


def render(ctx: Ctx, vm: MatchesVM) -> Markup:
    back = "/matches" + ("?page=%d" % vm.page if vm.page > 1 else "")
    head = page_head("Matches", lede="%d strong and stretch jobs, best first. %s" % (vm.total, TAG_HELP))
    if not vm.items:
        body = empty("No matches yet.", "They appear here as soon as a check finds a strong or stretch job.",
                     link_button("/jobs?tier=all", "See every job found"))
    else:
        body = join([el("ol", [_item(ctx, m, back) for m in vm.items], class_="matches"),
                     pager(vm.page, vm.pages, lambda n: "/matches?page=%d" % n) if vm.pages > 1 else None])
    return document(ctx, "Matches", join([head, body]), active="/matches", heading=False)
