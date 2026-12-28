"""One site search run (sessionlane.search_run, docs/SESSIONS.md, Search) against scripted result pages: no browser, no network,
no real site. The page loads its result links from the sanitised fixtures (tests/apply/fixtures/html/sitesearch_*) or from
made-up links of the same form; a fake clock stands in for the waits.

The real-browser class at the end (JOBWATCH_BROWSER=1) puts the fixtures into Chromium with every request answered locally or
aborted: the passive Turnstile of Wellfound and Cutshort is no security check, a visible one is, and one whole run reads the
fixture pages."""
from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import contextmanager
from unittest import mock
from typing import Dict, List, Optional

from jobwatch import sessionlane, sessions
from jobwatch.apply import runner
from jobwatch.apply import sitesearch as ss
from jobwatch.models import Profile

from tests.apply import session_fakes as F
from tests.apply.test_sitesearch import BASE, HTML, IDS
from tests.web.helpers import Base

MORE = ss.ADAPTERS["glassdoor"].more_button


class Clock:
    """clock() and wait(seconds) for search_run: waiting only moves the time on."""

    def __init__(self, t: float = 1000.0):
        self.t, self.waits = t, []

    def __call__(self) -> float:
        return self.t

    def wait(self, seconds: float) -> None:
        self.waits.append(round(seconds, 3))
        self.t += seconds


class Response:
    def __init__(self, status: int):
        self.status = status


def card(url: str, title: str = "", company: str = "", location: str = "") -> dict:
    return {"hrefs": [url], "title": title, "company": company, "location": [location] if location else [], "posted": "",
            "text": ""}


def wellfound(i: int, slug: str = "backend-engineer") -> str:
    return "https://wellfound.com/jobs/%d-%s" % (1000000 + i, slug)


def glassdoor(i: int) -> str:
    return ("https://www.glassdoor.co.in/job-listing/backend-engineer-acme-JV_IC2940587_KO0,16_KE17,21.htm?jl=%d"
            % (1000000000000 + i))


class ResultsPage(F.FakeSitePage):
    """The site's window: goto(url) shows what `pages[url]` scripts (else `default`): anchors (list of [href, text]), cards,
    more (lists of anchors each press of the more button adds), status, title, headings, alerts, password, sign_in, captcha,
    turnstile, land_on, markers, cost (seconds the load takes on `clock`)."""

    def __init__(self, pages: Dict[str, dict], clock: Optional[Clock] = None, default: Optional[dict] = None):
        super().__init__(title="Jobs", headings=())
        self.pages, self.clock, self.default = pages, clock, dict(default or {})
        self.spec: dict = {}
        self.loads: List[tuple] = []
        self._mark = 0

    def goto(self, url, wait_until=None, timeout=None):
        self.visits.append(url)
        spec = self.spec = dict(self.pages.get(url, self.default))
        self.url = spec.get("land_on") or url
        self.page_title = spec.get("title", "Jobs")
        self.headings, self.alerts = list(spec.get("headings", ())), list(spec.get("alerts", ()))
        self.password, self.sign_in, self.captcha = spec.get("password", 0), spec.get("sign_in", 0), spec.get("captcha", False)
        self.markers = dict(spec.get("markers", {}))
        self._mark = len(self.calls)
        if self.clock is not None:
            self.loads.append((url, self.clock()))
            self.clock.t += spec.get("cost", 0)
        if spec.get("raise"):
            raise spec["raise"]
        return Response(spec.get("status", 200))

    def presses(self) -> int:
        return sum(1 for c in self.calls[self._mark:] if c[:2] == ("click", "more"))

    def locator(self, selector: str):
        if selector == MORE and self.presses() < len(self.spec.get("more", ())):
            return F.FakeLoc(self, [F.FakeControl(self, "more", "Show more jobs")])
        return super().locator(selector)

    def evaluate(self, script: str, arg=None):
        if script == ss._COLLECT_JS:
            anchors = list(self.spec.get("anchors", ()))
            for extra in list(self.spec.get("more", ()))[:self.presses()]:
                anchors += list(extra)
            return {"anchors": anchors, "cards": list(self.spec.get("cards", ())), "ld": []}
        if script == sessionlane.TURNSTILE_JS:
            return bool(self.spec.get("turnstile"))
        return super().evaluate(script, arg)


