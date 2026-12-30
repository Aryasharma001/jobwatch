"""Profile.auto_scope (which jobs auto mode applies to) and engine.coverage ("Where your jobs went"): the scope helpers, the
queueing pass per scope, the submit-time guard, answered jobs, profile storage and the form, the dashboard lines and the honest
"submitted by jobwatch" / "submitted by you" split."""
from __future__ import annotations

import json
import os
import re
import time
import unittest
from unittest import mock

from jobwatch import engine, guards, paths
from jobwatch import matching as real_matching
from jobwatch.db import Store
from jobwatch.models import AUTO_SCOPE_DEFAULT, AUTO_SCOPES, Fit, Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _profile_fields as pf
from jobwatch.web.views import dashboard as dv

from tests.web.helpers import Base, WebBase, mk_job
from tests.web.test_applyqueue import QueueBase
from tests.web.test_question_queue import NIGHT, QuestionQueueBase
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

UNUSUAL = "unusual title: description needed"


def scoped(scope, **kw) -> Profile:
    p = Profile(max_apply_per_day=50, auto_scope=scope, **kw)
    engine.set_auto_mode(p, "auto")
    return p


def put(store, i, title, fit, company="Acme Corp", source="greenhouse", desc=None, location="Bengaluru, India"):
    j = mk_job(i, title, source=source, token=company.lower().replace(" ", "") + str(i), company=company, desc=desc,
               location=location)
    return store.upsert_jobs([j], [fit])[0]


class ScopeHelpers(unittest.TestCase):
    def test_default_and_unknown_scope_is_all(self):
        self.assertEqual((AUTO_SCOPES, AUTO_SCOPE_DEFAULT, Profile().auto_scope), (("strong", "stretch", "all"), "all", "all"))
        self.assertEqual(engine.auto_scope(Profile(auto_scope="everything")), "all")
        self.assertEqual(engine.auto_tiers(Profile(auto_scope="stretch")), ("strong", "stretch"))
        self.assertNotIn("excluded", engine.auto_tiers(Profile()))

    def test_auto_fit_block_per_scope(self):
        strong, stretch, every = Profile(auto_scope="strong", auto_min_score=80), Profile(auto_scope="stretch"), Profile()
        self.assertEqual([engine.auto_fit_block(strong, t, s) for t, s in (("strong", 85), ("strong", 79), ("stretch", 60))],
                         ["", "score", "tier"])
        self.assertEqual([engine.auto_fit_block(stretch, t, s) for t, s in (("stretch", 41), ("other", 30), ("strong", 70))],
                         ["", "tier", ""])
        self.assertEqual([engine.auto_fit_block(every, t, s) for t, s in (("other", 5), ("stretch", 40), ("excluded", 0))],
                         ["", "", "tier"])
        self.assertEqual(engine.auto_fit_block(every, "other", 20, pending=True), "undecided")
        self.assertEqual((engine.auto_floor(strong), engine.auto_floor(stretch), engine.auto_floor(every)), (80, 0, 0))

    def test_a_job_that_breaks_your_filters_is_blocked_in_every_scope(self):
        for scope in AUTO_SCOPES:
            p = Profile(auto_scope=scope)
            self.assertEqual(engine.auto_fit_block(p, "other", 20, hard=True), "tier" if scope != "all" else "filters", scope)
        self.assertEqual(engine.auto_fit_block(Profile(), "other", 20, hard=False), "")
        self.assertEqual(engine.auto_fit_block(Profile(), "other", 20, pending=True, hard=True), "filters")

    def test_hard_mismatch_reads_the_first_reason_of_a_stored_row_or_the_flag_of_a_queue_row(self):
        self.assertTrue(engine.hard_mismatch({"tier": "other", "reasons": ["location: Paris", "level not stated"]}))
        self.assertFalse(engine.hard_mismatch({"tier": "other", "reasons": ["location not stated", "location: Paris"]}))
        self.assertFalse(engine.hard_mismatch({"tier": "stretch", "reasons": ["management role"]}))
        self.assertFalse(engine.hard_mismatch({"tier": "other"}))
        self.assertTrue(engine.hard_mismatch({"tier": "other", "hard_mismatch": 1}))
        self.assertFalse(engine.hard_mismatch({"tier": "other", "hard_mismatch": 0, "reasons": ["management role"]}))

    def test_excluded_word_and_undecided(self):
        p = Profile(exclude_words=["Contract", "équipe"])
        self.assertEqual(engine.excluded_word(p, "Backend Engineer (contract)"), "Contract")
        self.assertEqual(engine.excluded_word(p, "Backend Engineer ÉQUIPE"), "équipe")
        self.assertEqual(engine.excluded_word(p, "Backend Engineer"), "")
        self.assertTrue(engine.undecided({"tier": "other", "needs_description": 1, "description": None}))
        self.assertFalse(engine.undecided({"tier": "other", "needs_description": 1, "description": "text"}))
        self.assertFalse(engine.undecided({"tier": "stretch", "needs_description": 1}))
        self.assertTrue(engine.undecided({"tier": "other", "needs_description": 1, "no_description": 1}))
        self.assertFalse(engine.undecided({"tier": "other", "needs_description": 1, "no_description": 0}))
        self.assertFalse(engine.undecided({"tier": "other", "needs_description": 1, "no_description": 0, "description": None}))


class ProfileStorage(Base):
    def test_saved_scope_loads_back(self):
        for scope in AUTO_SCOPES:
            engine.save_profile(Profile(auto_scope=scope))
            self.assertEqual(engine.load_profile().auto_scope, scope)

    def test_an_old_profile_without_the_key_and_an_invalid_value_load_as_the_default(self):
        old = Profile().asdict()
        del old["auto_scope"]
        paths.profile_path().write_text(json.dumps(old), encoding="utf-8")
        self.assertEqual(engine.load_profile().auto_scope, "all")
        paths.profile_path().write_text(json.dumps(dict(old, auto_scope="bogus")), encoding="utf-8")
        self.assertEqual(engine.load_profile().auto_scope, "all")
        paths.profile_path().write_text(json.dumps(dict(old, auto_scope=["strong"])), encoding="utf-8")
        self.assertEqual(engine.load_profile().auto_scope, "all")


