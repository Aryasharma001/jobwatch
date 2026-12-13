"""Welcome page (/welcome): preview scenarios, markup lint, CSS coverage, the one CTA, honest limits, escaping.

Also hosts the small helpers the other first-run/profile/settings page tests import (functions only, so nothing is collected twice):
scenario_pages() fetches paths from the mock-data preview, assert_ledger_page() runs the markup and CSS gates on a full page.
"""
from __future__ import annotations

import re
import unittest
from typing import Dict, Iterable, List, Tuple

from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import welcome as view

from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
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
    used on the page exists in the CSS bundle, and the Ledger shell (not the legacy one)."""
    assert_clean_page(html)
    test.assertNotRegex(html, r"\sstyle=", where)
    test.assertEqual(unstyled_classes(html), [], where)
    test.assertIn('data-region="main"', html, where)
    test.assertNotIn("/static/app.js", html, where)


class WelcomeScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/welcome"])

    def test_every_scenario_renders_clean(self):
        for (sc, path), (status, headers, body) in self.pages.items():
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("cache-control") or headers.get("Cache-Control"), "no-store")
                assert_ledger_page(self, body, sc)

    def test_one_primary_cta_depends_on_the_profile(self):
        fresh = self.pages[("fresh", "/welcome")][2]
        full = self.pages[("full", "/welcome")][2]
        main = lambda b: b.split('<main', 1)[1].split("</main>", 1)[0]   # noqa: E731
        self.assertEqual(main(fresh).count("btn--primary"), 1)
        self.assertEqual(main(full).count("btn--primary"), 1)
        self.assertRegex(main(fresh), r'<a href="/onboarding" class="btn btn--primary">')
        self.assertRegex(main(full), r'<a href="/" class="btn btn--primary">')
        self.assertNotIn("Create my profile", full)

    def test_four_numbered_steps_setup_and_limits(self):
        body = self.pages[("fresh", "/welcome")][2]
        self.assertEqual(body.count('class="welcome__step"'), 4)
        for n in ("01", "02", "03", "04"):
            self.assertIn('aria-hidden="true">%s<' % n, body)
        for text in ("Create your profile", "First market sweep", "Review the ranked list", "Auto applies for you",
                     "Optimal setup", "Add your resume path", "Fill the answers bank once", "Pick Review before Auto",
                     "Set a daily cap", "Choose how many at once", "What it cannot do"):
            self.assertIn(text, body)
        # the legacy honest-limits wording
        self.assertIn("Sites that need a CAPTCHA, an emailed security code or a login come to you", body)
        self.assertIn("LinkedIn, Naukri, Indeed and similar sites are never scraped", body)
        self.assertIn("decline to self-identify", body)
        self.assertIn("312 companies", body)          # the preview registry size, a real number


class WelcomeView(unittest.TestCase):
    def test_fmt_interval(self):
        for minutes, want in ((15, "15 minutes"), (1, "minute"), (60, "hour"), (180, "3 hours"), (90, "90 minutes"),
                              (2.5, "2.5 minutes"), ("x", "few minutes"), (None, "few minutes")):
            self.assertEqual(view.fmt_interval(minutes), want)

    def test_vm_uses_only_real_numbers(self):
        p = Profile(interval_minutes=20, market_interval_minutes=180)
        for size in (None, 0, -3, True, "7"):
            self.assertIsNone(view.welcome_vm(p, False, size).market_size, size)
        vm = view.welcome_vm(p, True, 7)
        self.assertEqual((vm.market_size, vm.watch_every, vm.market_every, vm.has_profile), (7, "20 minutes", "3 hours", True))
        html = view.render(Ctx(), view.welcome_vm(p, False, None))
        self.assertIn("the companies in its built-in registry", html)
        self.assertIn("every 20 minutes", html)

    def test_hostile_flash_is_escaped(self):
        html = view.render(Ctx(token="t", flash=hostile("flash"), flash_kind="warn"), view.WelcomeVM())
        assert_clean_page(html)
        assert_no_injection(html)


if __name__ == "__main__":
    unittest.main()
