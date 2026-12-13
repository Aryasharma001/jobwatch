"""Buttons, links styled as buttons, CSRF-carrying POST forms and safe external links.

Hooks emitted (spec section 7): data-confirm="text" on buttons (asks via dialog#confirm), form[data-enhance] (fetch submit),
form[data-key-action="save|dismiss"] (keyboard s / d inside a [data-keynav-item]), data-palette="Label" (command palette entry).
"""
from __future__ import annotations

from typing import Mapping, Optional, Sequence, Tuple, Union

from ..context import Ctx
from ..html import Markup, classes, el, join
from .icons import icon

KINDS = ("secondary", "primary", "ghost", "danger")
SIZES = ("md", "sm")
HiddenFields = Union[Mapping[str, object], Sequence[Tuple[str, object]], None]


def _btn_class(kind: str, size: str, icon_only: bool, extra: str) -> str:
    if kind not in KINDS:
        raise ValueError("unknown button kind: %r" % kind)
    if size not in SIZES:
        raise ValueError("unknown button size: %r" % size)
    return classes("btn", kind != "secondary" and "btn--" + kind, size == "sm" and "btn--sm", icon_only and "btn--icon", extra)


def _content(label: str, icon_name: Optional[str], icon_only: bool) -> Markup:
    glyph = icon(icon_name) if icon_name else None
    if icon_only:
        return join([glyph, el("span", label, class_="visually-hidden")])
    return join([glyph, el("span", label, class_="btn__label")])


def button(label: str, kind: str = "secondary", size: str = "md", icon_name: Optional[str] = None, icon_only: bool = False,
           type_: str = "button", name: Optional[str] = None, value: Optional[str] = None, disabled: bool = False,
           confirm: str = "", palette: str = "", extra_class: str = "", **data: object) -> Markup:
    """<button class="btn ..."> with optional icon. icon_only keeps the label for screen readers and as a tooltip."""
    return el("button", _content(label, icon_name, icon_only), class_=_btn_class(kind, size, icon_only, extra_class),
              type=type_, name=name, value=value, disabled=disabled, title=label if icon_only else None,
              data_confirm=confirm or None, data_palette=palette or None, **data)


def link_button(href: str, label: str, kind: str = "secondary", size: str = "md", icon_name: Optional[str] = None,
                icon_only: bool = False, palette: str = "", extra_class: str = "", **data: object) -> Markup:
    """<a class="btn ..."> for navigation that looks like a button."""
    return el("a", _content(label, icon_name, icon_only), href=href, class_=_btn_class(kind, size, icon_only, extra_class),
              title=label if icon_only else None, data_palette=palette or None, **data)


def is_web_url(url: object) -> bool:
    return str(url or "").lower().startswith(("http://", "https://"))


def external_link(url: object, label: str, kind: str = "secondary", size: str = "sm", icon_only: bool = False,
                  extra_class: str = "", seen_url: str = "") -> Markup:
    """Link to an employer page in a new tab, a[data-open]. seen_url ("/job/12/seen", only for still-new jobs) adds
    data-seen-url so JS marks the job seen on open. Empty unless the URL is http(s)."""
    if not is_web_url(url):
        return Markup("")
    return el("a", _content(label, "external", icon_only), href=str(url), target="_blank", rel="noopener noreferrer",
              class_=_btn_class(kind, size, icon_only, extra_class), title=label if icon_only else None, data_open=True,
              data_seen_url=seen_url or None)


def csrf(ctx: Ctx) -> Markup:
    """Hidden per-run CSRF token field."""
    return el("input", type="hidden", name="csrf", value=ctx.token)


def hidden(name: str, value: object) -> Markup:
    return el("input", type="hidden", name=name, value="" if value is None else str(value))


def _hidden_fields(fields: HiddenFields) -> Markup:
    if not fields:
        return Markup("")
    pairs = fields.items() if isinstance(fields, Mapping) else fields
    return join(hidden(k, v) for k, v in pairs)


def post_form(ctx: Ctx, action: str, label: str, next_url: str = "", kind: str = "secondary", size: str = "sm",
              icon_name: Optional[str] = None, icon_only: bool = False, fields: HiddenFields = None, confirm: str = "",
              enhance: bool = True, key_action: Optional[str] = None, palette: str = "", extra_class: str = "") -> Markup:
    """One-button POST form: CSRF token, optional next, hidden fields, submit button. Works without JS."""
    if key_action not in (None, "save", "dismiss"):
        raise ValueError("key_action must be save or dismiss")
    body = join([csrf(ctx), hidden("next", next_url) if next_url else None, _hidden_fields(fields),
                 button(label, kind=kind, size=size, icon_name=icon_name, icon_only=icon_only, type_="submit",
                        confirm=confirm, palette=palette, extra_class=extra_class)])
    return el("form", body, method="post", action=action, class_="inline-form", data_enhance=enhance, data_key_action=key_action)


def actions(*items: object) -> Markup:
    """Horizontal row of buttons and links (.actions)."""
    return el("div", list(items), class_="actions")