class Candidates(QueueBase):
    """One job of every kind, each at its own company so the company cooldown never decides."""

    def setUp(self):
        super().setUp()
        self.store.set_setting("apply_workers", 1)
        s = self.store
        self.strong_id = put(s, 1, "Backend Engineer", Fit("strong", 90), "Acme Corp")
        self.stretch_id = put(s, 2, "Platform Engineer", Fit("stretch", 55), "Globex")
        self.other_id = put(s, 3, "Systems Engineer", Fit("other", 20, reasons=["location not stated", "level not stated"]),
                            "Initech")
        self.weak_strong = put(s, 4, "Backend Developer", Fit("strong", 72), "Example Labs")
        put(s, 5, "Sales Engineer", Fit("excluded", 0), "Sample Co")
        s.set_job_state(put(s, 6, "Backend Engineer", Fit("strong", 99), "Vandelay Industries"), "dismissed")
        s.set_job_state(put(s, 7, "Backend Engineer", Fit("strong", 98), "Example Co 7"), "applied_manually")
        self.undecided_id = put(s, 8, "Member of Technical Staff", Fit("other", 30, reasons=[UNUSUAL], needs_description=True),
                                "Example Co 8")
        s.set_verdict(put(s, 9, "Backend Engineer", Fit("strong", 97), "Example Co 9"), "alert", "a site jobwatch cannot fill")
        self.contract_id = put(s, 10, "Backend Engineer Contract", Fit("strong", 96), "Example Co 10")
        put(s, 11, "Backend Engineer Équipe", Fit("strong", 95), "Example Co 11")
        self.hard_id = put(s, 12, "Systems Engineer", Fit("other", 25, reasons=["location: Paris", "level not stated"]),
                           "Example Co 12")

    def kick(self, p):
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        engine.APPLY.wait_idle(10)
        return r

    def profile(self, scope, **kw):
        return scoped(scope, exclude_words=["contract", "équipe"], **kw)

    def test_scope_strong_is_the_old_behaviour(self):
        self.kick(self.profile("strong", auto_min_score=80))
        self.assertEqual(self.rec.order(), [self.strong_id])

    def test_scope_stretch_adds_stretch_without_a_score_floor(self):
        self.kick(self.profile("stretch", auto_min_score=80))
        self.assertEqual(self.rec.order(), [self.strong_id, self.weak_strong, self.stretch_id])

    def test_scope_all_tries_every_software_job_that_passes_your_filters_best_fit_first(self):
        r = self.kick(self.profile("all", auto_min_score=80))
        self.assertEqual(self.rec.order(), [self.strong_id, self.weak_strong, self.stretch_id, self.other_id])
        self.assertEqual(r["queued"], 4)
        self.assertTrue(all(c["auto_submit"] and c["unattended"] for c in self.rec.calls))
        self.assertEqual(self.store.get_job(self.hard_id)["app_status"], "")

    def test_a_job_that_breaks_your_own_filters_is_never_a_candidate(self):
        for scope in AUTO_SCOPES:
            args = engine._scope_args(self.profile(scope))
            ids = [r["id"] for r in self.store.apply_candidates(engine._applyable_sources(), **args)]
            self.assertNotIn(self.hard_id, ids, scope)
            self.assertEqual(self.store.count_apply_candidates(engine._applyable_sources(), **args), len(ids), scope)
        self.assertIn(self.other_id, [r["id"] for r in self.store.apply_candidates(
            engine._applyable_sources(), **engine._scope_args(self.profile("all")))])

    def test_the_sql_never_returns_excluded_or_undecided_jobs(self):
        p = self.profile("all")
        rows = self.store.apply_candidates(engine._applyable_sources(), **engine._scope_args(p))
        tiers = {r["tier"] for r in rows}
        self.assertNotIn("excluded", tiers)
        self.assertNotIn(self.undecided_id, [r["id"] for r in rows])
        self.assertNotIn(self.hard_id, [r["id"] for r in rows])
        self.assertEqual(self.store.count_apply_candidates(engine._applyable_sources(), **engine._scope_args(p)), len(rows))
        self.assertEqual(self.store.apply_candidates(["greenhouse"], tiers=("excluded",)), [])
        old = [r["id"] for r in self.store.apply_candidates(["greenhouse"])]         # old callers: strong only, no exclude words
        self.assertIn(self.contract_id, old)
        self.assertNotIn(self.stretch_id, old)

    def test_an_undecided_job_is_tried_once_its_description_is_checked(self):
        self.store.update_description(self.undecided_id, "Build backend services.", Fit("other", 30))
        self.kick(self.profile("all"))
        self.assertIn(self.undecided_id, self.rec.order())

    def test_exclude_words_hold_in_every_scope_also_outside_ascii(self):
        for scope in AUTO_SCOPES:
            p = self.profile(scope)
            ids = {r["id"] for r in self.store.apply_candidates(engine._applyable_sources(), **engine._scope_args(p))}
            titles = {self.store.get_job(i)["title"] for i in ids}
            self.assertNotIn("Backend Engineer Contract", titles, scope)
        self.kick(self.profile("all"))
        titles = [self.store.get_job(i)["title"] for i in self.rec.order()]
        self.assertFalse([t for t in titles if "Contract" in t or "Équipe" in t], titles)

    def test_review_mode_fills_and_waits_in_every_scope(self):
        p = self.profile("all")
        engine.set_auto_mode(p, "review")
        self.kick(p)
        self.assertEqual(self.rec.order(), [self.strong_id, self.weak_strong, self.stretch_id, self.other_id])
        self.assertFalse(any(c["auto_submit"] or c["unattended"] for c in self.rec.calls))

    def test_the_reasons_when_nothing_is_queued_fit_the_scope(self):
        self.kick(self.profile("all"))
        r = self.kick(self.profile("all"))
        self.assertTrue(r["reason"].startswith("Nothing to queue right now: 1 job(s) wait"), r["reason"])     # the alert one
        for row in self.store.apply_candidates(engine._applyable_sources(), **engine._scope_args(self.profile("all"))):
            self.store.set_job_state(row["id"], "dismissed")
        r = self.kick(self.profile("all"))
        self.assertEqual(r["reason"], "No new jobs that can be applied to automatically yet.")


