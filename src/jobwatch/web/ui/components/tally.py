"""The tally: one ruled row of labelled figures (queues on Needs you and the dashboard, a paste result on Search). No hooks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from ..html import Markup, classes, el


@dataclass(frozen=True)
class Tally:
    label: str
    value: object                 # a figure or a short phrase; Markup is kept (fig() inside running text)
    href: str = ""                # local link for the whole value
    signal: bool = False          # the user is needed here


def tally(items: Sequence[Tally], label: str, id: Optional[str] = None) -> Markup:
    """dl.tally: label in mono small-caps above a tabular value, hairlines between items, wraps on narrow screens."""
    cells = []
    for t in items:
        value = el("a", t.value, href=t.href, class_="tally__link") if t.href else t.value
        cells.append(el("div", el("dt", t.label, class_="tally__label"), el("dd", value, class_="tally__value"),
                        class_=classes("tally__item", t.signal and "tally__item--signal")))
    return el("dl", cells, class_="tally", aria_label=label, id=id)
