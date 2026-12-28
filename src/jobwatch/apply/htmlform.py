"""Read the questions of a server-rendered application form from its HTML (Teamtailor, Personio, JazzHR, Keka, and the
server-rendered part of Pinpoint). Read-only, stdlib only.

The page's HTML -> a list of forms.Question, one per thing a person answers:

* labels come from `label[for]`, a wrapping `<label>`, `aria-labelledby`, `aria-label`, then the closest `<fieldset>` legend or
  `role=group` label; a one-word label inside a labelled group takes the group's label too ("First" in "Name" -> "First name");
* required is what the page shows: the `required` / `aria-required` attributes, a "*" or a "Required" / "(required)" marker
  inside the label or the group label, or the vendor's own mandatory flag on a wrapper (`Vendor.mandatory_attr`);
* radios and checkboxes sharing a name are one question: "radio" / "checkboxes" widgets when each value is the option's own text,
  else "group" (found by the fieldset or group label); a group whose boxes are all hidden (a custom dropdown) or a group that
  mixes inputs and selects (amount + currency) is kind "other", left to the person;
* hidden inputs, controls inside `<template>`, controls hidden by an attribute, `aria-hidden`, an off-screen or invisible style or a
  vendor's hidden class (honeypots, telemetry, tokens) and disabled controls are never questions. A file input hidden behind its
  own upload button is still the upload.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Dict, Iterator, List, Optional, Tuple, Union

from .forms import Question

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_NOT_ASKED = {"hidden", "submit", "button", "image", "reset"}
_TEXT_TYPES = {"text", "email", "tel", "url", "number", "search"}
_CONCEALED_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|(?:left|top)\s*:\s*-\d{3,}px|opacity\s*:\s*0(?![.\d])", re.I)
_MARKER = re.compile(r"^\(?\s*(\*|✱|required\.?)\s*\)?$", re.I)
_RESPONSIVE = re.compile(r"^[\w-]+:(block|flex|grid|inline|inline-block|inline-flex|table|contents)$")


@dataclass(frozen=True)
class Vendor:
    form_id: str = ""                       # id of the application <form>; "" = the first <form> on the page
    skip_ids: str = ""                      # regex: ids of a widget's own inner controls (a country search box), never questions
    drop_optional: str = ""                 # regex on name / id: optional controls left out (opt-ins nobody needs to touch)
    mandatory_attr: str = ""                # a wrapper attribute whose value "true" marks the question inside it as required
    hidden_classes: Tuple[str, ...] = ()    # class names that hide an element (unless a breakpoint class shows it again)
    style_hides: bool = True                # False: the page's own script reveals blocks the raw HTML hides with an inline style
    upload_attr: str = ""                   # an attribute marking an upload field whose file input only the page's script adds
    no_choice: str = ""                     # regex on option values: a select's "nothing chosen" entry, never an option


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"]):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: List[Union["Node", str]] = []

    def get(self, key: str) -> str:
        return self.attrs.get(key, "")

    def walk(self) -> Iterator["Node"]:
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.walk()

    def ancestors(self) -> Iterator["Node"]:
        n = self.parent
        while n is not None:
            yield n
            n = n.parent


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent  # type: ignore[assignment]
        if n is not self.root:
            self.cur = n.parent  # type: ignore[assignment]

    def handle_data(self, data):
        self.cur.children.append(data)


def parse(html: str) -> Node:
    t = _Tree()
    t.feed(html or "")
    t.close()
    return t.root


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def label_text(node: Node) -> Tuple[str, bool]:
    """(the label's words, whether it carries a required marker). Markers ("*", "Required", "(required)") are left out of the words,
    and so are controls, scripts, icons and templates inside the label."""
    marked = [False]

    def walk(n: Node) -> str:
        if n.tag in ("script", "style", "svg", "template", "input", "select", "textarea", "button"):
            return ""
        parts = [c if isinstance(c, str) else walk(c) for c in n.children]
        text = "".join(parts)
        if n is not node and _MARKER.match(_clean(text)):
            marked[0] = True
            return " "
        return text

    words = _clean(walk(node))
    while words[-1:] in ("*", "✱"):
        marked[0] = True
        words = words[:-1].rstrip()
    return words, marked[0]


def _hidden_class(n: Node, v: Vendor) -> bool:
    cls = n.get("class").split()
    return any(c in v.hidden_classes for c in cls) and not any(_RESPONSIVE.match(c) for c in cls)


def concealed(el: Node, v: Vendor) -> bool:
    """Not something a person sees on the page: inside a <template>, or it or a wrapper is hidden. A file input is judged only by
    its wrappers (upload buttons hide the input itself)."""
    for n in [el, *el.ancestors()]:
        if n.tag == "template":
            return True
        if n is el and el.get("type").lower() == "file":
            continue
        if "hidden" in n.attrs or n.get("aria-hidden") == "true" or _hidden_class(n, v) or \
                (v.style_hides and _CONCEALED_STYLE.search(n.get("style"))):
            return True
    return False


class _Page:
    def __init__(self, root: Node):
        self.by_id: Dict[str, Node] = {}
        self.label_for: Dict[str, Node] = {}
        for n in root.walk():
            if n.get("id") and n.get("id") not in self.by_id and not any(a.tag == "template" for a in n.ancestors()):
                self.by_id[n.get("id")] = n
            if n.tag == "label" and n.get("for"):
                self.label_for.setdefault(n.get("for"), n)

    def own_label(self, el: Node) -> Tuple[str, bool]:
        lab = self.label_for.get(el.get("id")) if el.get("id") else None
        if lab is None:
            lab = next((a for a in el.ancestors() if a.tag == "label"), None)
        if lab is not None:
            words, marked = label_text(lab)
            if words:
                return words, marked
        refs = [self.by_id[i] for i in el.get("aria-labelledby").split() if i in self.by_id]
        if refs:
            texts = [label_text(r) for r in refs]
            return _clean(" ".join(t for t, _ in texts)), any(m for _, m in texts)
        return _clean(el.get("aria-label")), False

    def group(self, el: Node) -> Tuple[Optional[Node], str, bool]:
        """The closest labelled fieldset or role=group around `el`: (the element, its label, whether that label is marked)."""
        for a in el.ancestors():
            if a.tag == "fieldset":
                legend = next((c for c in a.children if isinstance(c, Node) and c.tag == "legend"), None)
                if legend is not None:
                    words, marked = label_text(legend)
                    if words:
                        return a, words, marked
            if a.get("role") in ("group", "radiogroup"):
                refs = [self.by_id[i] for i in a.get("aria-labelledby").split() if i in self.by_id]
                texts = [label_text(r) for r in refs] or ([(_clean(a.get("aria-label")), False)] if a.get("aria-label") else [])
                words = _clean(" ".join(t for t, _ in texts))
                if words:
                    return a, words, any(m for _, m in texts)
        return None, "", False


def _form_root(root: Node, v: Vendor) -> Optional[Node]:
    for n in root.walk():
        if n.tag == "form" and (not v.form_id or n.get("id") == v.form_id):
            return n
    return None


def _kind_of(el: Node) -> str:
    if el.tag == "textarea":
        return "textarea"
    if el.tag == "select":
        return "multiselect" if "multiple" in el.attrs else "select"
    t = el.get("type").lower() or "text"
    if t == "file":
        return "file"
    return "text" if t in _TEXT_TYPES else "other"


def _options(sel: Node, v: Vendor) -> List[str]:
    out = []
    for o in sel.walk():
        if o.tag == "option" and o.get("value") != "" and "disabled" not in o.attrs and \
                not (v.no_choice and re.fullmatch(v.no_choice, o.get("value"))):
            out.append(label_text(o)[0])
    return out


def read(html: str, v: Vendor) -> List[Question]:
    """The form's questions in page order. Raises RuntimeError when the page has no such form."""
    root = parse(html)
    form = _form_root(root, v)
    if form is None:
        raise RuntimeError("the page has no application form")
    page = _Page(root)
    skip = re.compile(v.skip_ids) if v.skip_ids else None
    drop = re.compile(v.drop_optional) if v.drop_optional else None
    controls = []
    for el in form.walk():
        if v.upload_attr and el.get(v.upload_attr) and not any(
                n.tag == "input" and n.get("type").lower() == "file" and not any(a.tag == "template" for a in n.ancestors())
                for n in el.walk()):
            lab = next((n for n in el.walk() if n.tag == "label" and n.get("for")), None)
            if lab is not None:              # the upload field as the page's script completes it: a file input with the label's id
                req = {"required": ""} if el.get(v.upload_attr) == "true" else {}
                controls.append(Node("input", {"type": "file", "id": lab.get("for"), **req}, el))
            continue
        if el.tag not in ("input", "select", "textarea"):
            continue
        typ = el.get("type").lower() if el.tag == "input" else el.tag
        if typ in _NOT_ASKED or "disabled" in el.attrs or (skip and skip.search(el.get("id"))):
            continue
        if any(a.tag == "template" for a in el.ancestors()):
            continue
        controls.append(el)

    def mandatory(el: Node) -> bool:
        return bool(v.mandatory_attr) and any(a.get(v.mandatory_attr) == "true" for a in [el, *el.ancestors()])

    out: List[Question] = []
    done: set = set()
    for el in controls:
        if id(el) in done:
            continue
        typ = el.get("type").lower() if el.tag == "input" else el.tag
        box, glabel, gmarked = page.group(el)
        members = [c for c in controls if el.get("name") and c.get("name") == el.get("name") and c.get("type").lower() == typ]
        if typ == "radio" or (typ == "checkbox" and len(members) > 1):
            members = members or [el]
            done.update(id(c) for c in members)
            seen = [c for c in members if not concealed(c, v)]
            opts = [page.own_label(c)[0] for c in members]
            required = gmarked or mandatory(el) or any("required" in c.attrs or c.get("aria-required") == "true" for c in members)
            if not seen and (box is None or concealed(box, v)):
                continue
            label = glabel or el.get("name")
            if not seen:
                out.append(Question(label, required, "other", el.get("name"), opts, ftype=typ))
                continue
            values = [c.get("value") for c in members]
            if [o.lower() for o in opts] in (["yes", "no"], ["no", "yes"]) and typ == "radio":
                kind = "bool"
            else:
                kind = "select" if typ == "radio" else "multiselect"
            if values == opts:
                widget = "radio" if typ == "radio" else "checkboxes"
                if kind == "bool":
                    kind = "select"
            elif box is not None:
                widget = "group"
            else:
                out.append(Question(label, required, "other", el.get("name"), opts, ftype=typ))
                continue
            out.append(Question(label, required, kind, el.get("name"), opts, ftype=typ, widget=widget))
            continue
        if concealed(el, v):
            continue
        if box is not None and box.get("role") in ("group", "radiogroup"):
            parts = [c for c in controls if box in c.ancestors()]
            if len({c.tag for c in parts}) > 1:
                done.update(id(c) for c in parts)
                req = gmarked or mandatory(el) or any("required" in c.attrs for c in parts)
                out.append(Question(glabel, req, "other", el.get("id") or el.get("name"), ftype="compound"))
                continue
        own, marked = page.own_label(el)
        if box is not None and glabel and (not own or (len(own.split()) == 1 and glabel.lower() not in own.lower())):
            label = f"{own} {glabel.lower()}".strip() if own else glabel
        else:
            label = own or glabel or el.get("placeholder") or el.get("name")
        required = marked or gmarked or mandatory(el) or "required" in el.attrs or el.get("aria-required") == "true"
        name = el.get("id") or el.get("name")
        if not required and drop and (drop.search(el.get("name")) or drop.search(el.get("id"))):
            continue
        kind = "checkbox" if typ == "checkbox" else _kind_of(el)
        hints = {"autocomplete": el.get("autocomplete")} if el.get("autocomplete") else {}
        out.append(Question(label, required, kind, name, _options(el, v) if el.tag == "select" else [], ftype=typ, hints=hints))
    return out
