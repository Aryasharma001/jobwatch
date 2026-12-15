"""Jobs list (/jobs) and job detail (/job/<id>) on the Ledger UI: markup lint on every scenario, hostile data, filters returning
exactly what the store returns for the same query, the master-detail
and keyboard hooks, POST actions, and CSS coverage of every class these views emit."""
from __future__ import annotations

import html
import re
import time
import unittest
from urllib.parse import parse_qs

from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import job_detail as dv
from jobwatch.web.views import jobs as jv

from tests.web.helpers import WebBase
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
from tests.web.ui.test_css import _Classes, bundle, strip_comments

ROW_IDS = re.compile(r'data-href="/job/(\d+)"')
SHOWING = re.compile(r"Showing (\d+)-(\d+) of (\d+) jobs")
QUERIES = ["", "tier=all", "tier=strong&sort=newest", "tier=stretch", "tier=all&view=all&page=2", "tier=all&view=all&page=9",
           "tier=all&q=Engineer", "tier=all&q=Fish", "tier=all&source=greenhouse", "tier=all&remote=1", "tier=all&level=senior",
           "tier=all&family=data", "tier=all&domain=fintech", "tier=all&verdict=alert", "tier=all&verdict=auto&sort=newest",
           "tier=all&since=7&sort=newest", "tier=all&view=dismissed", "view=saved&tier=all", "view=applied&tier=all",
           "tier=all&location=Pune", "tier=zzz&view=zzz&sort=zzz&page=-3", "q=%3Cscript%3E&tier=all&view=all"]


def unstyled(html: str) -> list:
    """Classes in the markup that have no rule anywhere in the css bundle."""
    p = _Classes()
    p.feed(html)
    css = strip_comments(bundle())
    return sorted(c for c in p.found if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))


def hostile_row(i: int = 1, **over) -> jv.JobRow:
    h = hostile
    base = dict(id=i, title=h("title"), company=h("company"), location=h("location"), source=h("source"), score=87, tier="strong",
                first_seen="2026-12-12T10:00:00", posted=h("posted"), state="new", verdict="alert", verdict_reason=h("reason"),
                app_status="UNCONFIRMED", app_note=h("note"), url="https://example.com/x?a=1&b=\"'><script>", applyable=True,
                level=h("level"), families=(h("family"),), remote=True, required_yoe=5, salary=h("salary"),
                matched_domains=(h("domain"),), reasons=(h("why"),))
    base.update(over)
    return jv.JobRow(**base)


class JobsViewTest(unittest.TestCase):
    """The pure views with hostile strings in every field, and their empty states."""

    def setUp(self):
        self.ctx = Ctx(token="tok", path="/jobs")

    def page(self, **over) -> jv.JobsPage:
        f = jv.JobFilters(q=hostile("q"), tier="all", location=hostile("loc"), company=hostile("co"), source=hostile("src"))
        base = dict(filters=f, jobs=(hostile_row(1), hostile_row(2, state="dismissed", applyable=False, score=None)), total=60,
                    page=2, per_page=25, now=time.time(), next_url="/jobs?q=" + hostile("next"), sources=(hostile("src"), "lever"),
                    domain_labels=(("fintech", hostile("label")),), hidden_other=3)
        base.update(over)
        return jv.JobsPage(**base)

    def test_list_with_hostile_data_is_clean_and_escaped(self):
        out = str(jv.render(self.ctx, self.page()))
        assert_clean_page(out)
        assert_no_injection(out)
        self.assertIn('data-region="detail"', out)
        self.assertIn('data-preview="#job-detail"', out)
        self.assertIn("data-keynav", out)
        self.assertIn("data-search", out)
        self.assertIn("page 2 of 3", out)
        self.assertNotIn("more software jobs are hidden", out)          # only in the default "Best fits" view

    def test_empty_list_and_hidden_hint(self):
        out = str(jv.render(self.ctx, self.page(jobs=(), total=0, page=1, filters=jv.JobFilters())))
        assert_clean_page(out)
        self.assertIn("No jobs match these filters yet.", out)
        self.assertIn("3 more software jobs are hidden", out)
        self.assertIn("Show all software jobs", out)
        self.assertNotIn('class="pager"', out)
        filtered = str(jv.render(self.ctx, self.page(jobs=(), total=0, page=1, filters=jv.JobFilters(q="nothing"))))
        self.assertIn("Reset filters", filtered)

    def test_detail_with_hostile_data_and_every_status(self):
        timeline = tuple(dv.TimelineEntry("2026-12-1%dT10:00:00" % i, s, hostile("tl")) for i, s in
                         enumerate(("UNCONFIRMED", "NO_BROWSER", "FILLED", "NEEDS_HUMAN", "SUBMITTED", "ERROR")))
        vm = dv.JobDetail(job=hostile_row(), now=time.time(), description=hostile("desc") + "\nline two", timeline=timeline,
                          related=(hostile_row(9),))
        out = str(dv.render(Ctx(token="tok", path="/job/1"), vm))
        assert_clean_page(out)
        assert_no_injection(out)
        self.assertIn('<article id="job-detail"', out)
        self.assertIn("Not confirmed", out)
        self.assertIn(html.escape(dv.UNCONFIRMED_HINT), out)
        self.assertIn("Assisted apply", out)
        self.assertEqual(out.count("<h1"), 1)

    def test_detail_empty_states(self):
        vm = dv.JobDetail(job=jv.JobRow(id=3, title=""), now=time.time())
        out = str(dv.render(Ctx(token="tok"), vm))
        assert_clean_page(out)
        for text in ("Untitled job", "Company not stated", "Location not stated", "The description has not been fetched yet",
                     "Not started.", "No reasons were recorded"):
            self.assertIn(text, out)
        self.assertNotIn("/job/3/apply", out)                           # not an applyable board

    def test_every_class_is_styled(self):
        vm = dv.JobDetail(job=hostile_row(), now=time.time(), description="d", timeline=(dv.TimelineEntry("t", "UNCONFIRMED"),),
                          related=(hostile_row(9),))
        out = (str(jv.render(self.ctx, self.page())) + str(jv.render(self.ctx, self.page(jobs=(), total=0)))
               + str(dv.render(self.ctx, vm)))
        self.assertEqual(unstyled(out), [])

    def test_url_with_and_age(self):
        f = jv.JobFilters(q="a b", tier="all", domain="fintech")
        self.assertEqual(jv.url_with(f, page=2), "/jobs?q=a+b&tier=all&domain=fintech&view=active&sort=score&page=2")
        self.assertEqual(jv.url_with(jv.JobFilters(), tier=None, view=None, sort=None), "/jobs")
        now = time.mktime((2026, 12, 13, 12, 0, 0, 0, 0, -1))
        self.assertEqual(jv.age("2026-12-13T11:30:00", now)[0], "30m")
        self.assertEqual(jv.age("2026-12-13T07:00:00", now)[0], "5h")
        self.assertEqual(jv.age("2026-12-01T12:00:00", now)[0], "12d")
        self.assertEqual(jv.age("2026-08-01T12:00:00", now)[0], "4mo")
        self.assertEqual(jv.age("not a date", now), ("", ""))


