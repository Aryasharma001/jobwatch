"""The MVP flow of the apply queue: only complete forms are attempted (a form with an unanswered question parks with no
attempt, no alert and no browser); the inbox (engine.inbox) holds at most 10 question groups, the ones that unlock the most
in-scope jobs first, plus the checks at the form (the other question jobs wait too: "more"); Manual is only a job jobwatch
cannot finish (a site jobwatch fills but you submit, from the start in Auto mode) and it is never sent by itself; the company
cooldown counts only sent applications; one retry for a fill failure before Submit, then Manual; 14 days of waiting end Failed;
Pause stops new runs at once; the signed-in sites' unattended lanes and the awake-hours follow-up are off by default;
engine.bucket and bucket_counts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from jobwatch import awake, engine, matching, notify, sessionlane
from jobwatch.applyqueue import OPENED_NOTE
from jobwatch.apply import runner
from jobwatch.db import INTERRUPTED_NOTE, STALE_QUEUED_NOTE
from jobwatch.models import Job, Profile
from tests.web.helpers import Q, WebBase
from tests.web.test_applyqueue import COMPANIES, QueueBase, wait_for

REAL_SETUP_GAP = engine.setup_gap          # tests.web.helpers.Base stubs it: Setup's gate is tested here

SINGLES = ["Years of Python experience", "Preferred working hours", "Highest degree earned", "University attended",
           "Preferred office city", "Languages spoken", "Favourite programming language", "Size of the team you led",
           "Open source projects", "Preferred interview slot", "Shift preference"]
CAPTCHA = "missing: a CAPTCHA / human verification page is showing (only a person may solve it) [captcha]"
DAY = 86400


class FlowBase(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        engine._inbox_memo.clear()
        self.addCleanup(engine._inbox_memo.clear)

    def waiting(self, i, labels, title="Backend Engineer"):
        jid = self.strong(i, "Firm %d" % i, title=title)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s [question]" % "; ".join(labels))
        return jid

    def attempts(self):
        return len(self.store.attempts_since("2000-01-01"))

    def needs_alerts(self):
        return [a for a in notify.alerts_since(0) if "Needs you" in str(a.get("title"))]

    def row(self, jid):
        return next(r for r in engine.queue_sets(self.store).rows if int(r["job_id"]) == jid)


class InboxTest(FlowBase):
    def test_ten_groups_that_unlock_the_most_jobs_first_the_rest_more_and_still_waiting(self):
        big = [self.waiting(i, ["Notice period"]) for i in (1, 2, 3)]
        singles = [self.waiting(10 + i, [label]) for i, label in enumerate(SINGLES)]
        pair = self.waiting(30, ["Portfolio link", "GitHub profile"])
        other = self.waiting(31, ["Preferred team size"], title="Senior Backend Engineer")     # out of the apply scope
        manual = self.strong(32, "Firm 32")
        self.store.set_application(manual, "NEEDS_HUMAN", engine.manual_note("a site you submit yourself"))
        box = engine.inbox(self.store)
        self.assertEqual(len(box["groups"]), engine.INBOX_MAX)
        self.assertEqual(box["more"], 1 + len(SINGLES) + 2 + 1 - engine.INBOX_MAX)     # every group not shown
        first = box["groups"][0]
        self.assertEqual((first["label"], first["unlocks"], sorted(first["job_ids"])), ("Notice period", 3, sorted(big)))
        self.assertEqual([g["unlocks"] for g in box["groups"][1:]], [1] * (engine.INBOX_MAX - 1))
        self.assertTrue(all(set(g) >= {"key", "label", "kind", "options", "sensitive", "unlocks", "job_ids"}
                            for g in box["groups"]))
        shown = {j for g in box["groups"] for j in g["job_ids"]}
        self.assertNotIn(other, shown)
        self.assertNotIn(pair, shown)                       # unlocks nothing alone: below the ten
        self.assertEqual(engine.bucket(self.row(big[0])), "waiting")
        self.assertEqual(engine.bucket(self.row(pair)), "waiting")          # beyond the ten: waits, never Manual
        self.assertEqual(engine.bucket(self.row(other)), "waiting")
        self.assertEqual(engine.bucket(self.row(manual)), "manual")
        self.assertEqual(len([j for j in singles if j in shown]), engine.INBOX_MAX - 1)

    def test_checks_at_the_form_are_listed_with_their_kind(self):
        code, captcha, opened = (self.strong(i, "Firm %d" % i) for i in (1, 2, 3))
        for jid, note in ((code, runner.GH_CODE_NOTE), (captcha, CAPTCHA), (opened, OPENED_NOTE)):
            self.store.set_application(jid, "NEEDS_HUMAN", note)
        checks = {c["job_id"]: c["kind"] for c in engine.inbox(self.store)["checks"]}
        self.assertEqual(checks, {code: "code", captcha: "captcha", opened: "opened"})
        self.assertEqual({engine.bucket(self.row(j)) for j in (code, captcha, opened)}, {"waiting"})

    def test_a_job_the_ai_model_is_answering_is_left_out(self):
        jid = self.waiting(1, ["Notice period"])
        from jobwatch.ai import answer as ai
        with mock.patch.object(ai, "pending_ids", lambda store: {jid}, create=True):
            self.assertEqual(engine.inbox(self.store)["groups"], [])
            self.assertEqual(engine.bucket(self.row(jid)), "in_progress")     # the AI answers it: not yours to apply by hand
            self.assertEqual(engine.bucket_counts(self.store)["in_progress"], 1)

    def test_the_inbox_scope_is_the_one_auto_takes(self):
        stretch = self.waiting(1, ["Notice period"], title="Platform Engineer")
        self.assertEqual(self.store.get_job(stretch)["tier"], "stretch")
        self.assertEqual(engine.inbox(self.store)["groups"], [])                 # default scope: Auto takes Strong only
        engine.save_profile(self.auto_profile(cap=50, scope="stretch"))
        self.assertEqual([g["job_ids"] for g in engine.inbox(self.store)["groups"]], [[stretch]])

    def test_a_status_poll_reads_nothing_while_nothing_changed_and_each_cached_value_has_its_slot(self):
        self.waiting(1, ["Notice period"])
        first = engine.inbox(self.store)
        cached = engine.inbox(self.store, cached={})
        with mock.patch.object(self.store, "latest_applications", side_effect=AssertionError("read")):
            self.assertEqual(engine.inbox(self.store), first)
            self.assertEqual(engine.inbox(self.store, cached={}), cached)
        self.waiting(2, ["Notice period"])                                       # a write: read again
        self.assertEqual(len(engine.inbox(self.store)["groups"][0]["job_ids"]), 2)


class CompleteFormsOnlyTest(FlowBase):
    def test_a_form_with_an_unanswered_question_parks_with_no_attempt_no_alert_and_no_browser(self):
        self.apply.missing = [Q("Notice period")]
        jid = self.strong(1, COMPANIES[0])
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")
        self.assertEqual((self.rec.calls, self.attempts(), self.needs_alerts()), ([], 0, []))
        self.assertEqual([g["label"] for g in engine.inbox(self.store)["groups"]], ["Notice period"])

    def test_a_site_you_submit_yourself_is_manual_from_the_start_in_auto_mode(self):
        jid = self.strong(1, COMPANIES[0])
        row = dict(self.store.get_job(jid), apply_verdict="assist", apply_reason="you check and submit there")
        notify.clear_feed()
        with mock.patch.object(engine, "fresh_verdict", lambda store, r: None):
            self.assertEqual(engine._send(self.store, row, "auto"), "manual")        # no Needs you alert either
        self.assertEqual(self.needs_alerts(), [])
        note = self.store.get_job(jid)["app_note"]
        self.assertTrue(note.startswith(engine.MANUAL_PREFIX), note)
        self.assertEqual((self.rec.calls, self.attempts()), ([], 0))
        self.assertEqual(engine.bucket(self.row(jid)), "manual")
        self.assertEqual(engine._needs_count(self.store), 0)
        box = self.strong(2, COMPANIES[1])                       # a CAPTCHA box you tick: a check at the form instead
        row = dict(self.store.get_job(box), apply_verdict="assist", apply_reason="the form has a visible CAPTCHA checkbox "
                   "(recaptcha): you tick it and click Submit")
        with mock.patch.object(engine, "fresh_verdict", lambda store, r: None):
            self.assertEqual(engine._send(self.store, row, "auto"), "needs")
        self.assertEqual([(c["job_id"], c["kind"]) for c in engine.inbox(self.store)["checks"]], [(box, "captcha")])
        self.assertEqual((engine.bucket(self.row(box)), self.attempts()), ("waiting", 0))

    def test_an_answered_manual_job_is_never_sent_again_by_itself(self):
        jid = self.strong(1, COMPANIES[0])
        self.store.set_application(jid, "NEEDS_HUMAN", engine.manual_note("missing: Notice period [question]"))
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(self.status_of(jid), "NEEDS_HUMAN")


class CooldownTest(FlowBase):
    def test_only_sent_and_running_applications_cool_a_company(self):
        rows = (("Acme Corp", "NEEDS_HUMAN", "x"), ("Globex", "SUBMITTED", "x"), ("Initech", "FILLED", "x"),
                ("Example Labs", "UNCONFIRMED", "x"), ("Sample Co", "QUEUED", "x"), ("Vandelay Industries", "SKIPPED", "x"),
                ("Firm 7", "NEEDS_HUMAN", runner.GH_CODE_NOTE))         # Greenhouse's code step: its first Submit was pressed
        for i, (company, status, note) in enumerate(rows):
            self.store.set_application(self.strong(i, company), status, note)
        pacer = engine._Pacer(self.store)
        cooling = {c for c, _s, _n in rows if pacer.company_why_not({"company": c}) == "cooldown"}
        self.assertEqual(cooling, {"Globex", "Example Labs", "Sample Co", "Firm 7"})


class RetryOnceTest(FlowBase):
    def test_a_fill_failure_before_submit_is_tried_once_more_then_manual(self):
        self.rec.result = ("NEEDS_HUMAN", "missing: Email [unfilled field]")
        jid = self.strong(1, COMPANIES[0])
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        job = self.store.get_job(jid)
        self.assertEqual(job["app_status"], "ERROR")
        self.assertTrue(job["app_note"].startswith(engine.RETRY_ONCE_PREFIX))
        self.assertEqual(engine.bucket(self.row(jid)), "in_progress")
        self.assertEqual(self.needs_alerts(), [])
        again = self.store.apply_candidates(["greenhouse"], 50, retry_before="9999", max_attempts=engine.APPLY_RETRIES + 1)
        self.assertIn(jid, [r["id"] for r in again])             # the bounded retry takes it
        self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        job = self.store.get_job(jid)
        self.assertEqual(job["app_status"], "NEEDS_HUMAN")
        self.assertTrue(job["app_note"].startswith(engine.MANUAL_PREFIX), job["app_note"])
        self.assertEqual(engine.bucket(self.row(jid)), "manual")
        self.assertEqual(self.needs_alerts(), [])
        self.assertEqual(len(self.rec.calls), 2)

    def test_a_run_you_started_is_not_retried(self):
        self.rec.result = ("NEEDS_HUMAN", "missing: Email [unfilled field]")
        jid = self.strong(1, COMPANIES[0])
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui"))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.store.get_job(jid)["app_note"], "missing: Email [unfilled field]")


class ExpiryTest(FlowBase):
    def test_fourteen_days_of_waiting_end_failed_practice_fills_aside(self):
        notes = (("NEEDS_HUMAN", "missing: Notice period [question]"), ("FILLED", "form filled"),
                 ("ERROR", STALE_QUEUED_NOTE), ("ERROR", engine.RETRY_ONCE_PREFIX + "unfilled: Email"))
        ends = [self.strong(i, "Firm %d" % i) for i in range(len(notes))]
        for jid, (status, note) in zip(ends, notes):
            self.store.set_application(jid, status, note)
        stays = (("FILLED", engine.PRACTICE_NOTE), ("NEEDS_HUMAN", engine.manual_note()), ("NEEDS_HUMAN", OPENED_NOTE),
                 ("NEEDS_HUMAN", runner.GH_CODE_NOTE))
        kept = [self.strong(10 + i, "Firm %d" % (10 + i)) for i in range(len(stays))]
        for jid, (status, note) in zip(kept, stays):
            self.store.set_application(jid, status, note)
        now = engine.clock()
        self.assertEqual(engine.expire_waiting(self.store, now + 14 * DAY - 600), [])
        self.assertEqual(engine.expire_waiting(self.store, now + 14 * DAY + 600), [])     # at most once an hour
        self.assertEqual(sorted(engine.expire_waiting(self.store, now + 14 * DAY + 600, force=True)), sorted(ends))
        for jid, note in zip(ends, (engine.EXPIRED_NOTE,) * 2 + (engine.EXPIRED_STUCK_NOTE,) * 2):    # for you / for jobwatch
            job = self.store.get_job(jid)
            self.assertEqual((job["app_status"], job["app_note"]), ("SKIPPED", note))
            self.assertEqual(engine.bucket(self.row(jid)), "failed")
        self.assertEqual([(self.store.get_job(j)["app_status"], self.store.get_job(j)["app_note"]) for j in kept], list(stays))


class PauseTest(FlowBase):
    def test_pause_holds_waiting_jobs_refuses_the_kick_and_resume_starts_them(self):
        self.store.set_setting("apply_workers", 1)
        engine.set_paused(self.store, True)
        self.assertTrue(engine.paused(self.store))
        jid = self.strong(1, COMPANIES[0])
        out = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertEqual((out["queued"], out["started"], out["reason"]), (0, False, engine.PAUSED_TEXT))
        self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == engine.PAUSED_TEXT))
        self.assertEqual((self.rec.calls, self.status_of(jid)), ([], "QUEUED"))
        engine.set_paused(self.store, False)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_an_automatic_run_waiting_in_the_visible_lane_holds_your_own_run_goes_resume_runs_it(self):
        engine.set_paused(self.store, True)
        self.rec.result = ("FILLED", "form filled")
        auto, mine = self.strong(1, COMPANIES[0]), self.strong(2, COMPANIES[1])
        self.assertTrue(engine.APPLY.submit(self.store, auto, auto_submit=False, origin="auto"))
        self.assertTrue(engine.APPLY.submit(self.store, mine, auto_submit=False, origin="ui"))
        self.assertTrue(wait_for(lambda: [c["job_id"] for c in self.rec.calls] == [mine]))
        self.assertEqual((self.status_of(auto), engine.bucket(self.row(auto))), ("QUEUED", "in_progress"))   # held, no row
        self.assertIn(auto, engine.APPLY.live_ids())
        engine.set_paused(self.store, False)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([c["job_id"] for c in self.rec.calls], [mine, auto])
        self.assertEqual(self.status_of(auto), "FILLED")

    def test_pause_shows_in_the_blockers_holds_the_extension_and_no_stall_is_told(self):
        from jobwatch.web.routes import ext
        engine.set_paused(self.store, True)
        self.assertEqual(engine.queue_blockers(self.store)["code"], "paused")
        self.assertEqual(ext._window_hold(self.store), engine.PAUSED_TEXT)
        self.strong(1, COMPANIES[0])
        engine._stall.update(since=engine.clock() - 10 * engine.STALL_S, told=False)
        with mock.patch.object(self.store, "log_event", wraps=self.store.log_event) as log:
            engine._watch_stall(self.store, engine.load_profile())
        self.assertFalse([c for c in log.call_args_list if engine.STALL_TEXT[:20] in str(c)])
        engine.set_paused(self.store, False)
        self.assertEqual(ext._window_hold(self.store), "")


class OffByDefaultTest(FlowBase):
    def test_signed_in_sites_and_the_awake_follow_up_are_off_until_turned_on(self):
        self.assertFalse(sessionlane.auto_on(self.store))
        self.assertFalse(awake.follow_up_on(self.store))
        fake = SimpleNamespace(on_keys=mock.Mock(return_value=[]))
        with mock.patch.object(engine, "sessions_mod", lambda: fake):
            self.assertEqual(engine._kick_sessions(self.store, engine.load_profile()), 0)
            self.assertEqual(fake.on_keys.call_count, 0)
            with mock.patch.object(sessionlane.sessions, "on_keys", side_effect=AssertionError("searched")):
                self.assertEqual(sessionlane.LANES.schedule_searches(self.store), [])
            sessionlane.set_auto(self.store, True)
            engine._kick_sessions(self.store, engine.load_profile())
            self.assertEqual(fake.on_keys.call_count, 1)
        awake.set_follow_up(self.store, True)
        self.assertTrue(awake.follow_up_on(self.store))


class BucketTest(FlowBase):
    def test_every_status_has_one_bucket(self):
        cases = [({"status": "SUBMITTED"}, "applied"), ({"status": "ERROR", "state": "applied_manually"}, "applied"),
                 ({"status": "UNCONFIRMED"}, "sent_unconfirmed"), ({"status": "QUEUED"}, "in_progress"),
                 ({"status": "FILLED", "note": "form filled"}, "waiting"),
                 ({"status": "FILLED", "note": engine.PRACTICE_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.ANSWERED_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.manual_note()}, "manual"),
                 ({"status": "NEEDS_HUMAN", "note": runner.GH_CODE_NOTE}, "waiting"),
                 ({"status": "NEEDS_HUMAN", "note": "missing: Notice period [question]", "job_id": 7}, "waiting"),
                 ({"status": "NEEDS_HUMAN", "note": "missing: Notice period [question]", "job_id": 8}, "waiting"),
                 ({"status": "NEEDS_HUMAN", "note": "missing: Notice period [question]", "job_id": 9}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": "you recently applied to another opening at Acme Corp"}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": runner.SUBMIT_NOT_CLICKED_NOTE}, "waiting"),
                 ({"status": "ERROR", "note": INTERRUPTED_NOTE, "job_id": 11}, "in_progress"),
                 ({"status": "ERROR", "note": INTERRUPTED_NOTE, "job_id": 12}, "failed"),
                 ({"status": "NO_BROWSER", "note": engine.PLAYWRIGHT_MISSING + ": install it"}, "in_progress"),
                 ({"status": "ERROR", "note": "timeout: the page did not load", "job_id": 11}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.NO_RUNNER_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.NO_RUNNER_PAGE_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.EXT_SILENT_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.EXT_PAUSED_NOTE}, "in_progress"),
                 ({"status": "NEEDS_HUMAN", "note": engine.EXT_ACCESS_NOTE}, "in_progress"),
                 ({"status": "SKIPPED", "note": engine.manual_note("not for Auto: location not stated")}, "manual"),
                 ({"status": "ERROR", "note": STALE_QUEUED_NOTE}, "in_progress"),
                 ({"status": "ERROR", "note": engine.RETRY_ONCE_PREFIX + "x"}, "in_progress"),
                 ({"status": "ERROR", "note": "the page did not load"}, "failed"),
                 ({"status": "SKIPPED", "note": "apply yourself (Workday requires creating an account to apply)"}, "manual"),
                 ({"status": "SKIPPED", "note": engine.EXPIRED_NOTE}, "failed"),
                 ({"status": "NOT_INTERESTED"}, ""), ({"status": "SUBMITTED", "state": "dismissed"}, "")]
        for row, want in cases:
            with self.subTest(row=row):
                self.assertEqual(engine.bucket(row, {7}, pending={9}, retrying={11}), want)
        self.assertEqual(set(b for _r, b in cases) - {""}, set(engine.BUCKETS))

    def test_bucket_counts_add_the_strong_jobs_on_sites_you_apply_to_yourself(self):
        sent, need = self.strong(1, COMPANIES[0]), self.waiting(2, ["Notice period"])
        self.store.set_application(sent, "SUBMITTED", "auto-submitted")
        alert = self.strong(3, COMPANIES[2], source="workday")
        self.store.set_verdict(alert, "alert", "apply yourself (Workday requires creating an account to apply)")
        counts = engine.bucket_counts(self.store)
        self.assertEqual(set(counts), set(engine.BUCKETS))
        self.assertEqual((counts["applied"], counts["waiting"]), (1, 1))
        self.assertEqual(counts["manual"], 1)                   # the Workday job: no row, apply yourself
        self.assertIn(need, {j for g in engine.inbox(self.store)["groups"] for j in g["job_ids"]})


class AutoOkTest(FlowBase):
    """Auto takes only what matching.auto_ok accepts: at queueing (kick_auto_apply) and again when the run starts."""

    def refuse(self, why_by_id):
        self.match.auto_ok = lambda job, profile, now=None: (not why_by_id.get(job["id"]), why_by_id.get(job["id"], "found: Go"))

    def test_the_queueing_pass_takes_only_accepted_jobs_and_says_why_not(self):
        ok, old = self.strong(1, COMPANIES[0]), self.strong(2, COMPANIES[1])
        self.refuse({old: "posted 30 days ago (Auto takes jobs up to 21 days old)"})
        r = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((r["queued"], self.rec.order(), self.status_of(old)), (1, [ok], ""))
        self.refuse({ok: "x", old: "posted 30 days ago (Auto takes jobs up to 21 days old)"})
        self.store.set_application(ok, "SUBMITTED", "auto-submitted")
        r = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertIn("posted 30 days ago", r["reason"])
        review = self.auto_profile(cap=50, mode="review")       # Review mode: you submit, auto_ok does not hold it
        engine.save_profile(review)
        self.assertEqual(engine.kick_auto_apply(self.store, review, wait=None)["queued"], 1)

    def test_at_take_time_a_missing_description_waits_and_any_other_refusal_is_manual(self):
        wait, other = self.strong(1, COMPANIES[0]), self.strong(2, COMPANIES[1])
        self.refuse({wait: engine.AUTO_DESC_WAIT, other: "location not stated"})
        for jid in (wait, other):
            self.assertTrue(self.auto(jid))
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.calls, [])
        w, o = self.store.get_job(wait), self.store.get_job(other)
        self.assertEqual((w["app_status"], w["app_note"]), ("ERROR", STALE_QUEUED_NOTE))     # no attempt, not queued again
        self.assertEqual(engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)["queued"], 0)
        self.assertEqual((o["app_status"], engine.bucket(self.row(other))), ("SKIPPED", "manual"))
        self.assertIn("location not stated", o["app_note"])
        self.refuse({other: "location not stated"})               # the description was read
        self.assertEqual(engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)["queued"], 1)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.status_of(wait), "SUBMITTED")

    def test_the_real_auto_ok_on_a_stored_row(self):
        from jobwatch import matching
        jid = self.strong(1, COMPANIES[0], posted=engine.datetime.now().strftime("%Y-%m-%d"))
        row = dict(self.store.get_job(jid), description="Build Go services on Postgres.")
        profile = engine.load_profile()
        with mock.patch.object(engine, "matching", lambda: matching):
            self.assertEqual(engine.auto_refusal(row, profile), "")                  # no stack words: not held to them
            self.assertEqual(engine.auto_refusal(dict(row, description=""), profile), engine.AUTO_DESC_WAIT)
            self.assertIn("days ago", engine.auto_refusal(dict(row, posted="2026-01-02", posted_ts=""), profile))
            profile.stack_words = ["Rust"]
            self.assertIn("stack words", engine.auto_refusal(row, profile))
            profile.stack_words = ["Go"]
            self.assertEqual(engine.auto_refusal(row, profile), "")

    def test_the_queueing_pass_ends_a_refused_row_manual_and_a_description_wait_reaches_the_backfill(self):
        far, wait = self.strong(1, COMPANIES[0]), self.strong(2, COMPANIES[1])
        for jid in (far, wait):
            self.store.set_application(jid, "ERROR", STALE_QUEUED_NOTE)          # released earlier: back at once
        self.refuse({far: "location not stated", wait: engine.AUTO_DESC_WAIT})
        engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        f = self.store.get_job(far)
        self.assertEqual((f["app_status"], engine.bucket(self.row(far))), ("SKIPPED", "manual"))
        self.assertIn("location not stated", f["app_note"])
        self.assertEqual(self.store.get_job(wait)["app_note"], STALE_QUEUED_NOTE)
        self.assertIn(wait, [r["id"] for r in self.store.fits_without_description(["greenhouse"], 50)])
        self.assertEqual(self.rec.calls, [])

    def test_the_candidate_window_does_not_grow_over_refused_rows_without_end(self):
        ids = [self.strong(i, "Firm %d" % i) for i in range(100)]
        calls = []
        self.match.auto_ok = lambda job, profile, now=None: (calls.append(job["id"]) and False, "location not stated")
        with mock.patch.object(engine, "CANDIDATE_WINDOW", 5), mock.patch.object(engine, "AUTO_REFUSED_MAX", 10):
            r = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertLessEqual(len(calls), 20)
        self.assertEqual({self.status_of(j) for j in ids}, {""})                  # fresh matches stay in Matches


class DoubleApplyTest(FlowBase):
    """The review's double apply: a job the person may apply to by hand is never sent again by jobwatch by itself."""

    def test_a_manual_row_is_never_sent_by_unpark_requeue_released_or_the_queueing_pass(self):
        jid = self.strong(1, COMPANIES[0])
        self.store.set_application(jid, "NEEDS_HUMAN", engine.manual_note("you check and submit there"))
        self.assertEqual(engine.unpark_answered(self.store), [])
        res = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual((res["queued"], res["kept"]), ([], [jid]))
        self.assertNotIn(jid, [r["id"] for r in engine._released(self.store, engine.load_profile(), "auto")])
        engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.rec.calls, self.status_of(jid), engine.bucket(self.row(jid))), ([], "NEEDS_HUMAN", "manual"))

    def test_a_job_you_marked_applied_stays_applied(self):
        jid = self.waiting(1, ["Notice period"])
        self.store.set_job_state(jid, "applied_manually")
        self.store.set_application(jid, "SUBMITTED", "marked as applied by you", via="you")
        self.apply.answers["rules"] = [{"match": "notice period", "answer": "30 days"}]
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(engine.requeue_answered(self.store, [(jid, [])])["queued"], [])
        engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.rec.calls, engine.bucket(self.row(jid))), ([], "applied"))


