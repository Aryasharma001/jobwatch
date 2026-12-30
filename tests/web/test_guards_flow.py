"""The submit-time re-check (jobwatch.guards) inside the apply queue, the runner's pre-submit point, the engine's own queueing rules and
the browser extension's plan: fake apply API, no browser, no network (the one fetch is injected), nothing is ever submitted anywhere.
Fictional companies only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, guards, matching, net
from jobwatch.models import Job, Profile

from tests.ext.test_plan import PlanBase
from tests.web.test_applyqueue import QueueBase, Recorder, wait_for

URL = "https://example.com/acme/1/apply"
TITLE = "Backend Engineer II"


def mine(**over) -> Profile:
    p = Profile(yoe=4.5, families=["backend"], locations=["India"], auto_min_score=70, auto_apply=True, auto_submit=True,
                auto_scope="strong")
    for k, v in over.items():
        setattr(p, k, v)
    return p


class HookedRecorder(Recorder):
    """A run_apply that asks pre_submit once before it would click Submit, like the real runner."""

    def __init__(self, page_text="Backend Engineer. Name. Email. Submit", before=None):
        super().__init__()
        self.page_text, self.before, self.held = page_text, before, None

    def __call__(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False, pre_submit=None):
        self.calls.append({"job_id": job["id"], "pre_submit": pre_submit is not None})
        if self.before:
            self.before()
        self.held = pre_submit(self.page_text) if pre_submit else None
        return self.held or ("SUBMITTED", "auto-submitted")


class GuardBase(QueueBase):
    def setUp(self):
        super().setUp()
        self.match = matching
        engine.save_profile(mine())
        auto_ok = mock.patch.object(engine, "auto_refusal", lambda job, profile: "")    # Auto's own rules: test_mvp_flow
        auto_ok.start()
        self.addCleanup(auto_ok.stop)
        self.fetches = []
        self.answer = (200, URL, "<p>Apply</p>")
        self._probe = net.probe

        def probe(url, timeout=10):
            self.fetches.append(url)
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        net.probe = probe
        self.addCleanup(setattr, net, "probe", self._probe)
        guards.clear_cache()
        self.addCleanup(guards.clear_cache)
        self.refills = []
        self._refill = engine.refill_queue
        engine.refill_queue = lambda store, lane: self.refills.append(lane) or {"queued": 0, "reason": "", "started": False}
        self.addCleanup(setattr, engine, "refill_queue", self._refill)

    def job(self, i, company="Acme Corp", **kw) -> int:
        j = Job(source="greenhouse", company=company, token=company.lower().replace(" ", ""), id=str(i), title=kw.get("title", TITLE),
                location=kw.get("location", "Bengaluru, India"), url=f"https://example.com/{i}", apply_url=f"https://example.com/{i}/apply",
                posted="2026-12-10")
        return self.store.upsert_jobs([j], [matching.score(j, mine())])[0]

    def run_job(self, jid, origin="auto", **kw):
        if origin == "auto":
            self.auto(jid)
        else:
            engine.APPLY.submit(self.store, jid, auto_submit=False, origin=origin)
        self.assertTrue(engine.APPLY.wait_idle(10))

    def app(self, jid):
        j = self.store.get_job(jid)
        return j["app_status"], j["app_note"]


class QueueTime(GuardBase):
    def test_ok_path_is_unchanged(self):
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SUBMITTED", "auto-submitted"))
        self.assertEqual(len(self.rec.calls), 1)
        self.assertEqual(self.fetches, [f"https://example.com/{jid}/apply"])

    def test_profile_changed_after_queueing_skips_the_job_and_never_starts_the_runner(self):
        jid = self.job(1)
        engine.save_profile(mine(locations=["Germany"], allow_remote=False))
        self.run_job(jid)
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertTrue(note.startswith("no longer matches your location filter"), note)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(self.fetches, [])                     # the local checks come first

    def test_each_profile_gate_has_its_own_code_and_reason(self):
        cases = (({"exclude_words": ["backend"]}, "excluded_word", "the words you exclude"),
                 ({"yoe": 0.5}, "seniority_mismatch", "your seniority"),
                 ({"families": ["frontend"]}, "role_mismatch", "the roles you want"),
                 ({"locations": ["Germany"], "allow_remote": False}, "location_mismatch", "your location filter"))
        jid = self.job(1)
        for over, code, what in cases:
            engine.save_profile(mine(**over))
            v = guards.recheck(self.store.get_job(jid), engine.load_profile(), {}, 1.0, store=self.store, auto=True, live=False)
            self.assertEqual((v.ok, v.code), (False, code), over)
            self.assertIn(what, v.reason)

    def test_score_below_the_minimum(self):
        jid = self.job(1)
        engine.save_profile(mine(auto_min_score=100))
        v = guards.recheck(self.store.get_job(jid), engine.load_profile(), {}, 1.0, store=self.store, auto=True, live=False)
        self.assertEqual((v.ok, v.code), (False, "score_below_min"))
        self.assertIn("below your minimum of 100", v.reason)

    def test_a_fit_that_dropped_for_a_soft_reason_is_tier_dropped(self):
        jid = self.job(1, title="Backend Engineer")             # no level in the title: one soft mark -> stretch
        v = guards.recheck(self.store.get_job(jid), mine(), {}, 1.0, store=self.store, auto=True, live=False)
        self.assertEqual((v.ok, v.code), (False, "tier_dropped"))

    def test_a_job_you_queued_yourself_is_not_held_to_the_profile_gates(self):
        jid = self.job(1)
        engine.save_profile(mine(locations=["Germany"], allow_remote=False))
        self.run_job(jid, origin="ui")
        self.assertEqual(len(self.rec.calls), 1)
        self.assertEqual(self.app(jid)[0], "SUBMITTED")

    def test_a_company_added_to_the_not_interested_list_meanwhile_is_skipped(self):
        jid = self.job(1)
        self.store.suppress_company("Acme Corp")
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SKIPPED", "you are not interested in Acme Corp"))
        self.assertEqual(self.rec.calls, [])

    def test_another_opening_applied_to_in_the_cooldown_sends_it_to_needs_you(self):
        first, second = self.job(1), self.job(2)
        self.store.set_application(first, "SUBMITTED", "auto-submitted")
        self.run_job(second)
        status, note = self.app(second)
        self.assertEqual((status, note), ("NEEDS_HUMAN", "you recently applied to another opening at Acme Corp"))
        self.assertEqual(self.rec.calls, [])

    def test_the_jobs_own_queued_row_and_other_jobs_that_only_wait_do_not_cool_the_company(self):
        first, second = self.job(1), self.job(2)
        self.store.set_application(first, "QUEUED", "waiting")
        self.store.set_application(first, "NEEDS_HUMAN", "missing: x [y]")
        self.run_job(second)
        self.assertEqual(self.app(second)[0], "SUBMITTED")

    def test_zero_cooldown_days_turns_the_cooldown_off(self):
        first, second = self.job(1), self.job(2)
        self.store.set_application(first, "SUBMITTED", "auto-submitted")
        self.store.set_setting("company_cooldown_days", 0)
        self.run_job(second)
        self.assertEqual(self.app(second)[0], "SUBMITTED")

    def test_a_job_applied_to_meanwhile_is_not_submitted_again(self):
        jid = self.job(1)
        self.rec.hook = None
        orig = self.apply.load_answers

        def load():
            self.store.set_application(jid, "SUBMITTED", "the extension submitted it")
            return orig()
        self.apply.load_answers = load
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SUBMITTED", "the extension submitted it"))
        self.assertEqual(self.rec.calls, [])


class ClosedPostings(GuardBase):
    def test_a_404_skips_the_job_with_the_reason_and_it_leaves_the_lists(self):
        jid = self.job(1)
        self.answer = (404, URL, "")
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SKIPPED", "posting is closed"))
        self.assertEqual(self.store.job_state(jid), "dismissed")
        self.assertEqual(self.rec.calls, [])
        self.assertNotIn(jid, [r["id"] for r in self.store.list_jobs(states=["new", "seen", "saved"])])

    def test_410_and_each_phrase(self):
        answers = [(410, URL, "")] + [(200, URL, f"<p>{p}</p>") for p in guards.CLOSED_PHRASES]
        for i, answer in enumerate(answers, start=1):
            guards.clear_cache()
            self.answer = answer
            jid = self.job(i, company=f"Closed {i} Corp")
            self.run_job(jid)
            self.assertEqual(self.app(jid), ("SKIPPED", "posting is closed"), answer)

    def test_unknown_answers_never_block(self):
        for i, answer in enumerate((TimeoutError(), (403, URL, ""), (429, URL, ""), (503, URL, ""), (302, "https://login.example.net/", "")),
                                   start=1):
            self.answer = answer
            jid = self.job(i, company=f"Unknown {i} Corp")
            self.run_job(jid)
            self.assertEqual(self.app(jid)[0], "SUBMITTED", answer)

    def test_a_closed_page_is_checked_for_a_job_you_queued_yourself_too(self):
        jid = self.job(1)
        self.answer = (404, URL, "")
        self.run_job(jid, origin="ui")
        self.assertEqual(self.app(jid), ("SKIPPED", "posting is closed"))

    def test_the_live_answer_is_cached_for_ten_minutes(self):
        jid = self.job(1)
        job = self.store.get_job(jid)
        for now in (1000.0, 1500.0):
            guards.recheck(job, mine(), {}, now)
        self.assertEqual(len(self.fetches), 1)
        guards.recheck(job, mine(), {}, 1000.0 + 601)
        self.assertEqual(len(self.fetches), 2)

    def test_the_real_fetch_is_never_called_when_one_is_injected(self):
        net.probe = lambda *a, **k: (_ for _ in ()).throw(AssertionError("real fetch"))
        jid = self.job(1)
        v = guards.recheck(self.store.get_job(jid), mine(), {}, 1.0, lambda url: (404, url, ""))
        self.assertEqual(v.code, "posting_closed")


class PreSubmit(GuardBase):
    def use(self, rec):
        self.rec = rec
        self.apply.run_apply = rec

    def test_the_runner_is_given_the_hook_and_the_ok_path_submits(self):
        self.use(HookedRecorder())
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.rec.calls, [{"job_id": jid, "pre_submit": True}])
        self.assertEqual(self.app(jid), ("SUBMITTED", "auto-submitted"))

    def test_a_profile_changed_while_the_form_was_filling_stops_before_the_click(self):
        self.use(HookedRecorder(before=lambda: engine.save_profile(mine(locations=["Germany"], allow_remote=False))))
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.rec.held[0], "SKIPPED")
        status, note = self.app(jid)
        self.assertEqual(status, "SKIPPED")
        self.assertTrue(note.startswith("no longer matches your location filter"), note)

    def test_a_closed_page_in_the_browser_stops_before_the_click_without_another_fetch(self):
        self.use(HookedRecorder(page_text="Sorry, this job is no longer available."))
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SKIPPED", "posting is closed"))
        self.assertEqual(self.store.job_state(jid), "dismissed")
        self.assertEqual(len(self.fetches), 1)                  # the one at the start, none at the click

    def test_marking_the_job_not_interested_while_filling_stops_it_too(self):
        self.use(HookedRecorder(before=lambda: self.store.reject_job(1, "other")))
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.rec.held[0], "SKIPPED")
        self.assertEqual(self.app(jid)[0], "NOT_INTERESTED")

    def test_a_job_that_was_submitted_elsewhere_while_filling_keeps_its_row(self):
        self.use(HookedRecorder(before=lambda: self.store.set_application(1, "SUBMITTED", "the extension submitted it")))
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.app(jid), ("SUBMITTED", "the extension submitted it"))

    def test_a_cooldown_that_began_while_filling_goes_to_needs_you(self):
        other = self.job(2)
        self.use(HookedRecorder(before=lambda: self.store.set_application(other, "SUBMITTED", "auto-submitted")))
        jid = self.job(1)
        self.run_job(jid)
        self.assertEqual(self.app(jid)[0], "NEEDS_HUMAN")


class Refill(GuardBase):
    def test_a_blocked_job_frees_its_slot_and_the_lane_is_refilled(self):
        jid = self.job(1)
        self.answer = (404, URL, "")
        self.run_job(jid)
        self.assertTrue(wait_for(lambda: "unattended" in self.refills))
        self.assertEqual(engine.APPLY.lane_load("unattended"), 0)

    def test_the_next_job_runs_after_a_blocked_one(self):
        self.store.set_setting("apply_workers", 1)
        blocked, fine = self.job(1, company="Globex"), self.job(2)
        engine.save_profile(mine())
        self.store.suppress_company("Globex")
        self.auto(blocked)
        self.auto(fine)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.app(blocked)[0], "SKIPPED")
        self.assertEqual(self.app(fine)[0], "SUBMITTED")


class SharedPredicates(GuardBase):
    def ctx(self, profile):
        return engine._Ctx(self.store, profile, lambda *a, **k: None, SimpleNamespace())

    def test_queue_time_and_submit_time_share_the_fit_predicate(self):
        jid = self.job(1)
        row, profile = self.store.get_job(jid), mine()
        self.assertTrue(engine._may_auto_apply(self.ctx(profile), dict(row)))
        self.assertTrue(guards.recheck(row, profile, {}, 1.0, store=self.store, auto=True, live=False).ok)
        with mock.patch.object(engine, "auto_fit_block", return_value="tier") as p:
            self.assertFalse(engine._may_auto_apply(self.ctx(profile), dict(row)))
            v = guards.recheck(row, profile, {}, 1.0, store=self.store, auto=True, live=False)
            self.assertEqual((v.ok, v.code), (False, "tier_dropped"))
            self.assertGreaterEqual(p.call_count, 2)

    def test_queue_time_and_submit_time_share_the_scorer(self):
        jid = self.job(1)
        row, profile = self.store.get_job(jid), mine()
        fake = SimpleNamespace(score=lambda job, prof, **kw: SimpleNamespace(
            tier="other", score=5, reasons=["location: Nowhere"], needs_description=False))
        self.match = fake
        v = guards.recheck(row, profile, {}, 1.0, store=self.store, auto=True, live=False)
        self.assertEqual((v.ok, v.code), (False, "location_mismatch"))

    def test_queue_time_and_submit_time_share_the_company_rules(self):
        jid = self.job(1)
        row = self.store.get_job(jid)
        self.assertEqual(engine._Pacer(self.store).why_not(dict(row, apply_verdict="")), "")
        self.assertTrue(guards.recheck(row, mine(), {}, 1.0, store=self.store, auto=True, live=False).ok)
        with mock.patch.object(engine._Pacer, "company_why_not", return_value="suppressed"):
            self.assertEqual(engine._Pacer(self.store).why_not(dict(row, apply_verdict="")), "suppressed")
            v = guards.recheck(row, mine(), {}, 1.0, store=self.store, auto=True, live=False)
            self.assertEqual((v.ok, v.code), (False, "company_suppressed"))

    def test_the_queueing_pass_cooldown_still_counts_every_active_row(self):
        first, second = self.job(1), self.job(2)
        self.store.set_application(first, "QUEUED", "waiting")
        self.assertEqual(engine._Pacer(self.store).why_not(dict(self.store.get_job(second), apply_verdict="")), "cooldown")
        self.assertEqual(engine.company_block(self.store, self.store.get_job(second)), "")


class ExtensionPlan(PlanBase):
    def setUp(self):
        super().setUp()
        self.match = matching
        auto_ok = mock.patch.object(engine, "auto_refusal", lambda job, profile: "")    # Auto's own rules: test_mvp_flow
        auto_ok.start()
        self.addCleanup(auto_ok.stop)
        p = mine()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        self.apply.answers["consent"] = True
        self.apply.answers["rules"] = [{"match": "achievements", "answer": "Shipped a payments service."}]
        j = Job(source="greenhouse", company="Acme Corp", token="acme", id="77", title=TITLE, location="Bengaluru, India",
                url="https://example.com/acme/77", apply_url="https://example.com/acme/greenhouse/apply", posted="2026-12-10")
        self.jobs["greenhouse"] = self.store.upsert_jobs([j], [matching.score(j, p)])[0]
        self.store.set_application(self.jobs["greenhouse"], "QUEUED", "waiting for the extension")
        self._probe = net.probe
        net.probe = lambda *a, **k: (_ for _ in ()).throw(AssertionError("the extension path never fetches"))
        self.addCleanup(setattr, net, "probe", self._probe)

    def test_ok_plan_is_allowed_to_submit(self):
        b = self.plan("greenhouse")
        self.assertEqual((b["verdict"], b["submit_allowed"], b["missing"]), ("auto", True, []))

    def test_a_profile_that_no_longer_fits_stops_the_plan(self):
        p = mine(locations=["Germany"], allow_remote=False)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        b = self.plan("greenhouse")
        self.assertEqual((b["submit_allowed"], b["verdict"], b["fills"]), (False, "alert", []))
        self.assertTrue(b["reason"].startswith("no longer matches your location filter"), b["reason"])

    def test_a_company_added_to_the_not_interested_list_stops_the_plan(self):
        self.store.suppress_company("Acme Corp")
        b = self.plan("greenhouse")
        self.assertEqual((b["submit_allowed"], b["reason"]), (False, "you are not interested in Acme Corp"))

    def test_a_job_you_sent_yourself_is_not_held_to_the_profile_gates(self):
        self.store.set_application(self.jobs["greenhouse"], "NEEDS_HUMAN", "sent to the extension")
        p = mine(locations=["Germany"], allow_remote=False)
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        b = self.plan("greenhouse")
        self.assertEqual((b["verdict"], b["submit_allowed"]), ("auto", True))

    def test_a_second_submitted_opening_of_the_company_sends_it_to_needs_you_not_to_the_form(self):
        other = self.add_job(500, TITLE, company="Acme Corp", token="acme")
        self.store.set_application(other, "SUBMITTED", "auto-submitted")
        b = self.plan("greenhouse")
        self.assertEqual((b["submit_allowed"], b["verdict"]), (False, "alert"))
        self.assertIn("recently applied to another opening", b["reason"])
