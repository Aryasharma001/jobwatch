"""Escaping by construction: Markup marks trusted HTML, everything else is escaped on the way in.

    esc(x)                  -> Markup, HTML-escaped text (Markup passes through unchanged, None becomes "")
    tpl(template, **vars)   -> Markup, "{name}" substitution that escapes every non-Markup value; "{{" and "}}" are literal braces
    el(tag, *children, **a) -> Markup, one element; attribute names map class_ -> class, data_x -> data-x, aria_x -> aria-x
    join(items, sep="")     -> Markup, escapes each non-Markup item

Views never use f-strings to place data into HTML. el() refuses inline event handlers and style attributes (CSP forbids
both) and neutralises URL attributes whose scheme is not http, https or mailto.
"""
from __future__ import annotations

import html as _html
import re
from typing import Any, Iterable

VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
URL_ATTRS = frozenset({"href", "src", "action", "formaction", "poster", "cite"})
_ATTR_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9:.-]*$")
_TAG_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9-]*$")
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_FIELD = re.compile(r"\{\{|\}\}|\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_SAFE_SCHEMES = ("http", "https", "mailto")


class Markup(str):
    """A str that is already safe HTML. Concatenating with plain text escapes the plain side."""

    __slots__ = ()

    def __html__(self) -> "Markup":
        return self

    def __add__(self, other: Any) -> "Markup":
        return Markup(str.__add__(self, esc(other)))

    def __radd__(self, other: Any) -> "Markup":
        return Markup(str.__add__(esc(other), self))


def esc(value: Any) -> Markup:
    """Escape text for HTML text and attribute positions. Markup is returned unchanged."""
    if isinstance(value, Markup):
        return value
    if value is None:
        return Markup("")
    if hasattr(value, "__html__"):
        return Markup(value.__html__())
    return Markup(_html.escape(str(value), quote=True))


def _piece(value: Any) -> Markup:
    if isinstance(value, (list, tuple)):
        return Markup("".join(_piece(v) for v in value))
    return esc(value)


def tpl(template: str, **values: Any) -> Markup:
    """Fill "{name}" fields of a trusted template. Unknown names raise KeyError so typos fail loudly."""

    def sub(m: "re.Match[str]") -> str:
        tok = m.group(0)
        if tok == "{{":
            return "{"
        if tok == "}}":
            return "}"
        return _piece(values[m.group(1)])

    return Markup(_FIELD.sub(sub, template))


def safe_url(url: Any) -> str:
    """Relative URLs and http(s)/mailto pass; anything else (javascript:, data:, vbscript:) becomes "#"."""
    raw = "" if url is None else str(url)
    probe = re.sub(r"[\x00-\x20\x7f]", "", raw)
    m = _SCHEME.match(probe)
    if m and m.group(1).lower() not in _SAFE_SCHEMES:
        return "#"
    if probe.startswith(("//", "/\\", "\\")):
        return "#"
    return raw


def attr_name(key: str) -> str:
    """Python keyword to HTML attribute name: class_ -> class, data_key_action -> data-key-action."""
    name = key.rstrip("_").replace("_", "-")
    if not _ATTR_NAME.match(name):
        raise ValueError("invalid attribute name: %r" % key)
    low = name.lower()
    if low.startswith("on") or low == "style":
        raise ValueError("inline handlers and style attributes are not allowed: %r" % key)
    return name


def attrs(**values: Any) -> Markup:
    """Render attributes with a leading space each. True -> bare attribute, False/None -> omitted."""
    out = []
    for key, value in values.items():
        if value is None or value is False:
            continue
        name = attr_name(key)
        if value is True:
            out.append(" " + name)
            continue
        text = safe_url(value) if name.lower() in URL_ATTRS else value
        out.append(' %s="%s"' % (name, esc(text)))
    return Markup("".join(out))


def _children(items: Iterable[Any]) -> str:
    out = []
    for item in items:
        if item is None or item is False:
            continue
        if isinstance(item, (list, tuple)):
            out.append(_children(item))
        else:
            out.append(esc(item))
    return "".join(out)


def el(tag: str, *children: Any, **attributes: Any) -> Markup:
    """Build one element. Children are escaped unless Markup; nested lists are flattened; None is skipped."""
    if not _TAG_NAME.match(tag):
        raise ValueError("invalid tag name: %r" % tag)
    low = tag.lower()
    if low in ("script", "style"):
        raise ValueError("script and style elements are built by the shell only")
    opening = "<%s%s>" % (tag, attrs(**attributes))
    if low in VOID_TAGS:
        if children:
            raise ValueError("void element <%s> cannot have children" % tag)
        return Markup(opening)
    return Markup("%s%s</%s>" % (opening, _children(children), tag))


def join(items: Iterable[Any], sep: Any = "") -> Markup:
    """Join items into Markup, escaping each non-Markup item and the separator."""
    return Markup(esc(sep).join(_piece(i) for i in items if i is not None))


def classes(*names: Any) -> str:
    """Space-join the truthy class names: classes("btn", primary and "btn--primary")."""
    return " ".join(str(n) for n in names if n)
