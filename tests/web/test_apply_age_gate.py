"""Profile.max_posting_age_days (auto mode skips postings older than this many days; 0 = no limit): the profile field and its form,
engine.too_old against the SQL of apply_candidates / count / coverage on the same rows, the queueing pass, the paths that decide
scope (new jobs of a sweep, released and answered jobs), the submit-time guard and the dashboard line. Fake clock, fake apply API,
no network, nothing is ever submitted anywhere. Fictional companies only."""
from __future__ import annotations

import json
import os
import re
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from jobwatch import engine, guards, paths
from jobwatch.models import POSTING_AGE_LIMITS, Fit, Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _profile_fields as pf
from jobwatch.web.views import dashboard as dv

from tests.web.helpers import Base, WebBase, mk_job
from tests.web.test_applyqueue import QueueBase, ago
from tests.web.test_question_queue import NIGHT, QuestionQueueBase

UTC = timezone.utc
FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SECOND, HOUR, DAY = timedelta(seconds=1), timedelta(hours=1), timedelta(days=1)


def utc_text(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(FORMAT)


def limited(days=30, scope="all", **kw) -> Profile:
    p = Profile(max_apply_per_day=50, auto_scope=scope, max_posting_age_days=days, **kw)
    engine.set_auto_mode(p, "auto")
    return p


def put(store, i, posted="", company=None, fit=None, title="Backend Engineer") -> int:
    job = mk_job(i, title, token="co%d" % i, company=company or "Firm %d" % i)
    job.posted = posted
    return store.upsert_jobs([job], [fit or Fit("strong", 90)])[0]


def set_dates(store, jid, posted_ts="", first_seen=None, sort_date=None) -> None:
    sets, args = ["posted_ts=?", "posted_conf='exact'" if posted_ts else "posted_conf='unknown'", "sort_date=?"], [posted_ts]
    args.append(posted_ts if sort_date is None else sort_date)
    if first_seen is not None:
        sets.append("first_seen=?")
        args.append(first_seen)
    with store._tx() as db:
        db.execute("UPDATE jobs SET " + ", ".join(sets) + " WHERE id=?", args + [jid])


def srcs():
    return engine._applyable_sources()


class Helpers(unittest.TestCase):
    def test_off_by_default_and_clamped_to_its_limits(self):
        self.assertEqual((Profile().max_posting_age_days, POSTING_AGE_LIMITS), (0, (0, 365)))
        for given, want in ((0, 0), (1, 1), (30, 30), (365, 365), (366, 365), (100000, 365), (-1, 0), ("45", 45), (12.9, 12),
                            ("many", 0), (None, 0), ([5], 0), (float("nan"), 0), (float("inf"), 0), (float("-inf"), 0), (True, 0), (False, 0)):
            self.assertEqual(engine.max_posting_age(Profile(max_posting_age_days=given)), want, given)
        self.assertEqual(engine.max_posting_age(object()), 0)

    def test_the_limit_counts_whole_utc_days(self):
        now = datetime(2026, 12, 28, 23, 59, 59, tzinfo=UTC).timestamp()
        self.assertEqual(engine.posted_since(Profile(max_posting_age_days=30), now), "2026-11-28T00:00:00Z")
        self.assertEqual(engine.posted_since(Profile(max_posting_age_days=1), now), "2026-12-27T00:00:00Z")
        self.assertEqual(engine.posted_since(Profile(max_posting_age_days=365), now), "2025-12-28T00:00:00Z")
        self.assertIsNone(engine.posted_since(Profile(), now))
        self.assertIsNone(engine.posted_since(Profile(max_posting_age_days=30), 1e30))
        self.assertIsNone(engine.posted_since(Profile(max_posting_age_days=30), None))

    def test_too_old_reads_the_posting_time_then_first_seen_and_never_raises(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC).timestamp()
        p = Profile(max_posting_age_days=30)
        self.assertTrue(engine.too_old({"posted_ts": "2026-11-27T23:59:59Z"}, p, now))
        self.assertFalse(engine.too_old({"posted_ts": "2026-11-28T00:00:00Z"}, p, now))
        self.assertFalse(engine.too_old({"posted_ts": "2027-02-01T00:00:00Z"}, p, now))            # in the future
        self.assertTrue(engine.too_old({"posted_ts": "", "first_seen": "2026-11-27T23:59:59Z"}, p, now))
        self.assertTrue(engine.too_old({"first_seen": "2020-01-01T00:00:00"}, p, now))
        self.assertTrue(engine.too_old({"posted_ts": "2020-01-01T00:00:00Z", "first_seen": "2026-12-28T00:00:00"}, p, now))
        for row in ({}, {"posted_ts": None, "first_seen": None}, {"posted_ts": "not a date", "first_seen": "nor this"},
                    {"posted_ts": 12, "first_seen": 5}, {"posted_ts": "2020-01-01"}, None, "text"):
            self.assertFalse(engine.too_old(row, p, now), row)
        self.assertFalse(engine.too_old({"posted_ts": "2001-01-01T00:00:00Z"}, Profile(), now))       # no limit
        self.assertFalse(engine.too_old({"posted_ts": "2001-01-01T00:00:00Z"}, p, "soon"))

    def test_the_scope_arguments_carry_the_cutoff_at_the_engine_clock(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC).timestamp()
        with mock.patch.object(engine, "clock", lambda: now):
            self.assertEqual(engine._scope_args(limited(10))["posted_since"], "2026-12-18T00:00:00Z")
            self.assertIsNone(engine._scope_args(limited(0))["posted_since"])
        with mock.patch.object(engine, "clock", lambda: now + 3 * 86400):
            self.assertEqual(engine._scope_args(limited(10))["posted_since"], "2026-12-21T00:00:00Z")


class ProfileStorage(Base):
    def old_profile(self):
        old = Profile().asdict()
        del old["max_posting_age_days"]
        return old

    def test_saved_limit_loads_back(self):
        for days in (0, 1, 30, 365):
            engine.save_profile(Profile(max_posting_age_days=days))
            self.assertEqual(engine.load_profile().max_posting_age_days, days)
            self.assertEqual(json.loads(paths.profile_path().read_text(encoding="utf-8"))["max_posting_age_days"], days)

    def test_an_old_profile_without_the_key_loads_as_off(self):
        paths.profile_path().write_text(json.dumps(self.old_profile()), encoding="utf-8")
        self.assertEqual(engine.load_profile().max_posting_age_days, 0)

    def test_invalid_values_fall_back_to_off_and_out_of_range_ones_are_clamped(self):
        old = self.old_profile()
        for given, want in (("bogus", 0), (None, 0), ([30], 0), ({"a": 1}, 0), ("", 0), (-7, 0), (366, 365), (99999, 365),
                            (45, 45), ("45", 45), (45.9, 45), (True, 0), (False, 0)):
            paths.profile_path().write_text(json.dumps(dict(old, max_posting_age_days=given)), encoding="utf-8")
            self.assertEqual(engine.load_profile().max_posting_age_days, want, given)
        for literal in ("Infinity", "-Infinity", "NaN"):
            text = json.dumps(old)[:-1] + ', "max_posting_age_days": %s}' % literal
            paths.profile_path().write_text(text, encoding="utf-8")
            self.assertEqual(engine.load_profile().max_posting_age_days, 0, literal)

    def test_the_other_fields_survive_an_invalid_limit(self):
        paths.profile_path().write_text(json.dumps(dict(self.old_profile(), max_posting_age_days="x", yoe=7.5)), encoding="utf-8")
        self.assertEqual(engine.load_profile().yoe, 7.5)


class FormView(unittest.TestCase):
    def test_profile_form_carries_a_valid_limit(self):
        for given, want in ((30, 30), (0, 0), (400, 365), (-3, 0), ("x", 0), (None, 0), (True, 0), (float("inf"), 0)):
            self.assertEqual(pf.profile_form(Profile(max_posting_age_days=given), "auto").max_posting_age_days, want, given)
        self.assertEqual(pf.profile_form(object(), "auto").max_posting_age_days, 0)


class ProfilePage(WebBase):
    def form(self, **over):
        p = engine.load_profile()
        data = {"yoe": str(p.yoe), "current_title": p.current_title, "families": list(p.families),
                "locations": ", ".join(p.locations), "auto_mode": "off", "max_apply_per_day": "10", "auto_min_score": "70",
                "auto_scope": p.auto_scope, "allow_remote": "1"}
        data.update(over)
        return data

    def saved(self):
        return engine.load_profile().max_posting_age_days

    def test_the_form_shows_the_field_with_its_plain_helper_text(self):
        status, _h, body = self.get("/profile")
        self.assertEqual(status, 200)
        tag = re.search(r'<input[^>]*name="max_posting_age_days"[^>]*>', body).group(0)
        for want in ('type="number"', 'value="0"', 'min="0"', 'max="365"'):
            self.assertIn(want, tag)
        self.assertIn("Skip postings older than this many days when applying automatically. 0 means no limit. Postings with "
                      "no date count from the day jobwatch first saw them.", body)

    def test_it_saves_and_shows_the_saved_value(self):
        self.assertEqual(self.post("/profile", self.form(max_posting_age_days="30"))[0], 303)
        self.assertEqual(self.saved(), 30)
        self.assertIn('value="30"', re.search(r'<input[^>]*name="max_posting_age_days"[^>]*>', self.get("/profile")[2]).group(0))
        self.post("/profile", self.form(max_posting_age_days="0"))
        self.assertEqual(self.saved(), 0)

    def test_out_of_range_numbers_are_clamped(self):
        for sent, want in (("9999", 365), ("366", 365), ("-4", 0), ("12.9", 12), (" 21 ", 21), ("1e2", 100)):
            self.post("/profile", self.form(max_posting_age_days=sent))
            self.assertEqual(self.saved(), want, sent)

    def test_a_missing_or_tampered_value_keeps_the_saved_one(self):
        engine.update_profile(lambda p: setattr(p, "max_posting_age_days", 14))
        for sent in ("abc", "", "nan", "inf", "-inf", "1e400", "<script>", "1,5", "30 days"):
            self.assertEqual(self.post("/profile", self.form(max_posting_age_days=sent))[0], 303)
            self.assertEqual(self.saved(), 14, sent)
        self.post("/profile", self.form())                                   # a form without the field
        self.assertEqual(self.saved(), 14)

    def test_the_dashboard_line_names_the_limit_only_when_it_is_set(self):
        engine.update_profile(lambda p: setattr(p, "auto_scope", "strong"))
        self.add_job(1, "Backend Engineer")
        self.assertIn("Applying to: Strong fits only.", self.get("/")[2])
        engine.update_profile(lambda p: setattr(p, "max_posting_age_days", 14))
        self.assertIn("Applying to: Strong fits only, posted within the last 14 days.", self.get("/")[2])


class DashboardLine(unittest.TestCase):
    def line(self, **kw) -> str:
        vm = dv.DashboardVM(now=time.time(), apply=dv.ApplyState("auto", **kw))
        return str(dv.render(Ctx(token="tok", path="/"), vm))

    def test_one_short_clause_when_a_limit_is_set(self):
        self.assertIn("Applying to: Strong fits only.", self.line(scope="strong"))
        self.assertIn("Applying to: Strong fits only.", self.line(scope="strong", max_age=0))
        self.assertIn("Applying to: Strong and stretch fits, posted within the last 30 days.", self.line(scope="stretch", max_age=30))
        self.assertIn("Applying to: Strong fits only, posted within the last day.", self.line(scope="strong", max_age=1))
        self.assertIn("best fit first, posted within the last 7 days.", self.line(scope="all", max_age=7))

    def test_without_a_scope_there_is_no_line_at_all(self):
        self.assertNotIn("Applying to:", self.line(max_age=30))


class SqlAndPythonAgree(Base):
    """The same rows, asked of engine.too_old and of the SQL of apply_candidates, count_apply_candidates and coverage."""

    def setUp(self):
        super().setUp()
        self.now = time.time()
        patch = mock.patch.object(engine, "clock", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)
        self.profile = limited(30)
        self.since = engine.posted_since(self.profile, self.now)
        self.start = datetime.strptime(self.since, FORMAT).replace(tzinfo=UTC)
        engine._coverage_cache.clear()

    def use_timezone(self, name):
        old = os.environ.get("TZ")
        os.environ["TZ"] = name
        time.tzset()

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)

    def build(self):
        s, now = self.start, datetime.fromtimestamp(self.now, UTC)
        east, west = timezone(timedelta(hours=5, minutes=30)), timezone(timedelta(hours=-5))
        dated = [
            ("first second of the boundary day", utc_text(s), False),
            ("last second before it", utc_text(s - SECOND), True),
            ("last second of the boundary day", utc_text(s + DAY - SECOND), False),
            ("date only, the boundary day", s.strftime("%Y-%m-%d"), False),
            ("date only, the day before", (s - DAY).strftime("%Y-%m-%d"), True),
            ("an offset east: still the boundary date there, an hour too early in UTC", (s - HOUR).astimezone(east).isoformat(), True),
            ("an offset west: the day before there, an hour late in UTC", (s + HOUR).astimezone(west).isoformat(), False),
            ("an offset without a colon", (s - HOUR).astimezone(east).strftime("%Y-%m-%dT%H:%M:%S%z"), True),
            ("epoch seconds on the boundary", str(int(s.timestamp())), False),
            ("epoch seconds just before it", str(int(s.timestamp()) - 1), True),
            ("posted just now", utc_text(now), False),
            ("posted an hour from now", utc_text(now + HOUR), False),
            ("dated three days ahead (read as unknown)", utc_text(now + 3 * DAY), False),
            ("no date at all", "", False),
            ("text that is no date", "soon", False),
            ("a year old", utc_text(now - 365 * DAY), True),
            ("an old posting that was only found now", utc_text(now - 90 * DAY), True),
        ]
        rows = [(label, put(self.store, i, posted), old) for i, (label, posted, old) in enumerate(dated, 1)]
        i = len(rows) + 1
        local = lambda dt: dt.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")   # noqa: E731
        undated = [
            ("undated, first seen 90 days ago", local(now - 90 * DAY), utc_text(now - 90 * DAY), True),
            ("undated, first seen on the boundary", local(s), utc_text(s), False),
            ("undated, first seen a second before it", local(s - SECOND), utc_text(s - SECOND), True),
            ("undated, first seen with a Z", utc_text(s - SECOND), utc_text(s - SECOND), True),
            ("no dates stored at all", "", "", False),
            ("no posting date and a first seen that is no date", "yesterday-ish", "", False),
        ]
        for label, first_seen, sort_date, old in undated:
            jid = put(self.store, i)
            set_dates(self.store, jid, "", first_seen, sort_date)
            rows.append((label, jid, old))
            i += 1
        jid = put(self.store, i, utc_text(now - 90 * DAY))
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET first_seen=? WHERE id=?", (local(now), jid))
        rows.append(("posted long ago, first seen today: the posting time wins", jid, True))
        return rows

    def check(self):
        rows = self.build()
        args = engine._scope_args(self.profile)
        self.assertEqual(args["posted_since"], self.since)
        got = {r["id"] for r in self.store.apply_candidates(srcs(), **args)}
        for label, jid, old in rows:
            self.assertEqual(engine.too_old(self.store.get_job(jid), self.profile, self.now), old, ("python", label))
            self.assertEqual(jid not in got, old, ("sql", label))
        self.assertEqual(got, {jid for _l, jid, old in rows if not old})
        self.assertEqual(self.store.count_apply_candidates(srcs(), **args), len(got))
        n_old = sum(old for _l, _j, old in rows)
        cover = {r["key"]: r["count"] for r in engine.coverage(self.store, self.profile)}
        self.assertEqual((cover["outside"], cover["ready"]), (n_old, len(rows) - n_old))
        self.assertEqual(sum(cover.values()), len(rows))
        off = engine._scope_args(limited(0))
        self.assertEqual({r["id"] for r in self.store.apply_candidates(srcs(), **off)}, {jid for _l, jid, _o in rows})
        for _l, jid, _o in rows:
            self.store.set_application(jid, "QUEUED", "")
        latest = {r["job_id"]: r for r in self.store.latest_applications()}
        for label, jid, old in rows:
            self.assertEqual(engine.too_old(latest[jid], self.profile, self.now), old, ("queue row", label))
            self.assertFalse(engine.too_old(latest[jid], limited(0), self.now), label)

    def test_in_utc(self):
        self.use_timezone("UTC")
        self.check()

    def test_west_of_utc(self):
        self.use_timezone("America/Los_Angeles")
        self.check()

    def test_east_of_utc(self):
        self.use_timezone("Asia/Kolkata")
        self.check()