class FullScenario(unittest.TestCase):
    """The full dummy dataset through the real server."""

    @classmethod
    def setUpClass(cls):
        cls.p = Preview("full").__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.p.__exit__(None, None, None)

    def test_pages_are_200_and_clean(self):
        jobs = self.p.store.list_jobs(tiers=["strong", "stretch", "other"], limit=1000)
        hostile_ids = [j["id"] for j in jobs if "<" in j["title"] or "<" in j["company"]]
        self.assertTrue(hostile_ids)
        for path in ["/jobs?" + q for q in QUERIES] + ["/job/%d" % j["id"] for j in jobs[::9]] + ["/job/%d" % i for i in hostile_ids]:
            s, _, body = self.p.get(path)
            self.assertEqual(s, 200, path)
            assert_clean_page(body)
            self.assertNotIn("<script>alert", body, path)
            self.assertNotIn("<img src=x", body, path)
        self.assertEqual(self.p.get("/job/999999")[0], 404)

    def expected(self, query: str) -> tuple:
        """Ids and total straight from the store for the same query: independent of the route's own filter code."""
        from datetime import datetime, timedelta
        q = {k: v[0] for k, v in parse_qs(query).items()}
        tiers = {"fit": ["strong", "stretch"], "strong": ["strong"], "stretch": ["stretch"], "all": ["strong", "stretch", "other"]}
        states = {"active": ["new", "seen", "saved", "applied_manually"], "saved": ["saved"], "applied": ["applied_manually"],
                  "dismissed": ["dismissed"], "all": None}
        kw = dict(tiers=tiers.get(q.get("tier"), tiers["fit"]), states=states.get(q.get("view", "active"), states["active"]),
                  q=q.get("q"), source=q.get("source"), location=q.get("location"), level=q.get("level"), family=q.get("family"),
                  remote=True if q.get("remote") == "1" else None, domain=q.get("domain"), verdict=q.get("verdict"),
                  since=(datetime.now() - timedelta(days=int(q["since"]))).isoformat() if q.get("since") else None)
        try:
            page = max(1, int(q.get("page", "1")))
        except ValueError:
            page = 1
        sort = q.get("sort") if q.get("sort") in ("score", "newest") else "score"
        rows = self.p.store.list_jobs(sort=sort, limit=25, offset=(page - 1) * 25, **kw)
        return [r["id"] for r in rows], self.p.store.count_jobs(**kw)

    def test_filters_return_what_the_store_returns(self):
        for query in QUERIES:
            body = self.p.get("/jobs?" + query)[2]
            ids, total = self.expected(query)
            got = [int(x) for x in ROW_IDS.findall(body.split('<ol class="wire')[1])] if '<ol class="wire' in body else []
            self.assertEqual(got, ids, query)
            self.assertEqual(int(SHOWING.search(body).group(3)), total, query)

    def test_master_detail_contract(self):
        body = self.p.get("/jobs?tier=all")[2]
        links = re.findall(r'<a [^>]*href="/job/(\d+)"[^>]*data-preview="#job-detail"', body)
        self.assertEqual(len(links), 25)
        self.assertEqual(body.count('data-region="detail"'), 1)
        detail = self.p.get("/job/" + links[0])[2]
        start = detail.index('<article id="job-detail"')
        end = detail.index("</article>", start) + len("</article>")
        self.assertNotIn("<article", detail[start + 1:end - 1])          # one self-contained element to swap in
        self.assertIn('class="job-detail__title"', detail[start:end])

    def test_keyboard_hooks_on_rows(self):
        body = self.p.get("/jobs?tier=all")[2]
        rows = body.split('<li class="wire__row')[1:]
        self.assertEqual(len(rows), 25)
        for row in rows:
            self.assertIn("data-keynav-item", row.split(">", 1)[0])
            self.assertIn('data-key-action="save"', row)
            self.assertIn('data-key-action="dismiss"', row)

    def test_every_class_used_by_the_real_pages_is_styled(self):
        job = self.p.store.list_jobs(tiers=["strong"], limit=1)[0]["id"]
        out = "".join(self.p.get(path)[2] for path in ("/jobs", "/jobs?tier=all&view=all", "/jobs?q=nothing-matches", "/job/%d" % job))
        self.assertEqual(unstyled(out), [])


