"""Markup lint and hostile-data helpers shared by the UI kit tests and, later, the page tests.

    assert_clean_page(html)      full document: balanced tags, one <h1>, main + nav landmarks, unique ids, labelled
                                 controls, named buttons, <img alt>, no style=, no <style>, no inline script, no on*=
    assert_clean_fragment(html)  the same checks minus the document-level ones (h1 count, landmarks)
    HOSTILE / hostile(label)     strings that must come out escaped; assert_no_injection(html) proves they did
"""
from __future__ import annotations

from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
LABELABLE = {"input", "select", "textarea", "meter", "progress"}
NO_LABEL_TYPES = {"hidden", "submit", "button", "reset", "image"}

HOSTILE_SCRIPT = "<script>alert(1)</script>"
HOSTILE_ATTR = "\"'><img src=x onerror=1>"
HOSTILE_AMP = "&amp;"
HOSTILE = (HOSTILE_SCRIPT, HOSTILE_ATTR, HOSTILE_AMP)


def hostile(label: str = "x") -> str:
    """One string carrying every hostile pattern, tagged with a label so a failure points at the field."""
    return "%s %s %s %s" % (label, HOSTILE_SCRIPT, HOSTILE_ATTR, HOSTILE_AMP)


class _Node:
    __slots__ = ("tag", "attrs", "text", "parent")

    def __init__(self, tag: str, attrs: Dict[str, Optional[str]], parent: "Optional[_Node]") -> None:
        self.tag, self.attrs, self.text, self.parent = tag, attrs, [], parent


class _Linter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.errors: List[str] = []
        self.stack: List[_Node] = []
        self.ids: Dict[str, int] = {}
        self.label_for: set = set()
        self.controls: List[Tuple[_Node, bool]] = []    # (node, inside a <label>)
        self.buttons: List[_Node] = []
        self.counts: Dict[str, int] = {}
        self.script_text: List[str] = []
        self.doctype = False

    # parsing ---------------------------------------------------------------------------------------------
    def handle_decl(self, decl: str) -> None:
        if decl.lower().startswith("doctype"):
            self.doctype = True

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self._open(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self._open(tag, attrs, self_closing=True)

    def _open(self, tag: str, attrs: List[Tuple[str, Optional[str]]], self_closing: bool) -> None:
        a = dict(attrs)
        self.counts[tag] = self.counts.get(tag, 0) + 1
        for name, _value in attrs:
            low = name.lower()
            if low.startswith("on"):
                self.errors.append("inline handler %s= on <%s>" % (name, tag))
            if low == "style":
                self.errors.append("style= attribute on <%s>" % tag)
        if tag == "style":
            self.errors.append("<style> element")
        if tag == "script" and not a.get("src"):
            self.errors.append("inline <script> without src")
        if tag == "img" and "alt" not in a:
            self.errors.append("<img> without alt")
        if "id" in a and a["id"] is not None:
            self.ids[a["id"]] = self.ids.get(a["id"], 0) + 1
        if tag == "label" and a.get("for"):
            self.label_for.add(a["for"])
        node = _Node(tag, a, self.stack[-1] if self.stack else None)
        if tag in LABELABLE and not (tag == "input" and (a.get("type") or "text").lower() in NO_LABEL_TYPES):
            self.controls.append((node, any(n.tag == "label" for n in self.stack)))
        if tag == "button":
            self.buttons.append(node)
        if tag in VOID or self_closing and self._in_svg():
            return
        if self_closing:
            self.errors.append("self-closing non-void <%s/> outside svg" % tag)
            return
        self.stack.append(node)

    def _in_svg(self) -> bool:
        return any(n.tag == "svg" for n in self.stack)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            self.errors.append("end tag for void <%s>" % tag)
            return
        if not self.stack:
            self.errors.append("stray </%s>" % tag)
            return
        if self.stack[-1].tag != tag:
            self.errors.append("mismatched </%s>, open <%s>" % (tag, self.stack[-1].tag))
            if any(n.tag == tag for n in self.stack):
                while self.stack and self.stack[-1].tag != tag:
                    self.stack.pop()
                self.stack.pop()
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1].tag == "script" and data.strip():
            self.script_text.append(data.strip()[:40])
        for n in self.stack:
            n.text.append(data)

    # checks ----------------------------------------------------------------------------------------------
    def finish(self, page: bool) -> List[str]:
        errs = list(self.errors)
        if self.stack:
            errs.append("unclosed: " + ", ".join("<%s>" % n.tag for n in self.stack))
        errs.extend("inline script code: %r" % t for t in self.script_text)
        errs.extend("duplicate id %r (%d times)" % (i, n) for i, n in self.ids.items() if n > 1)
        for node, wrapped in self.controls:
            a = node.attrs
            named = wrapped or a.get("aria-label") or a.get("aria-labelledby") or (a.get("id") in self.label_for)
            if not named:
                errs.append("unlabelled <%s name=%r id=%r>" % (node.tag, a.get("name"), a.get("id")))
        for node in self.buttons:
            a = node.attrs
            if not ("".join(node.text).strip() or a.get("aria-label") or a.get("aria-labelledby") or a.get("title")):
                errs.append("button without an accessible name")
        if page:
            if not self.doctype:
                errs.append("missing <!doctype html>")
            if self.counts.get("h1", 0) != 1:
                errs.append("expected exactly one <h1>, found %d" % self.counts.get("h1", 0))
            if self.counts.get("main", 0) != 1:
                errs.append("expected exactly one <main>, found %d" % self.counts.get("main", 0))
            if not self.counts.get("nav"):
                errs.append("no <nav> landmark")
        return errs


def lint(html: str, page: bool = True) -> List[str]:
    """All problems found in the markup (empty list when clean)."""
    p = _Linter()
    p.feed(html)
    p.close()
    return p.finish(page)


def assert_clean_page(html: str) -> None:
    errs = lint(html, page=True)
    if errs:
        raise AssertionError("markup lint failed:\n  " + "\n  ".join(errs))


def assert_clean_fragment(html: str) -> None:
    errs = lint(html, page=False)
    if errs:
        raise AssertionError("markup lint failed:\n  " + "\n  ".join(errs))


def assert_no_injection(html: str, expect_amp: bool = True) -> None:
    """No hostile pattern survived unescaped: no inline script, no on*= attribute, no injected <img>, and (when the
    hostile "&amp;" was fed in) the ampersand came out re-escaped as "&amp;amp;"."""
    if HOSTILE_SCRIPT in html:
        raise AssertionError("unescaped <script> payload in output")
    if "<img src=x" in html:
        raise AssertionError("unescaped <img> payload in output")
    errs = [e for e in lint(html, page=False) if e.startswith(("inline handler", "inline <script>", "inline script"))]
    if errs:
        raise AssertionError("injection: " + "; ".join(errs))
    if expect_amp and "&amp;amp;" not in html:
        raise AssertionError("a literal '&amp;' in data was not re-escaped")
