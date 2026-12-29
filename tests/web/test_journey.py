"""Landing page, guided first run (/start, /api/journey), background/domains UI, jobs domain filter.

The engine functions (journey, start_initial_apply, refresh_domains) and the domains taxonomy are faked here, so these tests do
not depend on the engine's own implementation. No network, no browser.
"""
from __future__ import annotations

import builtins
import contextlib
import io
import json
import re
import unittest
from unittest import mock

from jobwatch import engine, paths
from jobwatch.models import Profile
from jobwatch.web import app as webapp

from tests.web.helpers import HOSTILE, Base, WebBase

KEYS = ("fintech", "health", "gaming")
LABELS = {"fintech": "Fintech", "health": "Health", "gaming": "Gaming"}
ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"


def checklist(**ok):
    items = [("name", "Your first and last name"), ("email", "Your email address"), ("phone", "Your phone number"),
             ("resume", "Your resume file")]
    return [{"key": k, "label": lbl, "ok": ok.get(k, True), "fix_url": "/profile#answers"} for k, lbl in items]


def jr(**kw):
    base = {"stage": "ready", "profile_done": True, "sweep_running": False, "sweep_done": True, "progress": None,
            "counts": {"strong": 12, "stretch": 5, "applyable_strong": 8, "total": 300}, "mode": "review", "domains": ["fintech"],
            "checklist": checklist(), "ready_to_apply": True,
            "apply": {"started": False, "queued": 0, "done_today": 2, "cap": 10}}
    base.update(kw)
    return base


class Fakes:
    """Patches the domains taxonomy and engine hooks for one test."""

    def fake_domains(self, keys=KEYS, labels=LABELS):
        p = mock.patch.object(webapp, "domain_taxonomy", lambda: (tuple(keys), dict(labels)))
        p.start()
        self.addCleanup(p.stop)

    def fake_journey(self, data):
        p = mock.patch.object(engine, "journey", create=True, side_effect=lambda store, profile: data)
        self.journey_mock = p.start()
        self.addCleanup(p.stop)


class SchedulerStub:
    def __init__(self):
        self.calls = []

    def run_now(self, kind="watch"):
        self.calls.append(kind)

    def status(self):
        return {"running": True, "state": "waiting", "server_time": 1}


class WelcomeTests(Fakes, WebBase):
    def test_welcome_without_profile_has_create_cta_and_core_content(self):
        paths.profile_path().unlink()
        status, headers, body = self.get("/welcome")
        self.assertEqual(status, 200)
        self.assertIn("Create my profile", body)
        self.assertIn('href="/onboarding"', body)
        self.assertNotIn("Open dashboard", body)
        for text in ("Create your profile", "First market sweep", "Review the ranked list", "Auto applies for you", "Use it optimally",
                     "Optimal setup", "What it will never do", "What it cannot do", "CAPTCHA", "LinkedIn", "never scraped",
                     "Keep this window open", "Click the page once for sound", "truststore", "Review before Auto",
                     "Set a daily cap", "Choose how many at once"):
            self.assertIn(text, body)
        self.assertIn("How it works", body)
        self.assertEqual(body.count("<h1"), 1)

    def test_welcome_with_profile_offers_dashboard(self):
        body = self.get("/welcome")[2]
        self.assertRegex(body, r'<a href="/" class="btn btn--primary">.*?Open dashboard</span></a>')   # the one primary CTA
        self.assertNotIn("Create my profile", body)
        self.assertIn('href="/profile"', body)

    def test_welcome_numbers_come_from_real_data_only(self):
        self.src.market = []
        self.app.market_size = None
        self.assertIn("the companies in its built-in registry", self.get("/welcome")[2])
        self.src.market = [mock.Mock() for _ in range(7)]
        self.app.market_size = None
        self.assertIn("7 companies", self.get("/welcome")[2])

    def test_welcome_shows_profile_intervals(self):
        engine.save_profile(Profile(interval_minutes=20, market_interval_minutes=180))
        body = self.get("/welcome")[2]
        self.assertIn("every 20 minutes", body)
        self.assertIn("every 3 hours", body)

    def test_nav_links_how_it_works_everywhere(self):
        for path in ("/", "/jobs", "/welcome"):
            self.assertIn('<a href="/welcome"', self.get(path)[2].replace(' class="active"', ""), path)


