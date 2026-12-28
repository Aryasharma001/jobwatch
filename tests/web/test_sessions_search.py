"""The signed-in sites' search wiring (sessionlane.Lanes.search, start_search, schedule_searches, search_now; engine.apply_tick)
against the scripted fakes of tests/apply/session_fakes.py and tests/apply/test_sitesearch_lane.py: no browser, no network, no
real site. When a search may run, in whose window, what it leaves for Auto mode's candidate selection, and LinkedIn's route."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import engine, linkedinlane, sessionlane, sessions
from jobwatch.apply import linkedin as li
from jobwatch.apply import sitesearch as ss
from jobwatch.models import Fit, Profile

from tests.apply.test_sitesearch_lane import Clock, ResultsPage, card, links, wellfound
from tests.web.helpers import mk_job
from tests.web.test_sessions_engine import Wiring

SITE = "wellfound"


class LocationMatching:
    """A backend title is strong; outside Bengaluru (or Remote) the owner's location filter fails, a hard mismatch."""

    def score(self, job, profile):
        loc = (job.location or "").lower()
        if loc and "bengaluru" not in loc and "remote" not in loc:
            return Fit("other", 10, reasons=["location: %s is not one of your locations" % job.location])
        if "sales" in job.title.lower():
            return Fit("excluded", 0)
        return Fit("strong", 90, level="mid", families=["backend"], reasons=["backend role"])


class SearchBase(Wiring):
    def setUp(self):
        super().setUp()
        self.match = LocationMatching()
        self.clock = Clock()
        self.lanes.search_wait, self.lanes.search_clock = self.clock.wait, self.clock
        self.results = ResultsPage({}, default={"anchors": []})
        self.opener.pages[:] = [self.results]
        self.mode("auto", families=["backend"], locations=["Bengaluru"], allow_remote=True)
        self.addCleanup(lambda: self.lanes.wait_searches(5))

    def plan(self, key=SITE):
        return ss.plan_pages(key, engine.load_profile())

    def script(self, key=SITE, **first):
        """The first result page of `key` shows `first` (anchors, cards); every other page is empty."""
        self.results.pages = {self.plan(key)[0]: first}

    def events(self, level=None):
        return [e["message"] for e in reversed(self.store.recent_events(500)) if level is None or e["level"] == level]

    def search(self, key=SITE, manual=False):
        return self.lanes.search(self.store, key, manual=manual)

    def on(self, site=SITE):
        sessions.accept(self.store, site)

    def job(self, i, *a, **kw):
        job = mk_job(i, "Backend Engineer", source=SITE, token=SITE, company="Acme Corp %d" % i, location="Bengaluru")
        job.url = job.apply_url = wellfound(100 + i)
        return self.store.upsert_jobs([job], [self.match.score(job, Profile())])[0]


class WhatIsStored(SearchBase):
    def test_found_jobs_are_stored_and_only_those_inside_the_filters_are_queued(self):
        self.on()
        near, far = wellfound(1), wellfound(2, "backend-engineer-berlin")
        self.script(anchors=links(near, far), cards=[card(near, "Backend Engineer", "Acme Corp", "Bengaluru"),
                                                     card(far, "Backend Engineer", "Globex", "Berlin")])
        out = self.search()
        self.assertEqual((out["ran"], out["new"], out["passed"], out["stopped"]), (True, 2, 1, ""), out)
        self.assertIn("Searched Wellfound: 2 new jobs, 1 passed your filters", self.events("info"))
        a = self.store.job_id_for_key("wellfound:wellfound:1000001")
        b = self.store.job_id_for_key("wellfound:wellfound:1000002")
        self.assertEqual(self.lanes.live_ids(), set())          # the search queues nothing itself
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 1)
        self.assertEqual(self.lanes.live_ids() | {a}, {a})
        self.wait()
        self.assertEqual(self.app(a)[0], "FILLED")
        self.assertFalse(self.app(b)[0])
        self.assertEqual(self.store.get_job(b)["tier"], "other")

    def test_every_fit_tier_but_never_an_exclude_word(self):
        self.mode("auto", families=["backend"], locations=["Bengaluru"], exclude_words=["blockchain"])
        self.on()
        urls = [wellfound(1), wellfound(2), wellfound(3)]
        self.script(anchors=links(*urls), cards=[card(urls[0], "Backend Engineer", "Firm 1", "Bengaluru"),
                                                 card(urls[1], "Blockchain Engineer", "Firm 2", "Bengaluru"),
                                                 card(urls[2], "Backend Engineer", "Firm 3", "")])
        self.match = mock.Mock()
        self.match.score = lambda job, profile: Fit("other" if job.company == "Firm 3" else "strong", 30, reasons=["ok"])
        out = self.search()
        self.assertEqual((out["new"], out["passed"]), (3, 2))
        self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 2)
        self.wait()