class QueueingAndCounts(Base):
    def setUp(self):
        super().setUp()
        s = self.store
        self.fresh = put(s, 1, ago(days=2), "Acme Corp")
        self.month = put(s, 2, ago(days=29, hours=2), "Globex")
        self.older = put(s, 3, ago(days=33), "Initech")
        self.ancient = put(s, 4, ago(days=400), "Firm 4")
        self.undated = put(s, 5, "", "Firm 5")
        self.undated_old = put(s, 6, "", "Firm 6")
        set_dates(s, self.undated_old, "", "2020-01-01T00:00:00", "2019-12-31T18:30:00Z")
        self.all = {self.fresh, self.month, self.older, self.ancient, self.undated, self.undated_old}
        engine._coverage_cache.clear()

    def ids(self, profile):
        return {r["id"] for r in self.store.apply_candidates(srcs(), **engine._scope_args(profile))}

    def test_old_postings_are_candidates_only_when_there_is_no_limit(self):
        self.assertEqual(self.ids(limited(0)), self.all)
        self.assertEqual(self.ids(Profile(auto_scope="all")), self.all)
        self.assertEqual(self.ids(limited(30)), {self.fresh, self.month, self.undated})
        self.assertEqual(self.ids(limited(7)), {self.fresh, self.undated})
        self.assertEqual(self.ids(limited(365)), {self.fresh, self.month, self.older, self.undated})

    def test_the_count_and_the_start_page_agree_with_the_candidates(self):
        for days, n in ((0, 6), (30, 3), (7, 2), (365, 4)):
            p = limited(days)
            self.assertEqual(self.store.count_apply_candidates(srcs(), **engine._scope_args(p)), n, days)
            self.assertEqual(engine.journey(self.store, p)["counts"]["applyable_strong"], n, days)

    def test_retries_are_held_to_the_limit_too(self):
        self.store.set_application(self.older, "ERROR", "stopped")
        self.store.set_application(self.month, "ERROR", "stopped")
        later = "2999-01-01T00:00:00"
        got = {r["id"] for r in self.store.apply_candidates(srcs(), retry_before=later, **engine._scope_args(limited(30)))}
        self.assertEqual(got, {self.fresh, self.month, self.undated})
        got = {r["id"] for r in self.store.apply_candidates(srcs(), retry_before=later, **engine._scope_args(limited(0)))}
        self.assertEqual(got, self.all)

    def test_every_job_lands_in_exactly_one_coverage_row(self):
        s = self.store
        s.set_application(put(s, 7, ago(days=90), "Firm 7"), "SUBMITTED", "auto-submitted")          # old, but already sent
        s.set_job_state(put(s, 8, ago(days=90), "Firm 8"), "dismissed")                              # counted nowhere
        put(s, 9, ago(days=90), "Firm 9", Fit("other", 20, reasons=["location: Paris", "level not stated"]))    # filters
        put(s, 10, ago(days=90), "Firm 10", Fit("excluded", 0))                                        # counted nowhere
        s.set_verdict(put(s, 11, ago(days=90), "Firm 11"), "alert", "x")                                # old: outside comes first
        universe = s.count_jobs(tiers=["strong", "stretch", "other"]) - s.count_jobs(
            tiers=["strong", "stretch", "other"], states=["dismissed", "applied_manually"])
        for days in (0, 30, 7):
            engine._coverage_cache.clear()
            rows = {r["key"]: r["count"] for r in engine.coverage(s, limited(days))}
            self.assertEqual(sum(rows.values()), universe, days)
            self.assertEqual(rows["filters"], 1, days)
            self.assertEqual(rows["by_you"] + rows["auto_submitted"], 1, days)
        engine._coverage_cache.clear()
        off = {r["key"]: r["count"] for r in engine.coverage(s, limited(0))}
        engine._coverage_cache.clear()
        month = {r["key"]: r["count"] for r in engine.coverage(s, limited(30))}
        self.assertEqual((off["outside"], off["unfillable"], off["ready"]), (0, 1, 6))
        self.assertEqual((month["outside"], month["unfillable"], month["ready"]), (4, 0, 3))

    def test_the_open_jobs_of_a_company_follow_the_same_limit(self):
        s = self.store
        a = put(s, 20, ago(days=2), "Firm 20")
        b = put(s, 21, ago(days=80), "Firm 20")
        args = engine._scope_args(limited(30))
        self.assertEqual([r["id"] for r in s.coverage_open_jobs(srcs(), {"firm 20"}, **args)], [a])
        off = engine._scope_args(limited(0))
        self.assertEqual({r["id"] for r in s.coverage_open_jobs(srcs(), {"firm 20"}, **off)}, {a, b})

    def test_the_cached_numbers_follow_the_limit(self):
        now = time.time()
        with mock.patch.object(engine, "clock", lambda: now):
            off = {r["key"]: r["count"] for r in engine.coverage(self.store, limited(0))}
            on = {r["key"]: r["count"] for r in engine.coverage(self.store, limited(30))}
        self.assertEqual((off["outside"], on["outside"]), (0, 3))


