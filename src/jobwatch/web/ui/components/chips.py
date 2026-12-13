"""Chips: plain tags, filter chips (links, aria-current on the selected one) and removable domain chips.

Hooks: domain chip remove forms are form[data-enhance] (in-place submit). No other hooks.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

from ..context import Ctx
from ..html import Markup, classes, el
from .buttons import csrf, hidden
from .icons import icon


@dataclass(frozen=True)
class ChipLink:
    href: str
    label: str
    current: bool = False
    count: Optional[int] = None


def chip(text: str, title: str = "", match: bool = False) -> Markup:
    """Quiet metadata tag (level, area, remote). match=True marks "matches your background"."""
    if not text:
        return Markup("")
    return el("span", text, class_=classes("chip", match and "chip--match"), title=title or None)


def chip_link(item: ChipLink) -> Markup:
    """Filter chip; the selected one carries aria-current="true"."""
    count = el("span", str(int(item.count)), class_="chip__count") if item.count is not None else None
    return el("a", el("span", item.label), count, href=item.href, class_="chip chip--link",
              aria_current="true" if item.current else None)


def chip_bar(items: Sequence[ChipLink], label: str) -> Markup:
    """Row of filter chips in a labelled nav-free list (filters are not site navigation)."""
    return el("ul", [el("li", chip_link(i)) for i in items], class_="chip-bar", aria_label=label)


def domain_chips(ctx: Ctx, keys: Sequence[str], labels: Mapping[str, str], next_url: str) -> Markup:
    """The user's industries as removable chips (POST /profile/domains action=remove)."""
    if not keys:
        return el("p", "No industry detected, and that is fine: matching works without one. "
                       "Add one yourself or press Re-detect after more jobs are stored.", class_="note")
    items = []
    for key in keys:
        label = labels.get(key, key)
        remove = el("form", csrf(ctx), hidden("action", "remove"), hidden("domain", key), hidden("next", next_url),
                    el("button", icon("x"), el("span", "Remove " + label, class_="visually-hidden"), type="submit",
                       class_="chip__x", title="Remove " + label),
                    method="post", action="/profile/domains", class_="inline-form", data_enhance=True)
        items.append(el("li", el("span", label), remove, class_="chip chip--removable"))
    return el("ul", items, class_="chip-list", aria_label="Your industries")
