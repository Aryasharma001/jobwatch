"""Signed-in sites, the lane side of confirmation review 7 (2026-12-29; docs/SESSIONS.md, "Decisions made while fixing
confirmation review 7"): N2, the owner's own Submit on this job counts when the window then shows a page that names no job
(/jobs/thank-you) or this job's own id in a parameter (/jobs/apply?jobId=<id>); a page that names another job id still keeps
that confirmation from this job. Fakes of tests/apply/session_fakes.py only: no browser, no network, no real site."""
from __future__ import annotations

from jobwatch import sessionlane
from jobwatch.models import Profile

from tests.web.helpers import mk_job
from tests.web.test_r6_lane import REVIEW_NOTE
from tests.web import test_r7_lane as _r7

THIS = "https://www.naukri.com/jobs/90001-backend-engineer"


class OwnerWindowOnPathKeyedJobs(_r7.OwnerWindowElsewhere):
    def own_job(self):
        j = mk_job(1, "Software Engineer", source="naukri", token="naukri", company="Acme Corp", location="Bengaluru, India")
        j.url, j.apply_url = THIS, ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def test_a_confirmation_page_under_jobs_is_this_job_s(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/jobs/thank-you")
        self.owner_submits()
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))

    def test_this_job_s_form_at_a_query_address_is_this_job_s(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/jobs/apply?jobId=90001")
        self.owner_submits()
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))

    def test_another_job_id_still_is_another_job(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/jobs/apply?jobId=90002")
        self.owner_submits()
        status, note = self.app(jid)
        self.assertEqual(status, "FILLED")
        self.assertTrue(note.startswith(REVIEW_NOTE), note)
        self.assertIn(sessionlane.OWNER_ELSEWHERE_NOTE.format(label="Naukri"), note)

    def test_another_job_without_an_id_still_is_another_job(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/jobs/data-engineer-globex")
        self.owner_submits()
        self.assertEqual(self.app(jid)[0], "FILLED")

    # the inherited tests use Naukri's own job addresses; they run in test_r7_lane
    test_a_confirmation_after_the_window_showed_another_job_is_not_this_job_s = None
    test_a_confirmation_page_of_this_job_still_counts = None
    test_going_back_to_this_job_after_another_one_still_is_not_counted = None