class TheQueueingPass(QueueBase):
    def test_a_pass_queues_the_fresh_job_and_leaves_the_old_one(self):
        self.store.set_setting("apply_workers", 1)
        fresh = self.strong(1, "Acme Corp", posted=ago(days=3))
        old = self.strong(2, "Globex", posted=ago(days=90))
        p = limited(30)
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual((r["queued"], self.rec.order()), (1, [fresh]))
        self.assertEqual(self.status_of(old), "")
        self.assertEqual(engine.kick_auto_apply(self.store, p, wait=None)["reason"], "No new jobs that can be applied to automatically yet.")
        engine.save_profile(limited(0))
        r = engine.kick_auto_apply(self.store, limited(0), wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual((r["queued"], self.rec.order()), (1, [fresh, old]))

    def test_a_job_that_aged_out_while_it_waited_is_skipped_with_a_plain_reason(self):
        jid = self.strong(1, "Acme Corp", posted=ago(days=25))
        p = limited(30)
        engine.save_profile(p)
        now = time.time()
        with mock.patch.object(engine, "clock", lambda: now):
            self.assertEqual([r["id"] for r in self.store.apply_candidates(srcs(), **engine._scope_args(p))], [jid])
        with mock.patch.object(engine, "clock", lambda: now + 10 * 86400):
            self.auto(jid)
            self.assertTrue(engine.APPLY.wait_idle(10))
        job = self.store.get_job(jid)
        self.assertEqual(job["app_status"], "SKIPPED")
        self.assertEqual(job["app_note"], "too old to apply to automatically (posted more than 30 day(s) ago)")
        self.assertEqual(self.rec.calls, [])

    def test_a_job_you_answered_still_goes_out_when_it_is_old(self):
        jid = self.strong(1, "Acme Corp", posted=ago(days=90))
        engine.save_profile(limited(30))
        engine.APPLY.submit(self.store, jid, auto_submit=True, origin="answered")
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order(), [jid])
        self.assertEqual(self.status_of(jid), "SUBMITTED")

    def test_a_job_you_answered_that_waited_for_room_is_sent_when_it_aged_past_the_limit(self):
        self.store.set_setting("apply_workers", 1)
        answered = self.strong(1, "Acme Corp", posted=ago(days=90))
        self.store.set_application(answered, "NEEDS_HUMAN", engine.ANSWERED_NOTE)
        waiting = self.strong(2, "Globex", posted=ago(days=90))
        self.store.set_application(waiting, "NEEDS_HUMAN", engine.NO_RUNNER_NOTE)
        p = limited(30)
        engine.save_profile(p)
        r = engine.kick_auto_apply(self.store, p, wait=None)
        engine.APPLY.wait_idle(10)
        self.assertEqual((r["queued"], self.rec.order()), (1, [answered]))
        self.assertEqual(self.status_of(answered), "SUBMITTED")
        self.assertEqual(self.status_of(waiting), "NEEDS_HUMAN")

    def test_a_job_you_answered_goes_to_jobwatch_s_browser_not_to_the_extension_when_it_is_too_old(self):
        row = {"id": 1, "source": "greenhouse", "company": "Acme Corp", "title": "Backend Engineer", "tier": "strong", "score": 90}
        with mock.patch.object(engine, "_route", return_value="ext"), mock.patch.object(engine, "_send_ext", return_value="queued") as ext, \
                mock.patch.object(engine.APPLY, "submit", return_value=True) as submit:
            self.assertEqual(engine._send(self.store, dict(row), "auto", priority=True, origin="answered"), "queued")
            self.assertEqual((ext.call_count, submit.call_args.kwargs["origin"]), (0, "answered"))
            self.assertEqual(engine._send(self.store, dict(row, id=2), "auto"), "queued")
            self.assertEqual(ext.call_count, 1)