class MarkAppliedTest(WebBase):
    def test_i_applied_on_a_manual_row_ends_submitted_with_a_record(self):
        engine.save_profile(QueueBase.auto_profile(self, cap=50))
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", engine.manual_note("you check and submit there"))
        self.post("/job/%d/applied" % jid, {"next": "/applications"})
        job = self.store.get_job(jid)
        self.assertEqual((job["app_status"], job["app_note"], job["state"]),
                         ("SUBMITTED", "marked as applied by you", "applied_manually"))
        self.assertTrue(self.store.proofs_for([jid]).get(jid))
        self.assertEqual(engine.bucket({"status": job["app_status"], "note": job["app_note"], "state": job["state"]}), "applied")
        self.assertEqual(engine.requeue_answered(self.store, [(jid, [])])["queued"], [])


class SetupGateTest(FlowBase):
    def gap(self, missing):
        p = mock.patch.object(engine, "setup_gap", lambda store, profile, answers=None: list(missing))
        p.start()
        self.addCleanup(p.stop)

    def test_auto_with_setup_incomplete_queues_nothing_and_a_queued_job_waits(self):
        jid = self.strong(1, COMPANIES[0])
        self.gap(["your resume file"])
        r = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertEqual((r["queued"], r["started"]), (0, False))
        self.assertIn("your resume file", r["reason"])
        self.assertEqual(engine.queue_blockers(self.store)["code"], "setup")
        self.assertTrue(self.auto(jid))                                    # queued before (a CLI, an old profile)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.status_of(jid), self.store.get_job(jid)["app_note"], self.rec.calls),
                         ("ERROR", STALE_QUEUED_NOTE, []))
        review = self.auto_profile(cap=50, mode="review")                  # Review mode: you submit, Setup does not hold it
        engine.save_profile(review)
        self.assertEqual(engine.kick_auto_apply(self.store, review, wait=None)["queued"], 1)

    def test_the_real_gate_reads_setup(self):
        self.assertTrue(REAL_SETUP_GAP(self.store, engine.load_profile()))  # this profile never went through Setup