class CompanyRulesStay(QueueBase):
    def test_the_cooldown_still_gives_one_role_per_company_best_first(self):
        a = put(self.store, 1, "Platform Engineer", Fit("stretch", 60), "Acme Corp")
        put(self.store, 2, "Systems Engineer", Fit("other", 30), "Acme Corp")
        p = scoped("all")
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual((r["queued"], self.rec.order()), (1, [a]))
        self.assertEqual(engine._pacing(self.store)["company_cooldown_days"], 7)


class MayAutoApply(Base):
    def ctx(self, p):
        return engine._Ctx(self.store, p, lambda *a, **k: None, None)

    def test_new_jobs_of_the_scope_are_cleared_in_the_cycle(self):
        row = {"id": 1, "source": "greenhouse", "company": "Acme Corp", "title": "Platform Engineer", "tier": "stretch",
               "score": 50}
        with mock.patch.object(engine, "_room", return_value=5):
            self.assertTrue(engine._may_auto_apply(self.ctx(scoped("all")), dict(row)))
            self.assertFalse(engine._may_auto_apply(self.ctx(scoped("strong")), dict(row, id=2, company="Globex")))
            self.assertFalse(engine._may_auto_apply(self.ctx(scoped("all", exclude_words=["platform"])),
                                                    dict(row, id=3, company="Initech")))
            self.assertFalse(engine._may_auto_apply(self.ctx(scoped("all")), dict(row, id=4, company="Sample Co", tier="other",
                                                                                     needs_description=True, description=None)))
            other = dict(row, tier="other", score=20, reasons=["location not stated", "level not stated"])
            self.assertTrue(engine._may_auto_apply(self.ctx(scoped("all")), dict(other, id=5, company="Example Labs")))
            self.assertFalse(engine._may_auto_apply(self.ctx(scoped("all")), dict(other, id=6, company="Vandelay Industries",
                                                                                     reasons=["management role", "location ok: Pune"])))


class SubmitTimeGuard(Base):
    def check(self, jid, p):
        return guards.recheck(self.store.get_job(jid), p, {}, 1.0, store=self.store, auto=True, live=False)

    def test_a_stretch_job_passes_in_scope_all_and_is_blocked_in_scope_strong(self):
        jid = self.add_job(1, "Platform Engineer")
        self.assertTrue(self.check(jid, scoped("all")).ok)
        self.assertTrue(self.check(jid, scoped("stretch")).ok)
        v = self.check(jid, scoped("strong"))
        self.assertEqual((v.ok, v.code), (False, "tier_dropped"))
        self.assertTrue(v.reason.startswith("no longer a strong match"), v.reason)

    def test_outside_the_scope_says_so_without_promising_strong(self):
        jid = self.add_job(1, "Systems Engineer")
        self.match.score = lambda job, profile: Fit("other", 20, reasons=["two soft gaps"])
        v = self.check(jid, scoped("stretch"))
        self.assertEqual((v.ok, v.code), (False, "tier_dropped"))
        self.assertEqual(v.reason, "outside what you apply to automatically (two soft gaps)")
        self.assertTrue(self.check(jid, scoped("all")).ok)
        self.match.score = lambda job, profile: Fit("excluded", 0, reasons=["not a software engineering role"])
        self.assertEqual(self.check(jid, scoped("all")).reason,
                         "outside what you apply to automatically (not a software engineering role)")

    def test_exclude_words_and_undecided_jobs_are_held_in_scope_all(self):
        jid = self.add_job(1, "Backend Engineer Contract")
        v = self.check(jid, scoped("all", exclude_words=["contract"]))
        self.assertEqual((v.ok, v.code, guards.STATUS_FOR[v.code]), (False, "excluded_word", "SKIPPED"))
        self.assertIn("excluded word 'contract'", v.reason)
        self.match.score = lambda job, profile: Fit("other", 20, reasons=[UNUSUAL], needs_description=True)
        v = self.check(jid, scoped("all"))
        self.assertEqual((v.ok, v.code), (False, "tier_dropped"))
        self.assertIn("description check", v.reason)

    def test_a_job_that_breaks_your_filters_is_held_in_scope_all_with_the_code_of_its_gate(self):
        jid = self.add_job(1, "Systems Engineer")
        for reason, code in (("location: Paris", "location_mismatch"), ("role family ml not in your targets (backend)", "role_mismatch"),
                             ("management role", "seniority_mismatch"), ("asks 8+ yrs, you have 3", "seniority_mismatch"),
                             ("too senior: level staff for 3 yrs", "seniority_mismatch"), ("excluded word 'x'", "excluded_word")):
            self.match.score = lambda job, profile, r=reason: Fit("other", 20, reasons=[r, "level not stated"])
            v = self.check(jid, scoped("all"))
            self.assertEqual((v.ok, v.code, guards.STATUS_FOR.get(v.code)), (False, code, "SKIPPED"), reason)
            self.assertIn(reason, v.reason)

    def test_the_soft_lookalikes_are_not_a_gate_and_pass_in_scope_all(self):
        jid = self.add_job(1, "Systems Engineer")
        for reason in ("asks 5+ yrs (stretch for 3)", "internship, you have 4 yrs", "location not stated"):
            self.match.score = lambda job, profile, r=reason: Fit("other", 20, reasons=[r, "level not stated"])
            self.assertTrue(self.check(jid, scoped("all")).ok, reason)
            v = self.check(jid, scoped("stretch"))
            self.assertEqual((v.ok, v.code), (False, "tier_dropped"), reason)
            self.assertEqual(v.reason, "outside what you apply to automatically (%s)" % reason)

    def test_the_score_floor_counts_only_in_scope_strong(self):
        jid = self.add_job(1, "Backend Engineer")
        self.assertEqual(self.check(jid, scoped("strong", auto_min_score=95)).code, "score_below_min")
        self.assertTrue(self.check(jid, scoped("all", auto_min_score=95)).ok)


