"""Overnight alert flood: loud OS alerts are rate limited and coalesced, Windows shows one popup at a time, quiet mode is feed only.

A fake clock, a fake timer and a fake platform layer: no sound is played and no dialog is opened."""
from __future__ import annotations

import threading
import types
import unittest
from unittest import mock

from jobwatch import notify


class FakeTimer:
    def __init__(self, delay, fn):
        self.delay, self.fn, self.cancelled = delay, fn, False

    def cancel(self):
        self.cancelled = True


class AlertCase(unittest.TestCase):
    def setUp(self):
        notify.reset_limits()
        notify.clear_feed()
        self.addCleanup(notify.reset_limits)
        self.now = [1_000_000.0]
        self.sent, self.timers = [], []
        patches = [mock.patch.object(notify, "OS_ENABLED", True),
                   mock.patch.object(notify, "_clock", lambda: self.now[0]),
                   mock.patch.object(notify, "_spawn", lambda fn, *a: fn(*a)),
                   mock.patch.object(notify, "_schedule", self._schedule),
                   mock.patch.object(notify, "_os_alert", lambda t, m, loud, speak: self.sent.append((t, m, loud)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _schedule(self, delay, fn):
        t = FakeTimer(delay, fn)
        t.due = self.now[0] + delay
        self.timers.append(t)
        return t

    def run_due_timers(self):
        for t in list(self.timers):
            if not t.cancelled and not getattr(t, "done", False) and self.now[0] >= t.due:
                t.done = True
                t.fn()

    def loud(self, n=1, i=0):
        for k in range(n):
            notify.notify(f"Needs you: Firm {i + k}", "Software Engineer: a question needs your answer", True, "A job needs you.",
                          link="/needs-you", job_id=i + k, kind="needs")


class RateLimit(AlertCase):
    def test_a_burst_of_500_gives_three_alerts_and_one_summary(self):
        start = notify.latest_id()
        for k in range(500):
            self.now[0] += 0.1
            self.loud(i=k)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(notify.latest_id() - start, 500)             # every alert is in the feed
        self.assertEqual(len(self.timers), 1)
        self.assertEqual(notify.limit_stats()["held"], 497)
        self.assertAlmostEqual(self.timers[0].delay, 600 - 0.3, places=3)   # due 10 minutes after the first loud alert
        self.now[0] = 1_000_000.1 + 600
        self.timers[0].fn()
        self.assertEqual(len(self.sent), 4)
        title, message, loud = self.sent[-1]
        self.assertTrue(loud)
        self.assertIn("497 more jobs need you since", message)
        self.assertEqual(notify.limit_stats()["held"], 0)

    def test_after_a_summary_the_next_one_waits_fifteen_minutes(self):
        self.loud(4)
        self.now[0] += 600
        self.timers[-1].fn()
        self.assertEqual(len(self.sent), 4)
        self.now[0] += 60
        self.loud(2)
        self.assertEqual(len(self.sent), 4)                           # still coalescing
        self.assertAlmostEqual(self.timers[-1].delay, 900 - 60, places=3)
        self.now[0] += 840
        self.timers[-1].fn()
        self.assertEqual(len(self.sent), 5)
        self.assertIn("2 more jobs need you", self.sent[-1][1])

    def test_never_more_than_three_loud_alerts_in_any_ten_minutes(self):
        times = []
        with mock.patch.object(notify, "_os_alert", lambda t, m, loud, speak: times.append(self.now[0])):
            for minute in range(240):          # one job needing you every minute for four hours
                self.now[0] += 60
                self.loud(i=minute)
                self.run_due_timers()
        for i, at in enumerate(times):
            self.assertLessEqual(sum(1 for b in times if at <= b < at + 600), 3, (i, at))
        self.assertGreater(len(times), 3)

    def test_individual_alerts_come_back_after_a_quiet_spell(self):
        self.loud(4)
        self.now[0] += 600
        self.timers[-1].fn()
        self.now[0] += 901
        self.loud(1)
        self.assertEqual(len(self.sent), 5)
        self.assertNotIn("more", self.sent[-1][1])

    def test_soft_alerts_are_not_held(self):
        for k in range(10):
            notify.notify(f"Applied: Firm {k}", "Software Engineer", False, kind="apply")
        self.assertEqual(len(self.sent), 10)
        self.assertEqual(self.timers, [])

    def test_os_alerts_off_sends_nothing(self):
        with mock.patch.object(notify, "OS_ENABLED", False):
            self.loud(5)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.timers, [])


class Quiet(AlertCase):
    def test_quiet_mode_keeps_alerts_in_the_feed_only(self):
        notify.set_quiet(True)
        self.assertTrue(notify.is_quiet())
        start = notify.latest_id()
        self.loud(5)
        notify.notify("Applied: Firm 9", "Software Engineer", False)
        self.assertEqual(self.sent, [])
        self.assertEqual(notify.latest_id() - start, 6)
        self.assertEqual(notify.limit_stats()["quiet_skipped"], 6)
        notify.set_quiet(False)                          # since P2-26 the end of quiet mode sends one summary of what it held
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].startswith("6 alerts arrived while alerts were quiet since "), self.sent[0])
        self.loud(1)
        self.assertEqual(len(self.sent), 2)

    def test_a_summary_due_while_quiet_is_not_sent(self):
        self.loud(5)
        notify.set_quiet(True)
        self.now[0] += 600
        self.timers[-1].fn()
        self.assertEqual(len(self.sent), 3)