def links(*urls: str) -> list:
    return [[u, "Backend Engineer"] for u in urls]


class RunBase(Base):
    """A real Store in a temp home; the run itself gets the fakes directly."""

    def setUp(self):
        super().setUp()
        q = mock.patch.object(sessionlane, "SETTLE_MS", 0)
        q.start()
        self.addCleanup(q.stop)
        self.clock = Clock()
        self.stop_after: Optional[int] = None

    def run_search(self, key: str, page: ResultsPage, profile: Profile, loads: Optional[dict] = None) -> dict:
        page.clock = page.clock or self.clock
        opener = F.FakeOpener(page)

        def should_stop() -> bool:
            return self.stop_after is not None and len(page.visits) >= self.stop_after

        self.opener = opener
        return sessionlane.search_run(self.store, key, profile, opener=opener, profile_dir="/tmp/x", should_stop=should_stop,
                                      wait=self.clock.wait, clock=self.clock, loads=loads)

    def events(self, level: Optional[str] = None) -> List[str]:
        return [e["message"] for e in reversed(self.store.recent_events(500)) if level is None or e["level"] == level]

    def plan(self, key: str, profile: Profile) -> List[List[str]]:
        return sessionlane._query_pages(key, profile)


WF = Profile(current_title="Engineer", families=["backend"], locations=["India"], allow_remote=True)
GD = Profile(current_title="", families=["backend"], locations=["Bengaluru"], allow_remote=False)


class Bounds(RunBase):
    def test_pages_follow_the_plan_in_order_and_at_least_the_gap_apart(self):
        groups = self.plan("wellfound", WF)
        flat = [u for g in groups for u in g]
        self.assertEqual(flat, ss.plan_pages("wellfound", WF))
        self.assertLessEqual(len(flat), ss.MAX_QUERIES * ss.MAX_PAGES)
        n = iter(range(1000))
        pages = {u: {"anchors": links(wellfound(next(n)), wellfound(next(n))), "cost": 3} for u in flat}
        page = ResultsPage(pages)
        out = self.run_search("wellfound", page, WF)
        self.assertEqual(page.visits, flat)
        times = [t for _u, t in page.loads]
        self.assertTrue(all(b - a >= ss.MIN_GAP_S for a, b in zip(times, times[1:])), times)
        self.assertEqual((out["pages"], out["found"], out["new"], out["stopped"]), (len(flat), 2 * len(flat), 2 * len(flat), ""))
        self.assertEqual(self.opener.dirs, ["/tmp/x"])

    def test_the_gap_also_holds_from_the_last_run(self):
        page = ResultsPage({}, default={"anchors": links(wellfound(1))})
        self.run_search("wellfound", page, WF, loads={"at": self.clock() - 5})
        self.assertEqual(self.clock.waits[0], ss.MIN_GAP_S - 5)

    def test_a_page_that_adds_no_new_job_ends_its_query(self):
        groups = self.plan("wellfound", WF)
        first = groups[0]
        self.assertEqual(len(first), 3)
        pages = {first[0]: {"anchors": links(wellfound(1), wellfound(2))}, first[1]: {"anchors": links(wellfound(2))},
                 first[2]: {"anchors": links(wellfound(3))}}
        page = ResultsPage(pages, default={"anchors": links(wellfound(9))})
        out = self.run_search("wellfound", page, WF)
        self.assertNotIn(first[2], page.visits)
        self.assertEqual(page.visits[:3], [first[0], first[1], groups[1][0]])
        self.assertEqual(out["found"], 3)          # 1, 2 and 9, each once

    def test_ten_minutes_at_most(self):
        n = iter(range(1000))
        pages = {u: {"anchors": links(wellfound(next(n))), "cost": 200} for g in self.plan("wellfound", WF) for u in g}
        page = ResultsPage(pages)
        out = self.run_search("wellfound", page, WF)
        self.assertEqual(out["stopped"], "time")
        self.assertEqual(len(page.visits), 3)
        self.assertLessEqual(page.loads[-1][1] - page.loads[0][1], sessionlane.SEARCH_MAX_S)
        self.assertIn("stopped early: a search stops after 10 minutes", out["message"])
        self.assertEqual(out["new"], 3)            # what was found before the limit is kept

    def test_should_stop_ends_the_run_at_once(self):
        self.stop_after = 1
        n = iter(range(1000))
        page = ResultsPage({u: {"anchors": links(wellfound(next(n)))} for g in self.plan("wellfound", WF) for u in g})
        out = self.run_search("wellfound", page, WF)
        self.assertEqual((len(page.visits), out["stopped"]), (1, "stopped"))
        self.assertEqual(out["new"], 1)

    def test_jobs_are_kept_once_per_site_id_across_pages(self):
        groups = self.plan("wellfound", WF)
        same = wellfound(7)
        page = ResultsPage({}, default={"anchors": links(same, same + "?utm=x")})
        out = self.run_search("wellfound", page, WF)
        self.assertEqual((out["found"], out["new"]), (1, 1))
        self.assertEqual(page.visits, groups[0][:2] + [g[0] for g in groups[1:]])
        self.assertIsNotNone(self.store.job_id_for_key("wellfound:wellfound:1000007"))


