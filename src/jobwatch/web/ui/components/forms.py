"""Form helpers: labelled fields with hint and error (aria-describedby), checkboxes, radio/checkbox groups, fieldsets,
native <progress>/<meter>.

Every control is labelled by construction. Hooks: search_field() puts data-search on the input ("/" focuses it).
Extra control attributes pass through **attrs (min, max, step, maxlength, autocomplete, inputmode, data_check, ...).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Optional, Sequence, Tuple, Union

from ..html import Markup, classes, el, join

TEXT_KINDS = ("text", "email", "url", "tel", "number", "password", "search", "date")
Option = Tuple[object, str]
Current = Union[str, int, float, None, Collection[str]]


def field_id(name: str) -> str:
    return "f-" + (re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-") or "field")


def _is_current(value: object, current: Current) -> bool:
    if isinstance(current, (list, tuple, set, frozenset)):
        return str(value) in {str(c) for c in current}
    return current is not None and str(value) == str(current)


def options(pairs: Sequence[Option], current: Current = None) -> Markup:
    """<option> list; selected when the value equals current (or is in it, for multiple selects)."""
    return join(el("option", label, value=str(value), selected=_is_current(value, current)) for value, label in pairs)


def field(name: str, label: str, value: object = "", kind: str = "text", hint: str = "", error: str = "",
          required: bool = False, placeholder: str = "", choices: Optional[Sequence[Option]] = None, id: Optional[str] = None,
          multiple: bool = False, rows: int = 4, wide: bool = False, describedby: str = "", **attrs: object) -> Markup:
    """Label above (mono small-caps), control, hint below, error below the hint. kind: text kinds, textarea or select.
    describedby adds the id of an extra description (a path_check() line, for example)."""
    fid = id or field_id(name)
    hint_id, err_id = fid + "-hint", fid + "-error"
    described = " ".join(x for x, on in ((hint_id, hint), (err_id, error), (describedby, describedby)) if on) or None
    common = dict(id=fid, name=name, required=required, aria_describedby=described, aria_invalid="true" if error else None)
    if kind == "textarea":
        control = el("textarea", "" if value is None else str(value), rows=str(rows), placeholder=placeholder or None,
                     class_="control", **common, **attrs)
    elif kind == "select":
        control = el("select", options(choices or (), value), multiple=multiple, class_="control control--select",
                     **common, **attrs)
    elif kind in TEXT_KINDS:
        control = el("input", type=kind, value="" if value is None else str(value), placeholder=placeholder or None,
                     class_="control", **common, **attrs)
    else:
        raise ValueError("unknown field kind: %r" % kind)
    req = el("span", "required", class_="field__req") if required else None
    return el("div", el("label", el("span", label), req, for_=fid, class_="field__label"), control,
              el("p", hint, id=hint_id, class_="field__hint") if hint else None,
              el("p", error, id=err_id, class_="field__error") if error else None,
              class_=classes("field", wide and "field--wide", error and "field--invalid"))


def search_field(name: str = "q", value: str = "", label: str = "Search", placeholder: str = "title, company, keyword",
                 id: Optional[str] = None) -> Markup:
    """Search input with the [data-search] hook; "/" focuses it."""
    return field(name, label, value, kind="search", placeholder=placeholder, id=id, wide=True, data_search=True,
                 autocomplete="off")


def check(name: str, label: str, checked: bool = False, value: str = "1", hint: str = "", id: Optional[str] = None) -> Markup:
    """Single checkbox with its label wrapped around it."""
    return el("label", el("input", type="checkbox", name=name, value=value, checked=checked, id=id),
              el("span", label, class_="check__label"), el("span", hint, class_="check__hint") if hint else None,
              class_="check")


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    desc: str = ""


def choices(legend: str, name: str, items: Sequence[Choice], current: Current = None, kind: str = "radio",
            hint: str = "", required: bool = False) -> Markup:
    """Radio (or checkbox) group in a fieldset; each option has a bold label and a description line."""
    if kind not in ("radio", "checkbox"):
        raise ValueError("choices kind must be radio or checkbox")
    opts = [el("label", el("input", type=kind, name=name, value=c.value, checked=_is_current(c.value, current),
                           required=required and kind == "radio" and i == 0),
               el("span", c.label, class_="choice__label"), el("span", c.desc, class_="choice__desc") if c.desc else None,
               class_="choice") for i, c in enumerate(items)]
    return el("fieldset", el("legend", legend, class_="field__label"), el("p", hint, class_="field__hint") if hint else None,
              el("div", opts, class_="choices__list"), class_=classes("choices", kind == "checkbox" and "choices--grid"))


def fieldset(legend: str, *children: object, lede: str = "", id: Optional[str] = None) -> Markup:
    """Ruled group of fields with a serif legend."""
    return el("fieldset", el("legend", legend, class_="fieldset__legend"), el("p", lede, class_="fieldset__lede") if lede else None,
              el("div", list(children), class_="fieldset__body"), class_="fieldset", id=id)


PATH_STATES = {"ok": ("file found", "ok"), "missing": ("file NOT found at that path", "signal"), "empty": ("not set", "muted")}


def path_check(state: str, note: str = "", id: Optional[str] = None) -> Markup:
    """[data-check-path-status] line for a file-path input (pair with field(..., data_check_path=True)).
    state: ok | missing | empty. JS replaces the span.pathcheck.stamp chip as the user types."""
    text, variant = PATH_STATES.get(state, PATH_STATES["empty"])
    chip = el("span", text, class_="pathcheck stamp stamp--" + variant)
    return el("p", chip, " " if note else None, note or None, class_="field__hint path-status", id=id, data_check_path_status=True,
              aria_live="polite")


def form_actions(*items: object) -> Markup:
    return el("div", list(items), class_="form-actions")


def progress_bar(label: str, value: Optional[float] = None, maximum: Optional[float] = None, id: Optional[str] = None) -> Markup:
    """Native <progress>; indeterminate when value is None."""
    if value is None or not maximum:
        return el("progress", class_="progress", aria_label=label, id=id)
    return el("progress", class_="progress", value=str(value), max=str(maximum), aria_label=label, id=id)


def meter(label: str, value: float, maximum: float = 100, low: Optional[float] = None, high: Optional[float] = None) -> Markup:
    """Native <meter> for a bounded measurement (daily cap used, for example)."""
    return el("meter", class_="meter", value=str(value), min="0", max=str(maximum), aria_label=label,
              low=None if low is None else str(low), high=None if high is None else str(high))
