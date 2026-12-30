"""The apply queue model: best fit first, two bounded lanes, refill when a slot frees, restart recovery, the daily cap that pauses
instead of dropping, the one definition of "needs you / queued / stalled" every page reads, and the status line that says why the
queue is not moving. Fake apply API, fictional companies, nothing is ever submitted anywhere."""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.models import AUTO_MIN_SCORE_DEFAULT, AUTO_MIN_SCORE_LIMITS, Company, Fit, Profile
from jobwatch.queuesets import queue_sets

from tests.web.helpers import Base, WebBase, mk_job
from tests.web.test_applyqueue import COMPANIES, VENDORS, QueueBase, ago, ready_answers, wait_for


def seed_job(store, match, i, company, score=90, title="Backend Engineer", source="greenhouse", posted="2026-12-10"):
    j = mk_job(i, title, source=source, token=company.lower().replace(" ", ""), company=company)
    j.posted = posted
    f = match.score(j, Profile())
    f.score = score
    return store.upsert_jobs([j], [f])[0]


def human(store, jid, note="2 question(s)"):
    store.set_application(jid, "NEEDS_HUMAN", note)


ASKED = "missing: Notice period [question]"     # a question of the inbox: the job waits for you (not Manual)


class SeedMixin:
    def seed(self, i, company=None, **kw):
        return seed_job(self.store, self.match, i, company or f"Company {i}", **kw)


class OrderTests(QueueBase):
    def test_two_lane_scenario_auto_in_score_order_and_alert_only_never_queued(self):
        self.store.set_setting("apply_workers", 1)
        auto = {s: self.seed_one(i, f"Auto {s}", s) for i, s in enumerate((84, 98, 88), 1)}
        alerts = {s: self.seed_one(i + 10, f"Alert {s}", s) for i, s in enumerate((95, 97), 1)}
        for jid in alerts.values():
            self.store.set_verdict(jid, "alert", "apply on the company site")
        p = self.auto_profile()
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        self.assertEqual(r["queued"], 3)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order(), [auto[98], auto[88], auto[84]])
        for jid in alerts.values():
            self.assertEqual(self.status_of(jid), "")
        self.assertEqual([j["id"] for j in self.store.alert_jobs()], [alerts[97], alerts[95]])
        self.assertEqual(self.store.count_alert_only(), 2)

    def seed_one(self, i, company, score):
        return self.strong(i, company, score=score)

    def test_new_98_jumps_waiting_87s(self):
        self.store.set_setting("apply_workers", 1)
        blocker = self.strong(1, "Acme Corp", score=80)
        self.rec.hook = lambda job: (self.gate.wait(5) if job["id"] == blocker else None) and None
        self.auto(blocker)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        waiting = [self.strong(i + 2, co, score=87, posted=ago(i)) for i, co in enumerate(COMPANIES[1:4])]
        for j in waiting:
            self.auto(j)
        top = self.strong(9, "Vandelay Industries", score=98, posted=ago(30))
        self.auto(top)
        self.gate.set()
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.rec.order()[:2], [blocker, top])
        self.assertEqual(self.rec.order()[2:], waiting)

    def test_min_score_excludes_below_threshold_on_the_kick_path(self):
        self.store.set_setting("apply_workers", 1)
        ids = {s: self.strong(i, f"Min {s}", score=s) for i, s in enumerate((95, 82, 79, 71), 1)}
        p = self.auto_profile(scope="strong")
        p.auto_min_score = 80
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual(r["queued"], 2)
        self.assertEqual(self.rec.order(), [ids[95], ids[82]])
        self.assertEqual((self.status_of(ids[79]), self.status_of(ids[71])), ("", ""))

    def test_min_score_default_is_70_and_keeps_every_strong_job(self):
        self.assertEqual((Profile().auto_min_score, AUTO_MIN_SCORE_DEFAULT, AUTO_MIN_SCORE_LIMITS), (70, 70, (40, 100)))
        ids = [self.strong(i, f"Min {i}", score=s) for i, s in enumerate((100, 70), 1)]
        p = self.auto_profile()
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 2)
        engine.APPLY.wait_idle(10)
        self.assertEqual(sorted(self.rec.order()), sorted(ids))

    def test_cooldown_goes_to_best_role_per_company(self):
        low = self.strong(1, "Acme Corp", score=75, title="Backend Developer", posted=ago(0))
        best = self.strong(2, "Acme Corp", score=96, posted=ago(9))
        mid = self.strong(3, "Acme Corp", score=85, title="Backend Engineer II", posted=ago(1))
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual(r["queued"], 1)
        self.assertEqual(self.rec.order(), [best])
        self.assertEqual((self.status_of(low), self.status_of(mid)), ("", ""))