DESC = "We build Go and Postgres services. 3+ years of experience."


class RealBase(FlowBase):
    """The real scorer and the real matching.auto_ok (a fake one hid the released-rows regression)."""

    def setUp(self):
        super().setUp()
        self.match = matching
        self.profile = Profile(yoe=4, families=["backend"], locations=["Bengaluru"], stack_words=["Go", "Postgres"],
                               max_apply_per_day=50)
        engine.set_auto_mode(self.profile, "auto")
        engine.save_profile(self.profile)

    def real(self, i, desc=DESC, days=2, rows=()):
        j = Job(source="greenhouse", company="Firm %d" % i, token="f%d" % i, id=str(i), title="Backend Engineer",
                location="Bengaluru", posted=(datetime.now(timezone.utc) - timedelta(days=days)).isoformat(), description=desc,
                url="https://example.com/%d" % i, apply_url="https://example.com/%d/apply" % i)
        jid = self.store.upsert_jobs([j], [matching.score(j, self.profile)])[0]
        for status, note in rows:
            self.store.set_application(jid, status, note)
        return jid

    def kick(self):
        r = engine.kick_auto_apply(self.store, engine.load_profile(), wait=None)
        self.assertTrue(engine.APPLY.wait_idle(10))
        return r


class ReleasedRowsTest(RealBase):
    def test_released_rows_go_again_and_one_auto_refuses_is_never_dropped_silently(self):
        sent = [self.real(i, rows=[("QUEUED", ""), ("NEEDS_HUMAN", note)]) for i, note in
                enumerate((engine.NO_RUNNER_NOTE, engine.EXT_SILENT_NOTE, engine.EXT_PAUSED_NOTE), 1)]
        self.assertEqual(engine.auto_refusal(self.store.get_job(sent[0]), self.profile), "")
        old = self.real(5, days=40, rows=[("QUEUED", ""), ("NEEDS_HUMAN", engine.NO_RUNNER_NOTE)])
        bare = self.real(6, desc=None, rows=[("QUEUED", ""), ("NEEDS_HUMAN", engine.EXT_SILENT_NOTE)])
        self.kick()
        self.assertEqual(sorted(self.rec.order()), sorted(sent))
        self.assertEqual({self.status_of(j) for j in sent}, {"SUBMITTED"})
        o = self.store.get_job(old)
        self.assertEqual((o["app_status"], engine.bucket(self.row(old))), ("SKIPPED", "manual"))
        self.assertIn("days ago", o["app_note"])
        b = self.store.get_job(bare)                                              # waits for its description, visibly
        self.assertEqual((b["app_status"], b["app_note"]), ("ERROR", STALE_QUEUED_NOTE))
        self.assertIn(bare, [r["id"] for r in self.store.fits_without_description(["greenhouse"], 50)])