class EmptyAndFreshScenarios(unittest.TestCase):
    def test_empty_and_fresh(self):
        for scenario in ("empty", "fresh"):
            with Preview(scenario) as p:
                for path in ("/jobs", "/jobs?tier=all&view=all", "/jobs?q=x"):
                    s, _, body = p.get(path)
                    self.assertEqual(s, 200, (scenario, path))
                    assert_clean_page(body)
                    self.assertIn("No jobs match these filters", body)


class JobActions(WebBase):
    """POST /job/<id>/<action>: same state changes, flashes and redirects as the legacy handler."""

    def test_actions_redirect_to_next_and_flash(self):
        jid = self.add_job(1, "Backend Engineer")
        for action, state, flash in (("saved", "saved", "Saved."), ("seen", "seen", "Restored."),
                                     ("dismissed", "dismissed", "Not interested: Backend Engineer. It is under Status: Not interested")):
            s, h, _ = self.post(f"/job/{jid}/{action}", {"next": "/jobs?tier=all&page=2"})
            self.assertEqual((s, h["Location"]), (303, "/jobs?tier=all&page=2"), action)
            self.assertEqual(self.store.get_job(jid)["state"], state)
            self.assertIn(flash, self.get("/jobs")[2], action)
        s, h, _ = self.post(f"/job/{jid}/applied", {"next": f"/job/{jid}"})
        self.assertEqual((s, h["Location"]), (303, f"/job/{jid}"))
        j = self.store.get_job(jid)
        self.assertEqual((j["state"], j["app_status"], j["app_note"]), ("applied_manually", "SUBMITTED", "marked as applied by you"))
        body = self.get(f"/job/{jid}")[2]
        self.assertIn("Marked as applied", body)
        self.assertIn("marked as applied by you", body)                    # the timeline

    def test_apply_refuses_boards_jobwatch_cannot_fill(self):
        jid = self.add_job(2, "Platform Engineer", source="lever")
        self.post(f"/job/{jid}/apply", {"next": "/jobs"})
        self.assertIn("cannot fill applications on this site", self.get("/jobs")[2])

    def test_csrf_unknown_action_missing_job_and_open_redirect(self):
        jid = self.add_job(1, "Backend Engineer")
        self.assertEqual(self.post(f"/job/{jid}/saved", {}, token=False)[0], 403)
        self.assertEqual(self.post(f"/job/{jid}/bogus", {})[0], 404)
        self.assertEqual(self.post("/job/99999/saved", {})[0], 404)
        self.assertEqual(self.get(f"/job/{jid}/saved")[0], 404)
        for bad in ("//evil.example", "https://evil.example", "/\\evil.example"):
            self.assertEqual(self.post(f"/job/{jid}/saved", {"next": bad})[1]["Location"], "/", bad)

    def test_timeline_lists_every_status_newest_first(self):
        jid = self.add_job(1, "Backend Engineer")
        for status, note in (("QUEUED", "queued"), ("NO_BROWSER", "Playwright is not installed"), ("UNCONFIRMED", "no page seen")):
            self.store.set_application(jid, status, note)
        body = self.get(f"/job/{jid}")[2]
        timeline = body.split('class="timeline"')[1].split("</ol>")[0]
        self.assertLess(timeline.index("no page seen"), timeline.index("Playwright is not installed"))
        self.assertLess(timeline.index("Playwright is not installed"), timeline.index("queued"))
        self.assertIn("Check the confirmation email", timeline)


if __name__ == "__main__":
    unittest.main()
