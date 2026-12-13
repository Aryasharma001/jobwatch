from __future__ import annotations

import json
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

from jobwatch import net
from jobwatch.discovery import discover
from jobwatch.discovery.extract import Candidate, Hit
from jobwatch.models import Job
from tests.discovery._util import load, no_network

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
GH = "https://boards.greenhouse.io/acmecorp/jobs/1"
LV = "https://jobs.lever.co/globex/0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa"


def job(jid, title="Backend Engineer", token="acmecorp", posted="", source="greenhouse", url=""):
    return Job(source=source, company="Acme Corp", token=token, id=jid, title=title, posted=posted,
               url=url or f"https://boards.greenhouse.io/{token}/jobs/{jid}")


def no_careers(*a, **kw):
    return []


class Discover(unittest.TestCase):
    def test_resolves_each_candidate_via_ats(self):
        calls = []

        def resolve(lead):
            calls.append(lead)
            return [job("1")] if lead == GH else [job("2", source="lever", token="globex")]

        with no_network():
            res = discover([Hit(GH, "Backend Engineer - Acme Corp"), Hit(LV + "?utm_source=x", "Globex - Platform Engineer")],
                           resolve=resolve, careers=no_careers)
        self.assertEqual(calls, [GH, LV])
        self.assertEqual([j.key for j in res.jobs], ["greenhouse:acmecorp:1", "lever:globex:2"])
        self.assertEqual((res.resolved, res.dead, res.skipped), (2, [], 0))

    def test_dead_posting_falls_back_to_careers_search(self):
        asked = []

        def careers(company, title, domain=None):
            asked.append((company, title, domain))
            return [job("99", title="Platform Engineer", source="lever", token="globex")]

        res = discover([Hit(LV, "Globex - Platform Engineer"), Hit("https://careers.initech.example/jobs/7", "Data Engineer - Initech")],
                       resolve=lambda lead: [], careers=careers)
        self.assertEqual(res.dead, [LV, "https://careers.initech.example/jobs/7"])
        self.assertEqual(asked, [("Globex", "Platform Engineer", None), ("Initech", "Data Engineer", "careers.initech.example")])
        self.assertEqual([j.key for j in res.jobs], ["lever:globex:99"])
        self.assertEqual(res.resolved, 2)
        self.assertTrue(any("own boards" in n for n in res.notes))

    def test_per_candidate_exception_is_isolated(self):
        def resolve(lead):
            if "lever" in lead:
                raise RuntimeError("socket closed")
            return [job("1")]

        def careers(company, title, domain=None):
            raise ValueError("careers page unreadable")

        res = discover([Hit(LV, "Globex - Platform Engineer"), Hit(GH, "Backend Engineer - Acme Corp")], resolve=resolve,
                       careers=careers)
        self.assertEqual([j.id for j in res.jobs], ["1"])
        self.assertEqual(res.dead, [LV])
        self.assertEqual(len(res.notes), 2)
        self.assertIn("RuntimeError: socket closed", res.notes[0])
        self.assertIn("careers search failed", res.notes[1])

    def test_dedupe_by_job_key(self):
        res = discover([Hit(GH), Hit("https://boards.greenhouse.io/acmecorp/jobs/2"), Hit(GH + "/?gh_src=x")],
                       resolve=lambda lead: [job("1"), job("3")], careers=no_careers)
        self.assertEqual([j.key for j in res.jobs], ["greenhouse:acmecorp:1", "greenhouse:acmecorp:3"])
        self.assertEqual(res.resolved, 2)

    def test_age_filter(self):
        jobs = [job("fresh", posted="2026-12-13T10:00:00Z"), job("old", posted="2026-12-11T10:00:00Z"),
                job("unknown", posted=""), job("garbage", posted="sometime"), job("day", posted="2026-12-13"),
                job("epoch", posted="1797141600")]
        res = discover([Hit(GH)], resolve=lambda lead: jobs, careers=no_careers, now=NOW, max_age_hours=24)
        self.assertEqual([j.id for j in res.jobs], ["fresh", "unknown", "garbage", "day", "epoch"])
        self.assertEqual(res.age_unknown, ["greenhouse:acmecorp:unknown", "greenhouse:acmecorp:garbage"])
        self.assertEqual(res.skipped, 1)
        tight = discover([Hit(GH)], resolve=lambda lead: jobs, careers=no_careers, now=NOW, max_age_hours=1)
        self.assertEqual([j.id for j in tight.jobs], ["unknown", "garbage"])
        self.assertEqual(len(discover([Hit(GH)], resolve=lambda lead: jobs, careers=no_careers).jobs), 6)

    def test_candidate_cap(self):
        hits = [Hit(f"https://boards.greenhouse.io/acmecorp/jobs/{i}") for i in range(10)]
        calls = []
        res = discover(hits, resolve=lambda lead: calls.append(lead) or [], careers=no_careers, max_candidates=3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(res.skipped, 7)

    def test_off_limits_never_resolved_and_results_guarded(self):
        calls = []

        def resolve(lead):
            calls.append(lead)
            return [job("1"), job("2", url="https://www.linkedin.com/jobs/view/2")]

        res = discover([Hit("https://www.linkedin.com/jobs/view/1", "Backend Engineer at Acme Corp"),
                        Candidate("https://in.indeed.com/viewjob?jk=1", "", "", "", "Acme", "Engineer"), Hit(GH)],
                       resolve=resolve, careers=no_careers)
        self.assertEqual(calls, [GH])
        self.assertEqual([j.id for j in res.jobs], ["1"])

    def test_never_raises_on_bad_input_or_bad_callables(self):
        def resolve(lead):
            return None

        for items in (None, [], [None, 5, object()], "", "not a lead", [Hit(GH)], "Backend Engineer at Globex"):
            res = discover(items, resolve=resolve, careers=lambda *a, **k: 7, max_age_hours=1)
            self.assertEqual(res.jobs, [])
        res = discover(12345, resolve=resolve, careers=no_careers)
        self.assertIn("could not read the input", res.notes[0])

    def test_url_less_lead_resolves_as_text(self):
        calls = []
        discover("Backend Engineer at Globex", resolve=lambda lead: calls.append(lead) or [], careers=no_careers)
        self.assertEqual(calls, ["Backend Engineer at Globex"])


class EndToEnd(unittest.TestCase):
    def test_pasted_results_to_jobs(self):
        routes = {
            "https://boards-api.greenhouse.io/v1/boards/acmecorp/jobs/4012345": load("greenhouse_job.json"),
            "https://api.lever.co/v0/postings/globex?mode=json": load("lever_board.json"),
        }
        requested, lock = [], threading.Lock()

        def fake_request(url, data, timeout, retries, headers):
            with lock:
                requested.append(url)
            if url in routes:
                return routes[url]
            raise net.HttpError(404, url)

        boom = AssertionError("real network use")
        with mock.patch.object(net, "_request", side_effect=fake_request), \
                mock.patch("socket.socket.connect", side_effect=boom), \
                mock.patch("socket.create_connection", side_effect=boom), \
                mock.patch("socket.getaddrinfo", side_effect=boom):
            res = discover(load("pasted_results.txt"), now=NOW, max_age_hours=24)
        self.assertEqual([(j.source, j.token, j.id, j.title) for j in res.jobs], [
            ("greenhouse", "acmecorp", "4012345", "Senior Backend Engineer"),
            ("lever", "globex", "22222222-2222-4a2b-9c3d-bbbbbbbbbbbb", "Platform Engineer")])
        self.assertEqual(res.jobs[0].company, "Acme Corp")
        self.assertEqual(res.jobs[0].posted, "2026-12-13T06:00:00Z")
        self.assertTrue(res.jobs[1].apply_url)
        self.assertEqual(res.dead, ["https://jobs.lever.co/globex/0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa"])
        self.assertEqual(res.resolved, 2)
        self.assertEqual(res.age_unknown, [])
        self.assertIn("https://api.lever.co/v0/postings/globex/0f3c2a11-1111-4a2b-9c3d-aaaaaaaaaaaa?mode=json", requested)
        self.assertEqual(requested.count("https://boards-api.greenhouse.io/v1/boards/acmecorp/jobs/4012345"), 1)
        for u in requested:
            self.assertNotIn("linkedin", u)
        self.assertLessEqual(len(requested), 1 + 2 + 12 + 3)
        json.dumps([j.asdict() for j in res.jobs])


if __name__ == "__main__":
    unittest.main()