class TerminalRowsTest(RealBase):
    def test_every_retry_row_is_in_progress_while_a_retry_remains_and_ends_within_14_days(self):
        once = self.real(1, rows=[("QUEUED", ""), ("ERROR", "timeout: the page did not load")])
        spent = self.real(2, rows=[("QUEUED", ""), ("ERROR", INTERRUPTED_NOTE)] * 3)
        old = self.real(3, days=25, rows=[("QUEUED", ""), ("ERROR", INTERRUPTED_NOTE)])        # Auto never picks it again
        self.assertEqual([engine.bucket(self.row(j), retrying=engine.retrying_ids(self.store)) for j in (once, spent, old)],
                         ["in_progress", "failed", "in_progress"])
        with mock.patch.object(engine, "clock", lambda: datetime.now().timestamp() + engine.RETRY_BACKOFF_S + 60):
            self.kick()
        self.assertEqual((self.status_of(once), self.rec.order()), ("SUBMITTED", [once]))
        self.assertEqual(self.status_of(old), "ERROR")
        self.assertEqual(engine.expire_waiting(self.store, engine.clock() + 15 * DAY, force=True), [old])
        self.assertEqual(self.store.get_job(old)["app_note"], engine.EXPIRED_STUCK_NOTE)
        self.assertEqual(engine.bucket(self.row(spent)), "failed")


