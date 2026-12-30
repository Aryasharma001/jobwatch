"""Applying hours: the window math (same-day, overnight, all day, weekdays, the weekday a window started on, the next start), the
settings, and the unattended lane that holds waiting jobs while the window is closed and starts them when it opens, while the
assist lane and Review mode never wait for it. Fake apply API, fake clock; no browser, no network, nothing is submitted
anywhere. Fictional companies only."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from unittest import mock

from jobwatch import engine
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Profile
from jobwatch.web.routes import dashboard as dash_route

from tests.ext.test_routing import pair_store
from tests.web.helpers import Base, WebBase
from tests.web.pages.test_settings import control
from tests.web.test_answered_unattended import NIGHT, AnsweredBase
from tests.web.test_applyqueue import COMPANIES, QueueBase, ago, wait_for

MONDAY = datetime(2026, 12, 28)
MON_FRI = 0b0011111
NIGHT_TEXT = "Applying hours: jobwatch applies between 22:00 and 07:00. Next start 22:00 today."


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return MONDAY + timedelta(days=day, hours=hour, minutes=minute)


def today_at(hour: int) -> float:
    return datetime.now().replace(hour=hour, minute=0, second=0, microsecond=0).timestamp()


def window(store, start: int, end: int, days: int = 127) -> None:
    store.set_setting("apply_hours_start", start)
    store.set_setting("apply_hours_end", end)
    store.set_setting("apply_days", days)


class WindowMath(Base):
    def open(self, when):
        return engine.apply_window_open(self.store, when)

    def test_the_test_calendar_starts_on_a_monday(self):
        self.assertEqual(MONDAY.weekday(), 0)

    def test_default_is_always_on(self):
        for when in (at(0, 0), at(2, 13, 30), at(5, 23, 59), at(6, 3)):
            self.assertTrue(self.open(when), when)
            self.assertEqual(engine.apply_window_text(self.store, when), "")
        self.assertEqual({k: engine.PACING_DEFAULTS[k] for k in ("apply_hours_start", "apply_hours_end", "apply_days")},
                         {"apply_hours_start": 0, "apply_hours_end": 0, "apply_days": 127})

    def test_same_start_and_end_means_all_day_whatever_the_hour(self):
        window(self.store, 9, 9)
        self.assertTrue(all(self.open(at(1, h)) for h in range(24)))
        window(self.store, 23, 23)
        self.assertTrue(all(self.open(at(1, h)) for h in range(24)))

    def test_a_window_inside_one_day(self):
        window(self.store, 9, 17)
        self.assertEqual([h for h in range(24) if self.open(at(1, h))], list(range(9, 17)))
        self.assertFalse(self.open(at(1, 8, 59)))
        self.assertTrue(self.open(at(1, 9, 0)))
        self.assertTrue(self.open(at(1, 16, 59)))
        self.assertFalse(self.open(at(1, 17, 0)))

    def test_a_window_across_midnight(self):
        window(self.store, 22, 7)
        self.assertEqual([h for h in range(24) if self.open(at(1, h))], list(range(0, 7)) + list(range(22, 24)))
        self.assertFalse(self.open(at(1, 21, 59)))
        self.assertTrue(self.open(at(1, 22, 0)))
        self.assertTrue(self.open(at(1, 23, 59)))
        self.assertTrue(self.open(at(2, 0, 0)))
        self.assertTrue(self.open(at(2, 6, 59)))
        self.assertFalse(self.open(at(2, 7, 0)))

    def test_a_window_ending_at_midnight(self):
        window(self.store, 20, 0)
        self.assertEqual([h for h in range(24) if self.open(at(1, h))], [20, 21, 22, 23])

    def test_weekdays_limit_a_same_day_window(self):
        window(self.store, 9, 17, MON_FRI)
        self.assertTrue(self.open(at(4, 10)))
        self.assertFalse(self.open(at(5, 10)))
        self.assertFalse(self.open(at(6, 10)))
        self.assertTrue(self.open(at(7, 10)))

    def test_weekdays_limit_an_all_day_window(self):
        window(self.store, 0, 0, MON_FRI)
        self.assertTrue(self.open(at(4, 23, 59)))
        self.assertFalse(self.open(at(5, 0, 0)))
        self.assertFalse(self.open(at(6, 23, 59)))
        self.assertTrue(self.open(at(7, 0, 0)))

    def test_an_overnight_window_belongs_to_the_day_it_started_on(self):
        window(self.store, 22, 7, MON_FRI)
        self.assertTrue(self.open(at(4, 23)), "Friday 23:00: started Friday")
        self.assertTrue(self.open(at(5, 3)), "Saturday 03:00: the Friday window, although Saturday is off")
        self.assertFalse(self.open(at(5, 7)), "Saturday 07:00: the Friday window is over")
        self.assertFalse(self.open(at(5, 23)), "Saturday 23:00: Saturday is off")
        self.assertFalse(self.open(at(6, 3)), "Sunday 03:00: the Saturday window never started")
        self.assertFalse(self.open(at(6, 23)), "Sunday 23:00: Sunday is off")
        self.assertFalse(self.open(at(7, 3)), "Monday 03:00: the Sunday window never started")
        self.assertTrue(self.open(at(7, 23)), "Monday 23:00")
        self.assertTrue(self.open(at(8, 3)), "Tuesday 03:00: the Monday window")

    def test_a_single_day_is_enough(self):
        window(self.store, 22, 7, 0b0000100)          # Wednesday only
        self.assertTrue(self.open(at(2, 22)))
        self.assertTrue(self.open(at(3, 6)))
        self.assertFalse(self.open(at(2, 6)))
        self.assertFalse(self.open(at(3, 22)))

    def test_when_may_be_epoch_seconds_and_defaults_to_the_engine_clock(self):
        window(self.store, 22, 7)
        self.assertTrue(engine.apply_window_open(self.store, at(1, 23).timestamp()))
        self.assertFalse(engine.apply_window_open(self.store, at(1, 12).timestamp()))
        with mock.patch.object(engine, "clock", lambda: at(1, 12).timestamp()):
            self.assertFalse(engine.apply_window_open(self.store))
            self.assertEqual(engine.apply_window_text(self.store), NIGHT_TEXT)
        with mock.patch.object(engine, "clock", lambda: at(1, 23).timestamp()):
            self.assertTrue(engine.apply_window_open(self.store))
            self.assertEqual(engine.apply_window_text(self.store), "")

    def test_an_aware_datetime_is_read_as_the_same_moment_in_local_time(self):
        local = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
        window(self.store, (local.hour + 2) % 24, (local.hour + 4) % 24)
        for zone in (timezone.utc, timezone(timedelta(hours=-7)), timezone(timedelta(hours=9)), local.tzinfo):
            closed, inside = local.astimezone(zone), (local + timedelta(hours=3)).astimezone(zone)
            self.assertEqual((engine.apply_window_open(self.store, closed), engine.apply_window_open(self.store, inside)),
                             (False, True), zone)
            self.assertNotEqual(engine.apply_window_text(self.store, closed), "", "the text agrees with apply_window_open")
            self.assertEqual(engine.apply_window_text(self.store, inside), "")
        self.assertEqual(engine.apply_window_text(self.store, local.astimezone(timezone.utc)),
                         engine.apply_window_text(self.store, local.replace(tzinfo=None)))

    def test_invalid_stored_values_fall_back_to_the_defaults(self):
        for key, bad in (("apply_hours_start", 24), ("apply_hours_end", -1), ("apply_hours_start", "late"),
                         ("apply_days", 0), ("apply_days", 128), ("apply_days", "weekdays")):
            self.store.set_setting(key, bad)
        self.assertEqual({k: engine.get_pacing(self.store, Profile())[k] for k in ("apply_hours_start", "apply_hours_end",
                                                                                   "apply_days")},
                         {"apply_hours_start": 0, "apply_hours_end": 0, "apply_days": 127})
        self.assertTrue(self.open(at(2, 3)))

    def test_it_never_raises(self):
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("database is locked")
        self.assertTrue(engine.apply_window_open(broken, at(0, 3)))
        self.assertEqual(engine.apply_window_text(broken, at(0, 3)), "")


class WindowText(Base):
    def text(self, when):
        return engine.apply_window_text(self.store, when)

    def test_the_sentence_names_the_hours_and_the_real_next_start(self):
        window(self.store, 22, 7)
        self.assertEqual(self.text(at(1, 12)), NIGHT_TEXT)
        self.assertEqual(self.text(at(1, 7)), NIGHT_TEXT)
        self.assertEqual(self.text(at(1, 21, 59)), NIGHT_TEXT)
        self.assertEqual(self.text(at(1, 22)), "")

    def test_next_start_tomorrow_and_on_a_later_day(self):
        window(self.store, 9, 17)
        self.assertEqual(self.text(at(1, 18)), "Applying hours: jobwatch applies between 09:00 and 17:00. Next start 09:00 tomorrow.")
        self.assertEqual(self.text(at(1, 8)), "Applying hours: jobwatch applies between 09:00 and 17:00. Next start 09:00 today.")
        window(self.store, 9, 17, MON_FRI)
        self.assertEqual(self.text(at(4, 18)), "Applying hours: jobwatch applies between 09:00 and 17:00 on Mon, Tue, Wed, Thu, Fri. "
                                               "Next start Monday 09:00.")

    def test_an_overnight_window_skips_the_days_that_are_off(self):
        window(self.store, 22, 7, MON_FRI)
        self.assertEqual(self.text(at(5, 8)), "Applying hours: jobwatch applies between 22:00 and 07:00 on Mon, Tue, Wed, Thu, Fri. "
                                               "Next start Monday 22:00.")
        self.assertEqual(self.text(at(2, 12)).split("Next start ")[1], "22:00 today.")

    def test_a_day_that_is_off_all_day_says_when_the_next_day_begins(self):
        window(self.store, 0, 0, MON_FRI)
        self.assertEqual(self.text(at(5, 12)), "Applying hours: jobwatch applies all day on Mon, Tue, Wed, Thu, Fri. "
                                               "Next start Monday 00:00.")
        window(self.store, 0, 0, 0b0011110)           # Tuesday to Friday
        self.assertEqual(self.text(at(0, 12)), "Applying hours: jobwatch applies all day on Tue, Wed, Thu, Fri. "
                                               "Next start 00:00 tomorrow.")

    def test_nothing_to_say_when_the_window_is_off_or_open(self):
        self.assertEqual(self.text(at(0, 3)), "")
        window(self.store, 9, 17)
        self.assertEqual(self.text(at(0, 10)), "")


class WindowSettings(Base):
    def test_save_and_read_back(self):
        p = Profile()
        got = engine.save_pacing(self.store, p, apply_hours_start="22", apply_hours_end=7, apply_days=MON_FRI)
        self.assertEqual((got["apply_hours_start"], got["apply_hours_end"], got["apply_days"]), (22, 7, MON_FRI))
        self.assertEqual(engine.get_pacing(self.store, p), got)
        self.assertEqual((self.store.get_setting("apply_hours_start"), self.store.get_setting("apply_days")), (22, MON_FRI))

    def test_blank_and_none_keep_a_value_and_the_other_settings_are_not_touched(self):
        p = Profile()
        self.store.set_setting("apply_workers", 4)
        self.store.set_setting("apply_gap_min", 3)
        self.store.set_setting("apply_gap_max", 9)
        engine.save_pacing(self.store, p, apply_hours_start=22, apply_hours_end=7, apply_days=MON_FRI)
        got = engine.save_pacing(self.store, p, apply_hours_start="", apply_hours_end=None, apply_days="")
        self.assertEqual((got["apply_hours_start"], got["apply_hours_end"], got["apply_days"]), (22, 7, MON_FRI))
        self.assertEqual((got["apply_workers"], got["apply_gap_min"], got["apply_gap_max"]), (4, 3, 9))
        got = engine.save_pacing(self.store, p, apply_gap_min=1)
        self.assertEqual((got["apply_hours_start"], got["apply_hours_end"], got["apply_days"]), (22, 7, MON_FRI))

    def test_invalid_values_are_refused_with_a_plain_sentence_and_nothing_is_saved(self):
        p = Profile()
        before = engine.save_pacing(self.store, p, apply_hours_start=22, apply_hours_end=7, apply_days=MON_FRI)
        for bad, said in (({"apply_hours_start": 24}, "Applying hours start must be between 0 and 23."),
                          ({"apply_hours_end": -1}, "Applying hours end must be between 0 and 23."),
                          ({"apply_hours_start": "late"}, "Applying hours start must be a whole number."),
                          ({"apply_hours_end": 7.5}, "Applying hours end must be a whole number."),
                          ({"apply_days": 0}, "Choose at least one day of the week for applying."),
                          ({"apply_days": 128}, "Applying days must be between 1 and 127."),
                          ({"apply_days": -3}, "Applying days must be between 1 and 127."),
                          ({"apply_hours_start": 5, "apply_days": 0}, "Choose at least one day of the week for applying.")):
            with self.assertRaises(ValueError, msg=bad) as e:
                engine.save_pacing(self.store, p, **bad)
            self.assertEqual(str(e.exception), said)
        self.assertEqual(engine.get_pacing(self.store, p), before)

    def test_saving_wakes_the_apply_queue(self):
        with mock.patch.object(engine.APPLY, "poke") as poke:
            engine.save_pacing(self.store, Profile(), apply_hours_start=1)
        poke.assert_called_once_with()


class ClosedBase(QueueBase):
    """Auto mode with the window 22:00 to 07:00 and a fake clock at noon."""

    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=50))
        self.store.set_setting("apply_workers", 1)
        window(self.store, 22, 7)
        self.now = today_at(12)
        clock = mock.patch.object(engine, "clock", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        engine.APPLY.cap_poll_s = 60.0          # only a wake-up, never the poll, can start a job in these tests
        self.rec.result = ("SUBMITTED", "auto-submitted")
        self.posted = ago(2)

    def jobs(self, n=3):
        return [self.strong(i, COMPANIES[i], posted=self.posted) for i in range(n)]

    def hold(self):
        return engine.APPLY.status()["lanes"]["unattended"]["hold"]

    def settle(self):
        """Wake the (single) worker once and wait until it has looked at the closed window again: it is back to waiting, and only
        another wake-up can move it now."""
        with mock.patch.object(engine, "apply_window_text", wraps=engine.apply_window_text) as seen:
            engine.APPLY.poke()
            self.assertTrue(wait_for(lambda: seen.call_count > 0))


class Closed(ClosedBase):
    def test_waiting_jobs_are_held_not_failed_and_start_when_the_window_opens(self):
        ids = self.jobs()
        self.assertTrue(all(self.auto(j) for j in ids))
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.settle()
        self.assertEqual(self.rec.calls, [])
        self.assertEqual([self.status_of(j) for j in ids], ["QUEUED"] * 3)
        lane = engine.APPLY.status()["lanes"]["unattended"]
        self.assertEqual((lane["queued"], lane["running"]), (3, 0))
        self.assertEqual(engine.APPLY.release_orphans(self.store), [], "they are waiting here, not orphaned")
        self.assertEqual(engine.recover_interrupted(self.store), [])
        self.assertEqual(set(ids), engine.APPLY.live_ids())
        self.now = today_at(23)
        engine.APPLY.poke()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(sorted(self.rec.order()), sorted(ids))
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 3)
        self.assertEqual(self.hold(), "")

    def test_the_minute_tick_wakes_workers_when_the_window_opens(self):
        ids = self.jobs(2)
        for j in ids:
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.settle()
        self.now = today_at(22)
        with mock.patch.object(engine, "kick_auto_apply"):
            engine.apply_tick(self.store)
        self.assertTrue(engine.APPLY.wait_idle(10), "the tick woke the workers; they did not wait for the 60 s poll")
        self.assertEqual(sorted(self.rec.order()), sorted(ids))

    def test_closing_the_window_lets_the_running_job_finish_and_holds_the_next(self):
        self.now = today_at(23)
        first, second = self.jobs(2)
        self.rec.hook = lambda job: self.gate.wait(5) and None
        self.auto(first)
        self.assertTrue(wait_for(lambda: self.rec.active == 1))
        self.auto(second)
        self.now = today_at(8)
        self.gate.set()
        self.assertTrue(wait_for(lambda: self.status_of(first) == "SUBMITTED"))
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.assertEqual((self.status_of(second), self.rec.order()), ("QUEUED", [first]))

    def test_a_job_you_answered_waits_for_the_window_like_the_others(self):
        ids = self.jobs(2)
        self.assertTrue(engine.APPLY.submit(self.store, ids[0], auto_submit=True, origin="answered", priority=True))
        self.assertTrue(self.auto(ids[1]))
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.settle()
        self.assertEqual((self.rec.calls, self.status_of(ids[0])), ([], "QUEUED"))
        self.now = today_at(23)
        engine.APPLY.poke()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual(self.rec.order()[0], ids[0], "the answered job still goes first")
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 2)

    def test_requeue_answered_queues_the_job_and_it_waits(self):
        engine.APPLY.stop(5)
        jid = self.jobs(1)[0]
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Are you willing to work night shifts? [unknown question]")
        res = engine.requeue_answered(self.store, [(jid, [])])
        self.assertEqual(res["queued"], [jid], res)
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.settle()
        self.assertEqual((self.rec.calls, self.status_of(jid)), ([], "QUEUED"))
        self.now = today_at(23)
        engine.APPLY.poke()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.rec.order(), self.status_of(jid)), ([jid], "SUBMITTED"))

    def test_a_job_picked_before_the_window_closes_goes_back_when_its_pause_ends_after_it(self):
        self.now = today_at(23)
        first, second = self.jobs(2)

        def closing_sleep(wait):
            self.slept.append(wait)
            if len(self.slept) == 1:
                self.now = today_at(8)

        engine.APPLY.sleep = closing_sleep
        self.auto(first)
        self.auto(second)
        self.assertTrue(wait_for(lambda: self.status_of(first) == "SUBMITTED"))
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.settle()
        self.assertEqual(self.rec.order(), [first], "the second job was picked, paused, and did not start")
        self.assertEqual(self.status_of(second), "QUEUED")
        lane = engine.APPLY.status()["lanes"]["unattended"]
        self.assertEqual((lane["queued"], lane["running"], engine.APPLY.status()["workers"]), (1, 0, []))
        self.assertEqual(engine.APPLY.release_orphans(self.store), [])
        self.assertIn(second, engine.APPLY.live_ids())
        self.now = today_at(23)
        engine.APPLY.poke()
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual((self.rec.order(), self.status_of(second)), ([first, second], "SUBMITTED"))

    def test_the_cap_is_said_before_the_window_in_the_queue_and_on_the_status_line(self):
        engine.save_profile(self.auto_profile(cap=1))
        self.store.set_application(self.strong(9, "Soylent Corp", posted=self.posted), "SUBMITTED", "auto-submitted")
        self.auto(self.jobs(1)[0])
        why = engine.cap_reason(self.store)
        self.assertTrue(wait_for(lambda: self.hold() == why))
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            self.assertEqual(engine.queue_blockers(self.store), {"code": "daily_cap", "resume_at": mock.ANY, "text": why})

    def test_the_settings_are_read_without_holding_the_queue_lock(self):
        seen, real = [], engine.apply_window_text

        def spy(store, when=None):
            done = threading.Event()
            threading.Thread(target=lambda: (engine.APPLY.status(), done.set()), daemon=True).start()
            seen.append(done.wait(2))
            return real(store, when)

        with mock.patch.object(engine, "apply_window_text", spy):
            self.auto(self.jobs(1)[0])
            self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.assertTrue(seen and all(seen), "status() had to wait for the queue lock while the window was being read")

    def test_the_assist_lane_and_a_job_you_start_yourself_never_wait(self):
        self.rec.result = ("FILLED", "form filled")
        held, mine, mine_auto = self.jobs(3)
        self.assertTrue(self.auto(held))
        self.assertTrue(engine.APPLY.submit(self.store, mine, auto_submit=False, origin="ui"))
        self.assertTrue(engine.APPLY.submit(self.store, mine_auto, auto_submit=True, origin="ui"))
        self.assertTrue(wait_for(lambda: {self.status_of(mine), self.status_of(mine_auto)} == {"FILLED"}))
        self.assertEqual(sorted(c["job_id"] for c in self.rec.calls), sorted([mine, mine_auto]))
        self.assertTrue(all(not c["unattended"] and c["thread"] == "jobwatch-apply" for c in self.rec.calls))
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.assertEqual(self.status_of(held), "QUEUED")

    def test_review_mode_is_not_held(self):
        self.rec.result = ("FILLED", "form filled")
        ids = self.jobs(2)
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            r = engine.kick_auto_apply(self.store, self.auto_profile(mode="review"), wait=None)
        self.assertEqual(r["queued"], 2, r)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["FILLED"] * 2)
        self.assertTrue(all(not c["unattended"] for c in self.rec.calls))


class QueueingWhenClosed(ClosedBase):
    def setUp(self):
        super().setUp()
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def test_nothing_is_queued_and_the_reason_is_the_window(self):
        ids = self.jobs(4)
        r = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual((r["queued"], r["reason"], r["started"]), (0, NIGHT_TEXT, True))
        self.assertEqual(self.store.get_setting(engine.LAST_KICK_KEY)["reason"], NIGHT_TEXT)
        self.assertEqual([self.status_of(j) for j in ids], [""] * 4)
        self.assertEqual((engine.APPLY.pending(), engine.APPLY.lane_load("unattended")), (0, 0))
        self.assertEqual(engine.refill_queue(self.store, "unattended")["reason"], NIGHT_TEXT)

    def test_the_queue_cap_does_not_fill_with_jobs_that_cannot_start(self):
        for i in range(60):
            self.strong(i, "Firm %d" % i, posted=ago(2))
        for _ in range(3):
            engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(engine.APPLY.pending(), 0)

    def test_the_first_pass_after_it_opens_queues_them(self):
        ids = self.jobs(3)
        engine.kick_auto_apply(self.store, wait=None)
        self.now = today_at(23)
        r = engine.kick_auto_apply(self.store, wait=None)
        self.assertEqual(r["queued"], 3, r)
        self.assertTrue(engine.APPLY.wait_idle(10))
        self.assertEqual([self.status_of(j) for j in ids], ["SUBMITTED"] * 3)

    def test_the_minute_tick_does_not_queue_either(self):
        self.jobs(3)
        engine.apply_tick(self.store)
        self.assertTrue(wait_for(lambda: self.store.get_setting(engine.LAST_KICK_KEY, {}).get("reason") == NIGHT_TEXT))
        self.assertEqual(engine.APPLY.pending(), 0)

    def test_every_status_line_says_it(self):
        self.assertEqual(engine.queue_blockers(self.store), {"code": "window", "text": NIGHT_TEXT})
        for j in self.jobs(2):
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        self.assertEqual(engine.queue_blockers(self.store), {"code": "window", "text": NIGHT_TEXT})
        self.now = today_at(23)
        self.assertNotEqual((engine.queue_blockers(self.store) or {}).get("code"), "window")

    def test_review_mode_status_does_not_mention_the_window(self):
        engine.save_profile(self.auto_profile(mode="review"))
        self.assertNotEqual((engine.queue_blockers(self.store) or {}).get("code"), "window")


class OnThePages(ClosedBase, WebBase):
    def setUp(self):
        super().setUp()
        checklist = mock.patch.object(engine, "setup_checklist", return_value=[])
        checklist.start()
        self.addCleanup(checklist.stop)

    def test_status_api_dashboard_applications_and_needs_you_carry_the_hold(self):
        for j in self.jobs(2):
            self.auto(j)
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        applying = json.loads(self.get("/api/status")[2])["applying"]
        self.assertEqual((applying["hold"], applying["breakers"]), (NIGHT_TEXT, []))
        self.assertEqual(dash_route.build(self.app, engine.load_profile()).apply.hold, NIGHT_TEXT)
        for path in ("/", "/applications", "/needs-you"):
            status, _h, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(NIGHT_TEXT, body, path)

    def test_the_status_line_is_there_with_nothing_queued(self):
        for path in ("/", "/applications", "/needs-you"):
            self.assertIn(NIGHT_TEXT, self.get(path)[2], path)
        self.now = today_at(23)
        for path in ("/", "/applications", "/needs-you"):
            self.assertNotIn("Applying hours:", self.get(path)[2], path)


class AnsweredWhenClosed(AnsweredBase):
    """A job answered in Needs you, Auto mode, applying hours closed: the extension and the LinkedIn lane have no hours of their own,
    so requeue_answered does not hand it to them."""

    def setUp(self):
        super().setUp()
        window(self.store, 22, 7)
        self.now = today_at(12)
        clock = mock.patch.object(engine, "clock", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.apply.add_rule(re.escape(NIGHT.lower()), "Yes", "select", exact=True)
        self.jid = self.strong(1, "Acme Corp")
        self.park(self.jid)
        pair_store(self.store, seen_ago=10)
        only_ext = mock.patch.object(engine, "pool_can_apply", return_value=False)   # a site only the extension fills
        only_ext.start()
        self.addCleanup(only_ext.stop)

    def opens(self):
        self.now = today_at(23)
        pair_store(self.store, seen_ago=10)

    def test_the_extension_does_not_get_it_and_the_next_pass_after_the_hours_sends_it(self):
        self.assertEqual(engine.ext_route(self.store, {"id": self.jid}), "ext")
        res = engine.requeue_answered(self.store, [(self.jid, [])])
        self.assertEqual(res, {"queued": [], "waiting": [self.jid], "kept": [], "skipped": []})
        self.assertEqual((ext_queue.list(self.store), self.status_of(self.jid), self.store.get_job(self.jid)["app_note"]),
                         ([], "NEEDS_HUMAN", engine.ANSWERED_NOTE))
        self.assertEqual(self.rec.calls, [])
        self.opens()
        self.assertEqual(engine.kick_auto_apply(self.store, wait=None)["queued"], 1)
        self.assertEqual(ext_queue.list(self.store), [self.jid])

    def test_the_minute_tick_does_the_same_and_does_not_try_again_every_minute(self):
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual((ext_queue.list(self.store), self.store.get_job(self.jid)["app_note"]), ([], engine.ANSWERED_NOTE))
        rows = len(self.store.application_history(self.jid))
        self.assertEqual(engine.unpark_answered(self.store), [])
        self.assertEqual(len(self.store.application_history(self.jid)), rows)

    def test_with_the_window_open_it_goes_to_the_extension_as_before(self):
        self.opens()
        res = engine.requeue_answered(self.store, [(self.jid, [])])
        self.assertEqual((res["queued"], res["waiting"], ext_queue.list(self.store)), ([self.jid], [], [self.jid]))

    def test_jobwatchs_own_browser_still_takes_it_and_it_waits_for_the_hours(self):
        with mock.patch.object(engine, "ext_route", return_value=""):
            res = engine.requeue_answered(self.store, [(self.jid, [])])
        self.assertEqual((res["queued"], ext_queue.list(self.store)), ([self.jid], []))
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(self.status_of(self.jid), "QUEUED")

    def test_review_mode_is_not_held(self):
        self.mode("review")
        res = engine.requeue_answered(self.store, [(self.jid, [])])
        self.assertEqual((res["queued"], ext_queue.list(self.store)), ([self.jid], [self.jid]))

    def test_a_linkedin_job_is_not_submitted_and_the_minute_tick_tries_again_when_the_hours_open(self):
        __import__("jobwatch.sessionlane", fromlist=["x"]).set_auto(self.store, True)     # opt-in (Settings, Advanced)
        with mock.patch.object(engine, "_li_claims", return_value=True), mock.patch.object(engine, "ext_route", return_value=""), \
                mock.patch.object(engine.APPLY, "submit", return_value=True) as submit:
            res = engine.requeue_answered(self.store, [(self.jid, [])])
            self.assertEqual((res["queued"], res["kept"]), ([], [self.jid]))
            self.assertEqual(engine.unpark_answered(self.store), [])
            submit.assert_not_called()
            self.assertNotIn(str(self.jid), self.store.get_setting(engine.UNPARK_SEEN_KEY, {}))
            self.opens()
            self.assertEqual(engine.unpark_answered(self.store), [self.jid])
            submit.assert_called_once_with(self.store, self.jid, auto_submit=True, extra_rules=[], origin="auto", priority=True)


class TheForm(WebBase):
    def days_checked(self, body):
        return sorted(re.findall(r'<input[^>]*name="apply_days"[^>]*value="(\d)"[^>]*checked', body)
                      + re.findall(r'<input[^>]*name="apply_days"[^>]*checked[^>]*value="(\d)"', body))

    def test_the_form_shows_the_defaults(self):
        body = self.get("/settings")[2]
        self.assertRegex(control(body, "apply_hours_start"), r'<option value="0" selected>00:00</option>')
        self.assertRegex(control(body, "apply_hours_end"), r'<option value="0" selected>00:00</option>')
        self.assertEqual(len(re.findall(r'<option value="\d+"', control(body, "apply_hours_start"))), 24)
        self.assertEqual(self.days_checked(body), [str(i) for i in range(7)])
        for text in ("Start applying at", "Stop applying at", "Days jobwatch applies on", "Monday", "Sunday",
                     "leave both the same for all day", "jobs you answer in Needs you in Auto mode wait for these hours too"):
            self.assertIn(text, body)

    def test_it_saves_the_hours_and_the_days_and_shows_them_again(self):
        s, h, _ = self.post("/settings/pacing", {"apply_hours_start": "22", "apply_hours_end": "7", "apply_days_form": "1",
                                                 "apply_days": ["0", "1", "2", "3", "4"]})
        self.assertEqual((s, h["Location"]), (303, "/settings#pacing"))
        self.assertEqual(self.page_flash(), "Pacing saved. It applies to the next applications.")
        p = engine.get_pacing(self.store)
        self.assertEqual((p["apply_hours_start"], p["apply_hours_end"], p["apply_days"]), (22, 7, MON_FRI))
        body = self.get("/settings")[2]
        self.assertRegex(control(body, "apply_hours_start"), r'<option value="22" selected>22:00</option>')
        self.assertRegex(control(body, "apply_hours_end"), r'<option value="7" selected>07:00</option>')
        self.assertEqual(self.days_checked(body), ["0", "1", "2", "3", "4"])

    def test_a_form_without_the_days_keeps_them(self):
        self.post("/settings/pacing", {"apply_days_form": "1", "apply_days": ["5", "6"]})
        self.assertEqual(engine.get_pacing(self.store)["apply_days"], 0b1100000)
        self.post("/settings/pacing", {"apply_workers": "4"})
        self.assertEqual(engine.get_pacing(self.store)["apply_days"], 0b1100000)

    def test_no_day_ticked_is_refused_and_nothing_changes(self):
        before = engine.get_pacing(self.store)
        self.post("/settings/pacing", {"apply_hours_start": "22", "apply_hours_end": "7", "apply_days_form": "1"})
        self.assertIn("Choose at least one day of the week for applying", self.page_flash())
        self.assertEqual(engine.get_pacing(self.store), before)

    def test_a_bad_hour_is_refused_with_a_sentence(self):
        before = engine.get_pacing(self.store)
        self.post("/settings/pacing", {"apply_hours_start": "24", "apply_hours_end": "7"})
        self.assertIn("Applying hours start must be between 0 and 23", self.page_flash())
        self.post("/settings/pacing", {"apply_hours_start": "<b>"})
        self.assertIn("whole numbers", self.page_flash())
        self.assertEqual(engine.get_pacing(self.store), before)

    def test_a_stray_day_value_is_ignored(self):
        self.post("/settings/pacing", {"apply_days_form": "1", "apply_days": ["2", "9", "", "x", "-1", "10"]})
        self.assertEqual(engine.get_pacing(self.store)["apply_days"], 0b0000100)