class SubmitTimeGuard(Base):
    def check(self, jid, p, now=None, **kw):
        kw = dict(dict(store=self.store, auto=True, live=False), **kw)
        return guards.recheck(self.store.get_job(jid), p, {}, time.time() if now is None else now, **kw)

    def old_job(self, days=90, i=1):
        jid = self.add_job(i, "Backend Engineer")
        set_dates(self.store, jid, ago(days=days))
        return jid

    def test_a_queued_job_that_is_too_old_now_is_skipped(self):
        jid = self.old_job()
        v = self.check(jid, limited(30))
        self.assertEqual((v.ok, v.code, guards.status_for(v.code)), (False, "posting_too_old", "SKIPPED"))
        self.assertEqual(v.reason, "too old to apply to automatically (posted more than 30 day(s) ago)")
        self.assertTrue(self.check(jid, limited(0)).ok)
        self.assertTrue(self.check(jid, limited(365)).ok)
        self.assertTrue(self.check(self.old_job(10, 2), limited(30)).ok)

    def test_the_age_is_judged_at_the_time_the_guard_runs(self):
        jid = self.add_job(1, "Backend Engineer")
        base = datetime.now(UTC)
        set_dates(self.store, jid, utc_text(base - 25 * DAY))
        self.assertTrue(self.check(jid, limited(30), base.timestamp()).ok)
        self.assertEqual(self.check(jid, limited(30), (base + 10 * DAY).timestamp()).code, "posting_too_old")

    def test_a_job_without_a_posting_date_counts_from_the_day_it_was_first_seen(self):
        jid = self.add_job(1, "Backend Engineer")
        set_dates(self.store, jid, "", "2020-01-01T00:00:00", "2019-12-31T18:30:00Z")
        v = self.check(jid, limited(30))
        self.assertEqual((v.code, v.reason), ("posting_too_old", "too old to apply to automatically (first seen more than 30 day(s) ago)"))
        set_dates(self.store, jid, "", datetime.now().isoformat(timespec="seconds"), utc_text(datetime.now(UTC)))
        self.assertTrue(self.check(jid, limited(30)).ok)

    def test_a_job_you_sent_or_answered_yourself_is_not_held_to_the_limit(self):
        jid = self.old_job()
        self.assertTrue(self.check(jid, limited(30), auto=False).ok)
        self.assertTrue(self.check(jid, limited(30), auto=False, answered=True).ok)

    def test_the_excluded_word_still_comes_first(self):
        jid = self.old_job()
        self.assertEqual(self.check(jid, limited(30, exclude_words=["backend"])).code, "excluded_word")


