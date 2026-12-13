"""ui/html.py: escaping by construction."""
from __future__ import annotations

import unittest

from jobwatch.web.ui.html import Markup, attrs, classes, el, esc, join, safe_url, tpl


class EscTest(unittest.TestCase):
    def test_escapes_text_and_quotes(self):
        self.assertEqual(esc("<a href='x'>&\""), "&lt;a href=&#x27;x&#x27;&gt;&amp;&quot;")

    def test_markup_passes_and_none_is_empty(self):
        self.assertEqual(esc(Markup("<b>")), "<b>")
        self.assertEqual(esc(None), "")
        self.assertIsInstance(esc(3), Markup)

    def test_markup_concatenation_escapes_plain_side(self):
        out = Markup("<b>") + "<i>"
        self.assertEqual(out, "<b>&lt;i&gt;")
        self.assertIsInstance(out, Markup)
        self.assertEqual("<i>" + Markup("<b>"), "&lt;i&gt;<b>")


class TplTest(unittest.TestCase):
    def test_substitutes_and_escapes(self):
        self.assertEqual(tpl("<p>{a} {b}</p>", a="<x>", b=Markup("<y>")), "<p>&lt;x&gt; <y></p>")

    def test_none_lists_and_braces(self):
        self.assertEqual(tpl("{a}|{b}|{{c}}", a=None, b=["<", Markup("<br>"), 1]), "|&lt;<br>1|{c}")

    def test_unknown_name_raises(self):
        with self.assertRaises(KeyError):
            tpl("{missing}")


class ElTest(unittest.TestCase):
    def test_attribute_mapping_and_bools(self):
        out = el("input", type="checkbox", class_="c", data_key_action="save", aria_label="L", checked=True, disabled=False,
                 for_=None)
        self.assertEqual(out, '<input type="checkbox" class="c" data-key-action="save" aria-label="L" checked>')

    def test_children_escape_and_flatten(self):
        self.assertEqual(el("p", "<x>", [Markup("<b>y</b>"), None, ["z"]]), "<p>&lt;x&gt;<b>y</b>z</p>")

    def test_attribute_values_escaped(self):
        self.assertEqual(el("a", "t", title='"><img src=x onerror=1>'),
                         '<a title="&quot;&gt;&lt;img src=x onerror=1&gt;">t</a>')

    def test_refuses_handlers_style_and_scripts(self):
        for bad in ({"onclick": "x"}, {"style": "color:red"}, {"ONLOAD": "x"}):
            with self.assertRaises(ValueError):
                el("div", **bad)
        with self.assertRaises(ValueError):
            el("script", "alert(1)")
        with self.assertRaises(ValueError):
            el("img src=x", "")
        with self.assertRaises(ValueError):
            el("br", "child")

    def test_unsafe_urls_neutralised(self):
        for url in ("javascript:alert(1)", " JaVaScRiPt:alert(1)", "java\nscript:x", "data:text/html,x", "vbscript:x", "//evil.example.com"):
            self.assertEqual(safe_url(url), "#", url)
            self.assertIn('href="#"', el("a", "x", href=url))
        for url in ("/jobs?tier=all", "https://example.com/a?b=1&c=2", "mailto:you@example.com", "#main", "page.html"):
            self.assertEqual(safe_url(url), url)
        self.assertIn('action="#"', el("form", "", action="javascript:x"))

    def test_join_and_classes(self):
        self.assertEqual(join(["<a>", Markup("<b>")], ", "), "&lt;a&gt;, <b>")
        self.assertEqual(classes("a", "", None, "b"), "a b")
        self.assertEqual(attrs(x=None, y=True), " y")


if __name__ == "__main__":
    unittest.main()
