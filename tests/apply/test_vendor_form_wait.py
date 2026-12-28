"""The wait for a form after the page opens: it must end as soon as a form or control a person can see is there. On the recorded
Teamtailor page the first `form, input` in the page is a checkbox inside a closed dialog, so waiting for that selector used up the
whole 30 seconds. Runs with JOBWATCH_BROWSER=1 against tests/apply/fixtures/html served on 127.0.0.1 only."""
from __future__ import annotations

import time
import unittest

from jobwatch.apply import runner
from tests.apply._vendor import ENABLED, LocalPages
from tests.apply.test_vendor_teamtailor import JOB, RULES, without_work_authorisation


class SelectorTests(unittest.TestCase):
    def test_every_part_of_the_wait_asks_for_a_visible_element(self):
        parts = [p.strip() for p in runner.FORM_SHOWN_SELECTOR.split(",")]
        self.assertEqual(parts, ["form:visible", "input:visible", "textarea:visible", "select:visible"])


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowserTests(LocalPages):
    page = "teamtailor_form.html"

    def test_the_old_selector_waits_on_a_hidden_box_and_the_new_one_returns_at_once(self):
        with self.browser_page(self.page) as p:
            self.assertFalse(p.locator("form, input").first.is_visible())
            with self.assertRaises(Exception):
                p.wait_for_selector("form, input", timeout=1500)
            start = time.monotonic()
            el = p.wait_for_selector(runner.FORM_SHOWN_SELECTOR, timeout=30000)
            self.assertLess(time.monotonic() - start, 2.0)
            self.assertTrue(el.is_visible())

    def test_a_whole_run_no_longer_spends_thirty_seconds_waiting(self):
        self.patches(self.page, without_work_authorisation())
        start = time.monotonic()
        status, _note = runner.run_apply(JOB, self.answers(rules=RULES), auto_submit=True, headless=True)
        self.assertEqual(status, "FILLED")
        self.assertLess(time.monotonic() - start, 25.0)


if __name__ == "__main__":
    unittest.main()
