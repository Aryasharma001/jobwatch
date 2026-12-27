"""outcomes.insights (the "What gets replies" numbers: pure, from what the person recorded) and Store.applied_for_insights (the rows
it reads, with the resume variant named in the application log)."""
from __future__ import annotations

import copy
import unittest
from datetime import datetime, timedelta

from jobwatch import outcomes, record

from tests.core.test_db import StoreCase, fit, mk
from tests.core.test_outcomes import backdate

NOW = datetime(2026, 12, 23, 12, 0, 0)       # a Wednesday: the ISO week 2026-W52 started on Monday 21 December
TS = NOW.timestamp()


def ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat(timespec="seconds")


def app(days: float = 20, outcome: str = "", **kw) -> dict:
    return dict({"status": "SUBMITTED", "time": ago(days), "outcome": outcome, "state": "seen", "tier": "strong", "score": 90,
                 "source": "greenhouse"}, **kw)


def many(n: int, days: float = 20, outcome: str = "", **kw) -> list:
    return [app(days, outcome, **kw) for _ in range(n)]


def week(monday: str, n: int, **kw) -> list:
    return [app(time=monday + "T12:00:00", **kw) for _ in range(n)]


def dim(result: dict, key: str) -> list:
    return next(d["groups"] for d in result["dimensions"] if d["key"] == key)


def group(result: dict, dimension: str, key: str) -> dict:
    return next(g for g in dim(result, dimension) if g["key"] == key)


def overall(result: dict) -> dict:
    return group(result, "volume", "all")


