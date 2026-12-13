"""The "Why forms need you" section of Needs you: attempts of the last 30 days, with data, empty, hostile text, and CSS coverage."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import needs as view

from tests.web.helpers import WebBase
from tests.web.pages.test_needs import assert_classes_styled
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile


def section(html: str) -> str:
    return html.split('id="needs-why"', 1)[1].split("</section>", 1)[0]


class WhyPage(WebBase):
    def setUp(self):
        super().setUp()
        self.jid = self.add_job(1, "Backend Engineer")

    def attempt(self, codes, completed=False, vendor="greenhouse", questions=(), req=(1, 2), every=(2, 4)):
        self.store.add_attempt(self.jid, "extension", vendor, completed, codes, list(questions), req[0], req[1], every[0], every[1])

    def page(self):
        status, _h, body = self.get("/needs-you")
        self.assertEqual(status, 200)
        return body

    def test_empty_state_reads_correctly(self):
        body = self.page()
        assert_clean_page(body)
        text = section(body)
        self.assertIn("Why forms need you", body)
        self.assertIn("No applications tried in the last 30 days.", text)
        self.assertNotIn("<table", text)
        assert_classes_styled(self, body)

    def test_section_with_data(self):
        for _ in range(3):
            self.attempt(["captcha"], vendor="greenhouse", questions=["Favourite colour?"])
        self.attempt(["missing_required:unknown question", "missing_required:essay / free text"], vendor="lever",
                     questions=["Favourite colour?", "Shoe size?"], req=(0, 2), every=(1, 4))
        self.attempt([], completed=True, vendor="greenhouse", req=(2, 2), every=(4, 4))
        body = self.page()
        assert_clean_page(body)
        text = section(body)
        for want in ("A CAPTCHA only you can solve", "Required question jobwatch did not recognise",
                     "Required question: essay / free text", "greenhouse", "lever", "Favourite colour?", "Shoe size?"):
            self.assertIn(want, text)
        self.assertRegex(text, r"Tried</dt><dd[^>]*>5<")
        self.assertRegex(text, r"Finished without you</dt><dd[^>]*>1<")
        self.assertRegex(text, r"Required fields answered</dt><dd[^>]*>50%<")
        self.assertRegex(text, r"All fields answered</dt><dd[^>]*>55%<")
        self.assertLess(text.index("A CAPTCHA only you can solve"), text.index("Required question jobwatch did not recognise"))
        assert_classes_styled(self, body)

    def test_the_section_shows_on_the_page_with_waiting_jobs_too(self):
        self.store.set_application(self.jid, "NEEDS_HUMAN", "missing: Why? [essay / free text (never invented)]")
        self.attempt(["captcha"])
        body = self.page()
        self.assertIn("<article", body)
        self.assertIn("A CAPTCHA only you can solve", section(body))
        assert_clean_page(body)
        assert_classes_styled(self, body)

    def test_only_the_last_30_days_count(self):
        self.attempt(["captcha"])
        self.attempt(["no_browser"])
        old = (datetime.now() - timedelta(days=45)).isoformat(timespec="seconds")
        self.store._conn.execute("UPDATE apply_attempts SET time=? WHERE reasons LIKE '%no_browser%'", (old,))
        text = section(self.page())
        self.assertIn("A CAPTCHA only you can solve", text)
        self.assertNotIn("No browser was available", text)

    def test_all_attempts_finished_without_you(self):
        self.attempt([], completed=True, req=(1, 1), every=(1, 1))
        text = section(self.page())
        self.assertIn("Every application in the last 30 days finished without you.", text)
        self.assertNotIn("<table", text)

    def test_no_required_fields_reads_as_none_yet(self):
        self.attempt(["other"], req=(0, 0), every=(0, 0))
        self.assertRegex(section(self.page()), r"Required fields answered</dt><dd[^>]*>none yet<")

    def test_hostile_labels_are_escaped(self):
        self.attempt(["missing_required:unknown question"], vendor="greenhouse", questions=[hostile("q")])
        body = self.page()
        assert_no_injection(body)
        assert_clean_page(body)


class WhyView(unittest.TestCase):
    def test_every_reason_code_has_text(self):
        from jobwatch.ext import reasons
        for code in reasons.FIXED_CODES:
            self.assertIn(code, view.REASON_TEXT)
            self.assertNotEqual(view.reason_text(code), code)

    def test_missing_required_text(self):
        self.assertEqual(view.reason_text("missing_required:unknown question"), "Required question jobwatch did not recognise")
        self.assertEqual(view.reason_text("missing_required:consent box"), "Required question: consent box")
        self.assertEqual(view.reason_text("surprise"), "surprise")

    def test_render_without_why_data_uses_the_empty_state(self):
        out = str(view.render(Ctx(token="tok", path="/needs-you"), view.NeedsVM()))
        self.assertIn("No applications tried in the last 30 days.", out)


if __name__ == "__main__":
    unittest.main()
