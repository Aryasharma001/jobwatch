"""Empty states, flash messages and the alert feed.

Hooks: flash() is .flash[role=status] (JS moves it into a toast when enhancing; an Undo form in .flash__undo goes along). alert_feed() is ul[data-alert-feed]; its empty
line carries [data-empty] (removed by live.js on the first alert). Rows match what live.js creates:
li.alert.alert--loud|soft[data-id] > span.alert__when, strong.alert__title, span.alert__msg.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from ..html import Markup, classes, el
from .icons import icon

FLASH_KINDS = ("info", "ok", "warn")
FLASH_ICONS = {"info": "bell", "ok": "check", "warn": "hand"}


def empty(what: str, todo: str, action: Optional[Markup] = None) -> Markup:
    """Typographic empty state: what is empty, what to do, one button. No illustration."""
    return el("div", el("p", what, class_="empty__what"), el("p", todo, class_="empty__todo"),
              el("div", action, class_="empty__action") if action else None, class_="empty")


def flash(text: str, kind: str = "info", undo: Optional[Markup] = None) -> Markup:
    """One-shot message at the top of main. Unknown kinds fall back to info. `undo` is a one-button POST form (post_form): it is
    shown next to the text as div.flash__undo, and enhance.js carries it into the toast."""
    if not text:
        return Markup("")
    k = kind if kind in FLASH_KINDS else "info"
    return el("div", icon(FLASH_ICONS[k]), el("p", text, class_="flash__text"),
              el("div", undo, class_="flash__undo") if undo else None, class_="flash flash--" + k, role="status")


def notice(text: Markup, kind: str = "info") -> Markup:
    """Static in-page note (not announced): hints such as "12 more jobs are hidden". Accepts Markup for inline links."""
    k = kind if kind in FLASH_KINDS else "info"
    return el("div", el("p", text, class_="flash__text"), class_="notice notice--" + k)


@dataclass(frozen=True)
class AlertItem:
    id: int
    when: str          # "14:05", already formatted
    title: str
    message: str = ""
    link: str = ""     # local path only; anything else is shown as plain text
    loud: bool = False


def alert_item(a: AlertItem) -> Markup:
    local = a.link.startswith("/") and not a.link.startswith("//") and not a.link.startswith("/\\")
    title = el("a", a.title, href=a.link) if local else a.title
    return el("li", el("span", a.when, class_="alert__when"), " ", el("strong", title, class_="alert__title"), " ",
              el("span", a.message, class_="alert__msg"),
              class_=classes("alert", "alert--loud" if a.loud else "alert--soft"), data_id=str(int(a.id)))


def alert_feed(items: Sequence[AlertItem], empty_text: str = "No alerts yet. They appear here the moment a new fitting job shows up.",
               label: str = "Recent alerts") -> Markup:
    """Newest first. live.js prepends new alerts and removes the [data-empty] line."""
    rows = [alert_item(a) for a in items] or [el("li", empty_text, class_="alert alert--empty", data_empty=True)]
    return el("ul", rows, class_="alerts", data_alert_feed=True, aria_label=label)