class AnsweredJobs(Base):
    def setUp(self):
        super().setUp()
        self.sent = []

        def submit(store, job_id, **kw):
            self.sent.append((job_id, kw))
            store.set_application(job_id, "QUEUED", "")
            return True
        patch = mock.patch.object(engine.APPLY, "submit", side_effect=submit)
        patch.start()
        self.addCleanup(patch.stop)

    def answered(self, scope, title, fit, company):
        engine.save_profile(scoped(scope))
        jid = put(self.store, len(self.sent) + 1, title, fit, company)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Night shifts? [unknown question]")
        return jid, engine.requeue_answered(self.store, [(jid, [])])

    def test_stretch_and_other_jobs_go_out_unattended_in_scope_all(self):
        for title, fit, company in (("Platform Engineer", Fit("stretch", 55), "Acme Corp"),
                                    ("Systems Engineer", Fit("other", 20), "Globex")):
            jid, res = self.answered("all", title, fit, company)
            self.assertEqual(res["queued"], [jid])
            kw = dict(self.sent)[jid]
            self.assertEqual((kw["auto_submit"], kw["origin"], kw["priority"]), (True, "auto", True))

    def test_a_job_that_breaks_your_filters_is_never_sent_unattended_even_when_you_answered_it(self):
        jid, res = self.answered("all", "Systems Engineer", Fit("other", 20, reasons=["too senior: level staff for 3 yrs"]), "Initech")
        self.assertEqual(res["queued"], [jid])
        kw = dict(self.sent)[jid]
        self.assertEqual((kw["auto_submit"], kw["origin"]), (False, "ui"))

    def test_in_scope_strong_a_stretch_job_goes_as_the_one_you_answered(self):
        jid, res = self.answered("strong", "Platform Engineer", Fit("stretch", 55), "Initech")
        self.assertEqual(res["queued"], [jid])
        kw = dict(self.sent)[jid]
        self.assertEqual((kw["auto_submit"], kw["origin"]), (True, "answered"))


FILTERS = dict(yoe=3, families=["backend"], locations=["Bangalore"], allow_remote=False, allow_intern=False)
# (label, title, location, description, profile changes, submit-time code): each is scored by the real scorer and is "other"
HARD_CASES = (
    ("excluded word", "Backend Engineer Contract", "Bangalore", " ", {"exclude_words": ["contract"]}, "excluded_word"),
    ("role family", "Frontend Engineer", "Bangalore", " ", {}, "role_mismatch"),
    ("location", "Backend Engineer", "San Francisco, CA", " ", {}, "location_mismatch"),
    ("remote only", "Backend Engineer", "Remote", " ", {}, "location_mismatch"),
    ("management", "Engineering Manager", "Bangalore", " ", {}, "seniority_mismatch"),
    ("internship", "Software Engineering Intern", "Bangalore", " ", {}, "seniority_mismatch"),
    ("too senior", "Principal Software Engineer", "Bangalore", " ", {}, "seniority_mismatch"),
    ("too junior", "Associate Software Engineer", "Bangalore", " ", {"yoe": 8}, "seniority_mismatch"),
    ("asks too many years", "Backend Engineer", "Bangalore", "Requires 8+ years of experience in backend systems.", {},
     "seniority_mismatch"),
)
SOFT_CASES = (
    ("two soft gaps", "Software Engineer", "", " ", {}),
    ("location not stated", "Backend Engineer", "", " ", {}),
    ("stretch for the years", "Backend Engineer", "Bangalore", "Requires 5+ years of experience.", {"yoe": 3.5}),
    ("interns allowed, you have years", "Software Engineering Intern", "Bangalore", " ", {"allow_intern": True}),
    ("remote allowed", "Backend Engineer", "Remote", " ", {"allow_remote": True}),
    ("a fit", "Backend Engineer II", "Bangalore", "3+ years of experience.", {}),
)