class Counting(unittest.TestCase):
    def test_empty_input_is_all_zero_and_has_no_resume_dimension(self):
        r = outcomes.insights([], TS, 10)
        self.assertEqual((r["applied"], r["recorded"], r["wait_days"]), (0, 0, 10))
        self.assertEqual([d["key"] for d in r["dimensions"]], ["tier", "score", "source", "volume"])
        self.assertEqual([d["groups"] for d in r["dimensions"]], [[], [], [], []])

    def test_only_applied_statuses_count_and_unconfirmed_is_applied(self):
        rows = [app(status=s) for s in ("QUEUED", "FILLED", "NEEDS_HUMAN", "ERROR", "SKIPPED", "NOT_INTERESTED", "NO_BROWSER", "")]
        rows += [app(status="SUBMITTED"), app(status="UNCONFIRMED")]
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual(r["applied"], 2)
        self.assertEqual(overall(r)["applied"], 2)

    def test_every_outcome_lands_in_its_column(self):
        rows = (many(2, outcome="interview") + many(1, outcome="offer") + many(3, outcome="rejected") + many(2, outcome="withdrawn")
                + many(4) + many(3, days=3) + many(2, days=3, outcome="interview") + many(1, days=3, outcome="withdrawn"))
        r = outcomes.insights(rows, TS, 10)
        g = overall(r)
        self.assertEqual({k: g[k] for k in ("applied", "replied", "positive", "withdrawn", "no_reply_yet", "too_new", "too_new_replied",
                                            "counted")},
                         {"applied": 18, "replied": 6, "positive": 3, "withdrawn": 2, "no_reply_yet": 4, "too_new": 6,
                          "too_new_replied": 2, "counted": 10})
        self.assertEqual((g["reply_rate"], g["positive_rate"]), (60, 30))
        self.assertEqual((r["applied"], r["recorded"]), (18, 11))
        self.assertEqual(g["applied"], g["counted"] + g["withdrawn"] + g["too_new"])

    def test_withdrawn_is_the_persons_own_act_not_a_reply_and_not_counted(self):
        r = outcomes.insights(many(12, outcome="withdrawn") + many(10, outcome="rejected"), TS, 10)
        g = overall(r)
        self.assertEqual((g["applied"], g["replied"], g["withdrawn"], g["counted"], g["reply_rate"]), (22, 10, 12, 10, 100))
        self.assertEqual(r["recorded"], 22)

    def test_a_new_application_is_left_out_of_the_rate_whatever_is_recorded_on_it(self):
        rows = many(10, days=30) + many(5, days=2, outcome="rejected") + many(15, days=2)
        g = overall(outcomes.insights(rows, TS, 10))
        self.assertEqual({k: g[k] for k in ("applied", "replied", "positive", "no_reply_yet", "too_new", "too_new_replied", "counted")},
                         {"applied": 30, "replied": 0, "positive": 0, "no_reply_yet": 10, "too_new": 20, "too_new_replied": 5,
                          "counted": 10})
        self.assertEqual((g["reply_rate"], g["positive_rate"]), (0, 0))

    def test_the_rate_is_the_same_with_or_without_the_new_applications(self):
        old = many(6, days=30, outcome="interview") + many(4, days=30, outcome="rejected") + many(10, days=30)
        new = many(7, days=1, outcome="offer") + many(9, days=3, outcome="withdrawn") + many(30, days=4)
        a, b = overall(outcomes.insights(old, TS, 10)), overall(outcomes.insights(old + new, TS, 10))
        for key in ("replied", "positive", "no_reply_yet", "withdrawn", "counted", "reply_rate", "positive_rate"):
            self.assertEqual(a[key], b[key], key)
        self.assertEqual((b["too_new"], b["too_new_replied"]), (46, 7))

    def test_a_new_application_that_was_withdrawn_is_new_and_not_withdrawn(self):
        g = overall(outcomes.insights(many(3, days=2, outcome="withdrawn") + many(2, outcome="withdrawn"), TS, 10))
        self.assertEqual((g["too_new"], g["too_new_replied"], g["withdrawn"], g["counted"]), (3, 0, 2, 0))

    def test_nothing_to_divide_by_gives_no_rate_and_no_error(self):
        for rows in (many(15, outcome="withdrawn"), many(15, days=1), many(3)):
            g = overall(outcomes.insights(rows, TS, 10))
            self.assertEqual((g["reply_rate"], g["positive_rate"]), (None, None))
        self.assertEqual(overall(outcomes.insights(many(15, days=1), TS, 10))["counted"], 0)

    def test_the_cutoff_is_inclusive_like_no_reply_yet(self):
        cut = outcomes.cutoff(10, TS)
        edge = (datetime.fromisoformat(cut) + timedelta(seconds=1)).isoformat(timespec="seconds")
        g = overall(outcomes.insights([app(time=cut), app(time=edge), app(time=cut, outcome="rejected"),
                                       app(time=edge, outcome="rejected")], TS, 10))
        self.assertEqual((g["no_reply_yet"], g["replied"], g["too_new"], g["too_new_replied"]), (1, 1, 2, 1))
        self.assertEqual([outcomes.is_no_reply(app(time=t), cut) for t in (cut, edge)], [True, False])

    def test_follow_up_off_or_unreadable_waits_the_default_days(self):
        for days in (0, -3, None, "5", 2.5):
            r = outcomes.insights([app(days=9), app(days=10)], TS, days)
            self.assertEqual(r["wait_days"], outcomes.FOLLOWUP_DEFAULT, days)
            g = overall(r)
            self.assertEqual((g["too_new"], g["no_reply_yet"]), (1, 1), days)

    def test_the_waiting_time_is_the_follow_up_days(self):
        r = outcomes.insights([app(days=4), app(days=6)], TS, 5)
        self.assertEqual((r["wait_days"], overall(r)["too_new"], overall(r)["no_reply_yet"]), (5, 1, 1))

    def test_not_interested_without_an_outcome_is_left_out_with_one_it_stays(self):
        rows = [app(state="dismissed"), app(state="dismissed", outcome="rejected"), app(state="dismissed", days=1), app()]
        r = outcomes.insights(rows, TS, 10)
        g = overall(r)
        self.assertEqual((r["applied"], g["replied"], g["no_reply_yet"], g["too_new"]), (2, 1, 1, 0))

    def test_an_unknown_outcome_text_is_no_outcome(self):
        r = outcomes.insights([app(outcome="hired"), app(outcome=None), app(outcome="Interview")], TS, 10)
        self.assertEqual((overall(r)["replied"], overall(r)["no_reply_yet"], r["recorded"]), (0, 3, 0))