class OnboardingTests(Fakes, WebBase):
    FORM = {"current_title": "Engineer", "yoe": "3", "families": ["backend"], "locations": "Pune", "auto_mode": "review",
            "ans_present": "1", "ans_first_name": "Test", "ans_last_name": "User", "ans_email": "test@example.com"}

    def test_onboarding_form_asks_for_past_employers_with_privacy_note(self):
        body = self.get("/onboarding")[2]
        self.assertIn('name="past_employers"', body)
        self.assertIn("Where have you worked?", body)
        self.assertIn("It stays on this computer, except as background for the optional AI answers", body)
        self.assertNotIn('name="domains"', body)    # no domain picker at this stage

    def test_onboarding_saves_employers_starts_sweep_and_goes_to_start(self):
        paths.profile_path().unlink()
        sched = SchedulerStub()
        self.app.scheduler = sched
        with mock.patch.object(engine, "refresh_domains", create=True) as refresh:
            s, headers, _ = self.post("/onboarding", dict(self.FORM, past_employers="Acme Corp, Example Bank , acme corp"))
        self.assertEqual((s, headers["Location"]), (303, "/start"))
        self.assertEqual(engine.load_profile().past_employers, ["Acme Corp", "Example Bank"])
        self.assertIn("market", sched.calls)
        self.assertEqual(refresh.call_count, 1)
        self.assertIn("first market sweep has started", self.page_flash())

    def test_profile_page_round_trips_and_escapes_past_employers(self):
        self.post("/profile", dict(self.FORM, past_employers=f"{HOSTILE}, Acme Corp"))
        self.assertEqual(engine.load_profile().past_employers, [HOSTILE, "Acme Corp"])
        body = self.get("/profile")[2]
        self.assertNotIn(HOSTILE, body)
        self.assertIn(ESC, body)

    def test_posts_without_the_field_keep_existing_employers(self):
        p = engine.load_profile()
        p.past_employers = ["Acme Corp"]
        engine.save_profile(p)
        self.post("/profile", {"yoe": "2"})
        self.assertEqual(engine.load_profile().past_employers, ["Acme Corp"])

    def test_employers_limited(self):
        names = ",".join(f"Company {i}" for i in range(40))
        self.post("/profile", dict(self.FORM, past_employers=names + "," + "x" * 200))
        got = engine.load_profile().past_employers
        self.assertEqual(len(got), 20)
        self.assertTrue(all(len(n) <= 80 for n in got))


