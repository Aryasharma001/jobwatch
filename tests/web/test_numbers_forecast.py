"""Forecast honesty (G5): the measured share of recent tries that finished without a person discounts what will go out by
itself, "not measured yet" below 20 tries, the cooldown sentence reads as a sentence; and an unreadable practice switch counts as
practice on (P2-28). Synthetic store, fixed clock, fictional companies."""
from __future__ import annotations

from jobwatch import engine, forecast

from tests.web.test_forecast import ForecastBase


class Share(ForecastBase):
    def tries(self, done, failed, codes=("missing_required:Notice period",)):
        jid = self.jobs(["Try Co %d" % self.n])[0]
        self.store.set_job_state(jid, "dismissed")
        for _ in range(done):
            self.store.add_attempt(jid, "server", "greenhouse", True, [], [], 1, 1, 1, 1)
        for _ in range(failed):
            self.store.add_attempt(jid, "server", "greenhouse", False, list(codes), [], 0, 1, 0, 1)

    def test_fewer_than_20_tries_is_not_measured_yet(self):
        p = self.profile(cap=10)
        self.jobs(["Firm %d" % i for i in range(10)])
        self.tries(5, 14)
        got = self.tonight(p)
        self.assertEqual((got["fillable_share"], got["share_attempts"], got["expected_by_itself"], got["expected_need_you"]),
                         (None, 19, None, None))
        self.assertIn("Not measured yet: fewer than 20 tries in the last 14 days, so how many forms will stop on a question and "
                      "need you is not known.", got["sentences"])
        self.assertIn("not measured yet", got["headline"])
        self.assertEqual(got["expected"], 10, "expected stays what the limits let go out")

    def test_7_of_20_finished_gives_about_3_by_themselves_and_7_that_need_you(self):
        p = self.profile(cap=10)
        self.jobs(["Firm %d" % i for i in range(10)])
        self.tries(7, 13)
        got = self.tonight(p)
        self.assertEqual((got["fillable_share"], got["expected"], got["expected_by_itself"], got["expected_need_you"]),
                         (0.35, 10, 3, 7))
        self.assertEqual(got["headline"], "About 3 applications will go out by themselves from now until 00:00; about 7 will need "
                                          "you (limited by the daily limit of 10).")
        self.assertIn("35% of the last 20 tries finished without you, so about 3 will go out by themselves and about 7 will need "
                      "you.", got["sentences"])

    def test_a_filled_unsent_form_counts_as_finished_and_no_browser_is_left_out(self):
        self.tries(0, 10, codes=("review_mode",))
        self.tries(0, 10, codes=("no_confirmation",))
        self.tries(0, 30, codes=("no_browser",))
        self.tries(0, 5)
        got = forecast.fillable_share(self.store, self.now)
        self.assertEqual((got["attempts"], got["finished"], got["share"]), (25, 20, 0.8))

    def test_the_limit_stops_the_tries_once_it_is_reached(self):
        self.assertEqual(forecast.by_itself(10, 10, 0.35), (3, 7))
        self.assertEqual(forecast.by_itself(15, 10, 0.35), (5, 10))
        self.assertEqual(forecast.by_itself(40, 10, 0.5), (10, 10), "20 tried to send 10, then nothing more starts")
        self.assertEqual(forecast.by_itself(40, 0, 0.5), (0, 0))
        self.assertEqual(forecast.by_itself(8, None, 0.0), (0, 8))
        self.assertEqual(forecast.by_itself(8, 5, None), (None, None))

    def test_review_mode_sends_nothing_by_itself_and_practice_is_worded_as_filling(self):
        self.jobs(["Acme Corp", "Globex", "Initech"])
        self.tries(10, 10)
        got = self.tonight(self.profile(mode="review"))
        self.assertEqual((got["expected"], got["expected_by_itself"], got["expected_need_you"]), (0, 0, 0))
        self.store.set_setting("rehearsal", 1)
        got = self.tonight(self.profile(cap=1))
        self.assertEqual((got["expected_by_itself"], got["expected_need_you"]), (1, 2))
        self.assertEqual(got["headline"], "Practice run: about 1 form will be filled completely from now until 00:00 and nothing "
                                          "sent; about 2 will stop on a question (limited by only 3 jobs are ready).")

    def test_the_cooldown_sentence_is_a_sentence(self):
        p = self.profile()
        for title in ("Backend Engineer", "Frontend Engineer"):
            self.jobs(["Acme Corp", "Globex"], title=title)
        got = self.tonight(p)
        self.assertTrue(got["headline"].endswith("limited by one application per company every 7 days, and 2 companies have a "
                                                 "job ready; how many forms will stop on a question and need you is not "
                                                 "measured yet."), got["headline"])
        self.store.set_setting("company_cooldown_days", 1)
        self.jobs(["Initech"])
        got = self.tonight(p)
        self.assertEqual(got["limit_text"], "one application per company every 1 day, and 3 companies have a job ready")


class PracticeSwitch(ForecastBase):
    def test_an_unreadable_value_counts_as_practice_on(self):
        for stored, on in ((0, False), ("0", False), ("off", False), (False, False), (1, True), ("1", True), ("on", True),
                           ("x", True), ("", True), (None, True), (2, True), ([1], True)):
            self.store.set_setting("rehearsal", stored)
            self.assertEqual(engine.practice_on(self.store), on, repr(stored))
        self.store._conn.execute("DELETE FROM settings WHERE key='rehearsal'")
        self.assertFalse(engine.practice_on(self.store), "never set: off")