class Threshold(unittest.TestCase):
    def test_a_group_needs_ten_applications_old_enough(self):
        self.assertEqual(outcomes.MIN_GROUP, 10)
        nine = overall(outcomes.insights(many(9, outcome="rejected"), TS, 10))
        ten = overall(outcomes.insights(many(10, outcome="rejected"), TS, 10))
        self.assertEqual((nine["counted"], nine["reply_rate"], nine["positive_rate"]), (9, None, None))
        self.assertEqual((ten["counted"], ten["reply_rate"], ten["positive_rate"]), (10, 100, 0))

    def test_new_and_withdrawn_applications_do_not_fill_the_group(self):
        g = overall(outcomes.insights(many(9, outcome="rejected") + many(6, days=2) + many(4, outcome="withdrawn"), TS, 10))
        self.assertEqual((g["applied"], g["counted"], g["reply_rate"]), (19, 9, None))
        g = overall(outcomes.insights(many(10, outcome="rejected") + many(6, days=2) + many(4, outcome="withdrawn"), TS, 10))
        self.assertEqual((g["counted"], g["reply_rate"]), (10, 100))

    def test_the_threshold_applies_to_each_group_on_its_own(self):
        rows = many(12, outcome="rejected", tier="strong") + many(9, outcome="rejected", tier="stretch")
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual(group(r, "tier", "strong")["reply_rate"], 100)
        self.assertIsNone(group(r, "tier", "stretch")["reply_rate"])

    def test_percent_rounds_half_up(self):
        def rate(replied, counted):
            return overall(outcomes.insights(many(replied, outcome="rejected") + many(counted - replied), TS, 10))["reply_rate"]
        self.assertEqual(rate(1, 40), 3)        # 2.5
        self.assertEqual(rate(1, 41), 2)        # 2.44
        self.assertEqual(rate(1, 39), 3)        # 2.56
        self.assertEqual(rate(1, 16), 6)        # 6.25
        self.assertEqual(rate(3, 10), 30)
        self.assertEqual(rate(0, 10), 0)
        self.assertEqual(rate(10, 10), 100)

    def test_positive_rate_counts_interview_and_offer_only(self):
        g = overall(outcomes.insights(many(2, outcome="interview") + many(1, outcome="offer") + many(7, outcome="rejected"), TS, 10))
        self.assertEqual((g["replied"], g["positive"], g["reply_rate"], g["positive_rate"]), (10, 3, 100, 30))


class Dimensions(unittest.TestCase):
    def test_score_band_boundaries(self):
        scores = {100: "90+", 90: "90+", 89: "80-89", 80: "80-89", 79: "70-79", 70: "70-79", 69: "Below 70", 0: "Below 70",
                  89.9: "80-89"}
        for score, band in scores.items():
            r = outcomes.insights([app(score=score)], TS, 10)
            self.assertEqual([g["key"] for g in dim(r, "score")], [band], score)

    def test_unscored_rows_form_their_own_last_group(self):
        r = outcomes.insights([app(score=None), app(score="high"), app(score=True), app(score=float("nan")), app(score=95), app(score=10)],
                              TS, 10)
        self.assertEqual([(g["key"], g["applied"]) for g in dim(r, "score")], [("90+", 1), ("Below 70", 1), ("unscored", 4)])
        self.assertEqual(group(r, "score", "unscored")["label"], "Not scored")

    def test_score_groups_keep_their_fixed_order_and_empty_ones_are_omitted(self):
        r = outcomes.insights([app(score=50)] * 3 + [app(score=95)] + [app(score=72)] * 2, TS, 10)
        self.assertEqual([g["key"] for g in dim(r, "score")], ["90+", "70-79", "Below 70"])

    def test_tiers_in_fixed_order_and_unknown_or_excluded_ones_are_not_scored(self):
        rows = [app(tier="other"), app(tier="stretch"), app(tier="strong"), app(tier="excluded"), app(tier=""), app(tier=None),
                app(tier="weird")]
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([(g["key"], g["label"], g["applied"]) for g in dim(r, "tier")],
                         [("strong", "Strong fit", 1), ("stretch", "Stretch", 1), ("other", "Other", 1), ("unscored", "Not scored", 4)])
        self.assertEqual((overall(r)["applied"], group(r, "source", "greenhouse")["applied"]), (7, 7))

    def test_the_fit_tables_say_they_are_as_scored_now(self):
        titles = {d["key"]: d["title"] for d in outcomes.insights([], TS, 10)["dimensions"]}
        self.assertEqual((titles["tier"], titles["score"]), ("Fit (as scored now)", "Fit score (as scored now)"))

    def test_groups_are_never_ordered_by_their_rate(self):
        rows = many(10, tier="strong") + many(10, tier="other", outcome="interview")
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([g["key"] for g in dim(r, "tier")], ["strong", "other"])
        self.assertEqual([g["reply_rate"] for g in dim(r, "tier")], [0, 100])
        rows = many(12, source="lever") + many(10, source="ashby", outcome="offer") + many(3, source="workday", outcome="offer")
        self.assertEqual([g["key"] for g in dim(outcomes.insights(rows, TS, 10), "source")], ["lever", "ashby", "workday"])

    def test_sources_by_number_of_applications_then_name_unknown_last(self):
        rows = (many(2, source="lever") + many(2, source="ashby") + many(5, source="greenhouse") + many(1, source="")
                + many(4, source=None) + [app(source="  lever  ")])
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([(g["key"], g["label"], g["applied"]) for g in dim(r, "source")],
                         [("greenhouse", "greenhouse", 5), ("lever", "lever", 3), ("ashby", "ashby", 2), ("", "Unknown source", 5)])

    def test_source_text_is_kept_as_it_is_for_the_view_to_escape(self):
        r = outcomes.insights([app(source="<script>alert(1)</script>")], TS, 10)
        self.assertEqual(dim(r, "source")[0]["label"], "<script>alert(1)</script>")

    def test_the_resume_dimension_only_exists_when_a_variant_is_recorded(self):
        self.assertNotIn("variant", [d["key"] for d in outcomes.insights(many(3), TS, 10)["dimensions"]])
        self.assertNotIn("variant", [d["key"] for d in outcomes.insights(many(3, variant=""), TS, 10)["dimensions"]])
        rows = many(2) + many(3, variant="Backend") + many(1, variant="default resume") + many(3, variant="Backend (v2)")
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([d["key"] for d in r["dimensions"]], ["tier", "score", "source", "variant", "volume"])
        self.assertEqual([(g["label"], g["applied"]) for g in dim(r, "variant")],
                         [("Backend", 3), ("Backend (v2)", 3), ("default resume", 1), ("Not recorded", 2)])