class HardMismatchMatrix(Base):
    """The real scorer, every hard reason and every soft lookalike: the SQL (apply_candidates, count, coverage), engine.auto_fit_block
    and the submit-time guard all give the same answer."""

    def setUp(self):
        super().setUp()
        engine.matching = lambda: real_matching
        for name, value in (("auto_refusal", lambda job, profile: ""), ("_auto_scope_args", engine._scope_args)):
            auto_ok = mock.patch.object(engine, name, value)      # Auto's own rules (matching.auto_ok): test_mvp_flow
            auto_ok.start()
            self.addCleanup(auto_ok.stop)
        self.cases = []
        for i, (label, title, location, desc, change, code) in enumerate(HARD_CASES + tuple(c + (None,) for c in SOFT_CASES), 1):
            profile = scoped("all", **dict(FILTERS, **change))
            job = mk_job(i, title, company="Company %d" % i, token="company%d" % i, location=location, desc=desc)
            fit = real_matching.score(job, profile)
            self.cases.append((label, profile, self.store.upsert_jobs([job], [fit])[0], code))
        self.hard = {jid for _l, _p, jid, code in self.cases if code}

    def test_the_scorer_gives_every_hard_case_tier_other(self):
        for label, _p, jid, code in self.cases:
            if code:
                self.assertEqual(self.store.get_job(jid)["tier"], "other", label)

    def test_sql_and_python_agree_in_scope_all(self):
        every = scoped("all", **FILTERS)
        rows = self.store.apply_candidates(engine._applyable_sources(), **engine._scope_args(every))
        queued = {r["id"] for r in rows}
        self.assertEqual(self.store.count_apply_candidates(engine._applyable_sources(), **engine._scope_args(every)), len(rows))
        self.assertEqual(queued, {jid for _l, _p, jid, _c in self.cases} - self.hard)
        for label, profile, jid, code in self.cases:
            row = self.store.get_job(jid)
            block = engine.auto_fit_block(profile, row["tier"], row["score"], engine.undecided(row), engine.hard_mismatch(row))
            self.assertEqual(block, "filters" if code else "", label)
            self.assertEqual(jid in queued, not code, label)

    def test_the_submit_time_guard_agrees_and_names_the_gate(self):
        for label, profile, jid, code in self.cases:
            v = guards.recheck(self.store.get_job(jid), profile, {}, 1.0, store=self.store, auto=True, live=False)
            self.assertEqual((v.ok, v.code), (not code, code or ""), (label, v.reason))

    def test_every_other_scope_leaves_them_all_out_too(self):
        for scope in ("strong", "stretch"):
            ids = {r["id"] for r in self.store.apply_candidates(engine._applyable_sources(),
                                                                **engine._scope_args(scoped(scope, **FILTERS)))}
            self.assertFalse(ids & self.hard, scope)

    def test_the_start_page_counts_only_what_would_be_queued(self):
        counts = engine.journey(self.store, scoped("all", **FILTERS))["counts"]
        self.assertEqual(counts["applyable_strong"], len(SOFT_CASES))

    def test_the_coverage_row_counts_exactly_the_hard_ones(self):
        rows = {r["key"]: r["count"] for r in engine.coverage(self.store, scoped("all", **FILTERS))}
        self.assertEqual(rows["filters"], len(HARD_CASES))
        self.assertEqual(rows["ready"], len(SOFT_CASES))
        self.assertEqual(sum(rows.values()), len(HARD_CASES) + len(SOFT_CASES))