class MoreButton(RunBase):
    def test_at_most_two_presses_each_collected_and_read(self):
        url = self.plan("glassdoor", GD)[0][0]
        spec = {"anchors": links(glassdoor(1), glassdoor(2)),
                "more": [links(glassdoor(3)), links(glassdoor(4)), links(glassdoor(5))]}
        page = ResultsPage({url: spec})
        out = self.run_search("glassdoor", page, GD)
        self.assertEqual(out["presses"], ss.MORE_PRESSES)
        self.assertEqual(out["found"], 4)
        self.assertEqual([c[:2] for c in page.calls], [("click", "more")] * 2)
        self.assertEqual(self.clock.waits[:2], [ss.MIN_GAP_S] * 2)     # each press waits out the gap like a page load

    def test_a_press_that_adds_nothing_ends_the_pressing(self):
        url = self.plan("glassdoor", GD)[0][0]
        page = ResultsPage({url: {"anchors": links(glassdoor(1)), "more": [links(glassdoor(1)), links(glassdoor(2))]}})
        out = self.run_search("glassdoor", page, GD)
        self.assertEqual((out["presses"], out["found"]), (1, 1))

    def test_a_block_after_a_press_stops(self):
        url = self.plan("glassdoor", GD)[0][0]
        page = ResultsPage({url: {"anchors": links(glassdoor(1)), "more": [links(glassdoor(2))]}})
        real = page.locator

        def locator(sel):
            if sel == '[role="alert"]' and page.presses():
                return F.FakeLoc(page, [F.FakeControl(page, "text", text="Let's do a quick security check")])
            return real(sel)

        page.locator = locator
        out = self.run_search("glassdoor", page, GD)
        self.assertEqual((out["stopped"], out["presses"]), ("challenge", 1))
        self.assertTrue(sessions.paused(self.store, "glassdoor"))