class OnePopup(unittest.TestCase):
    def setUp(self):
        notify.reset_limits()
        self.addCleanup(notify.reset_limits)
        self.gate = threading.Event()
        self.addCleanup(self.wait_closed)
        self.addCleanup(self.gate.set)
        self.shown = []
        fake_os = types.SimpleNamespace(name="nt", environ={})
        for p in (mock.patch.object(notify, "os", fake_os),
                  mock.patch.object(notify, "_win_popup", self._popup),
                  mock.patch.object(notify, "_win_beeps", lambda loud: None)):
            p.start()
            self.addCleanup(p.stop)

    def _popup(self, title, msg):
        self.shown.append(title)
        self.gate.wait(10)

    def wait_closed(self):
        if notify._popup_lock.acquire(timeout=10):
            notify._popup_lock.release()

    def wait_shown(self, n):
        for _ in range(500):
            if len(self.shown) >= n:
                return
            threading.Event().wait(0.01)

    def test_only_one_popup_is_open_and_the_rest_are_counted(self):
        for k in range(5):
            notify._os_alert(f"Needs you: Firm {k}", "m", True, "")
        self.wait_shown(1)
        self.assertEqual(len(self.shown), 1)
        self.assertEqual(notify.limit_stats()["popups_skipped"], 4)
        self.gate.set()
        self.wait_closed()
        self.gate.clear()
        notify._os_alert("Needs you: Firm 9", "m", True, "")
        self.wait_shown(2)
        self.assertEqual(len(self.shown), 2)
        self.gate.set()

    def test_500_needs_you_outcomes_open_at_most_one_popup(self):
        from jobwatch import applyqueue
        now = [5_000.0]
        with mock.patch.object(notify, "OS_ENABLED", True), mock.patch.object(notify, "_clock", lambda: now[0]), \
                mock.patch.object(notify, "_spawn", lambda fn, *a: fn(*a)), \
                mock.patch.object(notify, "_schedule", lambda d, fn: FakeTimer(d, fn)):
            for k in range(500):
                now[0] += 1
                applyqueue._notify_outcome({"company": f"Firm {k}", "title": "Software Engineer"}, k, "NEEDS_HUMAN",
                                           "missing: Notice period [notice period]")
        self.wait_shown(1)
        self.assertEqual(len(self.shown), 1)
        self.assertEqual(notify.limit_stats()["popups_skipped"], 2)
        self.assertEqual(notify.limit_stats()["held"], 497)


if __name__ == "__main__":
    unittest.main()