class WaitingIsListedTest(RealBase):
    def test_every_waiting_row_is_a_question_a_check_or_a_form_to_finish(self):
        q = self.real(1, rows=[("QUEUED", ""), ("NEEDS_HUMAN", "missing: Notice period [question]")])
        code = self.real(2, rows=[("QUEUED", ""), ("NEEDS_HUMAN", runner.GH_CODE_NOTE)])
        filled = self.real(3, rows=[("QUEUED", ""), ("FILLED", "filled, not submitted")])
        stuck = self.real(4, rows=[("QUEUED", ""), ("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE)])
        cool = self.real(5, rows=[("QUEUED", ""), ("NEEDS_HUMAN", "you recently applied to another opening at Firm 5")])
        box = engine.inbox(self.store)
        self.assertEqual(sorted(r["job_id"] for r in box["ready"]), sorted([filled, stuck]))
        listed = {j for g in box["groups"] for j in g["job_ids"]} | {c["job_id"] for c in box["checks"]} | \
            {r["job_id"] for r in box["ready"]}
        waiting = {int(r["job_id"]) for r in engine.queue_sets(self.store).rows if engine.bucket(r) == "waiting"}
        self.assertEqual(waiting, listed)
        self.assertEqual(waiting, {q, code, filled, stuck})
        self.assertEqual([engine.waiting_kind(self.row(j)) for j in (q, code, filled, stuck, cool)],
                         ["question", "check", "ready", "ready", ""])
        self.assertEqual(engine.bucket(self.row(cool)), "in_progress")              # waits for the company cooldown
        self.assertEqual(engine.bucket_counts(self.store)["waiting"], 4)


class AnsweredJobsTest(RealBase):
    def test_an_answered_job_waiting_for_room_goes_as_answered(self):
        jid = self.real(1, desc="We build services in Java.", rows=[("QUEUED", ""), ("NEEDS_HUMAN", engine.ANSWERED_NOTE)])
        self.assertTrue(engine.auto_refusal(self.store.get_job(jid), self.profile))  # Auto alone would not take it
        self.kick()
        self.assertEqual((self.status_of(jid), self.rec.order()), ("SUBMITTED", [jid]))

    def test_a_setup_gap_holds_an_answered_job_answered_and_it_goes_once_setup_is_complete(self):
        jid = self.real(1, rows=[("QUEUED", ""), ("NEEDS_HUMAN", engine.ANSWERED_NOTE)])
        notify.clear_feed()
        with mock.patch.object(engine, "setup_gap", lambda store, profile, answers=None: ["your resume file"]):
            self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=True, origin="answered", priority=True))
            self.assertTrue(engine.APPLY.wait_idle(10))
            job = self.store.get_job(jid)
            self.assertEqual((job["app_status"], job["app_note"], self.rec.calls), ("NEEDS_HUMAN", engine.ANSWERED_NOTE, []))
            self.assertEqual(self.needs_alerts(), [])
            self.assertEqual(self.kick()["queued"], 0)
        self.kick()
        self.assertEqual(self.status_of(jid), "SUBMITTED")