class TriggerMinScoreTests(QueueBase):
    def test_min_score_applies_to_jobs_found_by_a_watch_cycle(self):
        scores = {"Role 95": 95, "Role 79": 79, "Role 82": 82}
        self.match.score = lambda job, profile: Fit("strong", scores[job.title], level="mid")
        for i, name in enumerate(("Alpha", "Beta", "Gamma")):
            self.store.add_company(Company(name, "greenhouse", name.lower()))
            self.src.boards[("greenhouse", name.lower())] = []
        engine.run_watch_cycle(self.store, Profile())
        for (token, title), n in zip((("alpha", "Role 95"), ("beta", "Role 79"), ("gamma", "Role 82")), range(3)):
            self.src.boards[("greenhouse", token)] = [mk_job(n, title, token=token, company=token.title())]
        p = self.auto_profile(scope="strong")
        p.auto_min_score = 80
        res = engine.run_watch_cycle(self.store, p)
        engine.APPLY.wait_idle(10)
        self.assertEqual(res.queued_apply, 2)
        self.assertEqual(sorted(c["title"] for c in self.rec.calls), ["Role 82", "Role 95"])


class CapacityTests(QueueBase):
    def seed_many(self, n, **kw):
        return [self.strong(i, f"Firm {i}", source=VENDORS[i % 2], score=70 + i % 30, **kw) for i in range(n)]

    def test_auto_lane_holds_50(self):
        self.store.set_setting("apply_workers", 2)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        ids = self.seed_many(80)
        p = self.auto_profile(cap=200)
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        self.assertEqual(r["queued"], engine.AUTO_QUEUE_CAP)
        self.assertEqual(engine.AUTO_QUEUE_CAP, 50)
        self.assertEqual(engine.APPLY.lane_load(applyqueue.UNATTENDED), 50)
        sets = queue_sets(self.store)
        self.assertEqual(len(sets.queued_ids), 50)
        again = engine.kick_auto_apply(self.store, p, wait=None)
        self.assertEqual(again["queued"], 0)
        self.assertIn("50 of 50", again["reason"])
        waiting = [j for j in ids if self.status_of(j) == ""]
        self.assertEqual(len(waiting), 30)
        top50 = sorted(ids, key=lambda j: -self.store.get_job(j)["score"])[:50]
        self.assertTrue(all(self.status_of(j) == "QUEUED" for j in top50 if self.store.get_job(j)["score"] > 90))
        self.gate.set()
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in ids), 40))
        self.assertEqual(len(self.rec.order()), 80)

    def test_refill_on_slot_free(self):
        self.store.set_setting("apply_workers", 1)
        with mock.patch.object(engine, "AUTO_QUEUE_CAP", 3), mock.patch.object(applyqueue, "AUTO_QUEUE_CAP", 3):
            ids = [self.strong(i, f"Firm {i}", score=95 - i) for i in range(6)]
            a, b, c, d, e, f = ids
            self.rec.hook = lambda job: (self.gate.wait(10) if job["id"] == b else None) and None
            p = self.auto_profile(cap=50)
            engine.save_profile(p)
            self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 3)
            self.assertTrue(wait_for(lambda: self.status_of(a) == "SUBMITTED"))
            self.assertTrue(wait_for(lambda: self.status_of(d) == "QUEUED"), "a freed slot pulls the next best job in")
            self.assertEqual(self.status_of(e), "")
            self.gate.set()
            self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in ids), 15))
            self.assertEqual(self.rec.order(), ids)

    def test_refill_after_dismiss_frees_needs_room(self):
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 2):
            n1, n2 = (self.strong(i, f"Held {i}") for i in (1, 2))
            human(self.store, n1, ASKED)
            human(self.store, n2, ASKED)
            waiting = self.strong(3, "Waiting Co")
            self.store.set_verdict(waiting, "assist", "the form has an essay question")
            p = self.auto_profile()
            engine.save_profile(p)
            r = engine.kick_auto_apply(self.store, p, wait=None)
            self.assertEqual(r["queued"], 0)
            self.assertIn("Needs you is full (2 of 2)", r["reason"])
            self.assertEqual(self.status_of(waiting), "")
            self.store.set_job_state(n1, "dismissed")
            engine.APPLY.request_refill(self.store)
            self.assertTrue(wait_for(lambda: self.status_of(waiting) == "NEEDS_HUMAN"))

    def test_needs_lane_capped_at_50(self):
        self.assertEqual(engine.NEEDS_QUEUE_CAP, 50)
        for i in range(50):
            human(self.store, self.strong(i, f"Held {i}"), ASKED)
        extra = self.strong(99, "Extra Co")
        self.store.set_verdict(extra, "assist", "the form has an essay question")
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("Needs you is full (50 of 50)", r["reason"])
        self.assertEqual(self.status_of(extra), "")
        self.assertEqual(self.rec.calls, [])

    def test_a_full_needs_lane_does_not_hold_back_jobs_that_need_nobody(self):
        for i in range(50):
            human(self.store, self.strong(i, f"Held {i}"), ASKED)
        ready = self.strong(98, "Ready Co")
        held = self.strong(99, "Essay Co", score=85)
        self.store.set_verdict(held, "assist", "the form has an essay question")
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 1)
        self.assertTrue(wait_for(lambda: self.status_of(ready) == "SUBMITTED"))
        self.assertEqual(self.status_of(held), "")

    def test_review_mode_is_held_back_by_a_full_needs_lane(self):
        for i in range(50):
            human(self.store, self.strong(i, f"Held {i}"), ASKED)
        extra = self.strong(99, "Extra Co")
        r = engine.kick_auto_apply(self.store, self.auto_profile(mode="review"), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("Needs you is full (50 of 50)", r["reason"])
        self.assertEqual(self.status_of(extra), "")

    def test_a_job_waiting_in_the_extension_queue_is_never_also_started_on_the_server(self):
        from jobwatch.ext import queue as ext_queue
        jid = self.strong(1, "Acme Corp")
        ext_queue.add(self.store, jid)
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(self.status_of(jid), "")

    def test_failed_jobs_waiting_for_their_retry_are_explained(self):
        jid = self.strong(1, "Acme Corp")
        self.store.set_application(jid, "ERROR", "the page crashed")
        r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(r["queued"], 0)
        self.assertIn("will be tried again within", r["reason"])
        self.assertNotIn("No new strong matches", r["reason"])

    def test_assist_verdicts_are_manual_and_take_no_needs_room(self):
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 3):
            ids = [self.strong(i, f"Form {i}", score=95 - i) for i in range(6)]
            for jid in ids:
                self.store.set_verdict(jid, "assist", "the form has an essay question")
            r = engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
            self.assertEqual(r["queued"], 0)
            self.assertIn("6 job(s) are Manual", r["reason"])
            self.assertEqual([self.status_of(j) for j in ids], ["NEEDS_HUMAN"] * 6)        # MVP flow: Manual from the start
            self.assertTrue(all(self.store.get_job(j)["app_note"].startswith(engine.MANUAL_PREFIX) for j in ids))
            self.assertEqual(self.rec.calls, [])                                            # no browser, no attempt
            self.assertEqual(engine._needs_count(self.store), 0)

    def test_lanes_counted_separately(self):
        self.store.set_setting("apply_workers", 2)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        autos = [self.strong(i, f"Auto {i}", source=VENDORS[i]) for i in range(3)]
        for j in autos:
            self.auto(j)
        mine = self.strong(10, "Mine Co")
        engine.APPLY.submit(self.store, mine, origin="ui")
        self.assertTrue(wait_for(lambda: self.rec.active == 3))
        sets = queue_sets(self.store)
        self.assertEqual((sets.auto_running, sets.auto_waiting, sets.assist_running, sets.assist_waiting), (2, 1, 1, 0))
        q = engine.queue_status(self.store)
        self.assertEqual((q["auto"]["queued"] + q["auto"]["running"], q["caps"]["auto"], q["caps"]["needs"]), (3, 50, 50))
        self.assertEqual(engine.APPLY.lane_load(applyqueue.UNATTENDED), 3)
        self.gate.set()

    def test_vendor_limit_is_five_and_lookahead_lets_others_pass(self):
        self.store.set_setting("apply_workers", 7)
        self.rec.hook = lambda job: (self.gate.wait(10) if job["title"].endswith("Hold") else None) and None
        self.assertEqual((applyqueue.VENDOR_LIMIT, applyqueue.LOOKAHEAD), (5, 30))
        held =[self.strong(i, f"Same {i}", source="greenhouse", title="Backend Engineer Hold", score=99 - i) for i in range(7)]
        other = [self.strong(10 + i, f"Other {i}", source="ashby", score=60 + i) for i in range(2)]
        for j in held + other:
            self.auto(j)
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in other)))
        running ={c["job_id"] for c in self.rec.calls} & set(held)
        self.assertEqual(running, set(held[:5]))
        self.assertEqual([self.status_of(j) for j in held[5:]], ["QUEUED", "QUEUED"])
        self.gate.set()
        self.assertTrue(wait_for(lambda: all(self.status_of(j) == "SUBMITTED" for j in held)))


