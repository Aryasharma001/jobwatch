"""Assisted apply is offered only for a link jobwatch's extension may fill: a posting on LinkedIn, Naukri and the other sites that
are never automated keeps only "Open posting". The link decides, not the row's source."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from jobwatch import engine
from jobwatch.web.views.jobs import JobRow, assist_link
from jobwatch.web.views import job_detail


def row(url: str, apply_url: str = "", source: str = "greenhouse") -> JobRow:
    return JobRow(id=7, title="Backend Engineer", company="Acme Corp", source=source, url=url, apply_url=apply_url)


class AssistLinkBySite(unittest.TestCase):
    def test_off_limits_links_get_no_assisted_apply(self):
        for url in ("https://www.linkedin.com/jobs/view/123", "https://www.naukri.com/job-listings-backend-acme-123",
                    "https://in.indeed.com/viewjob?jk=abc", "https://www.glassdoor.co.in/job-listing/x.htm"):
            with self.subTest(url=url):
                self.assertEqual(str(assist_link(row(url, source="web"))), "")
                self.assertEqual(str(assist_link(row(url, source="greenhouse"))), "", "the link decides, not the source")

    def test_an_off_limits_apply_link_counts_even_when_the_posting_is_elsewhere(self):
        self.assertEqual(str(assist_link(row("https://boards.example.com/acme/1", "https://www.linkedin.com/jobs/view/1"))), "")

    def test_an_employer_board_link_keeps_assisted_apply_even_for_a_web_find(self):
        html = str(assist_link(row("https://job-boards.greenhouse.io/acme/jobs/1", source="web")))
        self.assertIn("Assisted apply", html)
        self.assertIn('data-assist="7"', html)

    def test_the_job_page_uses_the_same_rule(self):
        self.assertIs(job_detail.assist_link, assist_link)


class WebFindsSpendNoDescriptionBudget(unittest.TestCase):
    def test_web_is_a_source_without_descriptions(self):
        src = SimpleNamespace(ATS={"greenhouse": SimpleNamespace(description=lambda job: "text"),
                                   "lever": SimpleNamespace(description=None)})
        self.assertEqual(engine._without_descriptions(src), {"lever", "web"})
        self.assertIn("web", engine._without_descriptions(SimpleNamespace()))


if __name__ == "__main__":
    unittest.main()