class Stops(RunBase):
    def test_a_security_check_pauses_the_site_six_hours_and_stops(self):
        flat = [u for g in self.plan("wellfound", WF) for u in g]
        for how in ({"status": 403}, {"status": 429}, {"title": "Just a moment..."}, {"alerts": ["Verify you are human"]},
                    {"captcha": True}, {"turnstile": True}, {"land_on": "https://wellfound.com/cdn-cgi/challenge-platform/x"}):
            with self.subTest(how=how):
                self.store.set_setting("session:wellfound", {"state": "on"})
                pages = {flat[0]: {"anchors": links(wellfound(1))}, flat[1]: dict(how, anchors=links(wellfound(2)))}
                page = ResultsPage(pages, default={"anchors": links(wellfound(3))})
                out = self.run_search("wellfound", page, WF)
                self.assertEqual(out["stopped"], "challenge")
                self.assertEqual(page.visits, flat[:2])
                until = sessions.get(self.store, "wellfound")["paused_until"]
                import time as _t
                self.assertAlmostEqual(until - _t.time(), sessions.PAUSE_S, delta=60)
                self.assertIn(sessionlane.SEARCH_CHALLENGE_NOTE.format(label="Wellfound"), self.events("warn"))
                self.assertEqual(out["found"], 1)        # page 2 is never collected
                self.assertIn("stopped early: Wellfound showed a security check", out["message"])

    def test_linkedin_answering_a_search_with_its_home_page_is_a_block(self):
        url = ss.plan_pages("linkedin", WF)[0]
        page = ResultsPage({url: {"land_on": "https://www.linkedin.com/", "anchors": links()}})
        out = self.run_search("linkedin", page, WF)
        self.assertEqual(out["stopped"], "challenge")
        self.assertTrue(sessions.paused(self.store, "linkedin"))

    def test_a_sign_in_wall_marks_the_site_signed_out_and_stops(self):
        flat = [u for g in self.plan("wellfound", WF) for u in g]
        for how in ({"password": 1}, {"sign_in": 1}, {"headings": ["Please sign in to continue"]},
                    {"land_on": "https://wellfound.com/login"},
                    {"markers": {ss.ADAPTERS["wellfound"].signed_out_css[0]: 1}}):
            with self.subTest(how=how):
                self.store.set_setting("session:wellfound", {"state": "on"})
                page = ResultsPage({flat[0]: dict(how, anchors=links(wellfound(1)))})
                out = self.run_search("wellfound", page, WF)
                self.assertEqual((out["stopped"], page.visits), ("signed_out", flat[:1]))
                self.assertTrue(sessions.is_signed_out(self.store, "wellfound"))
                self.assertFalse(sessions.paused(self.store, "wellfound"))

    def test_an_unverified_site_without_a_known_link_stops_once_with_the_layout_note(self):
        for key in sorted(ss.UNVERIFIED):
            with self.subTest(key=key):
                flat = ss.plan_pages(key, WF)
                self.assertGreater(len(flat), 1)
                odd = [["https://%s/jobs/12345" % ss.ADAPTERS[key].label.lower(), "x"]]
                page = ResultsPage({}, default={"anchors": odd})
                before = len(self.events())
                out = self.run_search(key, page, WF)
                self.assertEqual((out["stopped"], page.visits), ("layout", flat[:1]))
                new = self.events()[before:]
                note = ss.LAYOUT_NOTE.format(label=ss.ADAPTERS[key].label)
                self.assertEqual(new.count(note), 1)
                self.assertEqual(out["found"], 0)

    def test_a_verified_site_without_results_goes_on_with_the_next_query(self):
        groups = self.plan("wellfound", WF)
        page = ResultsPage({groups[1][0]: {"anchors": links(wellfound(1))}}, default={"anchors": []})
        out = self.run_search("wellfound", page, WF)
        self.assertEqual(page.visits, [g[0] for g in groups[:2]] + groups[1][1:2] + [g[0] for g in groups[2:]])
        self.assertEqual((out["stopped"], out["found"]), ("", 1))
        self.assertNotIn(ss.LAYOUT_NOTE.format(label="Wellfound"), self.events())

    def test_a_page_that_does_not_load_stops_the_run(self):
        flat = ss.plan_pages("wellfound", WF)
        page = ResultsPage({flat[0]: {"anchors": links(wellfound(1))}, flat[1]: {"raise": TimeoutError("Timeout 60000ms")}})
        out = self.run_search("wellfound", page, WF)
        self.assertEqual((out["stopped"], out["new"], len(page.visits)), ("error", 1, 2))

    def test_no_browser(self):
        opener = F.FakeOpener(error=sessionlane.NoBrowser("install Playwright"))
        out = sessionlane.search_run(self.store, "wellfound", WF, opener=opener, profile_dir="/tmp/x",
                                     should_stop=lambda: False, wait=self.clock.wait, clock=self.clock)
        self.assertEqual((out["stopped"], out["pages"]), ("no_browser", 0))