class NewJobsOfASweep(Base):
    def ctx(self, p):
        return engine._Ctx(self.store, p, lambda *a, **k: None, None)

    def test_a_new_job_posted_before_the_limit_is_not_cleared_for_auto_apply(self):
        row = {"id": 1, "source": "greenhouse", "company": "Acme Corp", "title": "Platform Engineer", "tier": "stretch", "score": 50}
        old = dict(row, posted_ts=ago(days=90), first_seen=datetime.now().isoformat(timespec="seconds"))
        fresh = dict(row, posted_ts=ago(days=3))
        with mock.patch.object(engine, "_room", return_value=5):
            self.assertFalse(engine._may_auto_apply(self.ctx(limited(30)), dict(old, company="Globex")))
            self.assertTrue(engine._may_auto_apply(self.ctx(limited(0)), dict(old, company="Initech")))
            self.assertTrue(engine._may_auto_apply(self.ctx(limited(30)), dict(fresh, company="Firm 4")))
            self.assertTrue(engine._may_auto_apply(self.ctx(limited(30)), dict(row, company="Firm 5")))      # no date at all


class ReleasedJobs(Base):
    def park(self, i, note, days, company):
        jid = put(self.store, i, ago(days=days), company)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def test_a_job_that_is_too_old_is_not_released_back_to_the_queue_unless_you_answered_it(self):
        old = self.park(1, engine.ANSWERED_NOTE, 90, "Acme Corp")
        fresh = self.park(2, engine.ANSWERED_NOTE, 3, "Globex")
        no_runner = self.park(3, engine.NO_RUNNER_NOTE, 90, "Initech")
        engine.save_profile(limited(30))
        got = {r["job_id"] for r in engine._released(self.store, engine.load_profile(), "auto")}
        self.assertEqual(got, {old, fresh})
        engine.save_profile(limited(0))
        got = {r["job_id"] for r in engine._released(self.store, engine.load_profile(), "auto")}
        self.assertEqual(got, {old, fresh, no_runner})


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

    def answered(self, profile, days, company="Acme Corp", title="Backend Engineer"):
        engine.save_profile(profile)
        jid = put(self.store, len(self.sent) + 1, ago(days=days), company, title=title)
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Night shifts? [unknown question]")
        return jid, engine.requeue_answered(self.store, [(jid, [])])

    def test_an_old_job_you_answered_goes_out_as_yours_in_auto_mode(self):
        jid, res = self.answered(limited(30), 90)
        self.assertEqual(res["queued"], [jid])
        kw = dict(self.sent)[jid]
        self.assertEqual((kw["auto_submit"], kw["origin"], kw["priority"]), (True, "answered", True))

    def test_the_same_job_within_the_limit_goes_the_usual_way(self):
        jid, res = self.answered(limited(30), 3)
        self.assertEqual(dict(self.sent)[jid]["origin"], "auto")
        jid, res = self.answered(limited(0), 90, "Globex")
        self.assertEqual(dict(self.sent)[jid]["origin"], "auto")

    def test_in_review_mode_an_old_job_is_filled_for_you_and_never_submitted(self):
        p = limited(30)
        engine.set_auto_mode(p, "review")
        jid, res = self.answered(p, 90)
        self.assertEqual(res["queued"], [jid])
        kw = dict(self.sent)[jid]
        self.assertEqual((kw["auto_submit"], kw["origin"]), (False, "ui"))

    def test_an_excluded_word_still_ends_it_skipped(self):
        jid, res = self.answered(limited(30, exclude_words=["backend"]), 90)
        self.assertEqual((res["skipped"], res["queued"], self.sent), ([jid], [], []))
        self.assertEqual(self.store.get_job(jid)["app_status"], "SKIPPED")

    def test_a_company_you_are_not_interested_in_still_ends_it_skipped(self):
        self.store.suppress_company("Acme Corp")
        jid, res = self.answered(limited(30), 90)
        self.assertEqual((res["skipped"], self.sent), ([jid], []))


