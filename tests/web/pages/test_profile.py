"""Profile and answers (/profile): ruled sections with the index, every legacy field, the domain tools (add / remove / re-detect /
mode), the remembered answers, escaping, and the POST flows (save, tri-state answers, Auto kick, domain actions)."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.web import app as webapp
from jobwatch.web.routes import profile as routes
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import profile as view
from jobwatch.web.views._profile_fields import ANSWER_BOOL, ANSWER_MORE, ANSWER_TEXT, AnswersForm, ProfileForm, domains_form

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.pagekit import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

LABELS = {"fintech": "Fintech", "health": "Health", "gaming": "Gaming"}
PROFILE_FIELDS = ("current_title", "yoe", "past_employers", "families", "locations", "allow_remote", "allow_intern", "exclude_words",
                  "stack_words", "skills", "ans_present", "ans_resume_path", "ans_cover_letter_path", "ans_consent")


class ProfileScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/profile"])

    def test_every_scenario_renders_clean(self):
        for (sc, _p), (status, _h, body) in self.pages.items():
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc)

    def test_sections_index_and_fields(self):
        body = self.pages[("full", "/profile")][2]
        for anchor in ("about", "looking", "facts", "answers", "background", "rules"):
            self.assertNotIn('id="applying"', body)
            self.assertIn('href="#%s"' % anchor, body)
            self.assertIn('id="%s"' % anchor, body)
        self.assertRegex(body, r'<nav class="index" data-spy')
        names = list(PROFILE_FIELDS) + ["ans_" + k for k, _l, _p in ANSWER_TEXT] + ["ans_" + k for k, _l in ANSWER_BOOL] + \
            ["ans_" + k for k, _l, _p, _h in ANSWER_MORE] + ["ans_preferred_work_mode"]
        form = body.split('action="/profile"', 1)[1].split("</form>", 1)[0]
        for name in names:
            self.assertIn('name="%s"' % name, form, name)
        self.assertIn("file found", body)
        self.assertRegex(body, r'<option value="yes" selected>Yes</option>')       # authorized_to_work from the bank
        self.assertIn("Fintech", body)
        self.assertIn("Re-detect", body)

    def test_domain_forms_are_enhanced_posts(self):
        body = self.pages[("full", "/profile")][2]
        forms = re.findall(r'<form method="post" action="/profile/domains"[^>]*>', body)
        self.assertGreaterEqual(len(forms), 4)                       # 2 chips + add + re-detect + mode
        self.assertTrue(all("data-enhance" in f for f in forms), forms)
        for action in ("remove", "add", "redetect", "mode"):
            self.assertIn('name="action" value="%s"' % action, body)


class ProfileView(unittest.TestCase):
    def test_hostile_everything(self):
        bad = hostile("p")
        vm = view.ProfileVM(
            form=ProfileForm(current_title=bad, past_employers=bad, locations=bad, exclude_words=bad, families=(bad,)),
            answers=AnswersForm(text={k: bad for k, _l, _p in ANSWER_TEXT}, resume_path=bad, cover_letter_path=bad),
            domains=domains_form(["fintech"], {"fintech": bad, "health": bad}, "focus", False),
            rules=view.rules_from([{"match": bad, "answer": bad}, {"match": "notice", "answer": "__skip__"},
                                   {"match": "relocate", "answer": True}, "junk"]),
            rules_total=4)
        html = view.render(Ctx(token="t", flash=bad), vm)
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertIn("Remembered answers (4)", html)
        self.assertIn("(skip)", html)
        self.assertRegex(html, r'name="domain_mode" value="focus" checked')
        self.assertNotRegex(html, r'name="domains_auto" value="1" checked')

    def test_no_rules_is_an_honest_empty_state_and_no_taxonomy_hides_background(self):
        html = view.render(Ctx(), view.ProfileVM(form=ProfileForm(), answers=AnswersForm()))
        self.assertIn("No remembered answers yet.", html)
        self.assertNotIn("Your background", html)
        self.assertNotIn('href="#background"', html)

    def test_rules_are_capped(self):
        rules = view.rules_from([{"match": str(i), "answer": "a"} for i in range(80)])
        self.assertEqual(len(rules), view.MAX_RULES)
        html = view.render(Ctx(), view.ProfileVM(form=ProfileForm(), answers=AnswersForm(), rules=rules, rules_total=80))
        self.assertIn("Showing the first 50 of 80.", html)

    def test_resume_state(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "resume.pdf")
            with open(f, "wb") as fh:
                fh.write(b"%PDF-1.4")
            self.assertEqual(routes.resume_state('"%s"' % f), "ok")           # quotes from "copy as path" are stripped
            self.assertEqual(routes.resume_state(d), "missing")                # a directory is not a resume
        self.assertEqual(routes.resume_state("  "), "empty")
        self.assertEqual(routes.resume_state("/definitely/not/here.pdf"), "missing")


class ProfileFlow(WebBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(webapp, "domain_taxonomy", lambda: (tuple(LABELS), dict(LABELS)))
        p.start()
        self.addCleanup(p.stop)
        r = mock.patch.object(engine, "rescore_async")
        self.rescore = r.start()
        self.addCleanup(r.stop)

    def test_page_lints_with_hostile_profile_data(self):
        self.apply.answers.update(first_name=HOSTILE, rules=[{"match": HOSTILE, "answer": HOSTILE}])
        self.post("/profile", {"yoe": "4", "families": ["backend"], "locations": HOSTILE, "past_employers": HOSTILE,
                               "current_title": HOSTILE})
        body = self.get("/profile")[2]
        assert_ledger_page(self, body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)

    def test_save_round_trip(self):
        s, h, _ = self.post("/profile", {"yoe": "5.5", "families": ["backend", "data"], "locations": "Pune, Remote",
                                         "allow_intern": "1", "exclude_words": "Sales, PHP", "stack_words": "Go, Kafka, SQL",
                                         "skills": "Go, Kafka, SQL, Docker", "ans_present": "1", "ans_city": "Pune",
                                         "ans_authorized_to_work": "yes", "ans_needs_sponsorship": "no", "ans_adult": ""})
        self.assertEqual((s, h["Location"]), (303, "/profile"))
        p = engine.load_profile()
        self.assertEqual((p.yoe, p.families, p.locations, p.allow_remote, p.allow_intern, p.exclude_words),
                         (5.5, ["backend", "data"], ["Pune", "Remote"], False, True, ["sales", "php"]))
        from jobwatch.web.routes import _mvp
        self.assertEqual((_mvp.stack_words(self.store, p), _mvp.skills(self.store, p)),
                         (["Go", "Kafka", "SQL"], ["Go", "Kafka", "SQL", "Docker"]))
        self.rescore.assert_called()
        a = self.apply.answers
        self.assertEqual((a["city"], a["authorized_to_work"], a["needs_sponsorship"], a["adult"], a["consent"]),
                         ("Pune", True, False, None, False))
        self.assertEqual(self.page_flash(), "Saved.")
        body = self.get("/profile")[2]
        self.assertIn("Go, Kafka, SQL, Docker", body)
        self.assertRegex(body, r'<input type="checkbox" name="allow_intern" value="1" checked>')

    def test_work_status_and_minimum_pay_round_trip(self):
        body = self.get("/profile")[2]
        for name in ("ans_work_status", "ans_min_pay"):
            self.assertRegex(body, r'<textarea[^>]*name="%s"' % name)
        for status in ("citizen", "permanent resident", "work visa", "student visa with work rights", "no right to work yet"):
            self.assertIn(status, body)
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_country": "United States", "ans_expected_ctc": "90000",
                               "ans_work_status": "usa: Citizen\nCanada : work visa holder\nNarnia: citizen\nUK: H-1B\nEurope: citizen\n"
                                                  "Germany: no right to work\nFrance: citizen\nFrance: work visa",
                               "ans_min_pay": "usd 100,000\nINR 1800000\nXYZ 5\nUSD 1\nfoo"})
        a = self.apply.answers
        self.assertEqual(a["work_status"], "United States: citizen\nCanada: work visa\nGermany: no right to work yet\nFrance: citizen")
        self.assertEqual(a["min_pay"], "USD 100000\nINR 1800000")
        flash = self.page_flash()
        for dropped in ("Narnia: citizen", "UK: H-1B", "Europe: citizen", "France: work visa", "XYZ 5"):
            self.assertIn(dropped, flash)
        self.assertIn("Not saved (not recognised)", flash)
        self.assertIn("under your minimum pay in USD", flash)
        body = self.get("/profile")[2]
        self.assertIn("United States: citizen", body)
        self.assertIn("USD 100000", body)
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_country": "United States", "ans_expected_ctc": "120000",
                               "ans_min_pay": "USD 100000", "ans_work_status": ""})
        self.assertEqual((self.apply.answers["work_status"], self.page_flash()), ("", "Saved."))

    def test_optional_answers_round_trip(self):
        self.apply.answers.update(first_name="Test", city="Seattle", country="United States")    # saved before these keys existed
        body = self.get("/profile")[2]
        self.assertIn('name="ans_region"', body)
        self.assertRegex(body, r'name="ans_region"[^>]*autocomplete="address-level1"|autocomplete="address-level1"[^>]*name="ans_region"')
        self.assertRegex(body, r'name="ans_postal_code"[^>]*autocomplete="postal-code"|autocomplete="postal-code"[^>]*name="ans_postal_code"')
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_authorized_to_work": "", "ans_region": " Washington ",
                               "ans_postal_code": "98101", "ans_work_authorised_in": "USA, canada, Narnia",
                               "ans_needs_sponsorship_in": "UK; United Kingdom", "ans_available_from": "2031-02-30",
                               "ans_expected_pay_other": "usd 150,000\nEUR 120000\nXYZ 5", "ans_field_of_study": "Computer Science",
                               "ans_graduation_month": "6", "ans_languages": "English, Spanish, English",
                               "ans_former_employers": "Acme Corp, Example Bank", "ans_preferred_work_mode": ["hybrid", "moon", "remote"]})
        a = self.apply.answers
        self.assertEqual((a["region"], a["postal_code"], a["work_authorised_in"], a["needs_sponsorship_in"], a["available_from"]),
                         ("Washington", "98101", "United States, Canada", "United Kingdom", ""))
        self.assertEqual((a["expected_pay_other"], a["field_of_study"], a["graduation_month"], a["languages"], a["former_employers"]),
                         ("USD 150000\nEUR 120000", "Computer Science", "6", "English, Spanish", "Acme Corp, Example Bank"))
        self.assertEqual(a["preferred_work_mode"], ["remote", "hybrid"])
        flash = self.page_flash()
        for dropped in ("Narnia", "2031-02-30", "XYZ 5"):
            self.assertIn(dropped, flash)
        body = self.get("/profile")[2]
        self.assertIn('value="United States, Canada"', body)
        self.assertRegex(body, r'<option value="6" selected>June</option>')
        self.assertRegex(body, r'name="ans_preferred_work_mode" value="hybrid" checked')
        self.assertNotRegex(body, r'name="ans_preferred_work_mode" value="onsite" checked')
        self.post("/profile", {"yoe": "4", "ans_present": "1", "ans_available_from": "2031-01-15", "ans_postal_code": "<b>"})
        self.assertEqual((self.apply.answers["available_from"], self.apply.answers["postal_code"]), ("2031-01-15", ""))
        self.assertEqual(self.apply.answers["preferred_work_mode"], ["remote", "hybrid"])          # short form leaves it alone

    def test_no_apply_mode_fields(self):
        body = self.get("/profile")[2]
        for gone in ("auto_mode", "max_apply_per_day", "auto_min_score", "auto_scope", "max_posting_age_days"):
            self.assertNotIn('name="%s"' % gone, body)

    def test_a_learned_answer_waits_for_your_ok(self):
        self.apply.answers["pending_rules"] = [{"match": "shift", "answer": "Night", "label": "Which shift?",
                                                "company": "Acme Corp", "learned": "2026-12-29"}]
        body = self.get("/profile")[2]
        assert_ledger_page(self, body)
        self.assertIn("Learned from your answers (1)", body)
        self.assertIn('action="/answers/learned/0/approve"', body)
        s, h, _ = self.post("/answers/learned/0/approve", {})
        self.assertEqual((s, h["Location"]), (303, "/profile#learned"))
        self.assertEqual(self.apply.answers["pending_rules"], [])
        self.assertEqual(self.apply.answers["rules"][-1]["answer"], "Night")
        self.post("/answers/learned/0/discard", {})
        self.assertIn("no longer waiting", self.page_flash())

    def test_domain_actions_from_the_profile_page(self):
        nxt = "/profile#background"
        s, h, _ = self.post("/profile/domains", {"action": "add", "domain": "gaming", "next": nxt})
        self.assertEqual((s, h["Location"]), (303, nxt))
        self.assertIn("Added Gaming", self.page_flash())
        body = self.get("/profile")[2]
        self.assertIn("Remove Gaming", body)
        self.assertNotIn('<option value="gaming">', body)
        self.post("/profile/domains", {"action": "remove", "domain": "gaming", "next": nxt})
        self.assertEqual(engine.load_profile().domains, [])
        self.post("/profile/domains", {"action": "mode", "domain_mode": "off", "auto_present": "1", "domains_auto": "1", "next": nxt})
        p = engine.load_profile()
        self.assertEqual((p.domain_mode, p.domains_auto), ("off", True))
        with mock.patch.object(engine, "refresh_domains", None, create=True):
            self.post("/profile/domains", {"action": "redetect", "next": nxt})
        self.assertIn("not available", self.page_flash())
        self.assertEqual(self.post("/profile/domains", {"action": "explode"})[0], 404)

    def test_requires_csrf(self):
        for path in ("/profile", "/profile/domains"):
            self.assertEqual(self.post(path, {"yoe": "3", "action": "mode"}, token=False)[0], 403, path)


class RememberedAnswers(WebBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(webapp, "domain_taxonomy", lambda: (tuple(LABELS), dict(LABELS)))
        p.start()
        self.addCleanup(p.stop)
        self.apply.answers["rules"] = [
            {"match": re.escape("do you have a valid driving licence?"), "answer": True, "kind": "bool"},
            {"match": "shift", "answer": "Day"},
            {"match": re.escape("github url"), "answer": "https://example.com/test-user", "kind": "text",
             "label": "GitHub URL", "company": "Acme Corp", "learned": "2026-12-13"}]

    def test_the_list_shows_each_question_in_words_and_can_forget_one(self):
        body = self.get("/profile")[2]
        assert_clean_page(body)
        self.assertIn("do you have a valid driving licence?", body)
        self.assertNotIn('rules__match">do\\ you', body)
        self.assertIn('rules__match">shift<', body)
        self.assertIn("learned from your typing at Acme Corp", body)
        self.assertIn('action="/answers/rules/2/delete"', body)
        s, h, _ = self.post("/answers/rules/2/delete", {"match": re.escape("github url"), "next": "/profile#rules"})
        self.assertEqual((s, h["Location"]), (303, "/profile#rules"))
        self.assertEqual([r["match"] for r in self.apply.answers["rules"]], [re.escape("do you have a valid driving licence?"), "shift"])
        self.post("/answers/rules/0/delete", {"match": "shift"})
        self.assertEqual(len(self.apply.answers["rules"]), 2)
        self.assertEqual(self.app._flash[1], "info")
        self.assertEqual(self.post("/answers/rules/0/delete", {"match": "x"}, token=False)[0], 403)


if __name__ == "__main__":
    unittest.main()
