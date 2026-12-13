"""posting_time tests: pure functions with a fixed `now`, no I/O."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone

from jobwatch import posting_time as pt
from jobwatch.posting_time import PostedTime, age_days, normalize, recency, sort_key, to_iso

UTC = timezone.utc
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
IST = timezone(timedelta(hours=5, minutes=30))
PST = timezone(timedelta(hours=-8))


def n(v, **kw):
    kw.setdefault("now", NOW)
    return normalize(v, **kw)


class Normalize(unittest.TestCase):
    def check(self, value, iso, conf, **kw):
        got = n(value, **kw)
        self.assertEqual((to_iso(got), got.confidence), (iso, conf), repr(value))
        if got.dt is not None:
            self.assertEqual(got.dt.utcoffset(), timedelta(0))

    def test_iso_with_zone_offsets_and_fractions(self):
        self.check("2026-12-02T23:54:11-08:00", "2026-12-03T07:54:11Z", "exact")
        self.check("2026-12-03T05:24:11+05:30", "2026-12-02T23:54:11Z", "exact")
        self.check("2026-12-03T05:24:11+0530", "2026-12-02T23:54:11Z", "exact")
        self.check("2026-12-02T23:54:11.102Z", "2026-12-02T23:54:11Z", "exact")
        self.check("2026-12-02T23:54:11,5+00:00", "2026-12-02T23:54:11Z", "exact")
        self.check("2026-12-09 10:27:30 UTC", "2026-12-09T10:27:30Z", "exact")
        self.check("2026-12-09T10:27", "2026-12-09T10:27:00Z", "exact")
        self.check("2026-12-09T10:27:30Z trailing text", "2026-12-09T10:27:30Z", "exact")

    def test_date_only_forms(self):
        self.check("2026-12-08", "2026-12-08", "date_only")
        self.check("December  8, 2026", "2026-12-08", "date_only")
        self.check("March 5, 2026", "2026-03-05", "date_only")
        self.check("Dec 8, 2026", "2026-12-08", "date_only")
        self.check("8 December 2026", "2026-12-08", "date_only")
        self.check(date(2026, 12, 8), "2026-12-08", "date_only")
        self.assertEqual(n("2026-12-08").dt, datetime(2026, 12, 8, tzinfo=UTC))

    def test_rfc_2822(self):
        self.check("Wed, 02 Dec 2026 23:54:11 -0800", "2026-12-03T07:54:11Z", "exact")
        self.check("Mon, 07 Dec 2026 11:31:06 +0100", "2026-12-07T10:31:06Z", "exact")
        self.check("Wed, 02 Dec 2026 23:54:11 GMT", "2026-12-02T23:54:11Z", "exact")

    def test_epoch_seconds_and_milliseconds(self):
        for v in (1797091565, 1797091565.0, "1797091565", "1797091565000", 1797091565000, "1797091565.25"):
            self.check(v, "2026-12-12T16:06:05Z", "exact")

    def test_relative_text(self):
        self.check("just now", "2026-12-13T12:00:00Z", "inferred")
        self.check("Posted Today", "2026-12-13T12:00:00Z", "inferred")
        self.check("Posted Yesterday", "2026-12-12T12:00:00Z", "inferred")
        self.check("a day ago", "2026-12-12T12:00:00Z", "inferred")
        self.check("an hour ago", "2026-12-13T11:00:00Z", "inferred")
        self.check("15 minutes ago", "2026-12-13T11:45:00Z", "inferred")
        self.check("5 hours ago", "2026-12-13T07:00:00Z", "inferred")
        self.check("Posted 3 Days Ago", "2026-12-10T12:00:00Z", "inferred")
        self.check("2 weeks ago", "2026-11-29T12:00:00Z", "inferred")
        self.check("3 months ago", "2026-09-14T12:00:00Z", "inferred")
        self.check("Posted 30+ Days Ago", "2026-11-13T12:00:00Z", "inferred")    # a lower bound on the age

    def test_naive_values_are_utc_unless_a_source_zone_is_given(self):
        self.check("2026-11-29T18:56:57", "2026-11-29T18:56:57Z", "exact")
        self.check("2026-11-29T18:56:57", "2026-11-29T13:26:57Z", "exact", source_tz=IST)
        self.check(datetime(2026, 11, 29, 18, 56, 57), "2026-11-29T18:56:57Z", "exact")
        self.check(datetime(2026, 11, 29, 18, 56, 57), "2026-11-30T02:56:57Z", "exact", source_tz=PST)
        self.check("2026-11-29T18:56:57+00:00", "2026-11-29T18:56:57Z", "exact", source_tz=IST)   # explicit zone wins
        self.check(datetime(2026, 11, 29, 18, 0, tzinfo=IST), "2026-11-29T12:30:00Z", "exact")
        self.assertEqual(to_iso(normalize("1 hour ago", now=datetime(2026, 12, 13, 12, 0))), "2026-12-13T11:00:00Z")

    def test_future_dates_are_clamped(self):
        self.check("2026-12-15T00:00:00Z", "", "unknown")
        self.check("2099-01-01", "", "unknown")
        self.check("2026-12-13T18:00:00Z", "2026-12-13T12:00:00Z", "exact")     # small clock skew: treated as now
        self.check("2026-12-14", "2026-12-14", "date_only")                     # a zone ahead of UTC can be on tomorrow

    def test_implausibly_old_dates_are_unknown(self):
        self.check(0, "", "unknown")
        self.check("0", "", "unknown")
        self.check(-1797091565, "", "unknown")
        self.check("1970-01-01T00:00:00Z", "", "unknown")
        self.check("1999-12-31", "", "unknown")
        self.check("2021-12-01", "", "unknown")                                 # older than five years
        self.check("2022-12-14", "2022-12-14", "date_only")

    def test_junk_never_raises(self):
        for v in (None, "", "   ", "abc", "2026-13-45", "2026-02-30T10:00:00Z", 1e30, -1e30, float("nan"), float("inf"), {}, [],
                  object(), True, "Posted recently", "30+ days", "9" * 40, b"2026-12-10"):
            got = normalize(v, now=NOW)
            self.assertEqual((got.dt, got.confidence, to_iso(got)), (None, "unknown", ""), repr(v))
        self.assertEqual(normalize("2026-12-10", now="not a datetime").confidence, "unknown")

    def test_real_clock_default(self):
        got = normalize(datetime.now(UTC) - timedelta(hours=2))
        self.assertEqual(got.confidence, "exact")
        self.assertAlmostEqual(age_days(got), 2 / 24.0, places=3)


class Helpers(unittest.TestCase):
    def test_to_iso_by_confidence(self):
        dt = datetime(2026, 12, 10, 8, 30, 15, 999, tzinfo=UTC)
        self.assertEqual(to_iso(PostedTime(dt, "exact")), "2026-12-10T08:30:15Z")
        self.assertEqual(to_iso(PostedTime(dt, "inferred")), "2026-12-10T08:30:15Z")
        self.assertEqual(to_iso(PostedTime(dt, "date_only")), "2026-12-10")
        self.assertEqual(to_iso(PostedTime(None, "unknown")), "")
        self.assertEqual(to_iso(PostedTime(dt, "unknown")), "")

    def test_age_and_recency_share_one_30_day_window(self):
        self.assertEqual(pt.RECENCY_WINDOW_DAYS, 30)
        self.assertAlmostEqual(age_days(n("2026-12-10T12:00:00Z"), NOW), 3.0)
        self.assertIsNone(age_days(n(""), NOW))
        self.assertEqual(recency(n("2026-12-13T12:00:00Z"), NOW), 1.0)
        self.assertAlmostEqual(recency(n("2026-11-28T12:00:00Z"), NOW), 0.5)
        self.assertEqual(recency(n("2026-11-01T00:00:00Z"), NOW), 0.0)
        self.assertEqual(recency(n(""), NOW), 0.3)
        self.assertAlmostEqual(recency(n("2026-12-03T12:00:00Z"), NOW, window=20), 0.5)
        self.assertEqual(recency(PostedTime(NOW + timedelta(hours=3), "date_only"), NOW), 1.0)

    def test_sort_key(self):
        self.assertEqual(sort_key(n("2026-12-10T08:30:00Z"), "2026-12-01T00:00:00"),
                         datetime(2026, 12, 10, 8, 30, tzinfo=UTC).timestamp())
        self.assertEqual(sort_key(n(""), "2026-12-01T10:00:00"), datetime(2026, 12, 1, 10, 0).timestamp())   # naive = local
        self.assertEqual(sort_key(n(""), "2026-12-01T10:00:00Z"), datetime(2026, 12, 1, 10, 0, tzinfo=UTC).timestamp())
        self.assertEqual(sort_key(n(""), datetime(2026, 12, 1, 10, 0, tzinfo=UTC)),
                         datetime(2026, 12, 1, 10, 0, tzinfo=UTC).timestamp())
        self.assertEqual(sort_key(n(""), ""), 0.0)
        self.assertEqual(sort_key(n(""), "garbage"), 0.0)
        self.assertEqual(sort_key(n("")), 0.0)
        self.assertGreater(sort_key(n("2026-12-10T21:00:00Z")), sort_key(n("2026-12-10T07:00:00Z")))

    def test_posted_time_is_frozen(self):
        p = n("2026-12-10")
        with self.assertRaises(Exception):
            p.confidence = "exact"


if __name__ == "__main__":
    unittest.main()
