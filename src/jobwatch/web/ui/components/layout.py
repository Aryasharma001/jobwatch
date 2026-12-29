"""Page header and ruled sections. No hooks.

page_head() renders the page's only <h1>; use it with document(..., heading=False) when a page needs an eyebrow, lede or actions.
"""
from __future__ import annotations

import re
from typing import Callable, Optional, Sequence

from ..html import Markup, classes, el, join
from .buttons import link_button


def page_head(title: str, eyebrow: str = "", lede: object = "", actions: Sequence[Markup] = ()) -> Markup:
    """header.page-head: eyebrow (mono small-caps), serif h1, lede (prose), actions aligned to the right."""
    return el("header",
              el("div", el("p", eyebrow, class_="page-head__eyebrow") if eyebrow else None,
                 el("h1", title, class_="page-head__title"),
                 el("p", lede, class_="page-head__lede") if lede else None, class_="page-head__text"),
              el("div", join(actions), class_="page-head__actions") if actions else None,
              class_="page-head")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


def section(title: str, *body: object, id: Optional[str] = None, lede: object = "", actions: Sequence[Markup] = (),
            eyebrow: str = "", level: int = 2, quiet: bool = False) -> Markup:
    """section.section ruled on top, heading row (eyebrow, h2/h3, actions), optional lede, then body. Labelled by its heading."""
    sid = id or "s-" + _slug(title)
    head_id = sid + "-title"
    tag = "h3" if level == 3 else "h2"
    head = el("div",
              el("div", el("p", eyebrow, class_="section__eyebrow") if eyebrow else None,
                 el(tag, title, class_="section__title", id=head_id)),
              el("div", join(actions), class_="section__actions") if actions else None,
              class_="section__head")
    return el("section", head, el("p", lede, class_="section__lede") if lede else None, list(body),
              class_=classes("section", quiet and "section--quiet"), id=sid, aria_labelledby=head_id)


def page_index(items: Sequence[tuple], label: str = "On this page") -> Markup:
    """Sticky in-page index: nav.index[data-spy] of (anchor id, label) links; JS sets aria-current="location" on the active one."""
    links = [el("li", el("a", text, href="#" + str(anchor), class_="index__link")) for anchor, text in items]
    return el("nav", el("p", label, class_="index__title"), el("ol", links, class_="index__list"), class_="index",
              data_spy=True, aria_label=label)


def pager(page: int, pages: int, url: Callable[[int], str]) -> Markup:
    """nav.pager: Previous page, "page N of M", Next page; nothing when there is one page. `url(n)` is the address of page n."""
    if pages <= 1:
        return Markup("")
    prev = link_button(url(page - 1), "Previous page", "ghost", "sm") if page > 1 else None
    nxt = link_button(url(page + 1), "Next page", size="sm", icon_name="chevron-right") if page < pages else None
    return el("nav", prev, el("span", "page %d of %d" % (min(page, pages), pages), class_="pager__where"), nxt,
              class_="pager", aria_label="Pages")


def prose(*paragraphs: object) -> Markup:
    """Reading-width text block (62ch)."""
    return el("div", [p if isinstance(p, Markup) else el("p", p) for p in paragraphs], class_="prose")


def meta_list(pairs: Sequence[tuple]) -> Markup:
    """Definition list of key (mono small-caps) and value pairs, for job facts and settings summaries."""
    return el("dl", [join([el("dt", k), el("dd", v)]) for k, v in pairs], class_="meta-list")
