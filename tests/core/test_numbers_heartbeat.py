"""The heartbeat (power.beat, run_started, run_stopped), report.coverage_of_period and the morning report's sleep and restart
lines: a fake clock and a fake heartbeat series on a temp store. No browser, no network."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import db, power, report
from jobwatch.db import Store

DAY = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
NIGHT = DAY.replace(hour=22)                      # the window 22:00 to 07:00, two days ago (stored event times are real "now")
MORNING = NIGHT + timedelta(hours=9)


def ts(dt: datetime) -> float:
    return dt.timestamp()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def event(self, level, message, when: datetime):
        self.s.log_event(level, message)
        self.s._conn.execute("UPDATE events SET time=? WHERE id=(SELECT MAX(id) FROM events)",
                             (when.isoformat(timespec="seconds"),))

    def run_from(self, start: datetime, end: datetime):
        """A run that started at `start` and beat every minute until `end`, then stopped answering (no stop line)."""
        power.run_started(self.s, ts(start))
        t = start
        while t < end:
            t += timedelta(minutes=1)
            power.beat(self.s, ts(t))

    def messages(self):
        return [e["message"] for e in self.s.recent_events(10000)][::-1]


class Heartbeat(StoreCase):
    def test_beats_are_written_at_most_once_a_minute_and_a_long_gap_is_logged_once(self):
        t = ts(NIGHT)
        power.run_started(self.s, t)
        self.assertEqual(self.s.get_setting(power.ALIVE_KEY), NIGHT.isoformat(timespec="seconds"))
        self.assertEqual(self.s.get_setting(power.SINCE_KEY), NIGHT.isoformat(timespec="seconds"))
        power.beat(self.s, t + 30)
        self.assertEqual(self.s.get_setting(power.ALIVE_KEY), NIGHT.isoformat(timespec="seconds"), "not again within BEAT_S")
        power.beat(self.s, t + 61)
        self.assertEqual(self.s.get_setting(power.ALIVE_KEY), (NIGHT + timedelta(seconds=61)).isoformat(timespec="seconds"))
        power.beat(self.s, t + 61 + 400)
        gaps = [m for m in self.messages() if m.startswith("jobwatch was not running")]
        self.assertEqual(gaps, ["jobwatch was not running or the computer was asleep from %s to %s"
                                % ((NIGHT + timedelta(seconds=61)).strftime("%Y-%m-%d %H:%M"),
                                   (NIGHT + timedelta(seconds=461)).strftime("%Y-%m-%d %H:%M"))])
        self.assertEqual(self.s.get_setting(power.SINCE_KEY), NIGHT.isoformat(timespec="seconds"), "the first beat stays")

    def test_a_restart_logs_the_time_jobwatch_was_not_running_and_stop_is_logged(self):
        self.run_from(NIGHT - timedelta(hours=1), NIGHT + timedelta(hours=1, minutes=10))
        power.run_started(self.s, ts(MORNING + timedelta(minutes=40)))
        power.run_stopped(self.s, ts(MORNING + timedelta(minutes=41)))
        life = [m for m in self.messages() if m.startswith("jobwatch")]
        self.assertEqual(life, [power.STARTED_TEXT,
                                "jobwatch was not running or the computer was asleep from %s to %s"
                                % ((NIGHT + timedelta(hours=1, minutes=10)).strftime("%Y-%m-%d %H:%M"),
                                   (MORNING + timedelta(minutes=40)).strftime("%Y-%m-%d %H:%M")),
                                power.STARTED_TEXT, power.STOPPED_TEXT])

    def test_the_keeper_logs_each_run_and_beats_on_a_real_store(self):
        clock = {"t": ts(NIGHT)}
        k = power.Keeper(self.s, call=None, want=lambda store: False, tick=0.01, wall=lambda: clock["t"])
        k.start()
        k.stop()
        self.assertEqual([m for m in self.messages() if m.startswith("jobwatch")], [power.STARTED_TEXT, power.STOPPED_TEXT])
        self.assertEqual(self.s.get_setting(power.ALIVE_KEY), NIGHT.isoformat(timespec="seconds"))

    def test_a_beat_never_raises(self):
        class Broken:
            def get_setting(self, *a):
                raise RuntimeError("locked")
        power.beat(Broken(), force=True)
        power.run_started(Broken())
        power.run_stopped(Broken())


class Coverage(StoreCase):
    def test_running_until_23_10_and_started_again_at_07_40(self):
        self.run_from(NIGHT - timedelta(hours=1), NIGHT + timedelta(hours=1, minutes=10))
        power.run_started(self.s, ts(MORNING + timedelta(minutes=40)))
        c = report.coverage_of_period(self.s, NIGHT, MORNING, now=MORNING + timedelta(minutes=45))
        self.assertEqual((c["minutes_total"], c["minutes_running"], c["complete"]), (540, 70, False))
        self.assertEqual(c["gaps"], [{"from": (NIGHT + timedelta(hours=1, minutes=10)).isoformat(timespec="seconds"),
                                      "to": MORNING.isoformat(timespec="seconds")}])
        self.assertEqual(c["headline"], "jobwatch was running for 1 h 10 min of the 9 h window: the rest it was not running or "
                                        "the computer was asleep.")
        r = report.last_night(self.s, NIGHT, MORNING, now=MORNING + timedelta(minutes=45))
        self.assertEqual(r["headlines"][:2], [c["headline"], "Nothing was applied to in this period."])
        self.assertEqual(r["coverage"], c)

    def test_running_all_night_says_nothing_more(self):
        self.run_from(NIGHT - timedelta(minutes=5), MORNING + timedelta(minutes=5))
        c = report.coverage_of_period(self.s, NIGHT, MORNING, now=MORNING + timedelta(minutes=5))
        self.assertEqual((c["minutes_running"], c["complete"], c["headline"], c["gaps"]), (540, True, "", []))
        self.assertEqual(report.last_night(self.s, NIGHT, MORNING, now=MORNING)["headlines"],
                         ["Nothing was applied to in this period."])

    def test_a_sleep_that_ends_after_the_window_and_one_that_spans_it_count(self):
        self.run_from(NIGHT - timedelta(hours=2), NIGHT - timedelta(hours=1))
        self.s.set_setting(power.ALIVE_KEY, (MORNING + timedelta(hours=1)).isoformat(timespec="seconds"))
        self.event("info", "The computer was asleep or paused for about 510 minutes", MORNING + timedelta(minutes=30))
        r = report.last_night(self.s, NIGHT, MORNING, now=MORNING + timedelta(hours=1))
        self.assertEqual([e["text"] for e in r["events"]["sleep"]], ["The computer was asleep or paused for about 510 minutes"])
        self.assertIn("The computer was asleep or paused 1 time.", r["headlines"])
        self.assertEqual(r["coverage"]["minutes_running"], 60, "22:00 to 23:00, then asleep")
        self.event("info", "The computer was asleep or paused for about 660 minutes, from 21:00 to 08:00",
                   MORNING + timedelta(hours=1))
        r = report.last_night(self.s, NIGHT, MORNING, now=MORNING + timedelta(hours=1))
        self.assertEqual(r["event_counts"]["sleep"], 2)
        self.assertEqual(r["coverage"]["minutes_running"], 0)

    def test_a_sleep_before_the_window_is_not_in_it(self):
        self.event("info", "The computer was asleep or paused for about 20 minutes", NIGHT - timedelta(minutes=1))
        self.event("info", "The computer was asleep or paused for about 20 minutes", NIGHT + timedelta(hours=10))
        self.assertNotIn("sleep", report.last_night(self.s, NIGHT, MORNING)["events"])

    def test_without_a_heartbeat_the_coverage_is_unknown(self):
        self.assertIsNone(report.coverage_of_period(self.s, NIGHT, MORNING, now=MORNING))
        self.assertIsNone(report.last_night(self.s, NIGHT, MORNING)["coverage"])

    def test_a_heartbeat_that_stopped_inside_an_open_window_counts_as_not_running_since(self):
        self.run_from(NIGHT - timedelta(minutes=10), NIGHT + timedelta(hours=3))
        c = report.coverage_of_period(self.s, NIGHT, None, now=NIGHT + timedelta(hours=5))
        self.assertEqual((c["minutes_total"], c["minutes_running"]), (300, 180))

    def test_the_time_before_the_first_heartbeat_ever_is_not_called_running(self):
        self.run_from(NIGHT + timedelta(hours=8), MORNING + timedelta(minutes=5))
        c = report.coverage_of_period(self.s, NIGHT, MORNING, now=MORNING + timedelta(minutes=5))
        self.assertEqual(c["minutes_running"], 60)


class LifecycleRetention(StoreCase):
    def test_sleep_restart_and_awake_lines_outlive_a_night_of_info_lines(self):
        self.event("info", "Keeping this computer awake while applying", NIGHT + timedelta(minutes=1))
        self.event("info", "The computer was asleep or paused for about 40 minutes, from 01:00 to 01:40",
                   NIGHT + timedelta(hours=3, minutes=40))
        self.event("info", "2 interrupted application(s) released: jobwatch was closed or restarted", NIGHT + timedelta(hours=4))
        with mock.patch.object(db, "_MAX_EVENTS", 100):
            for i in range(1000):
                self.s.log_event("info", "every required field is answered and filled; clicking Submit %d" % i)
            self.s.log_event("warn", "a warning")
        self.assertLessEqual(self.s._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1000 - 400)
        r = report.last_night(self.s, NIGHT, MORNING)
        self.assertEqual(r["event_counts"], {"awake": 1, "sleep": 1, "restart": 1})

    def test_lifecycle_lines_have_a_retention_of_their_own(self):
        with mock.patch.object(db, "_MAX_LIFE_EVENTS", 10):
            for i in range(500):
                self.s.log_event("info", power.STARTED_TEXT)
        self.assertEqual(self.s._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 10)
        self.assertEqual(len(self.s.lifecycle_events("")), 10)

    def test_every_lifecycle_text_is_kept_apart(self):
        for text in (power.AWAKE_TEXT, power.RELEASED_TEXT, power.STARTED_TEXT, power.STOPPED_TEXT,
                     power.SLEEP_TEXT.format(minutes=5, start=NIGHT, end=NIGHT),
                     power.GAP_TEXT.format(start=NIGHT, end=NIGHT), "1 interrupted application(s) released: jobwatch was closed or "
                                                                    "restarted"):
            self.assertTrue(any(t in text for t in db.LIFECYCLE_TEXTS), text)


if __name__ == "__main__":
    unittest.main()