class DailyCapTests(QueueBase):
    def test_daily_cap_pauses_queue_not_drops(self):
        self.store.set_setting("apply_workers", 1)
        p = self.auto_profile(cap=2)
        engine.save_profile(p)
        ids = [self.strong(i, f"Firm {i}", score=95 - i) for i in range(5)]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.store.applications_today() == 2))
        capped = engine.CAP_TEXT.format(done=2, cap=2)
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == capped))
        self.assertEqual(self.rec.order(), ids[:2])
        self.assertEqual([self.status_of(j) for j in ids[2:]], ["QUEUED"] * 3)
        self.assertEqual(len(queue_sets(self.store).queued_ids), 3)
        self.assertEqual(applyqueue.CAP_REASON, "daily cap reached, resumes at midnight")
        yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE status='SUBMITTED'", (yesterday,))
        self.assertTrue(wait_for(lambda: self.rec.order() == ids[:4]))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == capped))

    def test_running_jobs_count_toward_the_cap(self):
        self.store.set_setting("apply_workers", 3)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        p = self.auto_profile(cap=2)
        engine.save_profile(p)
        ids = [self.strong(i, f"Firm {i}", source=VENDORS[i]) for i in range(4)]
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.rec.active == 2))
        time.sleep(0.3)
        self.assertEqual(self.rec.active, 2)
        self.assertEqual(len(self.rec.calls), 2)
        self.gate.set()