class StartPageTests(Fakes, WebBase):
    def setUp(self):
        super().setUp()
        self.fake_domains()

    def test_start_redirects_to_welcome_without_profile(self):
        paths.profile_path().unlink()
        s, headers, _ = self.get("/start")
        self.assertEqual((s, headers["Location"]), (303, "/welcome"))

    def test_sweep_running_shows_progress_bar_and_polls(self):
        self.fake_journey(jr(stage="sweep", sweep_running=True, sweep_done=False, progress=[30, 120], counts={}))
        body = self.get("/start")[2]
        bar = re.search(r"<progress[^>]*\bdata-sweep-bar\b[^>]*>", body).group(0)
        self.assertIn('value="30" max="120"', bar)
        self.assertRegex(body, r'data-journey data-poll="1"')
        self.assertRegex(body, r"<p[^>]*data-sweep-text[^>]*>30 of 120 companies checked<")
        self.assertIn("30 of 120 companies checked", body)
        self.assertIn('data-poll="1"', body)
        self.assertIn("<noscript>", body)
        self.assertNotIn("Review matches", body)

    def test_sweep_not_started_offers_a_button(self):
        self.fake_journey(jr(stage="sweep", sweep_running=False, sweep_done=False, progress=None, counts={}))
        body = self.get("/start")[2]
        self.assertIn('action="/settings/market-now"', body)
        self.assertIn("Start the first sweep", body)

    def test_done_shows_counts_and_stops_polling(self):
        self.fake_journey(jr(mode="off", ready_to_apply=False))
        body = self.get("/start")[2]
        self.assertNotIn("data-poll", body)
        self.assertRegex(body, r"<strong[^>]*>12</strong> strong fits")
        self.assertRegex(body, r"<strong[^>]*>300</strong> software jobs")
        self.assertIn("Review matches", body)
        self.assertIn("Auto-apply is <strong>off</strong>", body)
        self.assertNotIn('action="/start/apply"', body)

    def test_review_mode_ready_shows_apply_button_with_cap_limited_n(self):
        self.fake_journey(jr(mode="review"))     # 8 applyable, cap 10, done today 2 -> 8
        body = self.get("/start")[2]
        self.assertIn('action="/start/apply"', body)
        self.assertIn("Start applying to the top 8 (you check each one)", body)
        self.fake_journey(jr(mode="review", apply={"started": False, "queued": 0, "done_today": 7, "cap": 10}))
        self.assertIn("Start applying to the top 3 (you check each one)", self.get("/start")[2])

    def test_review_mode_blocked_by_checklist_shows_fix_links_and_disabled_button(self):
        self.fake_journey(jr(mode="review", ready_to_apply=False, checklist=checklist(resume=False, phone=False)))
        body = self.get("/start")[2]
        self.assertNotIn('action="/start/apply"', body)
        self.assertRegex(body, r'<button class="btn btn--primary"[^>]*\sdisabled>')
        self.assertEqual(body.count('href="/profile#answers">Fix this'), 2)
        self.assertIn("Your resume file", body)

    def test_auto_mode_started_and_blocked(self):
        self.fake_journey(jr(mode="auto", apply={"started": True, "queued": 4, "done_today": 0, "cap": 10}, stage="applying"))
        body = self.get("/start")[2]
        self.assertIn("Applying has started: 4 queued", body)
        self.assertNotIn('action="/start/apply"', body)
        self.fake_journey(jr(mode="auto", ready_to_apply=False, checklist=checklist(email=False)))
        body = self.get("/start")[2]
        self.assertIn("Finish the checklist below first: Your email address", body)

    def test_domain_chips_with_remove_add_and_redetect(self):
        self.fake_journey(jr(domains=["fintech", "health", "bogus"]))
        body = self.get("/start")[2]
        self.assertEqual(body.count('name="action" value="remove"'), 2)      # unknown key not shown
        self.assertIn("Remove Fintech", body)
        self.assertIn('name="action" value="add"', body)
        self.assertIn('<option value="gaming">Gaming</option>', body)
        self.assertNotIn('<option value="fintech">', body)                   # already chosen
        self.assertIn('name="action" value="redetect"', body)
        self.assertIn('name="next" value="/start"', body)

    def test_no_domains_is_a_valid_state(self):
        self.fake_journey(jr(domains=[]))
        body = self.get("/start")[2]
        self.assertIn("No industry detected, and that is fine", body)

    def test_hostile_values_are_escaped_and_bad_fix_urls_neutralised(self):
        self.fake_domains(KEYS, dict(LABELS, fintech=HOSTILE))
        bad = checklist(resume=False)
        bad[3].update(label=HOSTILE, fix_url="javascript:alert(1)")
        bad[2].update(ok=False, fix_url="//evil.example.com")
        self.fake_journey(jr(checklist=bad, ready_to_apply=False))
        body = self.get("/start")[2]
        self.assertNotIn(HOSTILE, body)
        self.assertIn(ESC, body)
        self.assertNotIn("javascript:", body)
        self.assertNotIn("evil.example.com", body)

    def test_no_inline_handlers_and_only_own_script(self):
        self.fake_journey(jr())
        for path in ("/start", "/welcome", "/profile", "/jobs"):
            body = self.get(path)[2]
            tags = re.findall(r"<script[^>]*>", body)
            self.assertEqual(len(tags), 2, path)                                    # the Ledger shell: theme-boot + one module
            self.assertEqual(tags[0], '<script src="/static/js/theme-boot.js">', path)
            self.assertRegex(tags[1], r'^<script type="module" src="/static/js/main\.js\?v=[0-9a-f]+">$', path)
            self.assertIsNone(re.search(r"\son[a-z]+\s*=", body), path)

    def test_works_when_engine_has_no_journey_function(self):
        with mock.patch.object(engine, "journey", None, create=True):
            self.assertEqual(self.get("/start")[0], 200)
            data = json.loads(self.get("/api/journey")[2])
        for k in ("stage", "profile_done", "sweep_running", "sweep_done", "progress", "counts", "mode", "domains", "checklist",
                  "ready_to_apply", "apply"):
            self.assertIn(k, data)
        self.assertEqual([c["key"] for c in data["checklist"]], ["name", "email", "phone", "resume"])

    def test_engine_journey_exception_falls_back(self):
        with mock.patch.object(engine, "journey", create=True, side_effect=RuntimeError("boom")):
            self.assertEqual(self.get("/start")[0], 200)
            self.assertEqual(self.get("/api/journey")[0], 200)

    def test_api_journey_returns_engine_dict_without_csrf(self):
        data = jr(progress=[1, 2], sweep_done=False)
        self.fake_journey(data)
        s, headers, body = self.get("/api/journey")
        self.assertEqual(s, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(json.loads(body), data)
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_api_journey_rejects_foreign_host(self):
        self.assertEqual(self.raw("/api/journey", host="evil.example.com")[0], 403)


class StartApplyTests(Fakes, WebBase):
    def test_start_apply_calls_engine_and_flashes(self):
        with mock.patch.object(engine, "start_initial_apply", create=True, return_value={"queued": 3, "reason": ""}) as fn:
            s, headers, _ = self.post("/start/apply", {})
        self.assertEqual((s, headers["Location"]), (303, "/start"))
        self.assertEqual(fn.call_count, 1)
        self.assertIs(fn.call_args[0][0], self.store)
        self.assertIn("Applying has started: 3 queued", self.page_flash())

    def test_start_apply_message_matches_the_mode(self):
        for mode, said, unsaid in (("auto", "submitted only when every required answer is known", "click Submit"),
                                   ("review", "click Submit", "submitted only when every required answer is known")):
            profile = Profile(current_title="Engineer")
            engine.set_auto_mode(profile, mode)
            engine.save_profile(profile)
            with mock.patch.object(engine, "start_initial_apply", create=True, return_value={"queued": 3, "reason": ""}):
                self.post("/start/apply", {})
            flash = self.page_flash()
            self.assertIn("Applying has started: 3 queued", flash)
            self.assertIn(said, flash)
            self.assertNotIn(unsaid, flash)

    def test_start_apply_refusal_reason_is_shown_escaped(self):
        with mock.patch.object(engine, "start_initial_apply", create=True, return_value={"queued": 0, "reason": f"nope {HOSTILE}"}):
            self.post("/start/apply", {})
        flash = self.page_flash()
        self.assertIn("nope", flash)
        self.assertNotIn("<script>", flash)

    def test_start_apply_engine_error_is_contained(self):
        with mock.patch.object(engine, "start_initial_apply", create=True, side_effect=RuntimeError("secret detail")):
            s, headers, _ = self.post("/start/apply", {})
        self.assertEqual((s, headers["Location"]), (303, "/start"))
        self.assertNotIn("secret detail", self.page_flash())

    def test_start_apply_requires_csrf(self):
        with mock.patch.object(engine, "start_initial_apply", create=True) as fn:
            self.assertEqual(self.post("/start/apply", {}, token=False)[0], 403)
        fn.assert_not_called()

    def test_get_does_not_start_applying(self):
        with mock.patch.object(engine, "start_initial_apply", create=True) as fn:
            self.assertEqual(self.get("/start/apply")[0], 404)
        fn.assert_not_called()


class DomainActionTests(Fakes, WebBase):
    def setUp(self):
        super().setUp()
        self.fake_domains()
        p = mock.patch.object(engine, "rescore_async")
        self.rescore = p.start()
        self.addCleanup(p.stop)

    def test_add_and_remove(self):
        s, headers, _ = self.post("/profile/domains", {"action": "add", "domain": "fintech", "next": "/start"})
        self.assertEqual((s, headers["Location"]), (303, "/start"))
        self.post("/profile/domains", {"action": "add", "domain": "health"})
        self.post("/profile/domains", {"action": "add", "domain": "health"})      # idempotent
        p = engine.load_profile()
        self.assertEqual(p.domains, ["fintech", "health"])
        self.assertFalse(p.domains_auto)                                          # manual choice sticks
        self.post("/profile/domains", {"action": "remove", "domain": "fintech"})
        self.assertEqual(engine.load_profile().domains, ["health"])
        self.assertEqual(self.rescore.call_count, 4)

    def test_unknown_domain_and_unknown_action_are_rejected(self):
        self.post("/profile/domains", {"action": "add", "domain": "nonsense"})
        self.assertEqual(engine.load_profile().domains, [])
        self.assertIn("Pick a domain", self.page_flash())
        self.assertEqual(self.post("/profile/domains", {"action": "explode"})[0], 404)

    def test_mode_and_auto_toggle(self):
        self.post("/profile/domains", {"action": "mode", "domain_mode": "focus", "auto_present": "1"})
        p = engine.load_profile()
        self.assertEqual((p.domain_mode, p.domains_auto), ("focus", False))      # unchecked box means off
        self.post("/profile/domains", {"action": "mode", "domain_mode": "bogus", "auto_present": "1", "domains_auto": "1"})
        p = engine.load_profile()
        self.assertEqual((p.domain_mode, p.domains_auto), ("focus", True))       # invalid mode ignored

    def test_redetect_forces_refresh(self):
        with mock.patch.object(engine, "refresh_domains", create=True, return_value=["health"]) as fn:
            s, headers, _ = self.post("/profile/domains", {"action": "redetect", "next": "/profile#background"})
        self.assertEqual((s, headers["Location"]), (303, "/profile#background"))
        self.assertEqual(fn.call_args.kwargs, {"force": True})
        self.assertIn("Detected: Health.", self.page_flash())
        with mock.patch.object(engine, "refresh_domains", create=True, return_value=[]):
            self.post("/profile/domains", {"action": "redetect"})
        self.assertIn("No industry stood out", self.page_flash())
        with mock.patch.object(engine, "refresh_domains", create=True, side_effect=RuntimeError("x")):
            self.assertEqual(self.post("/profile/domains", {"action": "redetect"})[0], 303)

    def test_next_cannot_redirect_off_site(self):
        _, headers, _ = self.post("/profile/domains", {"action": "mode", "domain_mode": "off", "next": "//evil.example.com"})
        self.assertEqual(headers["Location"], "/")

    def test_requires_csrf(self):
        self.assertEqual(self.post("/profile/domains", {"action": "add", "domain": "fintech"}, token=False)[0], 403)
        self.assertEqual(engine.load_profile().domains, [])

    def test_profile_page_background_section(self):
        p = engine.load_profile()
        p.domains, p.domain_mode, p.domains_auto = ["health"], "focus", False
        engine.save_profile(p)
        body = self.get("/profile")[2]
        self.assertIn('id="background"', body)
        self.assertIn("Your background", body)
        self.assertIn('id="answers"', body)                     # target of the checklist's "/profile#answers" fix links
        self.assertIn("Remove Health", body)
        self.assertRegex(body, r'name="domain_mode" value="focus" checked')
        self.assertNotRegex(body, r'name="domains_auto" value="1" checked')
        for word in ("Prefer", "Focus", "Off", "Re-detect", "Detect my industries automatically"):
            self.assertIn(word, body)

    def test_profile_page_hides_background_without_taxonomy(self):
        self.fake_domains((), {})
        self.assertNotIn("Your background", self.get("/profile")[2])


class JobsDomainTests(Fakes, WebBase):
    def setUp(self):
        super().setUp()
        self.fake_domains()
        p = engine.load_profile()
        p.domains = ["fintech"]
        engine.save_profile(p)

    def spy(self, rows=None):
        calls = []

        def lj(**kw):
            calls.append(kw)
            return list(rows or [])
        self.addCleanup(setattr, self.store, "list_jobs", self.store.list_jobs)
        self.addCleanup(setattr, self.store, "count_jobs", self.store.count_jobs)
        self.store.list_jobs = lj
        self.store.count_jobs = lambda **kw: len(rows or [])
        return calls

    def test_filter_select_lists_labels_and_value_is_passed_to_store(self):
        calls = self.spy()
        body = self.get("/jobs?domain=health")[2]
        self.assertRegex(body, r'<select [^>]*name="domain"')
        self.assertIn('<option value="health" selected>Health</option>', body)
        self.assertEqual(calls[-1]["domain"], "health")

    def test_unknown_domain_is_ignored(self):
        calls = self.spy()
        self.assertEqual(self.get("/jobs?domain=zzz")[0], 200)
        self.assertNotIn("domain", calls[-1])
        self.get("/jobs")
        self.assertNotIn("domain", calls[-1])

    def test_filter_survives_pagination_links(self):
        rows = []
        for i in range(30):
            jid = self.add_job(i, f"Backend Engineer {i}", token="bulk")
            rows.append(self.store.get_job(jid))
        self.spy(rows[:25])
        self.store.count_jobs = lambda **kw: 30
        self.assertRegex(self.get("/jobs?domain=health")[2], r'href="/jobs\?[^"]*domain=health[^"]*page=2"')   # the pager link

    def test_badge_only_for_profile_domains(self):
        jid = self.add_job(1, "Backend Engineer")
        row = dict(self.store.get_job(jid), domains=["fintech", "health"])
        self.spy([row])
        body = self.get("/jobs")[2]
        self.assertIn('<span class="chip chip--match" title="Matches your background">Fintech</span>', body)
        self.assertNotIn(">Health</span>", body.split('<ol class="wire')[1])
        row["domains"] = ["health"]
        self.assertNotIn("chip--match", self.get("/jobs")[2])
        row["domains"] = None
        self.assertEqual(self.get("/jobs")[0], 200)

    def test_domain_filter_hidden_without_taxonomy(self):
        self.fake_domains((), {})
        self.spy()
        self.assertNotIn('name="domain"', self.get("/jobs")[2])


class DashboardBannerTests(Fakes, WebBase):
    def test_banner_until_setup_finished(self):
        self.fake_journey(jr(stage="sweep", sweep_running=True, sweep_done=False, progress=[5, 50]))
        body = self.get("/")[2]
        self.assertIn("Finish setup", body)
        self.assertIn('href="/start"', body)
        self.assertIn("5 of 50 companies", body)
        self.fake_journey(jr(stage="profile", sweep_running=False, sweep_done=False))
        self.assertIn("Finish setup", self.get("/")[2])
        for stage in ("ready", "applying"):
            self.fake_journey(jr(stage=stage))
            self.assertNotIn("Finish setup", self.get("/")[2], stage)

    def test_dashboard_still_renders_if_journey_is_broken(self):
        with mock.patch.object(engine, "journey", create=True, side_effect=RuntimeError("x")):
            self.assertEqual(self.get("/")[0], 200)


class SetupCliTests(Base):
    def test_setup_cli_asks_for_past_employers(self):
        from jobwatch import cli
        answers = iter(["Engineer", "4", "Acme Corp, Example Bank", "backend", "Pune", "y", "off",
                        "Test", "User", "test@example.com", "+91 90000 00000", "Pune", ""])
        with mock.patch.object(builtins, "input", lambda prompt="": next(answers)), contextlib.redirect_stdout(io.StringIO()):
            cli.setup_cli()
        p = engine.load_profile()
        self.assertEqual(p.past_employers, ["Acme Corp", "Example Bank"])
        self.assertEqual((p.current_title, p.yoe, p.locations), ("Engineer", 4.0, ["Pune"]))
        self.assertEqual(self.apply.answers["first_name"], "Test")


if __name__ == "__main__":
    unittest.main()