class Volume(unittest.TestCase):
    def test_the_overall_line_is_first_and_always_there(self):
        g = dim(outcomes.insights(many(3), TS, 10), "volume")[0]
        self.assertEqual((g["key"], g["label"], g["applied"]), ("all", "All applications", 3))

    def test_week_buckets_split_at_9_10_24_25(self):
        rows = (week("2026-11-23", 9) + week("2026-11-30", 10) + week("2026-12-07", 24) + week("2026-12-14", 25))
        r = outcomes.insights(rows, TS, 10)
        got = [(g["key"], g["label"], g["applied"], g["weeks"]) for g in dim(r, "volume")[1:]]
        self.assertEqual(got, [("1-9", "Weeks with 1-9 sent", 9, 1), ("10-24", "Weeks with 10-24 sent", 34, 2),
                               ("25+", "Weeks with 25 or more sent", 25, 1)])
        self.assertEqual(overall(r)["applied"], 68)

    def test_one_week_more_or_less_moves_the_bucket(self):
        for n, key in ((1, "1-9"), (9, "1-9"), (10, "10-24"), (24, "10-24"), (25, "25+"), (80, "25+")):
            r = outcomes.insights(week("2026-12-08", n), TS, 10)
            self.assertEqual([g["key"] for g in dim(r, "volume")[1:]], [key], n)

    def test_weeks_run_monday_to_sunday(self):
        rows = [app(time="2026-12-13T23:59:59")] * 9 + [app(time="2026-12-14T00:00:00")] * 10
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([(g["key"], g["applied"], g["weeks"]) for g in dim(r, "volume")[1:]], [("1-9", 9, 1), ("10-24", 10, 1)])

    def test_the_week_that_is_not_over_is_left_out_of_the_buckets_but_not_the_overall_line(self):
        rows = week("2026-12-21", 30) + [app(time="2026-12-22T09:00:00")] + week("2026-12-14", 3)
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([(g["key"], g["applied"]) for g in dim(r, "volume")[1:]], [("1-9", 3)])
        self.assertEqual(overall(r)["applied"], 34)

    def test_a_time_in_the_future_or_unreadable_is_in_no_bucket(self):
        rows = [app(time="2027-01-05T12:00:00"), app(time=""), app(time="soon")] + week("2026-12-14", 2)
        r = outcomes.insights(rows, TS, 10)
        self.assertEqual([(g["key"], g["applied"]) for g in dim(r, "volume")[1:]], [("1-9", 2)])
        self.assertEqual(overall(r)["applied"], 5)

    def test_every_application_of_a_busy_week_is_in_the_busy_bucket_with_its_own_outcome(self):
        rows = week("2026-11-16", 25, outcome="rejected") + week("2026-11-09", 4) + week("2026-11-02", 6, outcome="interview")
        r = outcomes.insights(rows, TS, 10)
        by = {g["key"]: g for g in dim(r, "volume")[1:]}
        self.assertEqual((by["25+"]["replied"], by["25+"]["reply_rate"]), (25, 100))
        self.assertEqual((by["1-9"]["applied"], by["1-9"]["replied"], by["1-9"]["reply_rate"]), (10, 6, 60))


