"""scripts/build_registry.py add-only mode for the vendors Indian employers use (keka, zohorecruit, workable, workday), network
stubbed: token forms, the India place filter and its false-match guards, vendor probes, pacing and 429 holds, candidates.txt deny
lines and names, and the written document."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.sources import _util  # noqa: F401  (temp JOBWATCH_HOME)
from jobwatch import net
from jobwatch.models import Job

_spec = importlib.util.spec_from_file_location(
    "build_registry_india", Path(__file__).resolve().parents[2] / "scripts" / "build_registry.py")
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)


def write(d: Path, name: str, text: str) -> str:
    p = d / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def quietly():
    stack = contextlib.ExitStack()
    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
    stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return stack


def job(title, location, url="https://example.com/x"):
    return Job("x", "Acme Corp", "x", title + location, title, location, url)


class Tokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_india_vendor_tokens(self):
        f = write(self.d, "t.txt", "keka:AcmeCorp\nKEKA:globex\nzohorecruit:Initech\nworkable:acme-corp\n"
                                   "workday:Globex/WD5/Globex_Careers\nworkday:acme/wd12/External\nsmartrecruiters:acme\n"
                                   "keka:acme.corp\nkeka:-acme\nzohorecruit:a_b\nworkday:acme/wd1\nworkday:acme/wdx/Site\n"
                                   "workday:acme/wd1/Site/extra\nworkday:ac.me/wd1/Site\nworkday:acme/wd1-impl/Site\n"
                                   "keka:acmecorp\n"
                                   "jazzhr:AcmeJobs\njazzhr:acme.jobs\nbreezy:acme\nzohorecruit:Acme.ZohoRecruit.in\n"
                                   "zohorecruit:careers.globex.example\n"
                                   "zohorecruit:acme..in\nzohorecruit:.acme.in\nzohorecruit:acme/jobs\nkula:globex\n"
                                   "oraclecloud:ACME.fa.ocs.oraclecloud.com/CX_1\noraclecloud:acme.example.com/CX_1\n"
                                   "oraclecloud:acme.fa.ocs.oraclecloud.com\n")
        self.assertEqual(B.parse_tokens([f], B.HARVEST_ATS),
                         [("keka", "acmecorp"), ("keka", "globex"), ("zohorecruit", "initech"), ("workable", "acme-corp"),
                          ("workday", "globex/wd5/Globex_Careers"), ("workday", "acme/wd12/External"),
                          ("smartrecruiters", "acme"),
                          ("jazzhr", "acmejobs"), ("zohorecruit", "acme.zohorecruit.in"),
                          ("zohorecruit", "careers.globex.example"),
                          ("kula", "globex"), ("oraclecloud", "acme.fa.ocs.oraclecloud.com/CX_1")])

    def test_default_vendors_still_skip_the_india_vendors(self):
        f = write(self.d, "t.txt", "keka:acme\nworkday:acme/wd1/Site\ngreenhouse:acme\n")
        self.assertEqual(B.parse_tokens([f]), [("greenhouse", "acme")])

    def test_candidate_boards_names_and_deny_lines(self):
        c = write(self.d, "c.txt", "Acme Corp = keka:AcmeCorp\nGlobex | globex\nInitech = workday:initech/wd3/Careers\n"
                                   "!workable:globex\n!KEKA:Initech\n")
        named, denied = B.candidate_boards(c)
        self.assertEqual(named, {("keka", "acmecorp"): "Acme Corp", ("workday", "initech/wd3/careers"): "Initech"})
        self.assertEqual(denied, {("workable", "globex"), ("keka", "initech")})
        self.assertEqual(B.candidate_boards(None), ({}, set()))
        self.assertEqual(B.candidate_boards(str(self.d / "missing.txt")), ({}, set()))


class IndiaPlaces(unittest.TestCase):
    def test_indian_places(self):
        for loc in ("Bengaluru, Karnataka, India", "Bangalore", "Gurugram", "Gurgaon, Haryana", "Delhi NCR", "Noida", "Pune",
                    "Hyderabad, Telangana", "Chennai", "Mumbai", "Kolkata", "Ahmedabad", "Kochi, Kerala", "Jaipur", "Indore",
                    "Chandigarh", "Coimbatore", "Thiruvananthapuram", "Trivandrum", "India", "Pan India", "Remote - India",
                    "Kochi, Japan; Bengaluru, India", "Pune; Berlin, Germany"):
            self.assertTrue(B.in_india(loc), loc)

    def test_shared_place_names_and_lookalikes_are_not_india(self):
        for loc in ("Kochi, Japan", "Hyderabad, Sindh, Pakistan", "Delhi, NY, USA", "Delhi, Ontario, Canada", "Indianapolis, IN",
                    "Neptune, NJ", "Indiana, USA", "Punekar Street, London", "Berlin", "", None):
            self.assertFalse(B.in_india(loc), loc)

    def test_workday_place_from_the_posting_address(self):
        self.assertEqual(B.workday_place("https://acme.wd5.myworkdayjobs.com/Ext/job/Bengaluru-India/Engineer_R1"),
                         "Bengaluru India")
        self.assertEqual(B.workday_place("https://acme.wd5.myworkdayjobs.com/Ext/job/IND-Pune_Office/Engineer_R2"),
                         "IND Pune Office")
        self.assertEqual(B.workday_place("https://acme.wd5.myworkdayjobs.com/Ext/details/Engineer_R3"), "")
        self.assertEqual(B.workday_place(None), "")


class Probes(unittest.TestCase):
    def setUp(self):
        stub = mock.patch.object(B.robots, "require")     # adapters check robots.txt first: no network in tests
        stub.start()
        self.addCleanup(stub.stop)

    def test_workday_counts_india_from_the_address_when_the_location_is_a_count(self):
        jobs = [job("Software Engineer", "2 Locations",
                    "https://acme.wd1.myworkdayjobs.com/Ext/job/Hyderabad/Software-Engineer_R1"),
                job("Software Engineer", "3 Locations",
                    "https://acme.wd1.myworkdayjobs.com/Ext/job/Austin-TX/Software-Engineer_R2"),
                job("Backend Engineer", "Pune, India", "https://acme.wd1.myworkdayjobs.com/Ext/job/Pune/Backend-Engineer_R3"),
                job("Payroll Specialist", "Chennai", "https://acme.wd1.myworkdayjobs.com/Ext/job/Chennai/Payroll_R4")]
        with mock.patch.object(B.ATS["workday"], "fetch", return_value=jobs):
            self.assertEqual(B.probe("workday", "acme/wd1/Ext"), ("ok", 4, 3, 2, 0))

    def test_workable_probe_reads_the_documented_list_once_and_keeps_the_board_name(self):
        data = {"name": "Acme Corp", "jobs": [
            {"shortcode": "A1", "title": "Senior Backend Engineer", "locations": [{"city": "Bengaluru", "country": "India"}]},
            {"shortcode": "A2", "title": "Data Engineer", "telecommuting": True, "locations": [{"country": "India"}]},
            {"shortcode": "A3", "title": "Account Manager", "locations": [{"city": "Mumbai", "country": "India"}]}]}
        calls, checked = [], []

        def fake_jget(url, **kw):
            calls.append((url, kw))
            return data
        with mock.patch.object(B._common, "jget", side_effect=fake_jget), \
                mock.patch.object(B.robots, "require", side_effect=checked.append):
            self.assertEqual(B.probe("workable", "acme-corp"), ("ok", 3, 2, 2, 1, "Acme Corp"))
        url = "https://www.workable.com/api/accounts/acme-corp?details=true"
        self.assertEqual(calls, [(url, {"retries": 0})])
        self.assertEqual(checked, [url])

    def test_robots_refusal_is_its_own_outcome(self):
        refuse = B._common.SourceError("www.workable.com: robots.txt asks jobwatch not to read /api/accounts/acme")
        with mock.patch.object(B.robots, "require", side_effect=refuse), mock.patch.object(B._common, "jget") as jget:
            self.assertEqual(B.probe("workable", "acme"), ("robots",))
        jget.assert_not_called()
        chosen, drops = B.select_additions([], {("workable", "acme"): ["robots"]}, [], 10)
        self.assertEqual((chosen, drops), ([], {"robots.txt keeps jobwatch away": 1}))

    def test_workable_429_carries_its_retry_after(self):
        err = net.HttpError(429, "https://www.workable.com/x", retry_after=30.0, hold=86000.0)
        with mock.patch.object(B._common, "jget", side_effect=err), mock.patch.object(B.robots, "require"):
            r = B.probe("workable", "acme")
        self.assertEqual((r[0], r[2]), ("error", 86000.0))
        self.assertIn("HTTP 429", r[1])
        with mock.patch.object(B._common, "jget", side_effect=net.HttpError(429, "https://www.workable.com/x")), \
                mock.patch.object(B.robots, "require"):
            self.assertIsNone(B.probe("workable", "acme")[2])

    def test_wrapped_429_keeps_its_retry_after(self):
        def boom(c):
            try:
                raise net.HttpError(429, "https://acme.wd1.myworkdayjobs.com/x", hold=120.0)
            except net.HttpError as e:
                raise B._common.SourceError(f"workday/{c.token}: {e}") from e
        with mock.patch.object(B.ATS["workday"], "fetch", side_effect=boom):
            r = B.probe("workday", "acme/wd1/Ext")
        self.assertEqual((r[0], r[2]), ("error", 120.0))

    def test_zoho_site_that_answers_an_html_page_is_no_board(self):
        page = "<!DOCTYPE html><html><head><link rel=stylesheet></head><body>Not here</body></html>"
        with mock.patch.object(B.ATS["zohorecruit"], "tget", return_value=page):
            self.assertEqual(B.probe("zohorecruit", "acme"), ("none",))
        with mock.patch.object(B.ATS["zohorecruit"], "tget", return_value="Oops! It seems that the joblist has been removed."):
            self.assertEqual(B.probe("zohorecruit", "acme"), ("none",))

    def test_zoho_rss_india_posting(self):
        rss = ("<rss><channel><item><title>Backend Developer</title>"
               "<link>https://acme.zohorecruit.com/jobs/Careers/1001/Backend</link>"
               "<guid>1001</guid><description>&lt;p&gt;Location: Coimbatore, Tamil Nadu, India&lt;br&gt;&lt;/p&gt;</description>"
               "</item></channel></rss>")
        with mock.patch.object(B.ATS["zohorecruit"], "tget", return_value=rss):
            self.assertEqual(B.probe("zohorecruit", "acme"), ("ok", 1, 1, 1, 0))

    def test_smartrecruiters_country_code_in(self):
        jobs = [job("Software Engineer", "Bengaluru, IN"), job("Backend Engineer", "IN (remote)"),
                job("Data Engineer", "Pune, IN"),
                job("Software Engineer", "Indianapolis, US"), job("Platform Engineer", "Berlin, DE"),
                job("QA Engineer", "Austin, US")]
        with mock.patch.object(B.ATS["smartrecruiters"], "fetch", return_value=jobs):
            self.assertEqual(B.probe("smartrecruiters", "Acme"), ("ok", 6, 6, 3, 1))
        with mock.patch.object(B.ATS["greenhouse"], "fetch", return_value=[job("Software Engineer", "Austin, IN")]):
            self.assertEqual(B.probe("greenhouse", "acme")[3], 0)    # IN is a US state outside SmartRecruiters

    def test_zoho_board_name_comes_from_the_feed_title(self):
        rss = ("<rss><channel><title>Globex Labs - Careers</title><item><title>Software Engineer</title>"
               "<link>https://globex.zohorecruit.in/jobs/Careers/7/Engineer</link><guid>7</guid>"
               "<description>&lt;p&gt;Location: Pune, India&lt;br&gt;&lt;/p&gt;</description></item></channel></rss>")
        with mock.patch.object(B.ATS["zohorecruit"], "tget", return_value=rss):
            self.assertEqual(B.probe("zohorecruit", "globex.zohorecruit.in"), ("ok", 1, 1, 1, 0, "Globex Labs"))

    def test_unknown_keka_tenant_and_unresolvable_hosts_are_no_board(self):
        with mock.patch.object(B.ATS["keka"], "jget", side_effect=ValueError("not JSON")):
            self.assertEqual(B.probe("keka", "acme"), ("none",))
        with mock.patch.object(B.ATS["keka"], "fetch",
                               side_effect=RuntimeError("curl: (6) Could not resolve host: acme.keka.com")):
            self.assertEqual(B.probe("keka", "acme"), ("none",))
        with mock.patch.object(B.ATS["keka"], "fetch", side_effect=RuntimeError("curl: (28) Operation timed out")):
            self.assertEqual(B.probe("keka", "acme")[0], "error")


class Selection(unittest.TestCase):
    def test_india_vendors_need_an_india_engineering_posting(self):
        self.assertTrue(B.worth_sweeping(["ok", 5, 2, 1, 0], "keka"))
        self.assertFalse(B.worth_sweeping(["ok", 5, 2, 0, 2], "workable"))
        self.assertTrue(B.worth_sweeping(["ok", 5, 2, 0, 2], "greenhouse"))
        self.assertTrue(B.worth_sweeping(["ok", 5, 2, 0, 2]))
        self.assertTrue(B.worth_sweeping(["ok", 5, 2, 1, 0, "Acme Corp"], "workable"))

    def test_noise_tokens(self):
        for ats, tok in (("keka", "acmedemo"), ("keka", "acme-uat"), ("workday", "acme/wd1/Site_Test"),
                         ("zohorecruit", "sandboxco"),
                         ("workday", "acme/wd3/Careers_Staging"), ("greenhouse", "acme_test"), ("workable", "test")):
            self.assertTrue(B.is_noise_token(ats, tok), tok)
        for ats, tok in (("keka", "testwise"), ("keka", "contestly"), ("workday", "acme/wd1/External"), ("zohorecruit", "qanvas"),
                         ("workable", "latest-co")):
            self.assertFalse(B.is_noise_token(ats, tok), tok)

    def test_select_additions_with_india_vendors(self):
        results = {("keka", "acme"): ["ok", 9, 4, 3, 0], ("workable", "remote-only"): ["ok", 9, 4, 0, 4],
                   ("greenhouse", "remote-only"): ["ok", 9, 4, 0, 4], ("workday", "acme/wd1/Ext_Demo"): ["ok", 9, 4, 4, 0],
                   ("zohorecruit", "globex"): ["ok", 3, 1, 1, 0]}
        chosen, drops = B.select_additions([], results, [], 10)
        self.assertEqual([(a, t) for a, t, _ in chosen],
                         [("keka", "acme"), ("zohorecruit", "globex"), ("greenhouse", "remote-only")])
        self.assertEqual(drops, {"no India engineering postings": 1, "sandbox, demo, test or internal board": 1})

    def test_display_names(self):
        self.assertEqual(B.display_name("workday", "globex-corp/wd5/Globex_Careers"), "Globex Corp")
        self.assertEqual(B.display_name("keka", "initech"), "Initech")
        self.assertEqual(B.display_name("workable", "acme-1", "Acme Corp "), "Acme Corp")
        self.assertEqual(B.display_name("zohorecruit", "initech.zohorecruit.in"), "Initech")
        self.assertEqual(B.display_name("zohorecruit", "careers.globex.example"), "Globex")
        self.assertEqual(B.display_name("zohorecruit", "acme"), "Acme")


class Pacing(unittest.TestCase):
    def test_gap_between_probe_starts_of_one_vendor(self):
        p = B.Pacer({"keka": 0.15})
        t0 = time.time()
        self.assertTrue(p.wait("keka"))
        self.assertTrue(p.wait("keka"))
        self.assertTrue(p.wait("greenhouse"))
        self.assertGreaterEqual(time.time() - t0, 0.14)

    def test_429_holds(self):
        p = B.Pacer({}, max_hold=900)
        self.assertTrue(p.hold("keka", 5))                 # short: paused at least 60 s
        self.assertGreater(p.until["keka"], time.time() + 55)
        self.assertFalse(p.hold("workable", None))         # wait not stated: stop for this run
        self.assertFalse(p.hold("workday", 86000))         # far longer than max_hold: stop for this run
        self.assertFalse(p.wait("workable"))
        self.assertFalse(p.wait("workday"))
        self.assertTrue(p.wait("zohorecruit"))


class AddOnlyIndia(unittest.TestCase):
    def test_add_tokens_with_india_vendors(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            out = d / "companies.json"
            out.write_text(json.dumps({"generated": "2026-01-01", "count": 2, "per_ats": {}, "engineering_jobs_seen": 100,
                                       "india_engineering_jobs_seen": 10, "companies": [
                {"name": "Acme Corp", "ats": "greenhouse", "token": "acme", "tier": "market"},
                {"name": "Wrong Co", "ats": "ashby", "token": "wrongco", "tier": "market"}]}), encoding="utf-8")
            toks = write(d, "t.txt", "keka:acmeindia\nkeka:globex\nkeka:denied-co\nzohorecruit:initech\nworkable:first-co\n"
                                     "workable:second-co\nworkday:initech/wd3/Careers\nworkday:onsite/wd1/Ext\nkeka:acmedemo\n")
            cands = write(d, "c.txt", "Acme India = keka:acmeindia\n!keka:denied-co\n!ashby:WrongCo\n")
            probes = {("keka", "acmeindia"): ("ok", 12, 6, 5, 0), ("keka", "globex"): ("ok", 4, 2, 0, 2),
                      ("zohorecruit", "initech"): ("ok", 3, 2, 1, 0),
                      ("workable", "first-co"): ("error", "HTTP 429 for https://apply.workable.com/x", None),
                      ("workday", "initech/wd3/Careers"): ("ok", 60, 40, 7, 1),
                      ("workday", "onsite/wd1/Ext"): ("ok", 20, 10, 0, 0)}
            seen = []

            def fake_probe(ats, tok):
                seen.append((ats, tok))
                return probes[(ats, tok)]
            a = SimpleNamespace(tokens=[toks], exclude=None, cache=str(d / "cache.json"), threads=6, max_add=10, dry_run=False,
                                candidates=cands)
            with mock.patch.object(B, "probe", side_effect=fake_probe), mock.patch.object(B, "board_owner", return_value=None), \
                    mock.patch.dict(B.VENDOR_GAP, {"keka": 0, "zohorecruit": 0, "workday": 0, "workable": 0}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(B.add_tokens(a, out), 0)
            self.assertNotIn(("keka", "denied-co"), seen)       # deny line: never probed
            self.assertNotIn(("keka", "acmedemo"), seen)        # demo tenant: never probed
            self.assertNotIn(("workable", "second-co"), seen)   # first Workable probe got a 429 with no stated wait
            doc = json.loads(out.read_text(encoding="utf-8"))
            got = {(e["ats"], e["token"]): e["name"] for e in doc["companies"]}
            self.assertEqual(got, {("greenhouse", "acme"): "Acme Corp",
                                   ("keka", "acmeindia"): "Acme India",   # deny line removed wrongco
                                   ("zohorecruit", "initech"): "Initech", ("workday", "initech/wd3/Careers"): "Initech"})
            self.assertEqual(doc["count"], 4)
            self.assertEqual(doc["per_ats"], {"greenhouse": 1, "keka": 1, "workday": 1, "zohorecruit": 1})
            self.assertEqual(doc["engineering_jobs_seen"], 148)
            self.assertEqual(doc["india_engineering_jobs_seen"], 23)
            self.assertIn("  keka: 3 tokens, 2 probed, 2 boards answered, 2 with engineering, 1 with India engineering, 1 added, "
                          "5 India engineering postings on the added boards", buf.getvalue())
            self.assertIn("  workable: 2 tokens, 0 probed", buf.getvalue())
            seen.clear()
            with mock.patch.object(B, "probe", side_effect=lambda ats, tok: seen.append((ats, tok)) or ("none",)), \
                    mock.patch.dict(B.VENDOR_GAP, {"keka": 0, "zohorecruit": 0, "workday": 0, "workable": 0}):
                with quietly():
                    B.add_tokens(a, out)
            self.assertEqual(seen, [("workable", "first-co"), ("workable", "second-co")])   # only the unprobed ones are retried


if __name__ == "__main__":
    unittest.main()
