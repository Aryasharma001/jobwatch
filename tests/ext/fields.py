"""Turns the recorded apply-form fixtures into the `fields` list the browser extension sends to POST /api/ext/plan."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

HTML_DIR = Path(__file__).resolve().parent.parent / "apply" / "fixtures" / "html"
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_TEXT_KINDS = {"", "text", "email", "tel", "url", "number", "search"}


class Node:
    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"]):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: List[Any] = []

    @property
    def cls(self) -> List[str]:
        return self.attrs.get("class", "").split()


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag not in _VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.cur = self.cur.parent

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def _walk(n: Node) -> Iterator[Node]:
    for c in n.children:
        if isinstance(c, Node):
            yield c
            yield from _walk(c)


def _text(n: Node) -> str:
    out: List[str] = []
    for c in n.children:
        if isinstance(c, str):
            out.append(c)
        elif c.tag not in ("script", "style", "select", "option", "textarea"):
            out.append(_text(c))
    return " ".join(out)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("*", " ").replace("✱", " ")).strip()


def _starred(s: str) -> bool:
    return "*" in s or "✱" in s


def _first(n: Node, pred) -> Optional[Node]:
    return next((x for x in _walk(n) if pred(x)), None)


def _ancestors(n: Node) -> Iterator[Node]:
    a = n.parent
    while a is not None:
        yield a
        a = a.parent


class _Form:
    def __init__(self, html: str):
        t = _Tree()
        t.feed(html)
        self.root = t.root
        self.form = _first(self.root, lambda x: x.tag == "form")
        self.by_id = {x.attrs["id"]: x for x in _walk(self.root) if x.attrs.get("id")}
        self.label_for = {x.attrs["for"]: x for x in _walk(self.root) if x.tag == "label" and x.attrs.get("for")}

    def question_text(self, n: Node, choice: bool) -> str:
        """Raw text of the question a control belongs to (stars kept so `required` can be read from it)."""
        if not choice and n.attrs.get("id") in self.label_for:
            return _text(self.label_for[n.attrs["id"]])
        if n.attrs.get("aria-labelledby") in self.by_id:
            return _text(self.by_id[n.attrs["aria-labelledby"]])
        for a in _ancestors(n):
            if a.tag == "fieldset":
                lg = next((c for c in a.children if isinstance(c, Node) and c.tag == "legend"), None)
                if lg is not None:
                    return _text(lg)
            if a.tag == "label" and not choice:
                inner = _first(a, lambda x: "application-label" in x.cls)
                return _text(inner if inner is not None else a)
            if {"field", "application-question"} & set(a.cls):
                lab = _first(a, lambda x: "application-label" in x.cls) or _first(a, lambda x: x.tag in ("label", "legend"))
                return _text(lab) if lab is not None and (not choice or lab.tag != "label") else ""
        return ""

    def choice_text(self, n: Node) -> str:
        if n.attrs.get("id") in self.label_for:
            return _clean(_text(self.label_for[n.attrs["id"]]))
        lab = next((a for a in _ancestors(n) if a.tag == "label"), None)
        if lab is None or _first(lab, lambda x: "application-label" in x.cls) is not None:
            return n.attrs.get("value", "")
        return _clean(_text(lab))


def _signals(n: Node, label: str) -> Dict[str, str]:
    a = n.attrs
    return {"label": label, "aria": a.get("aria-label", ""), "placeholder": a.get("placeholder", ""), "name": a.get("name", ""),
            "id": a.get("id", ""), "autocomplete": a.get("autocomplete", ""), "legend": "", "section": ""}


def fields_from_html(html: str) -> List[Dict[str, Any]]:
    f = _Form(html)
    out: List[Dict[str, Any]] = []
    groups: Dict[str, Dict[str, Any]] = {}

    def add(n: Node, kind: str, raw_label: str, options=(), required: bool = False, multiple: bool = False) -> Dict[str, Any]:
        label = _clean(raw_label)
        fd = {"ref": n.attrs.get("id") or n.attrs.get("name") or f"f{len(out)}", "label": label, "signals": _signals(n, label),
              "kind": kind, "type": n.attrs.get("type", n.tag), "required": required or _starred(raw_label) or "required" in n.attrs,
              "options": list(options), "accept": n.attrs.get("accept", ""), "multiple": multiple}
        out.append(fd)
        return fd

    for n in _walk(f.form):
        t = n.attrs.get("type", "").lower()
        if n.tag == "div" and "yesno" in n.cls:
            opts = [{"value": _text(b).strip(), "text": _text(b).strip()} for b in _walk(n) if b.tag == "button"]
            add(n, "radio", f.question_text(n, False), opts)
        elif n.tag == "input" and t in ("radio", "checkbox"):
            name = n.attrs.get("name", "")
            opt = {"value": n.attrs.get("value", ""), "text": f.choice_text(n)}
            if name in groups:
                groups[name]["options"].append(opt)
                groups[name]["required"] = groups[name]["required"] or "required" in n.attrs
                continue
            groups[name] = add(n, t, f.question_text(n, True), [opt], multiple=t == "checkbox")
            groups[name]["ref"] = name
        elif n.tag == "input" and t not in ("hidden", "submit", "button"):
            shell = next((a for a in _ancestors(n) if "select-shell" in a.cls), None)
            raw = f.question_text(n, False)
            if shell is not None:
                opts = [{"value": _clean(_text(o)), "text": _clean(_text(o))} for o in _walk(shell) if o.attrs.get("role") == "option"]
                multi = shell.attrs.get("data-multi") == "true"
                add(n, "multiselect" if multi else "select", raw, opts, multiple=multi)
            elif t == "file":
                add(n, "file", raw)
            else:
                add(n, "text" if t in _TEXT_KINDS else ("date" if t == "date" else "other"), raw)
        elif n.tag == "textarea":
            add(n, "textarea", f.question_text(n, False))
        elif n.tag == "select":
            opts = [{"value": o.attrs.get("value", _clean(_text(o))), "text": _clean(_text(o))} for o in _walk(n) if o.tag == "option"]
            multi = "multiple" in n.attrs
            add(n, "multiselect" if multi else "select", f.question_text(n, False), opts, multiple=multi)
    for fd in out:
        if fd["kind"] == "checkbox" and len(fd["options"]) == 1 and not fd["label"]:
            fd["label"] = fd["signals"]["label"] = fd["options"][0]["text"]
    return out


def fixture_fields(name: str) -> List[Dict[str, Any]]:
    return fields_from_html((HTML_DIR / f"{name}_form.html").read_text(encoding="utf-8"))
