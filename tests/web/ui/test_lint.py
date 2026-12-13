"""The lint helper itself must catch what the page tests rely on it to catch."""
from __future__ import annotations

import unittest

from .lint import assert_clean_fragment, assert_no_injection, lint

GOOD = ('<!doctype html><html><body><nav><a href="/">x</a></nav><main><h1>T</h1><label for="a">A</label><input id="a">'
        '<button><svg><use href="#i"/></svg>Go</button><img src="/x.png" alt=""></main></body></html>')


class LintTest(unittest.TestCase):
    def test_good_page_is_clean(self):
        self.assertEqual(lint(GOOD), [])

    def test_catches_each_problem(self):
        cases = {
            "<div><p>x</div>": "mismatched",
            "<p>x": "unclosed",
            '<p id="a"></p><p id="a"></p>': "duplicate id",
            '<input name="q">': "unlabelled",
            "<button></button>": "button without",
            '<img src="x">': "without alt",
            '<p style="color:red"></p>': "style=",
            '<p onclick="x"></p>': "inline handler",
            "<script>alert(1)</script>": "inline <script>",
            "<style>p{}</style>": "<style>",
            "<div/>": "self-closing",
        }
        for html, needle in cases.items():
            with self.subTest(html=html):
                self.assertTrue(any(needle in e for e in lint(html, page=False)), lint(html, page=False))

    def test_page_level_checks(self):
        errs = lint("<main><h1>a</h1><h1>b</h1></main>")
        self.assertTrue(any("exactly one <h1>" in e for e in errs))
        self.assertTrue(any("<nav>" in e for e in errs))
        self.assertTrue(any("doctype" in e for e in errs))

    def test_wrapped_and_aria_labels_count(self):
        assert_clean_fragment('<label>Q <input name="q"></label><select aria-label="S"></select><input type="hidden" name="h">')

    def test_injection_detector(self):
        with self.assertRaises(AssertionError):
            assert_no_injection("<p><script>alert(1)</script></p>")
        with self.assertRaises(AssertionError):
            assert_no_injection('<p>"\'><img src=x onerror=1></p>')
        with self.assertRaises(AssertionError):
            assert_no_injection("<p>&amp;</p>")
        assert_no_injection("<p>&lt;script&gt; &amp;amp;</p>")


if __name__ == "__main__":
    unittest.main()