class Stored(RunBase):
    def test_found_jobs_are_stored_scored_and_told_in_one_event(self):
        flat = ss.plan_pages("wellfound", WF)
        page = ResultsPage({flat[0]: {"anchors": links(wellfound(1), wellfound(2, "senior-engineer"), wellfound(3)),
                                      "cards": [card(wellfound(1), "Backend Engineer", "Acme Corp", "Bengaluru"),
                                                card(wellfound(2, "senior-engineer"), "Sales Lead", "Globex", "Bengaluru"),
                                                card(wellfound(3), "Platform Engineer", "Initech", "Remote")]}},
                           default={"anchors": []})
        out = self.run_search("wellfound", page, WF)
        self.assertEqual((out["new"], out["passed"]), (3, 2))
        rows = {r["job_id"]: r for r in (self.store.get_job(i) for i in range(1, 10)) if r}
        self.assertEqual(rows[str(1000001)]["source"], "wellfound")
        self.assertEqual(rows[str(1000001)]["tier"], "strong")
        self.assertEqual(rows[str(1000001)]["company"], "Acme Corp")
        self.assertEqual(rows[str(1000001)]["apply_url"], wellfound(1))
        self.assertEqual(rows[str(1000002)]["tier"], "excluded")
        self.assertEqual(sessions.site_for_job(rows[str(1000003)]), "wellfound")
        info = self.events("info")
        self.assertEqual(info.count("Searched Wellfound: 3 new jobs, 2 passed your filters"), 1)
        again = self.run_search("wellfound", ResultsPage(dict(page.pages), default={"anchors": []}), WF)
        self.assertEqual((again["found"], again["new"]), (3, 0))
        self.assertIn("Searched Wellfound: 0 new jobs, 0 passed your filters", self.events("info"))

    def test_nothing_is_queued_by_the_run(self):
        flat = ss.plan_pages("wellfound", WF)
        self.run_search("wellfound", ResultsPage({flat[0]: {"anchors": links(wellfound(1))}}, default={"anchors": []}), WF)
        jid = self.store.job_id_for_key("wellfound:wellfound:%d" % 1000001)
        self.assertIsNotNone(jid)
        self.assertFalse(self.store.get_job(jid).get("app_status"))
        self.assertEqual(self.apply.runs, [])


# ------------------------------------------------------------------------------------------------------- a real browser
try:
    import playwright  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False
ENABLED = bool(os.environ.get("JOBWATCH_BROWSER")) and HAVE_PW

# A Turnstile box drawn the way the widget draws itself: its frame inside a closed shadow root, next to the answer field.
SHADOW_BOX = """<script>
for (const t of document.querySelectorAll('[name="cf-turnstile-response"]')) {
  const host = t.parentElement.insertBefore(document.createElement('div'), t);
  const root = host.attachShadow({mode: 'closed'});
  root.innerHTML = '<iframe src="https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/turnstile/if/ov2/av0/x/normal" '
    + 'style="width:300px;height:65px;border:0"></iframe>';
  if (%s) t.value = 'answered';
}
</script>"""
LIGHT_FRAME = ('<iframe src="https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/turnstile/if/ov2/av0/x/normal" '
               'style="width:300px;height:65px;border:0"></iframe>')
# What a signed-in window would not show: the fixtures were seen signed out, so their sign-in controls are taken away.
SIGNED_IN = """<script>
for (const sel of ['#signedOutGlobalNav', '[data-test="sign-in-button"]', '#nav-user-login', '#nav-user-signup'])
  for (const n of document.querySelectorAll(sel)) n.remove();
for (const n of document.querySelectorAll('a, button'))
  if (/^\\s*(log ?in|sign ?in|sign up|candidate login)\\s*$/i.test(n.textContent || '')) n.remove();
</script>"""
PROFILES = {"wellfound": WF, "glassdoor": GD,
            "instahyre": Profile(current_title="", families=["backend"], locations=["Bangalore"], allow_remote=False),
            "cutshort": Profile(current_title="", families=["backend"], locations=["Bengaluru"], allow_remote=False)}