class RecoveryTests(QueueBase):
    def orphan(self, i, company, score=90):
        jid = self.strong(i, company, score=score)
        self.store.set_application(jid, "QUEUED", "waiting to start")
        return jid

    def test_orphan_queued_released_at_startup(self):
        a = self.orphan(1, "Acme Corp")
        b = self.orphan(2, "Globex")
        self.assertEqual(sorted(queue_sets(self.store).stalled_ids), sorted([a, b]))
        released = engine.recover_interrupted(self.store)
        self.assertEqual(sorted(released), sorted([a, b]))
        row = self.store.get_job(a)
        self.assertEqual((row["app_status"], row["app_note"]), ("ERROR", "not started: jobwatch was closed or restarted"))
        self.assertEqual(queue_sets(self.store).stalled_ids, ())
        self.assertEqual(engine.recover_interrupted(self.store), [])

    def test_released_orphan_no_longer_blocks_its_company_and_is_applied_to_at_once(self):
        a = self.orphan(1, "Acme Corp")
        engine.recover_interrupted(self.store)
        self.assertEqual(self.status_of(a), "ERROR")
        p = self.auto_profile()
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 1)
        engine.APPLY.wait_idle(10)
        self.assertEqual(self.status_of(a), "SUBMITTED")

    def test_fresh_queued_not_released(self):
        self.store.set_setting("apply_workers", 1)
        self.rec.hook = lambda job: (self.gate.wait(10), None)[1]
        running, waiting = self.strong(1, "Acme Corp"), self.strong(2, "Globex")
        self.auto(running)
        self.auto(waiting)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.assertEqual(engine.recover_interrupted(self.store), [])
        self.assertEqual((self.status_of(running), self.status_of(waiting)), ("QUEUED", "QUEUED"))
        self.assertEqual(queue_sets(self.store).stalled_ids, ())
        self.gate.set()

    def test_recent_orphan_waits_out_the_grace_period_while_running(self):
        a = self.orphan(1, "Acme Corp")
        self.assertEqual(engine.recover_interrupted(self.store, engine.ORPHAN_GRACE_S), [])
        self.assertEqual(self.status_of(a), "QUEUED")
        old = (datetime.now() - timedelta(seconds=engine.ORPHAN_GRACE_S + 60)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE job_id=?", (old, a))
        self.assertEqual(engine.recover_interrupted(self.store, engine.ORPHAN_GRACE_S), [a])

    def test_kick_releases_old_orphans_first(self):
        a = self.orphan(1, "Acme Corp")
        old = (datetime.now() - timedelta(seconds=engine.ORPHAN_GRACE_S + 60)).isoformat(timespec="seconds")
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE job_id=?", (old, a))
        engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        engine.APPLY.wait_idle(10)
        history = [(r["status"], r["note"]) for r in self.store._conn.execute(
            "SELECT status, note FROM applications WHERE job_id=? ORDER BY id", (a,)).fetchall()]
        self.assertIn(("ERROR", "not started: jobwatch was closed or restarted"), history)
        self.assertEqual(self.status_of(a), "SUBMITTED")

    def test_once_runs_skip_recovery(self):
        a = self.orphan(1, "Acme Corp")
        with mock.patch.object(engine, "RECOVER_ORPHANS", False):
            engine.kick_auto_apply(self.store, self.auto_profile(), wait=None)
        self.assertEqual(self.status_of(a), "QUEUED")

    def test_extension_queue_entries_are_not_touched(self):
        from jobwatch.ext import queue as ext_queue
        a = self.orphan(1, "Acme Corp")
        before = ext_queue.list(self.store)
        engine.recover_interrupted(self.store)
        self.assertEqual(ext_queue.list(self.store), before)


class StatusReasonTests(QueueBase):
    def setUp(self):
        super().setUp()
        self.patches = [mock.patch.object(engine, "browser_missing", return_value=False)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def blockers(self, profile=None):
        return engine.queue_blockers(self.store, profile or self.auto_profile(cap=3))

    def test_status_reasons(self):
        self.assertEqual(self.blockers(Profile())["code"], "off")
        self.apply.answers = ready_answers(self.tmp, phone="")
        b = self.blockers()
        self.assertEqual(b["code"], "checklist")
        self.assertIn("phone", b["text"].lower())
        self.apply.answers = ready_answers(self.tmp)
        self.assertIsNone(self.blockers())
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(self.blockers()["code"], "no_browser")
        for i in range(3):
            jid = self.strong(i, f"Done {i}")
            self.store.set_application(jid, "SUBMITTED", "ok")
        b = self.blockers()
        self.assertEqual(b["code"], "daily_cap")
        self.assertIn("3 of 3", b["text"])
        self.assertTrue(re.match(r"\d{4}-\d\d-\d\dT00:00:00$", b["resume_at"]), b["resume_at"])
        self.assertEqual(self.blockers(self.auto_profile(cap=9)), None)
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 1):
            human(self.store, self.strong(20, "Held Co"), "missing: a CAPTCHA / human verification page is showing (only a "
                  "person may solve it) [captcha]")         # a check at the form: it waits for you (not Manual)
            self.assertEqual(self.blockers(self.auto_profile(cap=9, mode="review"))["code"], "needs_full")
            self.assertIsNone(self.blockers(self.auto_profile(cap=9)))
        self.store.set_setting(engine.LAST_KICK_KEY, {"reason": "No new strong matches that can be applied to automatically yet."})
        self.assertEqual(self.blockers(self.auto_profile(cap=9))["code"], "last_kick")

    def test_priority_off_beats_everything_and_pacing_shows_the_resume_time(self):
        soon = time.time() + 120
        status = {"workers": [{"lane": "unattended", "resume_at": soon, "job_id": 1}], "queued": 0, "running": 1,
                  "lanes": {"unattended": {"running": 1, "queued": 0}, "assist": {"running": 0, "queued": 0}}}
        with mock.patch.object(engine.APPLY, "status", return_value=status):
            b = self.blockers(self.auto_profile(cap=9))
        self.assertEqual(b["code"], "pacing")
        self.assertEqual(b["resume_at"], datetime.fromtimestamp(soon).isoformat(timespec="seconds"))
        with mock.patch.object(engine, "browser_missing", return_value=True):
            self.assertEqual(self.blockers(Profile())["code"], "off")

    def test_waiting_for_the_extension(self):
        from jobwatch.ext import pairing, queue as ext_queue
        with mock.patch.object(ext_queue, "list", return_value=[{"job_id": 1}]), \
                mock.patch.object(pairing, "status", return_value={"paired": True}):
            b = self.blockers(self.auto_profile(cap=9))
        self.assertEqual(b["code"], "extension")
        self.assertIn("1 job", b["text"])

    def test_kick_remembers_what_it_said(self):
        self.strong(1, "Acme Corp")
        p = self.auto_profile(cap=0)
        engine.kick_auto_apply(self.store, p, wait=None)
        last = self.store.get_setting(engine.LAST_KICK_KEY)
        self.assertIn("Daily limit", last["reason"])


def chip_count(body, status):
    m = re.search(r'href="/applications\?status=%s" class="chip chip--link"[^>]*><span>[^<]*</span><span class="chip__count">(\d+)<'
                  % status, body)
    return int(m.group(1)) if m else None


def table_rows(body):
    tbody = body.split("<tbody>", 1)[1].split("</tbody>", 1)[0] if "<tbody>" in body else ""
    return tbody.count("<tr")


def waiting_chip(body):
    m = re.search(r'bucket=waiting" class="chip chip--link"[^>]*><span>Waiting for you</span>'
                  r'<span class="chip__count">(\d+)<', body)
    return int(m.group(1)) if m else None


def badge(body):
    m = re.search(r"<span class=\"count\" data-needs-count(?: hidden)?>(\d+)</span>", body)
    return int(m.group(1)) if m else 0


class SurfaceBase(SeedMixin, WebBase):
    def mixed(self):
        """Three jobs that need you (scores 80, 95, 90), one dismissed and one hand-applied job that still carry a NEEDS_HUMAN row,
        one stalled QUEUED row, one filled, one submitted."""
        self.ids = {}
        for n, score in ((1, 80), (2, 95), (3, 90)):
            self.ids[score] = self.seed(n, score=score, title=f"Role {score}")
            human(self.store, self.ids[score])
        self.dismissed = self.seed(4, score=99, title="Role dismissed")
        human(self.store, self.dismissed)
        self.store.set_job_state(self.dismissed, "dismissed")
        self.manual = self.seed(5, score=98, title="Role manual")
        human(self.store, self.manual)
        self.store.set_job_state(self.manual, "applied_manually")
        self.stalled = self.seed(6, score=85, title="Role stalled")
        self.store.set_application(self.stalled, "QUEUED", "waiting to start")
        self.filled = self.seed(7, score=75, title="Role filled")
        self.store.set_application(self.filled, "FILLED", "form filled")
        self.submitted = self.seed(8, score=77, title="Role submitted")
        self.store.set_application(self.submitted, "SUBMITTED", "done")


class OneNeedsYouSetTests(SurfaceBase):
    def test_dismissed_needs_human_is_excluded_from_every_count(self):
        self.assertIn("Nothing needs you.", self.get("/needs-you")[2])
        self.store.set_application(self.seed(9, title="Backend Developer"), "SUBMITTED", "done")
        jid = self.seed(1, title="Backend Engineer")
        human(self.store, jid, "a CAPTCHA page")          # waits for you at the form: Waiting for you, so the badge counts it
        self.assertEqual(badge(self.get("/jobs")[2]), 1)
        self.assertEqual(chip_count(self.get("/applications?status=")[2], "NEEDS_HUMAN"), 1)
        self.store.set_job_state(jid, "dismissed")
        body = self.get("/needs-you")[2]
        self.assertIn("Nothing needs you.", body)
        self.assertEqual(badge(self.get("/jobs")[2]), 0)
        apps = self.get("/applications?status=")[2]
        self.assertEqual(chip_count(apps, "NEEDS_HUMAN"), 0)
        self.assertEqual(self.get("/api/status")[2].count('"needs_you": 0') + self.get("/api/status")[2].count('"needs_you":0'), 1)
        self.assertEqual(table_rows(self.get("/applications?status=NEEDS_HUMAN")[2]), 0)
        self.assertEqual(engine.apply_stats(self.store)["needs_you"], 0)
        self.assertEqual(engine.queue_status(self.store)["needs"]["count"], 0)
        self.assertIn('<strong class="fig">0</strong> of 50', self.get("/")[2])

    def test_one_needs_you_set_across_surfaces(self):
        self.mixed()
        want = [self.ids[95], self.ids[90], self.ids[80]]
        sets = queue_sets(self.store)
        self.assertEqual(list(sets.needs_you_ids), want)
        self.assertEqual(badge(self.get("/jobs")[2]), waiting_chip(self.get("/applications")[2]),
                         "the badge is the Waiting for you chip")
        status = self.get("/api/status")[2]
        self.assertRegex(status, r'"needs_you":\s*3')
        needs = self.get("/needs-you")[2]
        self.assertEqual([int(i) for i in re.findall(r'id="need-(\d+)"', needs)], want)
        self.assertIn('<strong class="fig fig--signal">3</strong> of 50', needs)
        self.assertEqual(chip_count(self.get("/applications?status=")[2], "NEEDS_HUMAN"), 3)
        self.assertEqual(table_rows(self.get("/applications?status=NEEDS_HUMAN")[2]), 3)
        self.assertIn('<strong class="fig fig--signal">3</strong> of 50', self.get("/")[2])
        self.assertEqual(engine.apply_stats(self.store)["needs_you"], 3)
        q = engine.queue_status(self.store)
        self.assertEqual((q["needs"]["count"], q["needs"]["next_job_id"]), (3, self.ids[95]))
        for hidden in (self.dismissed, self.manual):
            self.assertNotIn('id="need-%d"' % hidden, needs)

    def test_chip_equals_list_length_for_every_status(self):
        self.mixed()
        apps = self.get("/applications?status=")[2]
        sets = queue_sets(self.store)
        self.assertEqual(sets.total, 6)
        seen = 0
        for status, n in sets.chips.items():
            body = self.get("/applications?status=%s" % status)[2]
            self.assertEqual(chip_count(apps, status), n, status)
            self.assertEqual(table_rows(body), n, status)
            seen += n
        self.assertEqual(seen, sets.total)
        self.assertEqual(chip_count(apps, "NEEDS_HUMAN"), 3)
        self.assertEqual(chip_count(apps, "STALLED"), 1)
        self.assertEqual(table_rows(apps), 6)
        self.assertEqual(re.search(r'aria-current="true"><span>All</span><span class="chip__count">(\d+)<', apps).group(1), "6")

    def test_stalled_rows_are_not_queued(self):
        self.mixed()
        apps = self.get("/applications?status=")[2]
        self.assertEqual((chip_count(apps, "QUEUED"), chip_count(apps, "STALLED")), (0, 1))
        self.assertEqual(table_rows(self.get("/applications?status=QUEUED")[2]), 0)
        stalled = self.get("/applications?status=STALLED")[2]
        self.assertEqual(table_rows(stalled), 1)
        self.assertIn("Role stalled", stalled)
        self.assertIn("Stalled</span>", stalled)
        self.assertIn("Nothing is working on this", stalled)
        sets = queue_sets(self.store)
        self.assertEqual((sets.queued_ids, sets.stalled_ids), ((), (self.stalled,)))
        self.assertEqual(engine.queue_status(self.store)["auto"]["queued"], 0)
        self.assertIn('<strong class="fig">0</strong> of 50', self.get("/")[2])
        self.assertIn("/applications?status=STALLED", self.get("/needs-you")[2])

    def test_live_jobs_are_queued_not_stalled(self):
        jid = self.seed(1)
        self.store.set_application(jid, "QUEUED", "waiting to start")
        sets = queue_sets(self.store, live=[jid])
        self.assertEqual((sets.queued_ids, sets.stalled_ids), ((jid,), ()))
        self.assertEqual(sets.in_pipeline, 1)
        self.assertEqual(queue_sets(self.store, live=[]).in_pipeline, 0)

    def test_funnel_queued_counts_the_pipeline_not_stalled_rows(self):
        self.mixed()
        sets = queue_sets(self.store)
        self.assertEqual(sets.in_pipeline, 3 + 1 + 1)
        self.assertEqual(sets.filled_ids, (self.filled,))
        self.assertEqual(sets.done["SUBMITTED"], 1)


class NeedsPageTests(SurfaceBase):
    def test_pagination_ten_per_page_and_plans_only_for_visible_rows(self):
        ids = [self.seed(i, score=60 + i, title=f"Role {i}") for i in range(1, 24)]
        for j in ids:
            human(self.store, j)
        best_first = list(reversed(ids))
        pages = {}
        for page, expect in ((1, 10), (2, 10), (3, 3)):
            self.apply.plan_calls = 0
            body = self.get("/needs-you?page=%d" % page)[2]
            pages[page] = [int(i) for i in re.findall(r'id="need-(\d+)"', body)]
            self.assertEqual(len(pages[page]), expect)
            self.assertEqual(self.apply.plan_calls, expect)
            self.assertIn("page %d of 3" % page, body)
        self.assertEqual(pages[1] + pages[2] + pages[3], best_first)
        self.assertEqual([int(i) for i in re.findall(r'id="need-(\d+)"', self.get("/needs-you?page=99")[2])], pages[3])
        self.assertEqual([int(i) for i in re.findall(r'id="need-(\d+)"', self.get("/needs-you?page=abc")[2])], pages[1])
        self.assertRegex(self.get("/needs-you")[2], r">23</strong> applications are waiting for you")
        self.assertIn('href="/needs-you?page=2"', self.get("/needs-you")[2])

    def test_pagination_keeps_the_category_filter(self):
        question = [self.seed(i, score=60 + i) for i in range(1, 13)]
        captcha = [self.seed(i, score=60 + i) for i in range(20, 23)]
        for j in question:
            human(self.store, j, "missing: Notice period? [unknown question]")
        for j in captcha:
            human(self.store, j, "the form has a CAPTCHA")
        body = self.get("/needs-you?category=question")[2]
        self.assertEqual(len(re.findall(r'id="need-(\d+)"', body)), 10)
        self.assertIn('href="/needs-you?category=question&amp;page=2"', body)
        self.assertEqual(len(re.findall(r'id="need-(\d+)"', self.get("/needs-you?category=question&page=2")[2])), 2)
        self.assertEqual(len(re.findall(r'id="need-(\d+)"', self.get("/needs-you?category=captcha")[2])), 3)
        self.assertEqual(len(re.findall(r'id="need-(\d+)"', self.get("/needs-you?category=nonsense")[2])), 10)

    def test_apply_yourself_section_lists_alert_only_best_first(self):
        mine = [self.seed(i, score=s, title=f"Alert {s}", source="lever") for i, s in enumerate((95, 97), 1)]
        for j in mine:
            self.store.set_verdict(j, "alert", "this site needs you")
        stretch = self.seed(5, score=60, title="Platform Alert stretch")
        self.store.set_verdict(stretch, "alert", "x")
        body = self.get("/needs-you")[2]
        self.assertIn("Apply yourself", body)
        self.assertEqual([int(i) for i in re.findall(r'id="alert-(\d+)"', body)], [mine[1], mine[0]])
        self.assertIn("https://example.com/", body)
        self.assertIn("Open and apply", body)
        self.assertIn("I applied", body)
        self.assertEqual(badge(body), 0)
        self.assertEqual(engine.apply_stats(self.store)["needs_you"], 0)
        self.assertEqual(queue_sets(self.store).needs_you_ids, ())
        self.post(f"/job/{mine[1]}/applied", {})
        self.post(f"/job/{mine[0]}/dismissed", {})
        self.assertNotIn("Apply yourself", self.get("/needs-you")[2])
        self.assertEqual(self.store.alert_jobs(), [])

    def test_apply_yourself_is_capped_and_has_no_application_rows(self):
        for i in range(60):
            self.store.set_verdict(self.seed(i, score=70 + i % 30, source="lever"), "alert", "x")
        self.assertEqual(len(self.store.alert_jobs()), 50)
        self.assertEqual(len(re.findall(r'id="alert-(\d+)"', self.get("/needs-you")[2])), 50)
        self.assertEqual(self.store.latest_status_counts(), {})

    def test_status_line_on_needs_and_dashboard(self):
        engine.save_profile(Profile(current_title="Engineer"))
        self.assertIn("Applying is off", self.get("/needs-you")[2])
        self.assertIn("Applying is off", self.get("/")[2])
        body = self.get("/")[2]
        self.assertIn('id="dash-queue-status"', body)


class FitMarksTests(SurfaceBase):
    def test_dashboard_marks_apply_yourself_and_auto(self):
        a = self.seed(1, score=97, title="Alert role", source="lever")
        self.store.set_verdict(a, "alert", "x")
        b = self.seed(2, score=88, title="Auto role")
        self.store.set_verdict(b, "auto", "")
        body = self.get("/")[2]
        self.assertIn("wire__mark wire__mark--alert", body)
        self.assertIn("wire__mark wire__mark--auto", body)
        self.assertRegex(body, r"wire__mark--alert[^>]*>apply yourself<")
        self.assertRegex(body, r"wire__mark--auto[^>]*>auto<")


class ProfileMinScoreTests(SurfaceBase):
    def test_form_field_and_clamping(self):
        body = self.get("/profile")[2]
        m = re.search(r'<input[^>]*name="auto_min_score"[^>]*>', body)
        self.assertTrue(m)
        self.assertIn('value="70"', m.group(0))
        self.assertIn('min="40"', m.group(0))
        self.assertIn('max="100"', m.group(0))
        for sent, saved in (("85", 85), ("10", 40), ("500", 100), ("junk", 100)):
            self.post("/profile", {"yoe": "3", "families": ["backend"], "locations": "Pune", "mode": "review",
                                   "auto_mode": "review", "max_apply_per_day": "5", "auto_min_score": sent, "ans_present": "1"})
            self.assertEqual(engine.load_profile().auto_min_score, saved, sent)
        self.assertIn('value="100"', re.search(r'<input[^>]*name="auto_min_score"[^>]*>', self.get("/profile")[2]).group(0))

    def test_round_trip_through_the_saved_profile(self):
        p = Profile(current_title="Engineer")
        p.auto_min_score = 88
        engine.save_profile(p)
        self.assertEqual(engine.load_profile().auto_min_score, 88)
        self.assertIn('value="88"', self.get("/profile")[2])


class RefillFromThePageTests(SeedMixin, QueueBase, WebBase):
    def test_dismiss_and_applied_actions_ask_for_a_refill(self):
        a, b = self.seed(1), self.seed(2)
        with mock.patch.object(engine.APPLY, "request_refill") as refill:
            self.post(f"/job/{a}/dismissed", {})
            self.assertEqual(refill.call_count, 1)
            self.post(f"/job/{b}/applied", {})
            self.assertEqual(refill.call_count, 2)

    def test_dismissing_a_needs_you_job_lets_the_waiting_one_in(self):
        with mock.patch.object(engine, "NEEDS_QUEUE_CAP", 2):
            n1, n2 = self.seed(1), self.seed(2)
            human(self.store, n1)
            human(self.store, n2)
            waiting = self.seed(3)
            self.store.set_verdict(waiting, "assist", "the form has an essay question")
            p = self.auto_profile()
            engine.save_profile(p)
            self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["queued"], 0)
            self.post(f"/job/{n2}/dismissed", {})
            self.assertTrue(wait_for(lambda: self.status_of(waiting) == "NEEDS_HUMAN"))


