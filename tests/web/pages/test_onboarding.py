"""Onboarding (/onboarding): the progressive wizard, every legacy field, the resume path check, escaping, and the POST flow
(saves the profile and answers, starts the first sweep, redirects to /start)."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine, paths
from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import onboarding as view
from jobwatch.web.views._profile_fields import AnswersForm, ProfileForm, answers_form, profile_form

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

FIELDS = ("current_title", "yoe", "past_employers", "families", "locations", "allow_remote", "allow_intern", "exclude_words",
          "auto_mode", "max_apply_per_day", "ans_present", "ans_resume_path", "ans_first_name", "ans_last_name", "ans_email",
          "ans_phone", "ans_city", "ans_country", "ans_notice_days", "ans_expected_ctc", "csrf")


class OnboardingScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/onboarding"])

    def test_every_scenario_renders_clean(self):
        for (sc, _p), (status, _h, body) in self.pages.items():
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc)

    def test_wizard_hooks_and_no_js_fallback(self):
        body = self.pages[("fresh", "/onboarding")][2]
        form = re.search(r'<form method="post" action="/onboarding" class="[^"]*" data-wizard>', body)
        self.assertIsNotNone(form)
        self.assertEqual(body.count("data-wizard-step"), 4)
        self.assertRegex(body, r"<button[^>]*data-wizard-back[^>]*hidden>")      # hidden until JS takes over
        self.assertRegex(body, r"<button[^>]*data-wizard-next[^>]*hidden>")
        self.assertRegex(body, r'<button class="btn btn--primary" type="submit" data-wizard-finish>')
        self.assertRegex(body, r'<nav class="index" data-spy aria-label="Steps">')
        for anchor in ("ob-about", "ob-looking", "ob-details", "ob-applying"):
            self.assertIn('href="#%s"' % anchor, body)
            self.assertIn('id="%s"' % anchor, body)

    def test_every_legacy_field_is_present(self):
        body = self.pages[("fresh", "/onboarding")][2]
        for name in FIELDS:
            self.assertIn('name="%s"' % name, body, name)
        self.assertNotIn('name="domains"', body)
        self.assertNotIn('name="ans_authorized_to_work"', body)       # the short form: the bools live on the profile page

    def test_auto_mode_choice_explained_honestly(self):
        body = self.pages[("fresh", "/onboarding")][2]
        for value in ("off", "review", "auto"):
            self.assertIn('name="auto_mode" value="%s"' % value, body)
        self.assertRegex(body, r'name="auto_mode" value="off" checked')
        self.assertIn("You read it and click Submit.", body)
        self.assertIn("never on a CAPTCHA, and runs several applications at once", body)

    def test_resume_path_check_hooks_and_state(self):
        full, empty = self.pages[("full", "/onboarding")][2], self.pages[("empty", "/onboarding")][2]
        for body in (full, empty):
            self.assertRegex(body, r'<input[^>]*aria-describedby="resume-status"[^>]*data-check-path')
            self.assertRegex(body, r'id="resume-status" data-check-path-status')
        self.assertIn("file found", full)
        self.assertIn("not set", empty)
        self.assertIn("Jordan", full)                                  # answers are prefilled from the bank


class OnboardingView(unittest.TestCase):
    def test_hostile_values_are_escaped(self):
        bad = hostile("v")
        vm = view.OnboardingVM(
            form=ProfileForm(current_title=bad, past_employers=bad, locations=bad, exclude_words=bad, yoe=bad),
            answers=AnswersForm(text={"first_name": bad, "email": bad, "expected_ctc": bad}, resume_path=bad, resume_state="missing"))
        html = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn("file NOT found at that path", html)

    def test_builders(self):
        f = profile_form(Profile(yoe=3.0, past_employers=["Acme Corp", "Example Bank"]), "bogus")
        self.assertEqual((f.mode, f.yoe, f.past_employers), ("off", "3", "Acme Corp, Example Bank"))
        a = answers_form({"authorized_to_work": True, "needs_sponsorship": False, "first_name": None}, "empty")
        self.assertEqual((a.bools["authorized_to_work"], a.bools["needs_sponsorship"], a.bools["adult"]), ("yes", "no", ""))
        self.assertEqual(a.text["first_name"], "")


class OnboardingFlow(WebBase):
    FORM = {"current_title": "Engineer", "yoe": "3", "families": ["backend"], "locations": "Pune", "auto_mode": "review",
            "ans_present": "1", "ans_first_name": "Test", "ans_last_name": "User", "ans_email": "test@example.com"}

    def test_get_marks_welcome_seen(self):
        self.assertFalse(self.store.get_setting("welcome_seen", False))
        self.assertEqual(self.get("/onboarding")[0], 200)
        self.assertTrue(self.store.get_setting("welcome_seen", False))

    def test_post_saves_starts_both_checks_and_redirects_to_start(self):
        paths.profile_path().unlink()
        calls = []
        self.app.scheduler = type("S", (), {"run_now": lambda s, k="watch": calls.append(k),
                                            "status": lambda s: {"running": True, "state": "waiting", "server_time": 1}})()
        s, h, _ = self.post("/onboarding", dict(self.FORM, past_employers=f"{HOSTILE}, Acme Corp"))
        self.assertEqual((s, h["Location"]), (303, "/start"))
        self.assertEqual(calls, ["watch", "market"])
        p = engine.load_profile()
        self.assertEqual((p.yoe, p.families, p.locations, engine.auto_mode(p)), (3.0, ["backend"], ["Pune"], "review"))
        self.assertEqual(p.past_employers, [HOSTILE, "Acme Corp"])
        self.assertEqual((self.apply.answers["first_name"], self.apply.answers["email"]), ("Test", "test@example.com"))
        self.assertNotIn("authorized_to_work", self.apply.answers)     # the short form leaves the yes/no answers alone
        flash = self.page_flash()
        self.assertIn("first market sweep has started", flash)
        body = self.get("/onboarding")[2]
        self.assertNotIn(HOSTILE, body)
        self.assertIn("&lt;script&gt;", body)

    def test_bad_years_go_back_to_onboarding_with_a_warning(self):
        s, h, _ = self.post("/onboarding", dict(self.FORM, yoe="61"))
        self.assertEqual((s, h["Location"]), (303, "/onboarding"))
        self.assertIn("between 0 and 60", self.page_flash())

    def test_auto_mode_kicks_applying_on_save(self):
        self.complete_setup()                 # Auto mode is refused until Setup is complete
        with mock.patch.object(engine, "kick_auto_apply", create=True,
                               return_value={"queued": 2, "reason": "Queued 2 job(s).", "started": True}) as kick:
            self.post("/onboarding", dict(self.FORM, auto_mode="auto"))
        self.assertEqual(kick.call_count, 1)
        self.assertEqual(kick.call_args.kwargs, {"reason": "profile saved"})
        self.assertIn("Queued 2 job(s).", self.page_flash())

    def test_requires_csrf(self):
        self.assertEqual(self.post("/onboarding", self.FORM, token=False)[0], 403)


if __name__ == "__main__":
    unittest.main()