class Purity(unittest.TestCase):
    def rows(self):
        return (many(12, outcome="rejected", source="lever", variant="A") + many(8, source="ashby", score=75, tier="stretch")
                + many(5, days=2, source="ashby") + week("2026-12-08", 11) + [app(state="dismissed"), app(status="QUEUED")])

    def test_it_does_not_change_its_input_and_gives_the_same_answer_twice(self):
        rows = self.rows()
        before = copy.deepcopy(rows)
        first = outcomes.insights(rows, TS, 10)
        self.assertEqual(rows, before)
        self.assertEqual(outcomes.insights(rows, TS, 10), first)

    def test_the_order_of_the_rows_does_not_matter(self):
        rows = self.rows()
        self.assertEqual(outcomes.insights(rows, TS, 10), outcomes.insights(list(reversed(rows)), TS, 10))

    def test_rows_with_missing_or_odd_fields_are_counted_not_raised_on(self):
        odd = {"status": "SUBMITTED", "time": None, "outcome": None, "state": None, "tier": object(), "score": "x", "source": None,
               "variant": None}
        r = outcomes.insights([odd, dict(odd, outcome=5, time=12), {"status": "UNCONFIRMED"}], TS, 10)
        self.assertEqual((r["applied"], r["recorded"]), (3, 0))

    def test_it_takes_any_iterable(self):
        rows = self.rows()
        self.assertEqual(outcomes.insights(iter(rows), TS, 10), outcomes.insights(rows, TS, 10))

    def test_the_minimum_of_all_applications_is_twenty(self):
        self.assertEqual(outcomes.MIN_APPLIED, 20)