@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class RealBrowser(RunBase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._tmp = tempfile.TemporaryDirectory(prefix="jobwatch-search-")
        cls._pw = sync_playwright().start()
        cls.ctx = runner.launch_browser(cls._pw, True, cls._tmp.name)
        cls.served: Dict[str, str] = {}
        cls.navigations: List[str] = []

        def route(r):
            if r.request.is_navigation_request():
                cls.navigations.append(r.request.url)
            body = cls.served.get(r.request.url)
            if body is not None and r.request.method == "GET":
                r.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
            else:
                r.abort()

        cls.ctx.route("**/*", route)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.ctx.close()
        finally:
            cls._pw.stop()
            cls._tmp.cleanup()

    def html(self, key: str, extra: str = "") -> str:
        return (HTML / ("sitesearch_%s_search.html" % key)).read_text(encoding="utf-8").replace("</body>", extra + "</body>", 1)

    def load(self, key: str, extra: str = ""):
        page = self.ctx.new_page()
        self.addCleanup(page.close)
        page.set_content(self.html(key, extra).replace("<head>", '<head><base href="%s">' % BASE[key], 1),
                         wait_until="domcontentloaded")
        return page

    def test_the_passive_turnstile_is_no_security_check(self):
        for key in ("wellfound", "cutshort"):
            with self.subTest(key=key):
                page = self.load(key)
                self.assertFalse(sessionlane.visible_check(page))
                self.assertNotEqual(sessionlane.read_state(page, key)[0], "challenge")
                self.assertNotEqual(sessionlane.search_state(page, key), "challenge")
                self.assertIsNone(runner._gate(page, runner._body(page) or ""))
        self.assertEqual(self.load("cutshort").locator('[name="cf-turnstile-response"]').count(), 1)

    def test_a_visible_turnstile_stops(self):
        for extra in (SHADOW_BOX % "false", LIGHT_FRAME):
            with self.subTest(extra=extra[:30]):
                page = self.load("cutshort", extra)
                self.assertTrue(sessionlane.visible_check(page))
                self.assertEqual(sessionlane.read_state(page, "cutshort")[0], "challenge")
                self.assertEqual(sessionlane.search_state(page, "cutshort"), "challenge")
        self.assertEqual(runner._gate(self.load("cutshort", LIGHT_FRAME), ""), "challenge")

    def test_an_answered_turnstile_is_no_security_check(self):
        self.assertFalse(sessionlane.visible_check(self.load("cutshort", SHADOW_BOX % "true")))

    def opener(self):
        ctx = self.ctx

        @contextmanager
        def opener(_profile_dir):
            page = ctx.new_page()
            try:
                yield type("Window", (), {"pages": [page], "new_page": lambda s: page})()
            finally:
                page.close()
        return opener

    def run_fixture(self, key: str, extra: str) -> dict:
        profile = PROFILES[key]
        planned = ss.plan_pages(key, profile)
        self.assertTrue(planned)
        type(self).served = {u: self.html(key, extra) for u in planned}
        del self.navigations[:]
        self.store.set_setting("session:" + key, {"state": "on"})
        return sessionlane.search_run(self.store, key, profile, opener=self.opener(), profile_dir="",
                                      should_stop=lambda: False, wait=self.clock.wait, clock=self.clock)

    def test_one_run_over_the_fixture_pages(self):
        for key in ("wellfound", "instahyre", "glassdoor", "cutshort"):
            with self.subTest(key=key):
                out = self.run_fixture(key, SIGNED_IN)
                groups = sessionlane._query_pages(key, PROFILES[key])
                self.assertEqual(out["stopped"], "", self.events())
                self.assertEqual(out["found"], len(IDS[key]))
                self.assertEqual(out["new"], len(IDS[key]))
                # the first query's second page adds nothing new (the same fixture), so later pages are not loaded
                self.assertEqual(self.navigations, groups[0][:2] + [g[0] for g in groups[1:]])
                self.assertLessEqual(out["presses"], ss.MORE_PRESSES)
                ids = {self.store.get_job(self.store.job_id_for_key("%s:%s:%s" % (key, key, sid)))["job_id"]
                       for sid in IDS[key]}
                self.assertEqual(ids, set(IDS[key]))

    def test_a_signed_out_result_page_stops_the_run(self):
        for key in ("wellfound", "instahyre", "glassdoor", "cutshort"):
            with self.subTest(key=key):
                out = self.run_fixture(key, "")
                self.assertEqual((out["stopped"], out["pages"], out["found"]), ("signed_out", 1, 0))
                self.assertTrue(sessions.is_signed_out(self.store, key))


if __name__ == "__main__":
    unittest.main()
