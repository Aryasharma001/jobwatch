"""forecast.tonight (how many applications the coming applying window can hold and the one limit that binds it) and
forecast.unblockers (the questions holding the most jobs in Needs you), on synthetic stores with a fixed clock. Pure reads: no
browser, no network, nothing written. Fictional companies only."""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest import mock

from jobwatch import engine, forecast
from jobwatch.models import Profile

from tests.web.helpers import Base, mk_job

SHIFTS = "Are you willing to work night shifts?"
VISA = "Do you require visa sponsorship to work in India?"
CTC = "What is your expected CTC?"


def today_at(hour, minute=0):
    return datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)


class ForecastBase(Base):
    def setUp(self):
        super().setUp()
        self.now = today_at(12)
        p = mock.patch.object(engine, "clock", lambda: self.now.timestamp())
        p.start()
        self.addCleanup(p.stop)
        self.n = 0

    def profile(self, cap=500, mode="auto", **kw):
        p = Profile(max_apply_per_day=cap, **kw)
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)
        return p

    def jobs(self, companies, score=90, title="Backend Engineer", source="greenhouse"):
        out = []
        for co in companies:
            self.n += 1
            j = mk_job(self.n, title, source=source, token=co.lower().replace(" ", ""), company=co)
            f = self.match.score(j, Profile())
            f.score = score
            out.append(self.store.upsert_jobs([j], [f])[0])
        return out

    def hours(self, start, end):
        self.store.set_setting("apply_hours_start", start)
        self.store.set_setting("apply_hours_end", end)

    def tonight(self, p):
        return forecast.tonight(self.store, p)