class AppliedRows(StoreCase):
    COLUMNS = {"job_id", "status", "time", "state", "tier", "score", "source", "outcome", "variant"}

    def log(self, jid, how, source="resume", label="Resume/CV"):
        row = record.answer_row(label, "/home/test/resume.pdf", how, True, True, "file")
        self.assertEqual(row["source"], source)
        self.s.add_application_event(jid, "server", "answer_summary", record.summary_text([row]), record.summary_data([row]))

    def variants(self):
        return {r["job_id"]: r["variant"] for r in self.s.applied_for_insights()}

    def test_only_jobs_whose_latest_row_is_submitted_or_unconfirmed(self):
        a, b, c, d, e, f = self.add([mk(i) for i in range(1, 7)])
        self.s.set_application(a, "SUBMITTED", "sent")
        self.s.set_application(b, "UNCONFIRMED", "no confirmation")
        self.s.set_application(c, "QUEUED", "")
        self.s.set_application(d, "SUBMITTED", "sent")
        self.s.set_application(d, "ERROR", "later run failed")
        self.s.set_application(e, "NEEDS_HUMAN", "missing: Salary")
        self.s.set_application(f, "SUBMITTED", "sent")
        self.s.reject_job(f)
        rows = self.s.applied_for_insights()
        self.assertEqual([(r["job_id"], r["status"]) for r in rows], [(f, "SUBMITTED"), (b, "UNCONFIRMED"), (a, "SUBMITTED")])
        self.assertEqual(rows[0]["state"], "dismissed")

    def test_the_columns_come_from_the_job_and_its_latest_row(self):
        a, b = self.add([mk(1, source="lever", token="globex"), mk(2)], [fit("stretch", 77), fit("strong", 91)])
        self.s.set_application(a, "SUBMITTED", "sent")
        self.s.set_application(b, "UNCONFIRMED", "no confirmation")
        self.s.set_outcome(a, "interview")
        backdate(self.s, a, 12)
        rows = {r["job_id"]: r for r in self.s.applied_for_insights()}
        self.assertEqual(set(rows[a]), self.COLUMNS)
        self.assertEqual((rows[a]["tier"], rows[a]["score"], rows[a]["source"], rows[a]["outcome"], rows[a]["variant"]),
                         ("stretch", 77, "lever", "interview", ""))
        self.assertEqual((rows[b]["tier"], rows[b]["score"], rows[b]["source"], rows[b]["outcome"]), ("strong", 91, "greenhouse", ""))
        self.assertEqual(rows[a]["time"], self.s.application_history(a)[0]["time"])
        self.assertIn(rows[a]["state"], ("new", "seen"))

    def test_the_limit_keeps_the_newest_and_zero_returns_nothing(self):
        ids = self.add([mk(i) for i in range(1, 6)])
        for jid in ids:
            self.s.set_application(jid, "SUBMITTED", "sent")
        self.assertEqual([r["job_id"] for r in self.s.applied_for_insights(limit=2)], [ids[4], ids[3]])
        self.assertEqual(self.s.applied_for_insights(limit=0), [])
        self.assertEqual(len(self.s.applied_for_insights()), 5)

    def test_nothing_applied_is_an_empty_list(self):
        self.add([mk(1)])
        self.assertEqual(self.s.applied_for_insights(), [])

    def test_the_variant_is_read_from_the_log_of_the_application(self):
        a, b, c, d = self.add([mk(i) for i in range(1, 5)])
        for jid in (a, b, c, d):
            self.s.set_application(jid, "SUBMITTED", "sent")
        self.log(a, "resume file (Backend)")
        self.log(b, "resume file (default resume)")
        self.log(c, "resume file")
        self.assertEqual(self.variants(), {a: "Backend", b: "default resume", c: "", d: ""})

    def test_the_newest_log_entry_that_names_a_variant_wins(self):
        (a,) = self.add([mk(1)])
        self.s.set_application(a, "SUBMITTED", "sent")
        self.log(a, "resume file (Backend)")
        self.log(a, "resume file (ML)")
        self.log(a, "resume file")
        self.assertEqual(self.variants(), {a: "ML"})

    def test_a_cover_letter_or_another_row_is_never_taken_for_a_variant(self):
        (a,) = self.add([mk(1)])
        self.s.set_application(a, "SUBMITTED", "sent")
        self.log(a, "cover letter file", label="Cover letter")
        rows = [record.answer_row("Name", "Test User", "profile: name", True, True, "text")]
        self.s.add_application_event(a, "server", "answer_summary", "1 of 1 answers filled", record.summary_data(rows))
        self.assertEqual(self.variants(), {a: ""})

    def test_parentheses_in_the_label_and_hostile_text_come_through_unchanged(self):
        a, b = self.add([mk(1), mk(2)])
        for jid in (a, b):
            self.s.set_application(jid, "SUBMITTED", "sent")
        self.log(a, "resume file (ML (v2))")
        self.log(b, "resume file (<script>alert(1)</script>)")
        self.assertEqual(self.variants(), {a: "ML (v2)", b: "<script>alert(1)</script>"})

    def test_unreadable_log_data_is_ignored_not_raised(self):
        a, b, c, d = self.add([mk(i) for i in range(1, 5)])
        blobs = {a: '{"rows":[{"basis":"resume file (X"', b: '[1,2] "basis":"resume file (',
                 c: '{"rows":[1,"x"],"basis":"resume file ("}', d: '{"rows":[{"source":"profile","basis":"resume file (X)"}]}'}
        for jid, blob in blobs.items():
            self.s.set_application(jid, "SUBMITTED", "sent")
            self.s._conn.execute("INSERT INTO application_events(job_id, time, via, kind, text, data) VALUES(?,?,?,?,?,?)",
                                 (jid, "2026-12-01T10:00:00", "server", "answer_summary", "", blob))
        self.assertEqual(self.variants(), {a: "", b: "", c: "", d: ""})

    def test_the_rows_feed_insights_with_the_resume_dimension(self):
        ids = self.add([mk(i) for i in range(1, 4)])
        for jid in ids:
            self.s.set_application(jid, "SUBMITTED", "sent")
            backdate(self.s, jid, 14)
        self.log(ids[0], "resume file (Backend)")
        self.log(ids[1], "resume file (Backend)")
        self.s.set_outcome(ids[0], "interview")
        r = outcomes.insights(self.s.applied_for_insights(), datetime.now().timestamp(), 10)
        self.assertEqual([(g["label"], g["applied"], g["replied"]) for g in dim(r, "variant")], [("Backend", 2, 1), ("Not recorded", 1, 0)])
        self.assertEqual((r["applied"], r["recorded"]), (3, 1))


if __name__ == "__main__":
    unittest.main()
