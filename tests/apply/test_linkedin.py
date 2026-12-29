"""apply.linkedin against a scripted fake LinkedIn page (tests/apply/linkedin_fakes.py): no browser, no network, nothing sent."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import linkedin as li
from jobwatch.apply import runner
from jobwatch.ext import questions as asked_questions

from tests.apply import linkedin_fakes as F
from tests.apply._common import HomeTestCase

URL = "https://www.linkedin.com/jobs/view/1234567890/"
JOB = {"id": 1, "url": URL, "title": "Software Engineer", "company": "Acme Corp", "source": "linkedin"}


class ParseJobLinkTests(unittest.TestCase):
    def test_job_view_links_become_the_canonical_address(self):
        for text in ("https://www.linkedin.com/jobs/view/1234567890/", "https://www.linkedin.com/jobs/view/1234567890",
                     "https://in.linkedin.com/jobs/view/1234567890/?trk=public_jobs", "www.linkedin.com/jobs/view/1234567890",
                     "https://linkedin.com/jobs/view/software-engineer-1234567890", " https://WWW.LinkedIn.com/jobs/view/1234567890 "):
            link = li.parse_job_link(text)
            self.assertTrue(link.ok, text)
            self.assertEqual((link.job_id, link.url), ("1234567890", URL), text)

    def test_title_and_company_come_from_the_slug(self):
        link = li.parse_job_link("https://www.linkedin.com/jobs/view/backend-engineer-at-globex-1234567890/")
        self.assertEqual((link.title, link.company), ("Backend Engineer", "Globex"))
        bare = li.parse_job_link("https://www.linkedin.com/jobs/view/1234567890/")
        self.assertEqual((bare.title, bare.company), ("LinkedIn job 1234567890", ""))

    def test_current_job_id_on_a_jobs_page(self):
        link = li.parse_job_link("https://www.linkedin.com/jobs/collections/recommended/?currentJobId=1234567890&start=0")
        self.assertTrue(link.ok)
        self.assertEqual(link.url, URL)

    def test_search_results_and_other_pages_are_refused_in_plain_words(self):
        cases = {"https://www.linkedin.com/jobs/search/?keywords=python": "search or list",
                 "https://www.linkedin.com/in/test-user/": "a person's profile",
                 "https://www.linkedin.com/feed/": "the LinkedIn feed",
                 "https://www.linkedin.com/company/initech/": "a company page",
                 "https://www.linkedin.com/messaging/": "your messages",
                 "https://www.linkedin.com/": "the LinkedIn home page"}
        for text, words in cases.items():
            link = li.parse_job_link(text)
            self.assertFalse(link.ok, text)
            self.assertIn(words, link.error, text)
            self.assertIn("linkedin.com/jobs/view/", link.error)

    def test_spoofed_hosts_and_unsafe_links_are_refused(self):
        for text in ("https://www.linkedin.com.evil.example/jobs/view/1234567890/", "https://evil-linkedin.com/jobs/view/1234567890/",
                     "https://linkedin.com@evil.example/jobs/view/1234567890/", "https://user@www.linkedin.com/jobs/view/1234567890/",
                     "http://www.linkedin.com/jobs/view/1234567890/", "https://www.linkedin.com:8443/jobs/view/1234567890/",
                     "javascript:alert(1)", "https://www.linkedin.com\\@evil.example/jobs/view/1234567890/",
                     "https://www.linkedin.com/jobs/view/\n1234567890/", "https://lnkd.in/abcdef", "", None,
                     "https://www.linkedin.com/jobs/view/12345/"):
            self.assertFalse(li.parse_job_link(text).ok, repr(text))

    def test_short_links_say_why(self):
        self.assertIn("lnkd.in", li.parse_job_link("https://lnkd.in/abcdef").error)


class PageStateTests(unittest.TestCase):
    def test_challenges_win_over_everything(self):
        self.assertEqual(li.page_state("https://www.linkedin.com/checkpoint/challenge/x", ""), "challenge")
        for text in ("Let's do a quick security check", "We noticed unusual activity", "Enter the verification code",
                     "Your account has been temporarily restricted", "Please verify you're human"):
            self.assertEqual(li.page_state(URL, text + " Sign in to view more jobs"), "challenge", text)

    def test_signed_out(self):
        self.assertEqual(li.page_state("https://www.linkedin.com/authwall?trk=x", ""), "signed_out")
        self.assertEqual(li.page_state("https://www.linkedin.com/login", ""), "signed_out")
        self.assertEqual(li.page_state(URL, "Sign in to view more jobs"), "signed_out")
        self.assertEqual(li.page_state(URL, "", password_fields=1), "signed_out")
        self.assertEqual(li.page_state(URL, "Software Engineer Acme Corp Easy Apply"), "")

    def test_closed_and_confirmed(self):
        self.assertTrue(li.is_closed("No longer accepting applications"))
        self.assertTrue(li.confirmed("Your application was sent to Acme Corp"))
        self.assertFalse(li.confirmed("Easy Apply Software Engineer"))


class SettingsTests(HomeTestCase):
    def setUp(self):
        super().setUp()
        from jobwatch.db import Store
        self.store = Store()
        self.addCleanup(self.store.close)

    def test_off_by_default_with_a_cap_of_15(self):
        self.assertFalse(li.enabled(self.store))
        self.assertEqual(li.max_per_day(self.store), 15)
        self.assertEqual(li.paused_until(self.store), 0.0)

    def test_save_validates_and_keeps_blank_values(self):
        li.save_settings(self.store, linkedin_apply="1", linkedin_max_per_day="10")
        self.assertTrue(li.enabled(self.store))
        self.assertEqual(li.max_per_day(self.store), 10)
        li.save_settings(self.store, linkedin_apply="", linkedin_max_per_day="")
        self.assertEqual((li.enabled(self.store), li.max_per_day(self.store)), (True, 10))
        for bad in ({"linkedin_max_per_day": "51"}, {"linkedin_max_per_day": "2.5"}, {"linkedin_max_per_day": "many"},
                    {"linkedin_apply": "maybe"}):
            with self.assertRaises(ValueError):
                li.save_settings(self.store, **bad)
        self.assertEqual((li.enabled(self.store), li.max_per_day(self.store)), (True, 10))
        li.save_settings(self.store, linkedin_apply="0")
        self.assertFalse(li.enabled(self.store))

    def test_pause_lasts_about_six_hours(self):
        until = li.pause(self.store, 1000.0)
        self.assertEqual(until, 1000.0 + 6 * 3600)
        self.assertEqual(li.paused_until(self.store), until)


class RunBase(HomeTestCase):
    def setUp(self):
        super().setUp()
        for name, value in (("SETTLE_MS", 0), ("POLL_MS", 0), ("SUBMIT_WAIT_S", 0.3), ("HUMAN_WAIT_S", 0.3)):
            p = mock.patch.object(li, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.events, self.records = [], []

    def run_site(self, site, answers=None, submit=True, job=None, **kw):
        kw.setdefault("on_record", lambda k, d: self.records.append((k, d)))
        return li.run(dict(job or JOB), answers or self.answers(resume_path=""), submit=submit, profile_dir=str(self.home / "li"),
                      on_event=lambda lvl, msg: self.events.append((lvl, msg)), sync_playwright=site.playwright(), **kw)

    def kinds(self):
        return [k for k, _d in self.records]

    def rows(self):
        return [r for k, d in self.records if k == "answers" for r in d]


class RunTests(RunBase):
    # ---- the happy path
    def test_multi_step_easy_apply_submits_and_confirms_from_the_page(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.RESUME, F.QUESTIONS, F.REVIEW])
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("SUBMITTED", li.SENT_NOTE))
        self.assertTrue(site.submitted)
        # the marker before every Easy Apply control (review 5, F-2): Next, Next, Review, then Submit
        self.assertEqual(self.kinds(), ["opened", "submitting", "submitting", "submitting", "answers", "submitting",
                                        "confirmation"])
        self.assertEqual(dict(site.filled)["first"], "Test")
        self.assertEqual(dict(site.filled)["auth"], "Yes")
        self.assertEqual(site.visits, [URL])

    def test_the_window_is_visible_on_jobwatchs_own_linkedin_profile(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW])
        self.run_site(site)
        self.assertEqual(len(site.launches), 1)
        self.assertIs(site.launches[0]["headless"], False)
        self.assertEqual(site.launches[0]["user_dir"], str(self.home / "li"))
        self.assertTrue(site.ctx.closed)

    def test_follow_company_is_unticked(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW])
        self.run_site(site)
        self.assertEqual(site.follow["checked"], [False])

    def test_resume_is_uploaded_only_when_asked_and_set(self):
        site = F.FakeLinkedIn(steps=[F.RESUME, F.REVIEW])
        self.assertEqual(self.run_site(site, answers=self.answers()).status, "SUBMITTED")
        self.assertEqual(site.uploads, [str(self.resume)])
        site = F.FakeLinkedIn(steps=[F.RESUME, F.REVIEW])
        self.assertEqual(self.run_site(site, answers=self.answers(resume_path="")).status, "SUBMITTED")
        self.assertEqual(site.uploads, [])

    def test_review_mode_fills_and_waits_for_the_person(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW])
        r = self.run_site(site, submit=False)
        self.assertEqual((r.status, r.note), ("FILLED", li.WAITING_NOTE))
        self.assertFalse(site.submitted)
        self.assertNotIn("submitting", self.kinds())

    def test_review_mode_reads_the_persons_submit_from_the_confirmation_dialog(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], human_submit=True)
        r = self.run_site(site, submit=False)
        self.assertEqual(r.status, "SUBMITTED")
        self.assertNotIn("submitting", self.kinds())
        self.assertIn("was sent", dict(self.records)["confirmation"]["text"])

    def test_review_mode_window_closed_without_a_confirmation_is_unconfirmed(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], human_submit=True, after_submit="closed")
        r = self.run_site(site, submit=False)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.CLOSED_BY_YOU_NOTE))

    def test_success_words_in_the_description_never_count_as_a_confirmation(self):
        desc = "Thank you for applying! Your application was sent to our team. Application submitted messages follow."
        job = {"title": "Software Engineer", "company": "Acme Corp", "location": "Bengaluru", "description": desc}
        r = self.run_site(F.FakeLinkedIn(steps=[F.REVIEW], job=job), submit=False)
        self.assertEqual(r.status, "FILLED")
        r = self.run_site(F.FakeLinkedIn(steps=[F.REVIEW], job=job, after_submit="none"))
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.UNSEEN_NOTE))

    def test_description_words_never_stop_pause_or_close_a_job(self):
        desc = ("We noticed unusual activity in our metrics, so you will build a verification code service and a security "
                "check pipeline. Applications stay open until the job is closed. Sign in to view more jobs is our banner. "
                "You've already applied? Apply again.")
        job = {"title": "Software Engineer", "company": "Acme Corp", "location": "Bengaluru", "description": desc}
        r = self.run_site(F.FakeLinkedIn(steps=[F.REVIEW], job=job))
        self.assertEqual((r.status, r.pause), ("SUBMITTED", False), r.note)

    def test_the_resolver_sees_the_job_as_the_page_shows_it(self):
        seen = []
        real = li.build_plan

        def spy(job, answers, questions=None):
            seen.append(dict(job))
            return real(job, answers, questions=questions)
        site = F.FakeLinkedIn(steps=[F.REVIEW], job={"title": "Backend Engineer", "company": "Globex", "location": "Pune",
                                                     "description": "Python."})
        with mock.patch.object(li, "build_plan", spy):
            self.run_site(site, job=dict(JOB, title="LinkedIn job 1234567890", company=""))
        self.assertEqual((seen[0]["title"], seen[0]["company"], seen[0]["location"]), ("Backend Engineer", "Globex", "Pune"))

    # ---- never logs in, stops on any security check
    def test_signed_out_parks_with_the_sign_in_note(self):
        site = F.FakeLinkedIn(landing="signed_out", steps=[F.CONTACT])
        r = self.run_site(site)
        self.assertEqual((r.status, r.note, r.pause), ("NEEDS_HUMAN", li.SIGNED_OUT_NOTE, False))
        self.assertIn("Sign in to LinkedIn in jobwatch's window", r.note)
        self.assertIn("I'm signed in", r.note)                    # the real control (there is no Try again button)
        self.assertEqual(site.filled, [])
        self.assertNotEqual(asked_questions.category(r.note), "question")

    def test_a_security_check_stops_and_pauses(self):
        site = F.FakeLinkedIn(landing="challenge", steps=[F.CONTACT])
        r = self.run_site(site)
        self.assertEqual((r.status, r.note, r.pause), ("NEEDS_HUMAN", li.CHALLENGE_NOTE, True))
        self.assertEqual(asked_questions.category(r.note), "captcha")
        self.assertEqual(site.filled, [])
        self.assertTrue(site.ctx.closed)

    def test_a_security_check_during_the_steps_stops_too(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.QUESTIONS, F.REVIEW], challenge_at_step=1)
        r = self.run_site(site)
        self.assertEqual((r.status, r.pause), ("NEEDS_HUMAN", True))
        self.assertFalse(site.submitted)

    # ---- what the page says
    def test_closed_and_already_applied_jobs(self):
        r = self.run_site(F.FakeLinkedIn(closed=True, steps=[F.REVIEW]))
        self.assertEqual((r.status, r.note), ("SKIPPED", li.CLOSED_NOTE))
        r = self.run_site(F.FakeLinkedIn(applied=True, steps=[F.REVIEW]))
        self.assertEqual((r.status, r.note), ("SKIPPED", li.APPLIED_NOTE))

    def test_the_lane_check_ends_the_run_before_easy_apply_opens(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], job={"title": "Senior Engineer", "company": "Initech", "location": "Pune",
                                                     "description": "Lead a team."})
        seen = []
        r = self.run_site(site, check_job=lambda d, text: seen.append(d) or ("SKIPPED", "not a strong fit"))
        self.assertEqual((r.status, r.note), ("SKIPPED", "not a strong fit"))
        self.assertEqual(seen[0]["company"], "Initech")
        self.assertEqual(seen[0]["description"], "Lead a team.")
        self.assertFalse(site.dialog_open)

    def test_no_apply_button_is_left_for_the_person(self):
        r = self.run_site(F.FakeLinkedIn(easy=False, steps=[F.REVIEW]))
        self.assertEqual((r.status, r.note), ("NEEDS_HUMAN", li.NO_BUTTON_NOTE))

    # ---- external Apply
    def test_external_apply_to_a_vendor_jobwatch_fills_is_handed_back(self):
        target = "https://boards.greenhouse.io/acme/jobs/1234567"
        href = "https://www.linkedin.com/redir/redirect?url=" + "https%3A%2F%2Fboards.greenhouse.io%2Facme%2Fjobs%2F1234567"
        r = self.run_site(F.FakeLinkedIn(easy=False, external={"href": href}))
        self.assertEqual((r.status, r.external), ("SKIPPED", target))

    def test_an_apply_button_without_an_address_is_never_clicked(self):
        site = F.FakeLinkedIn(easy=False, external={"opens": "https://jobs.lever.co/acme/0b3c6a1e-2f4d-4e5a-9b8c-7d6e5f4a3b2c"})
        r = self.run_site(site)
        self.assertEqual((r.status, r.note, r.external), ("NEEDS_HUMAN", li.NO_LINK_NOTE, ""))
        self.assertNotIn("Apply on company website", site.clicks)
        self.assertEqual(len(site.ctx.pages), 1)

    def test_external_apply_elsewhere_is_left_for_the_person_with_the_link(self):
        r = self.run_site(F.FakeLinkedIn(easy=False, external={"href": "https://careers.example.com/jobs/42"}))
        self.assertEqual((r.status, r.external), ("NEEDS_HUMAN", ""))
        self.assertIn("https://careers.example.com/jobs/42", r.note)
        r = self.run_site(F.FakeLinkedIn(easy=False, external={"href": "http://boards.greenhouse.io/acme/jobs/1234567"}))
        self.assertEqual((r.status, r.external), ("NEEDS_HUMAN", ""))

    # ---- questions nobody can answer
    def test_an_unanswered_question_discards_and_records_the_questions(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW])
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertTrue(r.note.startswith("missing: How many years of work experience do you have with"), r.note)
        self.assertIn("What is your expected salary in USD?", r.note)
        self.assertTrue(r.note.endswith("]"))
        self.assertEqual(asked_questions.category(r.note), "question")
        self.assertTrue(site.discarded)
        self.assertFalse(site.submitted)
        needs = [x for x in self.rows() if x.get("source") == "needs you"]
        self.assertEqual([(x["kind"], x["options"]) for x in needs],
                         [("text", []), ("select", ["Under 50000", "50000 or more"])])
        self.assertFalse(any(v == "skill" for v, _ in site.filled))

    def test_answers_from_rules_finish_it(self):
        rules = [{"match": "years of work experience do you have with kubernetes", "answer": "3", "kind": "text"},
                 {"match": "expected salary in usd", "answer": "50000 or more", "kind": "select"}]
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.SKILL, F.REVIEW])
        r = self.run_site(site, answers=self.answers(resume_path="", rules=rules))
        self.assertEqual(r.status, "SUBMITTED", r.note)
        self.assertEqual(dict(site.filled)["salary"], "50000 or more")

    # ---- safe stops
    def test_a_step_that_does_not_move_on_is_parked(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], always_stuck=True)
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("did not move on", r.note)
        self.assertIn(F.ERROR_TEXT, r.note)
        self.assertTrue(site.discarded)

    def test_at_most_twelve_steps(self):
        site = F.FakeLinkedIn(steps=[{"questions": [{"id": f"q{i}", "label": "First name", "kind": "text"}], "button": "next"}
                                     for i in range(li.MAX_STEPS + 2)])
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("after %d" % li.MAX_STEPS, r.note)
        self.assertEqual(site.step, li.MAX_STEPS)
        self.assertTrue(site.discarded)

    def test_a_required_question_marked_only_by_an_asterisk_is_never_left_blank(self):
        step = {"questions": [{"id": "colour", "label": "What is your favourite colour? *", "kind": "text", "required": False}],
                "button": "next"}
        site = F.FakeLinkedIn(steps=[step, F.REVIEW])
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("What is your favourite colour?", r.note)
        self.assertFalse(site.submitted)
        self.assertTrue(site.discarded)

    def test_another_dialog_with_a_continue_button_is_never_driven(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT], other_dialog="upsell")
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("not Easy Apply", r.note)
        self.assertFalse(site.upsell_clicked)
        self.assertEqual(site.filled, [])

    def test_unknown_dialogs_and_missing_buttons_stop_safely(self):
        r = self.run_site(F.FakeLinkedIn(steps=[F.CONTACT], other_dialog=True))
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("not Easy Apply", r.note)
        site = F.FakeLinkedIn(steps=[F.CONTACT], no_buttons=True)
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("no Next, Review or Submit button", r.note)
        self.assertTrue(site.discarded)

    # ---- after the Submit click
    def test_no_confirmation_is_unconfirmed(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], after_submit="none")
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.UNSEEN_NOTE))

    def test_a_click_that_raises_is_unconfirmed(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], submit_raises=True)
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_any_exception_after_the_click_is_unconfirmed(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], after_submit="none", crash_after_submit=True)
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE))

    def test_a_security_check_after_the_click_is_unconfirmed_and_pauses(self):
        r = self.run_site(F.FakeLinkedIn(steps=[F.REVIEW], after_submit="challenge"))
        self.assertEqual((r.status, r.pause), ("UNCONFIRMED", True))

    def test_submit_is_not_clicked_when_the_log_cannot_be_written(self):
        def on_record(kind, data):
            if kind == "submitting":
                raise OSError("disk full")
        site = F.FakeLinkedIn(steps=[F.REVIEW])
        r = self.run_site(site, on_record=on_record)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertFalse(site.submitted)

    def test_stopping_before_start_and_without_playwright(self):
        r = li.run(dict(JOB), self.answers(), submit=True, profile_dir="x", should_stop=lambda: True,
                   sync_playwright=F.FakeLinkedIn().playwright())
        self.assertEqual(r.status, "ERROR")
        with mock.patch.object(runner, "_load_playwright", return_value=None):
            self.assertEqual(li.run(dict(JOB), self.answers(), submit=True, profile_dir="x").status, "NO_BROWSER")

    def test_a_stored_link_that_is_not_a_job_is_never_opened(self):
        site = F.FakeLinkedIn()
        r = self.run_site(site, job=dict(JOB, url="https://www.linkedin.com/feed/"))
        self.assertEqual(r.status, "ERROR")
        self.assertEqual(site.launches, [])


class SecondReviewTests(RunBase):
    def test_success_words_inside_the_still_open_dialog_are_never_a_confirmation(self):
        site = F.FakeLinkedIn(steps=[F.REVIEW], after_submit="none",
                              dialog_extra="If your application was sent to us in the last 6 months, we keep it on file.")
        r = self.run_site(site)
        self.assertTrue(site.submitted)
        self.assertEqual((r.status, r.note), ("UNCONFIRMED", li.UNSEEN_NOTE))

    def test_without_a_company_jobwatch_does_not_apply_by_itself(self):
        page = {"title": "Software Engineer", "company": "", "location": "Pune", "description": "Python."}
        site = F.FakeLinkedIn(steps=[F.REVIEW], job=page)
        r = self.run_site(site, job=dict(JOB, company=""))
        self.assertEqual((r.status, r.note), ("NEEDS_HUMAN", li.NO_COMPANY_NOTE))
        self.assertFalse(site.dialog_open or site.submitted)
        site = F.FakeLinkedIn(steps=[F.REVIEW], job=page)
        self.assertEqual(self.run_site(site, job=dict(JOB, company=""), submit=False).status, "FILLED")

    def test_upsells_that_mention_applying_or_a_percentage_are_never_driven(self):
        for words in ("Try Premium and get hired 50% faster", "Apply to jobs faster with Premium", "Easy Apply is better with Premium"):
            site = F.FakeLinkedIn(steps=[F.CONTACT], other_dialog="upsell", upsell_text=words)
            r = self.run_site(site)
            self.assertEqual(r.status, "NEEDS_HUMAN", words)
            self.assertFalse(site.upsell_clicked, words)
            self.assertEqual(site.filled, [], words)

    def test_a_job_whose_title_sounds_like_a_security_check_is_applied_to(self):
        for title in ("Security Verification Engineer", "Security Check Systems", "Unusual Activity Detection"):
            page = {"title": title, "company": "Acme Corp", "location": "Pune", "description": "Python."}
            r = self.run_site(F.FakeLinkedIn(steps=[F.REVIEW], job=page), job=dict(JOB, title="LinkedIn job 1234567890"))
            self.assertEqual((r.status, r.pause), ("SUBMITTED", False), title)

    def test_a_real_security_check_still_stops(self):
        page = {"title": "Security Check Systems", "company": "Acme Corp", "location": "Pune", "description": "Python."}
        r = self.run_site(F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], job=page, challenge_at_step=1))
        self.assertEqual((r.status, r.pause), ("NEEDS_HUMAN", True))

    def test_only_the_jobs_own_easy_apply_button_is_pressed(self):
        site = F.FakeLinkedIn(easy=False, decoy=True, steps=[F.REVIEW])
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("NEEDS_HUMAN", li.NO_BUTTON_NOTE))
        self.assertFalse(site.decoy_clicked)
        site = F.FakeLinkedIn(top_card=False, steps=[F.REVIEW])
        self.assertEqual(self.run_site(site).note, li.NO_BUTTON_NOTE)
        self.assertFalse(site.dialog_open)

    def test_leaving_the_pasted_job_after_easy_apply_stops(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], navigates=True)
        r = self.run_site(site)
        self.assertEqual((r.status, r.note), ("NEEDS_HUMAN", li.MOVED_NOTE))
        self.assertEqual(site.filled, [])
        self.assertTrue(site.discarded)

    def test_another_dialog_covering_the_form_mid_way_is_discarded(self):
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW], upsell_at_step=1)
        r = self.run_site(site)
        self.assertEqual(r.status, "NEEDS_HUMAN")
        self.assertIn("not Easy Apply", r.note)
        self.assertFalse(site.upsell_clicked)
        self.assertTrue(site.discarded)

    def test_a_stop_while_waiting_for_the_person_keeps_the_filled_form(self):
        waiting = []

        def on_record(kind, data):
            if kind == "waiting":
                waiting.append(1)
        site = F.FakeLinkedIn(steps=[F.CONTACT, F.REVIEW])
        r = self.run_site(site, submit=False, on_record=on_record, should_stop=lambda: bool(waiting))
        self.assertEqual((r.status, r.note), ("FILLED", li.STOPPED_WAITING_NOTE))
        self.assertFalse(site.discarded)
        self.assertFalse(site.confirm_open)


class PlaceSuggestionTests(unittest.TestCase):
    def _fill(self, want, shown):
        from jobwatch.apply.resolver import Fill
        ctrl = mock.Mock()
        ctrl.input_value.return_value = shown
        dialog = mock.Mock()
        dialog.locator.return_value.first = ctrl
        entry = {"type": "text", "combo": True, "value": "", "key": "city"}
        fill = Fill("City", "text", "city", want)
        with mock.patch.object(runner, "pick_in_combobox") as pick:
            li.fill_entry(mock.Mock(), dialog, entry, fill)
        return pick

    def test_the_other_spelling_of_the_city_is_accepted(self):
        pick = self._fill("Bangalore", "Bengaluru, Karnataka, India")
        pick.assert_called_once()

    def test_another_city_is_refused(self):
        with self.assertRaises(runner.FillError):
            self._fill("Bangalore", "Pune, Maharashtra, India")


class LabelTests(unittest.TestCase):
    class Dialog:
        def __init__(self, entries):
            self.entries = entries

        def evaluate(self, script, arg=None):
            return [dict(e) for e in self.entries]

    def read(self, label, required=False, **kw):
        e = dict({"key": "q", "by": "id", "tag": "input", "type": "text", "label": label, "required": required, "options": [],
                  "ids": [], "checked": [], "value": ""}, **kw)
        return li.read_questions(self.Dialog([e]))[0]

    def test_words_that_belong_to_the_question_are_kept(self):
        for label in ("Is visa sponsorship required", "Are you willing to travel if required"):
            q = self.read(label)
            self.assertEqual((q["label"], q["required"]), (label, False))

    def test_required_markers_are_stripped_and_mark_the_question_required(self):
        for label in ("Years of experience *", "Years of experience (required)", "Years of experience - required",
                      "Years of experience: Required"):
            q = self.read(label)
            self.assertEqual((q["label"], q["required"]), ("Years of experience", True), label)

    def test_a_select_left_on_its_placeholder_is_blank(self):
        for v in ("Select an option", "Choose", "--", "Please select"):
            self.assertFalse(li._has_value({"tag": "select", "type": "select", "value": v}), v)
        self.assertTrue(li._has_value({"tag": "select", "type": "select", "value": "Yes"}))
        self.assertTrue(li._has_value({"tag": "input", "type": "text", "value": "--"}))

    def test_placeholders_with_dots_are_blank(self):
        for v in ("Please select...", "Select...", "Choose...", "Choose an option…", "Select option"):
            self.assertFalse(li._has_value({"tag": "select", "type": "select", "value": v}), v)
        self.assertTrue(li._has_value({"tag": "select", "type": "select", "value": "Select a city"}))


class ThirdReviewTests(unittest.TestCase):
    def on(self, url):
        page = type("P", (), {})()
        page.url = url
        return li._on_job_page(page, "1234567890")

    def test_the_job_page_check_matches_the_whole_id(self):
        self.assertTrue(self.on("https://www.linkedin.com/jobs/view/1234567890/"))
        self.assertTrue(self.on("https://www.linkedin.com/jobs/view/software-engineer-at-acme-corp-1234567890/?trk=x"))
        self.assertTrue(self.on("https://www.linkedin.com/jobs/search/?currentJobId=1234567890&keywords=x"))
        for url in ("https://www.linkedin.com/jobs/view/12345678901/", "https://www.linkedin.com/jobs/view/91234567890",
                    "https://www.linkedin.com/jobs/search/?currentJobId=12345678901"):
            self.assertFalse(self.on(url), url)

    def test_the_review_notes_say_the_window_closed_and_nothing_was_sent(self):
        for note in (li.WAITING_NOTE, li.STOPPED_WAITING_NOTE):
            self.assertIn("sent nothing", note)
            self.assertIn("closed", note)
            self.assertNotIn("press Submit there", note)


class SignInWindowTests(HomeTestCase):
    def test_opens_the_home_page_visible_and_types_nothing(self):
        site = F.FakeLinkedIn()
        ok, _msg = li.sign_in_window(str(self.home / "li"), sync_playwright=site.playwright(), wait_s=0)
        self.assertTrue(ok)
        self.assertEqual(site.visits, [li.SIGN_IN_URL])
        self.assertEqual(li.SIGN_IN_URL, "https://www.linkedin.com/login")
        self.assertIs(site.launches[0]["headless"], False)
        self.assertEqual(site.filled, [])
        self.assertTrue(site.ctx.closed)

    def test_it_ends_when_the_person_closes_the_window(self):
        site = F.FakeLinkedIn()
        orig = site.playwright()

        def closing():
            cm = orig()

            class Wrap:
                def __enter__(self):
                    pw = cm.__enter__()
                    launch = pw.chromium.launch_persistent_context

                    def launch_and_close(*a, **k):
                        ctx = launch(*a, **k)
                        ctx.pages[0].closed = True
                        return ctx
                    pw.chromium.launch_persistent_context = launch_and_close
                    return pw

                def __exit__(self, *exc):
                    return cm.__exit__(*exc)
            return Wrap()
        ok, _msg = li.sign_in_window(str(self.home / "li"), sync_playwright=closing, wait_s=30, poll_s=0.01)
        self.assertTrue(ok)


class LocatorTableTests(unittest.TestCase):
    def test_every_landmark_is_documented(self):
        from pathlib import Path
        doc = (Path(__file__).resolve().parents[2] / "docs" / "LINKEDIN.md").read_text(encoding="utf-8")
        self.assertIn("UNVERIFIED", doc)
        for key in li.LOCATORS:
            self.assertTrue("`%s`" % key in doc, key)


if __name__ == "__main__":
    unittest.main()