class EachLimitBinds(ForecastBase):
    def test_the_daily_limit(self):
        p = self.profile(cap=2)
        self.jobs(["Firm %d" % i for i in range(5)])
        got = self.tonight(p)
        self.assertEqual((got["ready"], got["expected"], got["binding"]), (5, 2, "cap"))
        self.assertEqual(got["limit_text"], "the daily limit of 2")
        # G5: with nothing measured the headline no longer promises "about N": it says "up to" and that the share is not measured
        self.assertEqual(got["headline"], "jobwatch may send up to 2 applications from now until 00:00, limited by the daily limit "
                                          "of 2; how many forms will stop on a question and need you is not measured yet.")

    def test_what_was_sent_today_is_taken_off_the_limit(self):
        p = self.profile(cap=5)
        ids = self.jobs(["Firm %d" % i for i in range(6)])
        for jid in ids[:2]:
            self.store.set_application(jid, "SUBMITTED", "auto-submitted")
        got = self.tonight(p)
        self.assertEqual((got["cap"], got["expected"], got["binding"]), ({"limit": 5, "left": 3}, 3, "cap"))
        self.assertIn("The daily limit leaves 3 of 5 applications for this window.", got["sentences"])

    def test_the_applying_hours(self):
        p = self.profile()
        self.hours(12, 13)
        self.now = today_at(12, 30)
        self.store.set_setting("apply_workers", 1)
        self.jobs(["Firm %d" % i for i in range(20)])
        got = self.tonight(p)
        run = forecast.DEFAULT_RUN_S + (5 + 15) / 2.0
        self.assertEqual(got["throughput"]["ceiling"], int(1800 // run))
        self.assertEqual((got["expected"], got["binding"], got["limit_text"]), (int(1800 // run), "hours", "the applying hours"))
        self.assertEqual(got["window"]["hours_left"], 0.5)
        self.assertIn("The applying hours give 30 min from now until 13:00.", got["sentences"])

    def test_the_ready_jobs(self):
        p = self.profile()
        self.jobs(["Acme Corp", "Globex", "Initech"])
        got = self.tonight(p)
        self.assertEqual((got["expected"], got["binding"], got["limit_text"]), (3, "ready", "only 3 jobs are ready"))

    def test_the_company_cooldown(self):
        p = self.profile()
        for title in ("Backend Engineer", "Frontend Engineer", "Data Engineer"):
            self.jobs(["Acme Corp", "Globex"], title=title)
        got = self.tonight(p)
        self.assertEqual((got["ready"], got["waiting"]["cooldown"], got["companies"]), (2, 4, 2))
        self.assertEqual((got["expected"], got["binding"]), (2, "cooldown"))
        self.assertEqual(got["limit_text"], "one application per company every 7 days, and 2 companies have a job ready")
        self.store.set_setting("company_cooldown_days", 0)
        self.assertEqual(self.tonight(p)["expected"], 6)


class WhatIsCounted(ForecastBase):
    def test_sites_that_need_a_person_are_counted_apart(self):
        p = self.profile()
        auto, alert, assist = self.jobs(["Acme Corp", "Globex", "Initech"])
        self.store.set_verdict(alert, "alert", "apply yourself")
        self.store.set_verdict(assist, "assist", "Workable shows a check: you submit")
        got = self.tonight(p)
        self.assertEqual((got["ready"], got["needs_person"]), (1, {"total": 2, "alert": 1, "assist": 1}))
        self.assertIn("2 jobs in your scope need you: 1 on sites jobwatch cannot fill and 1 on sites where you check the form and "
                      "submit it.", got["sentences"])

    def test_the_engines_own_rules_apply(self):
        p = self.profile(exclude_words=["intern"])
        keep = self.jobs(["Acme Corp"])
        self.jobs(["Globex"], title="Backend Intern")
        gone = self.jobs(["Initech"])
        self.store.set_job_state(gone[0], "dismissed")
        sent = self.jobs(["Example Labs"])
        self.store.set_application(sent[0], "SUBMITTED", "auto-submitted")
        self.assertEqual(self.tonight(p)["ready"], len(keep))

    def test_jobs_already_waiting_or_running_count(self):
        p = self.profile()
        self.jobs(["Acme Corp"])
        real = engine.APPLY.status()
        real["lanes"]["unattended"].update(running=2, queued=3)
        with mock.patch.object(engine.APPLY, "status", return_value=real):
            got = self.tonight(p)
        self.assertEqual((got["ready"], got["in_flight"], got["eligible"], got["expected"]), (1, 5, 6, 6))

    def test_the_cooldown_sentence_counts_what_the_number_counts(self):
        p = self.profile()
        for title in ("Backend Engineer", "Frontend Engineer"):
            self.jobs(["Acme Corp", "Globex"], title=title)
        real = engine.APPLY.status()
        real["lanes"]["unattended"].update(running=1, queued=0)
        with mock.patch.object(engine.APPLY, "status", return_value=real):
            got = self.tonight(p)
        self.assertEqual((got["companies"], got["in_flight"], got["expected"], got["binding"]), (2, 1, 3, "cooldown"))
        self.assertEqual(got["limit_text"], "one application per company every 7 days, and 3 companies have a job ready")

    def test_it_writes_nothing(self):
        p = self.profile()
        ids = self.jobs(["Acme Corp", "Globex"])
        before = (self.store._conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                  self.store._conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0])
        self.tonight(p)
        after = (self.store._conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                 self.store._conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0])
        self.assertEqual(before, after)
        self.assertEqual([self.store.get_job(j)["apply_verdict"] for j in ids], ["", ""])


class TheWindow(ForecastBase):
    def test_a_window_that_opens_tonight_gets_the_whole_limit(self):
        p = self.profile(cap=4)
        self.hours(22, 7)
        ids = self.jobs(["Firm %d" % i for i in range(9)])
        self.store.set_application(ids[0], "SUBMITTED", "auto-submitted")       # counts for last night's cap day, not tonight's
        got = self.tonight(p)
        self.assertEqual(got["window"], {"open_now": False, "begin": today_at(22).isoformat(timespec="seconds"),
                                         "end": (today_at(22) + timedelta(hours=9)).isoformat(timespec="seconds"),
                                         "hours_left": 9.0, "all_day": False})
        self.assertEqual((got["cap"]["left"], got["expected"], got["binding"]), (4, 4, "cap"))
        self.assertIn("from 22:00 to 07:00", got["headline"])

    def test_a_window_later_today_shares_todays_limit(self):
        p = self.profile(cap=4)
        self.hours(20, 23)
        ids = self.jobs(["Firm %d" % i for i in range(9)])
        self.store.set_application(ids[0], "SUBMITTED", "auto-submitted")
        self.assertEqual(self.tonight(p)["cap"]["left"], 3)

    def test_inside_a_window_that_crosses_midnight(self):
        p = self.profile()
        self.hours(22, 7)
        self.now = today_at(23)
        got = self.tonight(p)
        self.assertEqual((got["window"]["open_now"], got["window"]["hours_left"]), (True, 8.0))


class Throughput(ForecastBase):
    def test_the_time_one_application_takes_is_measured(self):
        p = self.profile()
        ids = self.jobs(["Acme Corp", "Globex", "Initech"])
        with self.store._tx() as db:
            for jid, took in zip(ids, (100, 140, 600)):
                end = today_at(11)
                db.execute("INSERT INTO application_events(job_id, time, via, kind, text, data) VALUES(?,?,?,?,?,?)",
                           (jid, (end - timedelta(seconds=took)).isoformat(timespec="seconds"), "server", "started", "t", "{}"))
                db.execute("INSERT INTO apply_attempts(job_id, time, via, vendor) VALUES(?,?,?,?)",
                           (jid, end.isoformat(timespec="seconds"), "server", "greenhouse"))
        self.assertEqual(forecast.run_seconds(self.store, self.now), (140.0, True))
        got = self.tonight(p)["throughput"]
        self.assertEqual((got["run_seconds"], got["measured"]), (140.0, True))

    def test_nothing_measured_uses_the_default(self):
        self.assertEqual(forecast.run_seconds(self.store, self.now), (forecast.DEFAULT_RUN_S, False))

    def test_at_most_five_at_once_on_one_application_site(self):
        p = self.profile()
        self.jobs(["Firm %d" % i for i in range(8)])
        self.assertEqual(self.tonight(p)["throughput"]["parallel"], 5)


class Modes(ForecastBase):
    def test_off_and_review_send_nothing_unattended(self):
        self.jobs(["Acme Corp"])
        got = self.tonight(self.profile(mode="off"))
        self.assertEqual((got["expected"], got["binding"]), (0, "off"))
        got = self.tonight(self.profile(mode="review"))
        self.assertEqual((got["expected"], got["binding"]), (0, "review"))
        self.assertEqual(got["headline"], "Review mode fills each form for you to check, so nothing goes out while you are away.")

    def test_practice_mode_fills_and_uses_no_limit(self):
        p = self.profile(cap=1)
        self.jobs(["Acme Corp", "Globex", "Initech"])
        self.store.set_setting("rehearsal", 1)
        got = self.tonight(p)
        self.assertEqual((got["practice"], got["cap"]["left"], got["expected"], got["binding"]), (True, None, 3, "ready"))
        self.assertTrue(got["headline"].startswith("Practice run: jobwatch can fill up to 3 forms"), got["headline"])


class SignedInSites(ForecastBase):
    """PRODUCT_REVIEW_3 G7: the signed-in sites' lanes are part of tonight's numbers and sentences."""

    def site_jobs(self, n, key="instahyre"):
        out = []
        for i in range(n):
            self.n += 1
            j = mk_job(self.n, "Backend Engineer", source=key, token=key, company="Firm %d" % self.n)
            j.url, j.apply_url = "https://www.instahyre.com/job-%d-backend-engineer/" % (900000 + self.n), ""
            out.append(self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0])
        return out

    def test_their_ready_jobs_count_up_to_the_sites_own_limit(self):
        from jobwatch import sessions
        p = self.profile(cap=500)
        sessions.accept(self.store, "instahyre")
        sessions.set_cap(self.store, "instahyre", 3)
        self.site_jobs(5)
        got = self.tonight(p)
        site = got["signed_in"]["sites"][0]
        self.assertEqual((site["key"], site["ready"], site["left"], site["expected"]), ("instahyre", 5, 3, 3))
        self.assertEqual((got["ready"], got["expected"]), (0, 3))
        self.assertIn("Instahyre, where jobwatch applies in your signed-in session: 5 jobs ready; its own daily limit leaves 3 of "
                      "3, so up to 3 can go out there from now until 00:00.", got["sentences"])

    def test_the_global_limit_still_binds_and_a_paused_site_sends_nothing(self):
        from jobwatch import sessions
        p = self.profile(cap=2)
        sessions.accept(self.store, "instahyre")
        self.site_jobs(4)
        self.jobs(["Firm A", "Firm B"])
        got = self.tonight(p)
        self.assertEqual((got["expected"], got["binding"]), (2, "cap"))
        sessions.pause(self.store, "instahyre", self.now.timestamp())
        got = self.tonight(p)
        self.assertEqual(got["signed_in"]["expected"], 0)
        self.assertTrue(any(s.startswith("Instahyre showed a security check: nothing goes out there until") for s in
                            got["sentences"]))

    def test_review_mode_counts_no_signed_in_lane(self):
        from jobwatch import sessions
        p = self.profile(mode="review")
        sessions.accept(self.store, "instahyre")
        self.site_jobs(2)
        self.assertEqual(self.tonight(p)["signed_in"]["expected"], 0)


class Unblockers(ForecastBase):
    def park(self, jid, *labels):
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: %s [question]" % "; ".join(labels))

    def test_ranked_by_the_jobs_each_question_holds_with_category_and_place(self):
        self.profile()
        a, b, c = self.jobs(["Acme Corp", "Globex", "Initech"])
        self.park(a, SHIFTS, VISA)
        self.park(b, VISA, CTC)
        self.park(c, VISA)
        got = forecast.unblockers(self.store)
        self.assertEqual([(g["label"], g["jobs"]) for g in got], [(VISA, 3), (SHIFTS, 1), (CTC, 1)])
        self.assertEqual([g["category"] for g in got], ["work authorisation or legal", "question", "pay"])
        self.assertEqual(sorted(got[0]["job_ids"]), sorted([a, b, c]))
        self.assertEqual(got[0]["href"], "/needs-you?ask=%s#asked-q-%s" % (got[0]["key"], got[0]["key"]))
        self.assertEqual(got[0]["text"], f"\"{VISA}\" holds 3 jobs: answer it once in Needs you and they go out again.")
        self.assertEqual([g.key for g in engine.question_groups(self.store)], [g["key"] for g in got], "the Needs you grouping")
        self.assertEqual(len(forecast.unblockers(self.store, limit=1)), 1)

    def test_an_answered_question_drops_out(self):
        self.profile()
        a, = self.jobs(["Acme Corp"])
        self.park(a, SHIFTS)
        self.assertEqual(len(forecast.unblockers(self.store)), 1)
        self.apply.answers["rules"] = [{"match": "night shifts", "answer": "Yes"}]
        self.assertEqual(forecast.unblockers(self.store), [])

    def test_it_never_raises(self):
        with mock.patch.object(engine, "question_groups", side_effect=RuntimeError("boom")):
            self.assertEqual(forecast.unblockers(self.store), [])
