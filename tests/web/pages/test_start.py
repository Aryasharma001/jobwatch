"""Getting started (/start): the live ledger of the first run, journey polling hooks, the checklist, the Start applying
button, the Auto mode switch (POST /start/mode), the stats split, escaping. Engine journey data is faked where a state is needed."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine, paths
from jobwatch.web import app as webapp
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import start as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

LABELS = {"fintech": "Fintech", "health": "Health"}


def journey(**kw):
    base = {"stage": "ready", "profile_done": True, "sweep_running": False, "sweep_done": True, "progress": None,
            "counts": {"strong": 12, "stretch": 5, "applyable_strong": 8, "total": 300}, "mode": "review",
            "domains": ["fintech"], "ready_to_apply": True,
            "checklist": [{"key": "name", "label": "Your first and last name", "ok": True, "fix_url": "/profile#answers"}],
            "apply": {"started": False, "queued": 0, "done_today": 2, "cap": 10}}
    base.update(kw)
    return base


class StartScenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/start"])

    def test_scenarios(self):
        for sc in ("full", "empty"):
            status, _h, body = self.pages[(sc, "/start")]
            with self.subTest(scenario=sc):
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc)
                self.assertEqual(body.count('class="journey__step '), 5)
                self.assertIn("data-journey", body)
        status, headers, _ = self.pages[("fresh", "/start")]
        self.assertEqual((status, headers["location"]), (303, "/welcome"))

    def test_full_is_done_and_applying(self):
        body = self.pages[("full", "/start")][2]
        self.assertNotIn("data-poll", body)
        self.assertIn("Review matches", body)
        self.assertIn("Applying has started", body)
        self.assertIn('action="/start/mode"', body)
        self.assertIn('id="stats-card"', body)

    def test_empty_is_still_sweeping_and_polls(self):
        body = self.pages[("empty", "/start")][2]
        self.assertIn('data-poll="1"', body)
        self.assertNotIn("Review matches", body)
        self.assertIn("Counted when the first sweep finishes.", body)


class StartView(unittest.TestCase):
    def render(self, **kw):
        return view.render(Ctx(token="t"), view.start_vm(journey(**kw), LABELS, None))

    def test_progress_bar_hooks(self):
        html = self.render(sweep_done=False, sweep_running=True, progress=[30, 120])
        self.assertRegex(html, r'<progress class="progress" value="30" max="120" aria-label="Sweep progress" data-sweep-bar>')
        self.assertRegex(html, r'data-sweep-text aria-live="polite">30 of 120 companies checked<')
        self.assertIn('data-journey data-poll="1"', html)
        self.assertIn("<noscript>", html)
        indeterminate = self.render(sweep_done=False, sweep_running=True, progress=None)
        self.assertRegex(indeterminate, r'<progress class="progress" aria-label="Sweep progress" data-sweep-bar>')
        self.assertIn("Sweep running...", indeterminate)
        for bad in ([1], [5, 0], "x", [None, None]):
            self.assertIsNone(view.start_vm(journey(progress=bad), {}).progress, bad)

    def test_step_states(self):
        html = self.render(sweep_done=False, sweep_running=False)
        states = re.findall(r'class="journey__step journey__step--([a-z]+)"', html)
        self.assertEqual(states, ["done", "current", "todo", "todo", "todo"])
        self.assertIn("Start the first sweep", html)
        html = self.render(apply={"started": True, "queued": 3, "done_today": 0, "cap": 10})
        self.assertEqual(re.findall(r'journey__step--([a-z]+)"', html), ["done"] * 5)

    def test_cap_limits_the_review_button_and_checklist_blocks_it(self):
        self.assertIn("Start applying to the top 8 (you check each one)", self.render())
        self.assertIn("Start applying to the top 1 (you check each one)",
                      self.render(apply={"started": False, "queued": 0, "done_today": 9, "cap": 10}))
        blocked = self.render(ready_to_apply=False, checklist=[{"label": "Your resume file", "ok": False, "fix_url": "/profile#answers"}])
        self.assertNotIn('action="/start/apply"', blocked)
        self.assertRegex(blocked, r'<button class="btn btn--primary" type="button" disabled>')
        self.assertIn("Finish the checklist below first: Your resume file.", blocked)
        self.assertIn('href="/profile#answers">Fix this</a>', blocked)
        self.assertIn("is-attention", blocked)
        self.assertIn("Start applying now", self.render(mode="auto"))

    def test_auto_started_shows_the_parallel_lane(self):
        html = self.render(mode="auto", apply={"started": True, "queued": 4, "done_today": 1, "cap": 10, "applying_now": 2,
                                               "waiting": 2, "parallel": 3})
        self.assertIn("Applying has started: 4 queued.", html)
        self.assertRegex(html, r'<strong class="fig">2</strong> applying now, <strong class="fig">2</strong> waiting, up to '
                               r'<strong class="fig">3</strong> at the same time')

    def test_local_fix_urls_only(self):
        for bad in ("javascript:alert(1)", "//evil.example.com", "https://evil.example.com/", "/\\evil", None):
            self.assertEqual(view.local_url(bad), "/profile#answers", bad)
        self.assertEqual(view.local_url("/settings#pacing"), "/settings#pacing")

    def test_hostile_strings_are_escaped(self):
        bad = hostile("x")
        j = journey(checklist=[{"label": bad, "ok": False, "fix_url": "javascript:alert(1)"}], ready_to_apply=False,
                    domains=["fintech", "health"])
        html = view.render(Ctx(token="t", flash=bad), view.start_vm(j, {"fintech": bad, "health": "Health"},
                                                                     {"auto_submitted": 3}))
        assert_clean_page(html)
        assert_no_injection(html)
        self.assertNotIn("javascript:", html)

    def test_stats_card_counts_only(self):
        html = view.render(Ctx(), view.start_vm(journey(), {}, {"auto_submitted": 3, "filled_waiting": "2", "needs_you": None}))
        card = html.split('id="stats-card"')[1].split("</section>")[0]
        self.assertIn("<strong>3</strong> sent and confirmed by the site", card)      # the dashboard's words (counts.LABELS)
        self.assertIn("<strong>2</strong> filled", card)
        self.assertIn("<strong>0</strong> need you", card)
        self.assertNotIn("%", card)
        self.assertNotIn('id="stats-card"', view.render(Ctx(), view.start_vm(journey(), {}, None)))


class StartModeFlow(WebBase):
    def test_switch_mode_only_changes_the_mode(self):
        p = engine.load_profile()
        p.locations, p.families, p.past_employers = ["Pune"], ["ml"], ["Acme Corp"]
        engine.save_profile(p)
        s, h, _ = self.post("/start/mode", {"auto_mode": "review"})
        self.assertEqual((s, h["Location"]), (303, "/start"))
        p = engine.load_profile()
        self.assertEqual((engine.auto_mode(p), p.locations, p.families, p.past_employers), ("review", ["Pune"], ["ml"], ["Acme Corp"]))
        self.assertIn("Review mode is on", self.page_flash())

    def test_auto_kicks_applying(self):
        self.complete_setup()                 # Auto mode is refused until Setup is complete
        with mock.patch.object(engine, "kick_auto_apply", create=True,
                               return_value={"queued": 0, "reason": "Finish your checklist first: Phone number.",
                                             "started": False}) as kick:
            self.post("/start/mode", {"auto_mode": "auto"})
        self.assertEqual(kick.call_args.kwargs, {"reason": "mode changed on the start page"})
        self.assertEqual(engine.auto_mode(engine.load_profile()), "auto")
        self.assertIn("Finish your checklist first: Phone number.", self.page_flash())

    def test_bad_mode_and_no_profile(self):
        before = engine.auto_mode(engine.load_profile())
        self.post("/start/mode", {"auto_mode": HOSTILE})
        self.assertEqual(engine.auto_mode(engine.load_profile()), before)
        self.assertIn("Pick Off, Review or Auto.", self.page_flash())
        paths.profile_path().unlink()
        s, h, _ = self.post("/start/mode", {"auto_mode": "auto"})
        self.assertEqual((s, h["Location"]), (303, "/welcome"))
        self.assertFalse(engine.profile_exists())

    def test_requires_csrf_and_post(self):
        self.assertEqual(self.post("/start/mode", {"auto_mode": "auto"}, token=False)[0], 403)
        self.assertEqual(self.get("/start/mode")[0], 404)

    def test_start_page_lint_with_taxonomy(self):
        with mock.patch.object(webapp, "domain_taxonomy", lambda: (tuple(LABELS), dict(LABELS))), \
                mock.patch.object(engine, "journey", create=True, side_effect=lambda store, profile: journey()):
            body = self.get("/start")[2]
        assert_ledger_page(self, body)
        self.assertIn("Remove Fintech", body)
        self.assertIn('<option value="health">Health</option>', body)


if __name__ == "__main__":
    unittest.main()