class CliRecoveryTests(Base):
    def test_orphans_released_before_the_scheduler_starts_and_the_queue_is_stopped_on_exit(self):
        from jobwatch import cli
        jid = seed_job(self.store, self.match, 1, "Acme Corp")
        self.store.set_application(jid, "QUEUED", "waiting to start")
        events = []

        class Sched:
            def __init__(s, store):
                pass

            def start(s, run_immediately=False):
                events.append(("sched.start", self.store.get_job(jid)["app_status"]))

            def stop(s):
                events.append(("sched.stop", None))

            def status(s):
                return {"running": False, "state": "idle"}

        class Srv:
            server_address = ("127.0.0.1", 0)

            def serve_forever(s, poll_interval=0.5):
                raise KeyboardInterrupt

            def server_close(s):
                events.append(("srv.close", None))

        from jobwatch import net
        real_stop = engine.APPLY.stop
        with mock.patch.object(cli, "_open_store", lambda: self.store), \
                mock.patch("jobwatch.scheduler.Scheduler", Sched), \
                mock.patch("jobwatch.web.server.make_server", lambda app, port: Srv()), \
                mock.patch.object(net, "preflight", lambda: (True, "")), \
                mock.patch.object(engine.APPLY, "stop", lambda *a, **k: (events.append(("apply.stop", None)), real_stop(*a, **k))[1]), \
                mock.patch.object(cli.webbrowser, "open", lambda url: None), \
                mock.patch("builtins.print"):
            self.assertEqual(cli.main(["--no-browser"]), 0)
        self.assertEqual([e[0] for e in events], ["sched.start", "sched.stop", "apply.stop", "srv.close"])
        self.assertEqual(events[0][1], "ERROR")
        self.assertEqual(self.store.get_job(jid)["app_note"], "not started: jobwatch was closed or restarted")

    def test_once_does_not_release_queued_rows(self):
        from jobwatch import cli
        jid = seed_job(self.store, self.match, 1, "Acme Corp")
        self.store.set_application(jid, "QUEUED", "waiting to start")
        saved = engine.RECOVER_ORPHANS
        self.addCleanup(setattr, engine, "RECOVER_ORPHANS", saved)
        with mock.patch.object(cli, "_open_store", lambda: self.store), mock.patch("builtins.print"):
            cli.main(["--once"])
        self.assertFalse(engine.RECOVER_ORPHANS)
        self.assertEqual(self.store.get_job(jid)["app_status"], "QUEUED")

    def test_once_moves_the_old_pacing_defaults_too(self):
        from jobwatch import cli
        for k, v in (("apply_workers", 3), ("apply_gap_min", 20), ("apply_gap_max", 60)):
            self.store.set_setting(k, v)
        saved = engine.RECOVER_ORPHANS
        self.addCleanup(setattr, engine, "RECOVER_ORPHANS", saved)
        with mock.patch.object(cli, "_open_store", lambda: self.store), mock.patch("builtins.print"):
            cli.main(["--once"])
        self.assertEqual([self.store.get_setting(k, None) for k in ("apply_workers", "apply_gap_min", "apply_gap_max")], [10, 5, 15])
