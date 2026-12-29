"""Signed-in sites, the lane side of confirmation review 6 (2026-12-29; docs/SESSIONS.md, "Decisions made while fixing
confirmation review 6"): a CAPTCHA beside a verification step pauses the site (P1-2), a confirmation after the owner's window
went to another job of the site is not this job's (P2-5), and the job page's timeline does not say "Submit was clicked" for a
marker a newer row followed (P2-7). Fakes of tests/apply/session_fakes.py only: no browser, no network, no real site."""
from __future__ import annotations

import re
import types
from unittest import mock

from jobwatch import sessionlane, sessions
from jobwatch.apply import generic, runner
from jobwatch.applyqueue import SUBMIT_CLICKED_NOTE
from jobwatch.models import Profile
from jobwatch.web.routes import jobs as jobs_routes
from jobwatch.web.views import job_detail

from tests.web.helpers import mk_job
from tests.web.pages.test_sessions_ui import SessionsBase
from tests.web.test_r6_lane import REVIEW_NOTE, OwnerPage, wait_until
from tests.web.test_sessions_engine import Wiring
from tests.web.test_sessions_lane import SITE, LaneBase

THIS = "https://www.naukri.com/job-listings-backend-engineer-acme-corp-bengaluru-123456789012"
OTHER = "https://www.naukri.com/job-listings-data-engineer-globex-bengaluru-210987654321"


class VerificationStepBesideACaptcha(LaneBase):
    def test_a_captcha_beside_a_verification_step_pauses_the_site(self):
        self.on()
        note = generic.VERIFY_NOTE.format(button="Continue")

        def code_and_captcha(page, kw):
            page.captcha = True                                 # a visible CAPTCHA frame in the same box
            return "NEEDS_HUMAN", note

        self.flow.before = code_and_captcha
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertTrue(sessions.paused(self.store, SITE))
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", sessionlane.CHALLENGE_NOTE.format(label="Naukri")))
        self.assertIsNone(sessions.get(self.store, SITE).get("signed_out_at") or None)

    def test_a_verification_step_on_a_page_that_reads_signed_out_is_still_no_sign_out(self):
        self.on()
        note = generic.VERIFY_NOTE.format(button="Continue")

        def code_box(page, kw):
            page.headings = ["Please sign in to continue"]      # read_state would call this signed out
            return "NEEDS_HUMAN", note

        self.flow.before = code_box
        jid = self.job(2)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", note))
        self.assertFalse(sessions.paused(self.store, SITE))
        self.assertIsNone(sessions.get(self.store, SITE).get("signed_out_at") or None)


class OwnerWindowElsewhere(Wiring):
    """P2-5: the owner-wait window counts a confirmation as this job's only while it never showed another job of the site."""

    def setUp(self):
        super().setUp()
        self.page = OwnerPage()
        self.opener.pages[:] = [self.page]
        for target, name, value in ((sessionlane, "OWNER_WAIT_S", 5.0), (runner, "POLL_S", 0.01)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.on()
        self.flow.result = ("FILLED", REVIEW_NOTE)
        self.mode("review")

    def own_job(self):
        j = mk_job(1, "Software Engineer", source="naukri", token="naukri", company="Acme Corp", location="Bengaluru, India")
        j.url, j.apply_url = THIS, ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def navigate(self, url):
        self.page.url = url
        for fn in list(self.page.listeners.get("framenavigated", [])):
            fn(types.SimpleNamespace(url=url, parent_frame=None))

    def owner_submits(self):
        self.page.owner_sends()
        self.page.body = "Thank you for applying! Your application was submitted."
        self.wait()

    def start(self):
        jid = self.own_job()
        self.send(jid, auto=False, origin="ui")
        self.assertTrue(wait_until(lambda: self.lanes.lane("naukri").status()["hold"].startswith("jobwatch's")))
        return jid

    def test_a_confirmation_after_the_window_showed_another_job_is_not_this_job_s(self):
        jid = self.start()
        self.navigate(OTHER)
        self.owner_submits()
        status, note = self.app(jid)
        self.assertEqual(status, "FILLED")
        self.assertTrue(note.startswith(REVIEW_NOTE), note)
        self.assertIn(sessionlane.OWNER_ELSEWHERE_NOTE.format(label="Naukri"), note)
        self.assertNotIn("confirmation", [e["kind"] for e in self.store.application_events(jid)])
        self.assertEqual(self.page.clicks(), [])

    def test_a_confirmation_page_of_this_job_still_counts(self):
        jid = self.start()
        self.navigate(THIS + "/apply")
        self.navigate("https://www.naukri.com/myapply/thank-you")      # names no job: this job's confirmation
        self.owner_submits()
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))

    def test_going_back_to_this_job_after_another_one_still_is_not_counted(self):
        jid = self.start()
        self.navigate(OTHER)
        self.navigate(THIS)
        self.owner_submits()
        self.assertEqual(self.app(jid)[0], "FILLED")


class PastMarkersOnTheJobPage(SessionsBase):
    """P2-7: a "Submit was clicked" marker row that a newer row followed reads "Press noted", without the marker's hint."""

    def rows(self, jid):
        body = self.get(f"/job/{jid}")[2].replace("&#x27;", "'")
        m = re.search(r'aria-label="Application history, newest first">(.*?)</ol>', body, re.S)
        self.assertIsNotNone(m, "no timeline")
        return re.findall(r'<li class="timeline__item">(.*?)</li>', m.group(1), re.S)

    def test_a_marker_a_newer_row_followed_is_a_press_noted(self):
        jid = self.job(1)
        for status, note in (("UNCONFIRMED", SUBMIT_CLICKED_NOTE), ("UNCONFIRMED", SUBMIT_CLICKED_NOTE),
                             ("ERROR", sessionlane.NOTHING_SENT_NOTE), ("NEEDS_HUMAN", "missing: Notice period [notice period]")):
            self.store.set_application(jid, status, note)
        entries = jobs_routes.timeline(self.store, self.store.get_job(jid))
        self.assertEqual([e.past_marker for e in entries], [False, False, True, True])
        rows = self.rows(jid)
        self.assertEqual(len(rows), 4)
        for row in rows[2:]:
            self.assertIn(job_detail.PAST_MARKER_LABEL, row)
            self.assertNotIn("Submit was clicked", row)
            self.assertNotIn(job_detail.UNCONFIRMED_HINT, row)

    def test_a_marker_that_is_the_newest_row_keeps_its_words(self):
        jid = self.job(2)
        self.store.set_application(jid, "UNCONFIRMED", SUBMIT_CLICKED_NOTE)
        rows = self.rows(jid)
        self.assertIn("Submit was clicked", rows[0])
        self.assertIn(job_detail.UNCONFIRMED_HINT, rows[0])