class OnlyWhatPassesYourFiltersIsQueued(QueueBase):
    def setUp(self):
        super().setUp()
        engine.matching = lambda: real_matching
        for name, value in (("auto_refusal", lambda job, profile: ""), ("_auto_scope_args", engine._scope_args)):
            auto_ok = mock.patch.object(engine, name, value)      # Auto's own rules (matching.auto_ok): test_mvp_flow
            auto_ok.start()
            self.addCleanup(auto_ok.stop)
        self.store.set_setting("apply_workers", 1)
        self.profile = scoped("all", **FILTERS)
        engine.save_profile(self.profile)
        rows = (("Backend Engineer", "San Francisco, CA"), ("Engineering Manager", "Bangalore"),
                ("Software Engineering Intern", "Bangalore"), ("Principal Software Engineer", "Bangalore"),
                ("Software Engineer", ""), ("Backend Engineer", "Bangalore"))
        self.ids = {}
        for i, (title, location) in enumerate(rows, 1):
            job = mk_job(i, title, company="Company %d" % i, token="company%d" % i, location=location, desc=" ")
            self.ids[(title, location)] = self.store.upsert_jobs([job], [real_matching.score(job, self.profile)])[0]

    def test_scope_all_applies_to_soft_gaps_only_and_never_to_the_user_s_own_filters(self):
        r = engine.kick_auto_apply(self.store, self.profile, wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual(r["queued"], 2)
        self.assertEqual(sorted(self.rec.order()), sorted([self.ids[("Software Engineer", "")], self.ids[("Backend Engineer", "Bangalore")]]))
        for key, jid in self.ids.items():
            if key not in (("Software Engineer", ""), ("Backend Engineer", "Bangalore")):
                self.assertEqual(self.store.get_job(jid)["app_status"], "", key)
        self.assertEqual(self.store.get_job(self.ids[("Software Engineer", "")])["tier"], "other")


class ReleasedAndUnparked(QuestionQueueBase):
    NIGHT_RULE = {"match": re.escape("are you willing to work night shifts?"), "answer": "Yes", "kind": "select"}

    def test_released_rows_use_the_explicit_fields_of_the_queue_query(self):
        soft = Fit("other", 20, reasons=["location not stated", "level not stated"])
        hard = Fit("other", 20, reasons=["management role", "level not stated"])
        waiting = Fit("other", 20, reasons=["location not stated", "level not stated"], needs_description=True)
        ids = {}
        for i, (name, fit, desc) in enumerate((("soft", soft, " "), ("hard", hard, " "), ("waiting", waiting, None),
                                               ("checked", waiting, "Build backend services.")), 1):
            ids[name] = put(self.store, i, "Systems Engineer", fit, "Company %d" % i, desc=desc)
            self.store.set_application(ids[name], "NEEDS_HUMAN", engine.ANSWERED_NOTE)
        rows = {r["job_id"]: r for r in self.store.latest_applications()}
        self.assertEqual([(rows[ids[k]]["hard_mismatch"], rows[ids[k]]["no_description"]) for k in ("soft", "hard", "waiting", "checked")],
                         [(0, 0), (1, 0), (0, 1), (0, 0)])
        self.assertEqual([engine.undecided(rows[ids[k]]) for k in ("soft", "hard", "waiting", "checked")], [False, False, True, False])
        released = {r["job_id"] for r in engine._released(self.store, engine.load_profile(), "auto")}
        self.assertEqual(released, {ids["soft"], ids["checked"]})

    def test_unpark_answered_leaves_a_job_that_breaks_your_filters_to_you(self):
        soft = self.park(1, "Acme Corp", [NIGHT], ext=False)
        hard = self.park(2, "Globex", [NIGHT], ext=False)
        self.store.update_description(soft, "Build backend services.", Fit("other", 20, reasons=["location not stated", "level not stated"]))
        self.store.update_description(hard, "Build backend services.", Fit("other", 20, reasons=["location: Paris", "level not stated"]))
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(engine.unpark_answered(self.store), [soft])
        self.assertEqual(self.status_of(hard), "NEEDS_HUMAN")


class HonestNumbers(Base):
    def test_only_jobwatch_s_own_submits_count_as_jobwatch_s(self):
        notes = ("auto-submitted", "browser extension: Submitted and the page confirmed it.",
                 "submitted with LinkedIn Easy Apply", "finished by hand", "submitted by you", "marked as applied by you",
                 "submitted by you on LinkedIn", "")
        for i, note in enumerate(notes, 1):
            self.store.set_application(self.add_job(i, "Backend Engineer %d" % i, token="t%d" % i), "SUBMITTED", note)
        st = engine.apply_stats(self.store)
        self.assertEqual((st["auto_submitted"], st["by_you"], st["total"]), (3, 5, 8))
        self.assertTrue(engine.submitted_by_jobwatch("auto-submitted (confirmation seen)"))
        self.assertFalse(engine.submitted_by_jobwatch("marked as applied by you"))


class Coverage(Base):
    """A hand-built store with one job in every row (and a few that count nowhere)."""

    def setUp(self):
        super().setUp()
        s, n = self.store, iter(range(1, 100))

        def job(title="Backend Engineer", fit=None, company=None, **kw):
            i = next(n)
            return put(s, i, title, fit or Fit("strong", 95 - i), company or "Company %d" % i, **kw)

        for note in ("auto-submitted", "browser extension: Submitted and the page confirmed it."):
            s.set_application(job(), "SUBMITTED", note)
        s.set_application(job(), "SUBMITTED", "marked as applied by you")
        for st in ("UNCONFIRMED", "QUEUED", "NEEDS_HUMAN", "FILLED", "ERROR", "NO_BROWSER", "SKIPPED"):
            s.set_application(job(), st, "")
        job("Member of Technical Staff", Fit("other", 30, reasons=[UNUSUAL], needs_description=True))
        job("Backend Engineer Contract")                                     # outside: an exclude word
        s.set_verdict(job(), "alert", "x")
        s.set_verdict(job(), "alert", "x")
        job(source="lever")                                                  # a board jobwatch does not apply on
        s.suppress_company("Initech")
        job(company="Initech")
        s.set_application(job(company="Globex"), "QUEUED", "")              # Globex cools down ...
        job(company="Globex")                                                # ... so this one waits
        s.set_job_state(job("Backend Engineer", company="Acme Corp", location="Pune"), "dismissed")
        job("Backend Engineer", company="Acme Corp", source="ashby", location="Pune")   # the same opening on another board
        job("Backend Engineer II", company="Example Labs")
        job("Backend Engineer III", company="Example Labs")                 # best of a company is ready, the next waits
        job("Platform Engineer", Fit("stretch", 50))
        job("Systems Engineer", Fit("other", 10))
        job("Systems Engineer", Fit("other", 12, reasons=["too senior: level staff for 3 yrs", "level not stated"]))   # filters
        job("Sales Engineer", Fit("excluded", 0))                            # counted nowhere
        s.set_job_state(job(), "applied_manually")                           # counted nowhere
        self.profile = Profile(exclude_words=["contract"])
        engine._coverage_cache.clear()

    def rows(self, profile=None):
        return {r["key"]: r for r in engine.coverage(self.store, profile or self.profile)}

    def test_every_job_counts_in_exactly_one_row(self):
        rows = self.rows()
        got = {k: r["count"] for k, r in rows.items() if r["count"]}
        self.assertEqual(got, {"auto_submitted": 2, "by_you": 1, "unconfirmed": 1, "queued": 2, "needs_you": 1, "filled": 1,
                               "errors": 2, "skipped": 1, "undecided": 1, "filters": 1, "outside": 1, "unfillable": 3,
                               "suppressed": 1, "cooldown": 2, "duplicate": 1, "ready": 3})
        universe = self.store.count_jobs(tiers=["strong", "stretch", "other"]) - self.store.count_jobs(
            tiers=["strong", "stretch", "other"], states=["dismissed", "applied_manually"])
        self.assertEqual(sum(r["count"] for r in rows.values()), universe)
        self.assertEqual([r["key"] for r in engine.coverage(self.store, self.profile)], [k for k, _l, _h in engine.COVERAGE_ROWS])

    def test_the_scope_moves_jobs_to_outside(self):
        engine._coverage_cache.clear()
        strong = self.rows(Profile(auto_scope="strong", exclude_words=["contract"]))
        self.assertEqual((strong["outside"]["count"], strong["ready"]["count"]), (3, 1))   # the stretch and the other job
        self.assertEqual(strong["undecided"]["count"], 1)

    def test_a_job_that_breaks_your_filters_has_its_own_row_in_every_scope(self):
        universe = self.store.count_jobs(tiers=["strong", "stretch", "other"]) - self.store.count_jobs(
            tiers=["strong", "stretch", "other"], states=["dismissed", "applied_manually"])
        for scope in AUTO_SCOPES:
            engine._coverage_cache.clear()
            rows = self.rows(Profile(auto_scope=scope, exclude_words=["contract"]))
            self.assertEqual(rows["filters"]["count"], 1, scope)
            self.assertEqual(sum(r["count"] for r in rows.values()), universe, scope)
        keys = [k for k, _l, _h in engine.COVERAGE_ROWS]
        self.assertEqual(keys.index("filters") + 1, keys.index("outside"))

    def test_unfillable_sites_name_the_top_hosts(self):
        extra = self.rows()["unfillable"]["extra"]
        self.assertEqual(dict(extra), {"example.com": 3})
        self.assertEqual(self.rows()["unfillable"]["href"], "/jobs?verdict=alert")

    def test_the_result_is_kept_for_30_seconds(self):
        now = [1000.0]
        with mock.patch.object(engine, "clock", lambda: now[0]):
            first = self.rows()["ready"]["count"]
            put(self.store, 500, "Backend Engineer", Fit("strong", 80), "Brand New Co")
            self.assertEqual(self.rows()["ready"]["count"], first)
            now[0] += engine.COVERAGE_TTL_S + 1
            self.assertEqual(self.rows()["ready"]["count"], first + 1)

    def test_the_result_follows_every_input_of_it_at_once(self):
        now = [1000.0]
        with mock.patch.object(engine, "clock", lambda: now[0]):
            base = self.rows()
            self.assertEqual(self.rows(Profile(exclude_words=["contract", "platform"]))["outside"]["count"],
                             base["outside"]["count"] + 1)
            low = self.rows(Profile(auto_scope="strong", auto_min_score=40, exclude_words=["contract"]))
            high = self.rows(Profile(auto_scope="strong", auto_min_score=99, exclude_words=["contract"]))
            self.assertGreater(high["outside"]["count"], low["outside"]["count"])
            self.store.set_setting("company_cooldown_days", 0)
            self.assertLess(self.rows()["cooldown"]["count"], base["cooldown"]["count"])
            other = Store(self.store.path.parent / "other.db")
            self.addCleanup(other.close)
            self.assertEqual(sum(r["count"] for r in engine.coverage(other, self.profile)), 0)
            self.assertGreater(sum(r["count"] for r in self.rows().values()), 0)
            self.assertTrue(any(k[0] is self.store for k in engine._coverage_cache))
            self.assertTrue(any(k[0] is other for k in engine._coverage_cache))

    def test_saving_the_profile_or_the_pacing_forgets_the_result(self):
        self.rows()
        self.assertTrue(engine._coverage_cache)
        engine.save_profile(Profile())
        self.assertEqual(engine._coverage_cache, {})
        self.rows()
        engine.save_pacing(self.store, Profile(), company_cooldown_days=3)
        self.assertEqual(engine._coverage_cache, {})

    def test_host_parsing(self):
        self.assertEqual([engine._host(x) for x in ("www.example.com:443?x=1", "jobs.example.org", "", "user@host.example")],
                         ["example.com", "jobs.example.org", "", "host.example"])


class CoverageWithoutCompany(Base):
    """A job without a company name is never cooled down by the queueing pass (_Pacer.take), so the numbers must not either."""

    def seed(self, applied=False):
        if applied:
            self.store.set_application(put(self.store, 9, "Backend Engineer Zeta", Fit("strong", 90), company=""), "SUBMITTED", "")
        for i, title in enumerate(("Backend Engineer", "Platform Engineer", "Systems Engineer"), 1):
            put(self.store, i, title, Fit("strong", 90 - i), company="")
        engine._coverage_cache.clear()
        return {r["key"]: r["count"] for r in engine.coverage(self.store, Profile())}

    def test_three_jobs_without_a_company_are_all_ready(self):
        rows = self.seed()
        self.assertEqual((rows["ready"], rows["cooldown"]), (3, 0))
        pacer = engine._Pacer(self.store)
        for row in self.store.apply_candidates(engine._applyable_sources(), tiers=("strong",)):
            self.assertEqual(pacer.why_not(row), "")
            pacer.take(row)

    def test_the_same_when_another_job_without_a_company_was_applied_to(self):
        rows = self.seed(applied=True)
        self.assertEqual((rows["ready"], rows["cooldown"], rows["by_you"]), (3, 0, 1))


class DashboardLines(unittest.TestCase):
    def test_coverage_panel_and_scope_line_escape_hostile_text(self):
        rows = (dv.CoverageRow("auto_submitted", hostile("label"), 3, "/applications?status=SUBMITTED"),
                dv.CoverageRow("unfillable", "on sites jobwatch cannot fill", 4, "javascript:alert(1)",
                               ((hostile("host"), 3), ("example.com", 1))),
                dv.CoverageRow("ready", "ready now, not queued yet", 5))
        vm = dv.DashboardVM(now=time.time(), coverage=rows, apply=dv.ApplyState("auto", scope="stretch"))
        out = str(dv.render(Ctx(token="tok", path="/"), vm))
        assert_clean_page(out)
        assert_no_injection(out)
        self.assertIn("Where your jobs went", out)
        self.assertIn('fig">12</strong> software jobs in the rows below', out)
        self.assertIn('fig--signal">5</strong> ready now and not queued yet', out)
        self.assertIn("Most of them on ", out)
        self.assertNotIn('href="javascript:', out)
        self.assertIn("Applying to: Strong and stretch fits.", out)

    def test_without_numbers_the_panel_is_left_out(self):
        out = str(dv.render(Ctx(token="tok", path="/"), dv.DashboardVM(now=time.time())))
        self.assertNotIn("Where your jobs went", out)
        self.assertNotIn("Applying to:", out)

    def test_did_rows_split_jobwatch_and_you(self):
        out = str(dv.render(Ctx(token="tok", path="/"), dv.DashboardVM(now=time.time(),
                                                                         did=(("auto_submitted", 2), ("by_you", 7)))))
        self.assertIn("<strong>2</strong> sent and confirmed by the site", out)      # wording of dashboard.DID_ROWS
        self.assertIn("<strong>7</strong> marked as applied by you", out)
        self.assertIn("Where your applications stand", out)
        self.assertNotIn("did by itself", out)

    def test_the_scope_line_for_all_names_the_filters_and_the_coverage_row_is_shown(self):
        rows = (dv.CoverageRow("filters", "outside your location, level or role filters", 4),)
        vm = dv.DashboardVM(now=time.time(), coverage=rows, apply=dv.ApplyState("auto", scope="all"))
        out = str(dv.render(Ctx(token="tok", path="/"), vm))
        self.assertIn("Applying to: Every software job that passes your location, level and role filters, best fit first.", out)
        self.assertIn("<strong>4</strong> outside your location, level or role filters", out)


class ProfilePage(WebBase):
    def form(self, scope):
        p = engine.load_profile()
        return {"yoe": str(p.yoe), "current_title": p.current_title, "families": list(p.families),
                "locations": ", ".join(p.locations), "auto_mode": "off", "max_apply_per_day": "10", "auto_min_score": "70",
                "auto_scope": scope, "allow_remote": "1"}

    def test_the_select_shows_and_saves_the_scope(self):
        status, _h, body = self.get("/profile")
        self.assertEqual(status, 200)
        self.assertIn("Which jobs to apply to automatically", body)
        self.assertIn('<option value="all" selected>Every software job that passes your location, level and role filters, best fit first</option>', body)
        self.assertEqual(self.post("/profile", self.form("stretch"))[0], 303)
        self.assertEqual(engine.load_profile().auto_scope, "stretch")
        self.assertIn('<option value="stretch" selected>Strong and stretch fits</option>', self.get("/profile")[2])
        self.assertEqual(self.post("/profile", self.form("bogus"))[0], 303)
        self.assertEqual(engine.load_profile().auto_scope, "stretch")              # an unknown value keeps the saved one
        data = self.form("strong")
        del data["auto_scope"]
        self.post("/profile", data)
        self.assertEqual(engine.load_profile().auto_scope, "stretch")              # a form without the field keeps it too

    def test_the_dashboard_says_what_is_applied_to_and_where_jobs_went(self):
        engine.update_profile(lambda p: setattr(p, "auto_scope", "strong"))
        engine._coverage_cache.clear()
        self.add_job(1, "Backend Engineer")
        status, _h, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("Applying to: Strong fits only.", body)
        self.assertIn("Where your jobs went", body)
        self.assertIn('fig">1</strong> software job in the rows below', body)


class FormView(unittest.TestCase):
    def test_profile_form_keeps_only_known_scopes(self):
        self.assertEqual(pf.profile_form(Profile(auto_scope="stretch"), "auto").auto_scope, "stretch")
        self.assertEqual(pf.profile_form(Profile(auto_scope="nope"), "auto").auto_scope, "all")
        self.assertEqual([v for v, _l in pf.SCOPE_CHOICES], list(AUTO_SCOPES))


@unittest.skipUnless(os.environ.get("JOBWATCH_SCALE"), "set JOBWATCH_SCALE=1 to time the queries on 150,000 jobs")
class Scale(Base):
    """Kept out of the normal suite: builds 150,000 synthetic jobs (no network) and times the hot queries."""

    N = 150_000

    def setUp(self):
        super().setUp()
        import random
        rnd = random.Random(7)
        tiers = ("strong",) * 5 + ("stretch",) * 15 + ("other",) * 60 + ("excluded",) * 20
        rows = []
        for i in range(self.N):
            tier = tiers[i % len(tiers)]
            score = {"strong": 70 + i % 30, "stretch": 40 + i % 30, "other": i % 40, "excluded": 0}[tier]
            co = "Company %d" % rnd.randrange(8000)
            rows.append((f"greenhouse:t{i}:{i}", "greenhouse" if i % 7 else "lever", co, f"t{i}", str(i), f"Engineer {i}",
                         "Pune", f"https://example.com/{i}", f"https://jobs{i % 40}.example.com/{i}/apply",
                         "2026-12-%02dT00:00:00Z" % (1 + i % 28), tier, score, int(tier == "other" and i % 9 == 0),
                         "alert" if i % 11 == 0 else "", "dismissed" if i % 50 == 0 else "new",
                         json.dumps(["location: Pune", "level not stated"] if i % 3 == 0 else ["location not stated", "level not stated"])))
        with self.store._tx() as db:
            db.executemany("INSERT INTO jobs(key, source, company, token, job_id, title, location, url, apply_url, sort_date, "
                           "tier, score, needs_description, apply_verdict, state, reasons) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            db.executemany("INSERT INTO applications(job_id, status, note, time) VALUES(?,?,?,?)",
                           [(i, "SUBMITTED" if i % 2 else "ERROR", "auto-submitted", "2026-12-20T00:00:00")
                            for i in range(1, self.N, 97)])
            db.execute("UPDATE jobs SET app_status = (SELECT status FROM applications a WHERE a.job_id = jobs.id) "
                       "WHERE id IN (SELECT job_id FROM applications)")
        self.store._conn.execute("ANALYZE")

    def timed(self, fn, runs=3):
        best = 1e9
        for _ in range(runs):
            t = time.perf_counter()
            fn()
            best = min(best, time.perf_counter() - t)
        return best

    def test_queueing_and_coverage_stay_fast(self):
        p = Profile()
        srcs = engine._applyable_sources()
        before = "2026-12-23T00:00:00"
        q = self.timed(lambda: self.store.apply_candidates(srcs, 200, retry_before=before, max_attempts=3,
                                                           **engine._scope_args(p)))
        pacer = self.timed(lambda: engine._Pacer(self.store))
        n = self.timed(lambda: self.store.count_apply_candidates(srcs, **engine._scope_args(p)))

        def cover():
            engine._coverage_cache.clear()
            engine.coverage(self.store, p)
        c = self.timed(cover)
        print("\n150k jobs: apply_candidates(200) %.0f ms, _Pacer %.0f ms, count %.0f ms, coverage %.0f ms"
              % (q * 1000, pacer * 1000, n * 1000, c * 1000))
        self.assertLess(q + pacer, 2.0)
        self.assertLess(c, 2.0)


if __name__ == "__main__":
    unittest.main()