class When(SearchBase):
    def test_not_while_a_job_runs_and_jobs_wait_for_a_search(self):
        self.on()
        release = threading.Event()
        self.addCleanup(release.set)
        self.flow.before = lambda page, kw: release.wait(5) and None
        jid = self.job(1)
        self.assertTrue(self.send(jid))
        end = time.monotonic() + 5
        while not self.lanes.lane(SITE).status()["running"] and time.monotonic() < end:
            time.sleep(0.01)
        busy = sessionlane.SEARCH_CLAIM["busy"].format(label="Wellfound")
        self.assertEqual(self.search()["reason"], busy)
        self.assertEqual(sessionlane.search_now(self.store, SITE), busy)
        release.set()
        self.wait()
        self.assertTrue(self.search()["ran"])

    def test_while_it_searches_jobs_wait_and_sign_in_is_refused(self):
        self.on()
        gate, inside = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        real = self.results.goto

        def goto(url, **kw):
            got = real(url, **kw)
            if not inside.is_set():
                inside.set()
                gate.wait(5)
            return got

        self.results.goto = goto
        self.script(anchors=links(wellfound(1)))
        self.assertEqual(sessionlane.search_now(self.store, SITE), "")
        self.assertTrue(inside.wait(5))
        self.assertEqual(sessionlane.search_now(self.store, SITE),
                         sessionlane.SEARCH_CLAIM["searching"].format(label="Wellfound"))
        self.assertEqual(self.lanes.sign_in(self.store, SITE), linkedinlane.SEARCH_SIGNIN.format(label="Wellfound"))
        jid = self.job(1)
        self.assertTrue(self.send(jid))
        self.assertEqual(self.hold(SITE), linkedinlane.SEARCH_REASON.format(label="Wellfound"))
        self.assertEqual(self.flow.calls, [])
        self.assertTrue(self.lanes.status()["lanes"][SITE]["searching"])
        self.assertTrue([r for r in sessionlane.status_rows(self.store) if r["key"] == SITE][0]["searching"])
        gate.set()
        self.assertTrue(self.lanes.wait_searches(5))
        self.wait()
        self.assertEqual(len(self.flow.calls), 1)
        self.assertEqual(self.app(jid)[0], "FILLED")

    def test_not_while_the_sign_in_window_is_open(self):
        self.on()
        closed = threading.Event()
        self.addCleanup(closed.set)
        self.lanes.signer = lambda opener, profile_dir, url, **kw: (closed.wait(5), "the window was closed")
        self.assertEqual(self.lanes.sign_in(self.store, SITE), "")
        text = sessionlane.SEARCH_CLAIM["signin"].format(label="Wellfound")
        self.assertEqual(self.search()["reason"], text)
        self.assertEqual(sessionlane.search_now(self.store, SITE), text)
        self.assertEqual(self.results.visits, [])
        closed.set()
        end = time.monotonic() + 5
        while self.lanes.lane(SITE).status()["signing_in"] and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(self.search()["ran"])

    def test_only_on_signed_in_unpaused_in_auto_mode_and_the_applying_hours(self):
        self.script(anchors=links(wellfound(1)))
        cases = []
        self.assertEqual(self.search()["reason"], sessionlane.NOT_ON.format(label="Wellfound"))
        self.on()
        sessions.mark_signed_out(self.store, SITE)
        cases.append(self.search()["reason"])
        sessions.mark_signed_in(self.store, SITE)
        sessions.pause(self.store, SITE, time.time())
        cases.append(self.search()["reason"])
        self.store.set_setting("session:" + SITE, dict(self.store.get_setting("session:" + SITE), paused_until=0))
        for mode in ("review", "off"):
            self.mode(mode, families=["backend"], locations=["Bengaluru"])
            cases.append(self.search()["reason"])
        self.mode("auto", families=["backend"], locations=["Bengaluru"])
        with mock.patch.object(engine, "apply_window_text", return_value="Applying hours: closed now."):
            cases.append(self.search()["reason"])
        self.assertEqual(cases[0], sessionlane.SEARCH_SIGNED_OUT.format(label="Wellfound"))
        self.assertTrue(cases[1].startswith("Wellfound showed a security check: jobwatch does not search or apply there"))
        self.assertEqual(cases[2:4], [sessionlane.SEARCH_AUTO_ONLY.format(label="Wellfound")] * 2)
        self.assertEqual(cases[4], "jobwatch searches Wellfound only in your applying hours. Applying hours: closed now.")
        self.assertEqual((self.results.visits, self.opener.dirs), ([], []))
        self.store.set_setting("rehearsal", 1)
        out = self.search()
        self.assertEqual((out["ran"], out["new"]), (True, 1))          # practice mode searches too
        self.assertEqual(self.opener.dirs, [str(sessions.profile_dir(SITE))])

    def test_a_site_switched_off_or_paused_during_a_run_stops_it(self):
        self.on()
        flat = self.plan()
        self.results.pages = {u: {"anchors": links(wellfound(i))} for i, u in enumerate(flat)}
        real = self.results.goto

        def goto(url, **kw):
            got = real(url, **kw)
            if len(self.results.visits) == 2:
                sessions.turn_off(self.store, SITE)
            return got

        self.results.goto = goto
        out = self.search()
        self.assertEqual((out["stopped"], out["pages"]), ("stopped", 2))

    def test_stop_ends_a_search_at_once(self):
        self.on()
        self.lanes.search_wait, self.lanes.search_clock = None, time.monotonic     # the real 20 s gap, cut short by stop
        self.results.pages = {u: {"anchors": links(wellfound(i))} for i, u in enumerate(self.plan())}
        self.assertEqual(sessionlane.search_now(self.store, SITE), "")
        end = time.monotonic() + 5
        while not self.results.visits and time.monotonic() < end:
            time.sleep(0.01)
        t0 = time.monotonic()
        self.assertTrue(self.lanes.stop(5))
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(len(self.results.visits), 1)
        self.assertTrue(any("stopped early: applying stopped" in m for m in self.events("info")))


