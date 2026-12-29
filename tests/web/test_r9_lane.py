"""Signed-in sites, the lane side of confirmation review 8 (2026-12-29; docs/SESSIONS.md, "Decisions made while fixing
confirmation review 8"): N-C, on a site whose job addresses carry a company number and no job number, the owner's Submit on
another job of that company is not this job's, and a confirmation page there still is. Fakes of tests/apply/session_fakes.py
only: no browser, no network, no real site."""
from __future__ import annotations

from jobwatch import sessionlane
from jobwatch.models import Profile

from tests.web.helpers import mk_job
from tests.web import test_r7_lane as _r7

THIS = "https://www.naukri.com/company/55555/jobs/backend-engineer"


class OwnerWindowUnderOneCompanyNumber(_r7.OwnerWindowElsewhere):
    def own_job(self):
        j = mk_job(1, "Software Engineer", source="naukri", token="naukri", company="Acme Corp", location="Bengaluru, India")
        j.url, j.apply_url = THIS, ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def test_another_job_of_the_same_company_is_another_job(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/company/55555/jobs/data-engineer")
        self.owner_submits()
        status, note = self.app(jid)
        self.assertEqual(status, "FILLED")
        self.assertIn(sessionlane.OWNER_ELSEWHERE_NOTE.format(label="Naukri"), note)

    def test_a_confirmation_page_of_the_company_is_this_job_s(self):
        jid = self.start()
        self.navigate("https://www.naukri.com/company/55555/jobs/thank-you")
        self.owner_submits()
        self.assertEqual(self.app(jid), ("SUBMITTED", sessionlane.BY_YOU_NOTE))

    # the inherited tests use Naukri's own job addresses; they run in test_r7_lane
    test_a_confirmation_after_the_window_showed_another_job_is_not_this_job_s = None
    test_a_confirmation_page_of_this_job_still_counts = None
    test_going_back_to_this_job_after_another_one_still_is_not_counted = None
