"""Helpers the page tests share (functions only, so nothing is collected twice): scenario_pages() fetches paths from the mock-data
preview, assert_ledger_page() runs the markup and CSS gates on a full page, assert_post_forms_carry_csrf(), form_fields() reads
a form the way a browser submits it, assert_classes_styled()."""
from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from typing import Dict, Iterable, List, Tuple

from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page
from tests.web.ui.test_css import _Classes, bundle, strip_comments

SCENARIOS = ("full", "empty", "fresh")


def scenario_pages(paths: Iterable[str], scenarios: Iterable[str] = SCENARIOS) -> Dict[Tuple[str, str], Tuple[int, dict, str]]:
    """{(scenario, path): (status, headers, body)} from the offline preview server (no sweeps, no network, no browser)."""
    out = {}
    for sc in scenarios:
        with Preview(sc) as p:
            for path in paths:
                out[(sc, path)] = p.get(path)
    return out


def unstyled_classes(html: str) -> List[str]:
    p = _Classes()
    p.feed(html)
    css = strip_comments(bundle())
    return sorted(c for c in p.found if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))


def assert_ledger_page(test: unittest.TestCase, html: str, where: str = "") -> None:
    """Markup lint (balanced, one h1, landmarks, labels, unique ids, no inline script/style/handlers), no style=, every class
    used on the page exists in the CSS bundle, and the Ledger shell."""
    assert_clean_page(html)
    test.assertNotRegex(html, r"\sstyle=", where)
    test.assertEqual(unstyled_classes(html), [], where)
    test.assertIn('data-region="main"', html, where)
    test.assertNotIn("/static/app.js", html, where)


def assert_classes_styled(test: unittest.TestCase, html: str) -> None:
    css = strip_comments(bundle())
    used = {c for m in re.findall(r'\sclass="([^"]*)"', html) for c in m.split()}
    missing = sorted(c for c in used if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))
    test.assertEqual(missing, [], "classes with no rule in the css bundle")


class PostForms(HTMLParser):
    """Every POST form's action and whether a csrf field sits inside it."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: List[Dict[str, object]] = []
        self.cur = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.cur = {"action": a.get("action"), "method": (a.get("method") or "get").lower(), "csrf": False}
            self.forms.append(self.cur)
        elif tag == "input" and self.cur is not None and a.get("name") == "csrf" and a.get("value"):
            self.cur["csrf"] = True

    def handle_endtag(self, tag):
        if tag == "form":
            self.cur = None


def assert_post_forms_carry_csrf(test: unittest.TestCase, html: str) -> List[str]:
    p = PostForms()
    p.feed(html)
    posts = [f for f in p.forms if f["method"] == "post"]
    for f in posts:
        test.assertTrue(f["csrf"], f["action"])
    return [str(f["action"]) for f in posts]


class FormFields(HTMLParser):
    """Collect the successful controls of the form whose action matches, the way a browser would submit them."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action, self.inside, self.fields = action, False, {}   # type: str, bool, Dict[str, List[str]]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
        elif self.inside and tag in ("input", "select", "textarea") and a.get("name"):
            if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                return
            self.fields.setdefault(a["name"], []).append(a.get("value") or "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


def form_fields(html: str, action: str) -> Dict[str, List[str]]:
    p = FormFields(action)
    p.feed(html)
    return p.fields