class HowOften(SearchBase):
    def test_four_runs_a_day_and_six_hours_apart_unless_asked(self):
        self.on()
        self.script(anchors=links(wellfound(1)))
        self.assertEqual(self.lanes.schedule_searches(self.store), [SITE])
        self.assertTrue(self.lanes.wait_searches(5))
        self.assertEqual(sessions.searches_today(self.store, SITE), 1)
        self.assertEqual(self.lanes.schedule_searches(self.store), [])
        reason = sessionlane.search_reason(self.store, SITE)
        self.assertRegex(reason, r"^jobwatch searched Wellfound at \d\d:\d\d; it searches Wellfound again after \d\d:\d\d\.$")
        for _ in range(3):
            self.assertEqual(sessionlane.search_now(self.store, SITE), "")
            self.assertTrue(self.lanes.wait_searches(5))
        self.assertEqual(sessions.searches_today(self.store, SITE), 4)
        self.assertEqual(sessionlane.search_now(self.store, SITE), sessionlane.SEARCH_RUNS.format(label="Wellfound"))
        self.assertEqual(self.lanes.search(self.store, SITE, manual=True)["reason"],
                         sessionlane.SEARCH_RUNS.format(label="Wellfound"))
        self.assertEqual(len(self.opener.dirs), 4)

    def test_due_again_six_hours_later_and_yesterdays_runs_do_not_count(self):
        self.on()
        old = (datetime.now() - timedelta(hours=6, minutes=1)).isoformat(timespec="microseconds")
        yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="microseconds")
        self.store.set_setting("session:" + SITE, dict(self.store.get_setting("session:" + SITE), last_search_at=old,
                                                       search_runs=[yesterday] * 6 + [old]))
        self.assertEqual(sessionlane.search_reason(self.store, SITE), "")
        five = (datetime.now() - timedelta(hours=5, minutes=59)).isoformat(timespec="microseconds")
        self.store.set_setting("session:" + SITE, dict(self.store.get_setting("session:" + SITE), last_search_at=five))
        self.assertTrue(sessionlane.search_reason(self.store, SITE).startswith("jobwatch searched Wellfound at "))
        self.assertEqual(sessionlane.search_reason(self.store, SITE, manual=True), "")

    def test_the_minute_tick_starts_only_due_searches(self):
        self.on()
        self.script(anchors=links(wellfound(1)))
        engine.apply_tick(self.store)
        self.assertTrue(self.lanes.wait_searches(5))
        self.assertEqual(len(self.opener.dirs), 1)
        engine.apply_tick(self.store)
        self.assertTrue(self.lanes.wait_searches(5))
        self.assertEqual(len(self.opener.dirs), 1)          # not due: nothing opened
        self.mode("review", families=["backend"], locations=["Bengaluru"])
        with mock.patch.object(sessionlane.Lanes, "schedule_searches", side_effect=AssertionError("asked")):
            engine.apply_tick(self.store)                    # outside Auto mode the tick does not even ask

    def test_the_tick_opens_nothing_for_a_site_that_is_off(self):
        with mock.patch.object(engine, "browser_missing", side_effect=AssertionError("checked")):
            self.assertEqual(engine.session_searches(self.store), [])
        self.assertEqual(self.opener.dirs, [])


