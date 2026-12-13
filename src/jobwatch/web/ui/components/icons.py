"""Icons from the sprite at /static/icons.svg (16px grid, 1.5 stroke, round caps, currentColor)."""
from __future__ import annotations

from typing import Optional

from ..html import Markup, el

SPRITE = "/static/icons.svg"

ICON_NAMES = (
    "dashboard", "jobs", "needs", "applications", "companies", "profile", "settings", "help", "search", "check", "x",
    "external", "play", "hand", "bell", "bookmark", "dismiss", "sun", "moon", "sound", "sound-off", "chevron-down",
    "chevron-right", "refresh", "filter", "download", "plus", "clock", "bolt", "more",
)


def icon(name: str, label: Optional[str] = None, extra_class: str = "") -> Markup:
    """<svg class="icon"> using the sprite. Decorative (aria-hidden) unless a label is given, then role="img"."""
    if name not in ICON_NAMES:
        raise ValueError("unknown icon: %r" % name)
    cls = "icon " + extra_class if extra_class else "icon"
    use = el("use", href=SPRITE + "#i-" + name)
    if label:
        return el("svg", el("title", label), use, class_=cls, role="img", focusable="false")
    return el("svg", use, class_=cls, aria_hidden="true", focusable="false")