class ParkedJobs(QuestionQueueBase):
    NIGHT_RULE = {"match": re.escape("are you willing to work night shifts?"), "answer": "Yes", "kind": "select"}

    def parked(self, i, company, days):
        jid = self.park(i, company, [NIGHT], ext=False)
        set_dates(self.store, jid, ago(days=days))
        return jid

    def test_a_saved_answer_sends_a_job_on_again_only_within_the_limit(self):
        old = self.parked(1, "Acme Corp", 90)
        fresh = self.parked(2, "Globex", 3)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        engine.update_profile(lambda p: setattr(p, "max_posting_age_days", 30))
        self.assertEqual(engine.unpark_answered(self.store), [fresh])
        self.assertEqual(self.status_of(old), "NEEDS_HUMAN")

    def test_a_job_the_linkedin_lane_claims_is_held_to_the_limit_too(self):
        old = self.parked(1, "Acme Corp", 90)
        fresh = self.parked(2, "Globex", 3)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        engine.update_profile(lambda p: setattr(p, "max_posting_age_days", 30))
        __import__("jobwatch.sessionlane", fromlist=["x"]).set_auto(self.store, True)     # opt-in (Settings, Advanced)
        with mock.patch.object(engine, "_li_claims", return_value=True):
            self.assertEqual(engine.unpark_answered(self.store), [fresh])
        self.assertEqual(self.status_of(old), "NEEDS_HUMAN")

    def test_without_a_limit_both_go(self):
        old = self.parked(1, "Acme Corp", 90)
        fresh = self.parked(2, "Globex", 3)
        self.apply.answers["rules"] = [dict(self.NIGHT_RULE)]
        self.assertEqual(sorted(engine.unpark_answered(self.store)), sorted([old, fresh]))


if __name__ == "__main__":
    unittest.main()