class SearchNowReasons(SearchBase):
    def test_plain_reasons(self):
        say = lambda key=SITE: sessionlane.search_now(self.store, key)  # noqa: E731
        self.assertEqual(say("host:acme.example"), "jobwatch cannot search acme.example.")
        self.assertEqual(say("nonsense"), "That is not a site jobwatch knows.")
        self.assertEqual(say(), sessionlane.NOT_ON.format(label="Wellfound"))
        self.on()
        self.on("glassdoor")
        self.assertEqual(say("glassdoor"), "")                       # Bengaluru: Glassdoor has a search page for it
        self.assertTrue(self.lanes.wait_searches(5))
        self.mode("auto", families=["backend"], locations=["Pune"], allow_remote=False)
        self.assertEqual(say("glassdoor"), "jobwatch has no Glassdoor search page for your roles and places, so it does not "
                                           "search Glassdoor.")
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(say(), sessionlane.NO_BROWSER)
        self.lanes._stopping = True
        try:
            self.assertEqual(say(), sessionlane.SEARCH_STOPPING)
        finally:
            self.lanes._stopping = False
        self.assertEqual(say(), "")
        self.assertTrue(self.lanes.wait_searches(5))
        for text in sessionlane.SEARCH_CLAIM.values():
            self.assertTrue(text.endswith("."), text)


class LinkedInSearch(SearchBase):
    def setUp(self):
        super().setUp()
        self.li_runs = []
        self.li_gate = threading.Event()
        self.addCleanup(self.li_gate.set)

        def runner(job, answers, **kw):
            self.li_runs.append(kw)
            self.li_gate.wait(5)
            return li.Result("SKIPPED", "the posting is closed")

        self.li_lane.runner = runner

    def test_results_go_through_add_link_into_linkedins_lane(self):
        sessions.accept(self.store, "linkedin")
        url = self.plan("linkedin")[0]
        old = "https://www.linkedin.com/jobs/view/2222222/"
        known = self.linkedin_job(2222222, "Backend Engineer")
        self.store.set_application(known, "SKIPPED", "outside your filters")
        found = {"anchors": [["https://www.linkedin.com/jobs/view/backend-engineer-at-acme-corp-1111111/", "Backend Engineer"],
                             [old, "Backend Engineer"]]}
        self.results.pages, self.results.default = {url: found}, found
        with mock.patch.object(linkedinlane, "add_link", wraps=linkedinlane.add_link) as add:
            out = self.search("linkedin")
        self.assertEqual((out["ran"], out["stopped"], out["new"], out["passed"]), (True, "", 1, 1), out)
        self.assertEqual([c.args[2] for c in add.call_args_list], ["https://www.linkedin.com/jobs/view/1111111/"])
        self.assertEqual([c.kwargs for c in add.call_args_list], [{"wide": True}])
        jid = self.store.job_id_for_key("linkedin:linkedin:1111111")
        self.assertIn(jid, self.li_lane.live_ids())
        self.assertNotIn(known, self.li_lane.live_ids())            # stored before: left to the engine's own rules
        self.assertEqual(self.opener.dirs, [str(sessions.profile_dir("linkedin"))])
        self.assertIn("Searched LinkedIn: 1 new job, 1 sent to jobwatch's LinkedIn window", self.events("info")[-1])
        self.li_gate.set()
        self.assertTrue(self.li_lane.wait_idle(5))
        self.assertEqual(len(self.li_runs), 1)

    def test_linkedin_waits_for_its_lane_and_its_lane_waits_for_the_search(self):
        sessions.accept(self.store, "linkedin")
        jid = self.linkedin_job(3333333, "Backend Engineer")
        self.assertTrue(self.li_lane.submit(self.store, jid, auto_submit=True, origin="auto", wide=True))
        end = time.monotonic() + 5
        while not self.li_runs and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(self.search("linkedin")["reason"], sessionlane.SEARCH_CLAIM["busy"].format(label="LinkedIn"))
        self.li_gate.set()
        self.assertTrue(self.li_lane.wait_idle(5))
        self.assertEqual(self.li_lane.claim_search(threading.current_thread()), "")
        try:
            self.assertEqual(self.li_lane.sign_in(self.store), linkedinlane.SEARCH_SIGNIN.format(label="LinkedIn"))
            self.assertEqual(self.li_lane._why_held(self.store), linkedinlane.SEARCH_REASON.format(label="LinkedIn"))
            self.assertTrue(self.li_lane.status()["searching"])
        finally:
            self.li_lane.release_search(threading.current_thread())
        self.assertFalse(self.li_lane.status()["searching"])

    def test_linkedin_off_searches_nothing(self):
        self.assertEqual(self.search("linkedin")["reason"], sessionlane.NOT_ON.format(label="LinkedIn"))
        self.assertEqual(self.opener.dirs, [])
