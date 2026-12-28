"""The overnight pieces wired into the running app: housekeeping at start and every minute tick, the tracker CSV flushed at
shutdown, tracebacks of broad excepts in the log file, a breaker that opens logged as a warning, new work held while too many
runs hang, and quiet OS alerts inside the applying hours. Fake apply API, fake server, fake clock; no browser, no network."""
from __future__ import annotations

import io
import threading
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

from jobwatch import applyqueue, cli, diagnostics, engine, notify, scheduler
from jobwatch.apply import runner
from jobwatch.models import Profile

from tests.web.helpers import Base
from tests.web.test_applyqueue import QueueBase, wait_for

FAIL = ("ERROR", "the application form did not load (posting closed or page changed)")


class _Server:
    server_address = ("127.0.0.1", 8765)

    def __init__(self, calls):
        self.calls = calls

    def serve_forever(self, poll_interval=0.5):
        self.calls.append("serve")
        raise KeyboardInterrupt

    def server_close(self):
        self.calls.append("server_close")


class StartAndStop(Base):
    def run_cli(self):
        calls = []
        store = mock.Mock(wraps=self.store)
        store.flush_tracker.side_effect = lambda: calls.append("flush")
        sched = mock.Mock()
        sched.stop.side_effect = lambda: calls.append("sched_stop")
        lock = mock.Mock()
        patches = [mock.patch.object(cli, "_open_store", return_value=store),
                   mock.patch.object(engine, "recover_interrupted", side_effect=lambda s: calls.append("recover")),
                   mock.patch.object(engine, "ext_startup", side_effect=lambda s: calls.append("ext_startup")),
                   mock.patch.object(runner, "maybe_housekeeping", side_effect=lambda s=None: calls.append(("housekeeping", s))),
                   mock.patch.object(engine.APPLY, "stop", side_effect=lambda *a: calls.append("apply_stop")),
                   mock.patch("jobwatch.scheduler.Scheduler", return_value=sched),
                   mock.patch("jobwatch.web.server.App", return_value=mock.Mock()),
                   mock.patch("jobwatch.web.server.make_server", return_value=_Server(calls)),
                   mock.patch("jobwatch.net.preflight", return_value=(True, "")),
                   mock.patch.object(cli.power, "start"), mock.patch.object(cli.power, "stop")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli._run(cli._parser().parse_args(["--no-browser"]), lock), 0)
        return calls, store

    def test_housekeeping_starts_after_the_release_of_interrupted_jobs_with_the_store(self):
        calls, store = self.run_cli()
        self.assertLess(calls.index("recover"), calls.index(("housekeeping", store)))
        self.assertLess(calls.index(("housekeeping", store)), calls.index("serve"))

    def test_the_pending_tracker_change_is_written_after_the_apply_queue_stopped(self):
        calls, _store = self.run_cli()
        self.assertEqual(calls.count("flush"), 1)
        self.assertLess(calls.index("apply_stop"), calls.index("flush"))
        self.assertLess(calls.index("server_close"), calls.index("flush"))


class SchedulerWiring(Base):
    def test_the_minute_tick_asks_for_housekeeping_with_its_store(self):
        s = scheduler.Scheduler(self.store)
        with mock.patch.object(engine, "reroute_ext_jobs"), mock.patch.object(engine, "apply_tick"), \
                mock.patch.object(scheduler.daily, "tick"), mock.patch.object(runner, "maybe_housekeeping") as hk:
            s._heal(1000.0)
            s._heal(1001.0)                         # within the minute: nothing again
        hk.assert_called_once_with(self.store)

    def test_housekeeping_runs_even_when_the_apply_tick_fails(self):
        s = scheduler.Scheduler(self.store)
        with mock.patch.object(engine, "reroute_ext_jobs"), mock.patch.object(engine, "apply_tick", side_effect=RuntimeError("x")), \
                mock.patch.object(scheduler.daily, "tick"), mock.patch.object(runner, "maybe_housekeeping") as hk:
            with self.assertRaises(RuntimeError):
                s._heal(1000.0)
        hk.assert_called_once_with(self.store)

    def test_a_failing_step_and_a_failing_run_leave_their_traceback_in_the_log(self):
        s = scheduler.Scheduler(self.store, watch_fn=mock.Mock(side_effect=ValueError("bad cycle")))
        boom = RuntimeError("step broke")
        with mock.patch.object(diagnostics, "log_exception") as log:
            with mock.patch.object(s, "_step", side_effect=[boom]), mock.patch.object(s._wake, "wait",
                                                                                     side_effect=lambda t: s._stop.set()):
                s._loop()
            s._run("watch")
        self.assertEqual(log.call_args_list[0], mock.call("scheduler", boom))
        self.assertEqual(log.call_args_list[1][0][0], "scheduler")
        self.assertIsInstance(log.call_args_list[1][0][1], ValueError)


class QueueWiring(QueueBase):
    def setUp(self):
        super().setUp()
        p = self.auto_profile(cap=500)
        engine.save_profile(p)

    def test_an_exception_in_a_run_and_a_form_that_cannot_be_read_are_logged_with_their_traceback(self):
        jid = self.strong(1, "Acme Corp")
        jid2 = self.strong(2, "Globex", source="ashby")
        self.rec.hook = lambda job: (_ for _ in ()).throw(OSError("disk full")) if job["id"] == jid else None
        real_plan = self.apply.build_plan
        self.apply.build_plan = lambda job, a: (_ for _ in ()).throw(ValueError("odd form")) if job["id"] == jid2 \
            else real_plan(job, a)
        with mock.patch.object(diagnostics, "log_exception") as log:
            self.assertTrue(self.auto(jid) and self.auto(jid2))
            self.assertTrue(wait_for(lambda: self.status_of(jid) == "ERROR" and self.status_of(jid2) == "ERROR"))
            engine.APPLY.wait_idle(5)
        where = {c[0][0]: c[0][1] for c in log.call_args_list}
        self.assertIsInstance(where.get(f"apply job {jid}"), OSError)
        self.assertIsInstance(where.get("read form"), ValueError)

    def test_a_breaker_that_opens_is_logged_as_a_warning_the_report_finds(self):
        self.store.set_setting("apply_workers", 1)
        t = datetime.now().timestamp()
        with mock.patch.object(engine, "clock", lambda: t), mock.patch.object(engine, "refill_queue", lambda store, lane: {}):
            ids = [self.strong(i, f"Firm {i}") for i in range(1, applyqueue.BREAKER_FAILS + 1)]
            self.rec.hook = lambda job: FAIL
            self.assertTrue(all(self.auto(j) for j in ids))
            self.assertTrue(wait_for(lambda: engine.APPLY.breakers().get("greenhouse", {}).get("until", 0) > t))
            engine.APPLY.wait_idle(5)
        warns = [e["message"] for e in self.store.recent_events(200) if e["level"] == "warn"]
        self.assertIn("Applications to Greenhouse failed 5 times in a row and are paused for 30 min.", warns)
        self.assertEqual(sum("are paused for" in m for m in warns), 1)


class HungRunsHoldTheQueue(QueueBase):
    def setUp(self):
        super().setUp()
        engine.save_profile(self.auto_profile(cap=500))
        self.hung = {"on": True}
        runs = [{"job": {}, "started": 0, "profile_dir": None}] * runner.ABANDONED_LIMIT
        for name, fn in (("too_many_abandoned", lambda limit=runner.ABANDONED_LIMIT: self.hung["on"]),
                         ("abandoned_runs", lambda: runs if self.hung["on"] else [])):
            p = mock.patch.object(runner, name, fn)
            p.start()
            self.addCleanup(p.stop)
        applyqueue._abandoned_told["on"] = False

    def test_new_work_waits_with_the_hold_text_and_starts_once_they_closed(self):
        text = applyqueue.ABANDONED_HOLD.format(n=runner.ABANDONED_LIMIT)
        self.assertEqual(text, "8 applications stopped answering and their browsers are still open: new applications wait until "
                               "they close.")
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(self.auto(jid))
        self.assertTrue(wait_for(lambda: engine.APPLY.status()["lanes"]["unattended"]["hold"] == text))
        self.assertEqual((self.rec.calls, self.status_of(jid)), ([], "QUEUED"))
        with mock.patch.object(engine, "setup_checklist", return_value=[]):
            self.assertEqual(engine.queue_blockers(self.store)["text"], text)
        self.assertEqual([e["message"] for e in self.store.recent_events(50) if e["message"] == text], [text], "logged once")
        self.hung["on"] = False
        engine.APPLY.poke()
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "SUBMITTED"))

    def test_the_assist_lane_is_not_held(self):
        jid = self.strong(1, "Acme Corp")
        self.assertTrue(engine.APPLY.submit(self.store, jid, auto_submit=False, origin="ui"))
        self.assertTrue(wait_for(lambda: self.status_of(jid) == "SUBMITTED"))


class QuietHours(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(notify.reset_limits)
        engine._quiet.update(on=False, at=None)
        self.addCleanup(engine._quiet.update, on=False, at=None)
        p = Profile()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)

    def at(self, hour):
        return mock.patch.object(engine, "clock", lambda: datetime(2026, 12, 29, hour, 30).timestamp())   # a Tuesday

    def test_quiet_inside_hours_you_set_and_loud_again_outside(self):
        self.store.set_setting("apply_hours_start", 22)
        self.store.set_setting("apply_hours_end", 7)
        with self.at(23):
            self.assertTrue(engine.update_quiet(self.store))
            self.assertTrue(notify.is_quiet())
        with self.at(12):
            self.assertFalse(engine.update_quiet(self.store))
            self.assertFalse(notify.is_quiet())
        msgs = [e["message"] for e in self.store.recent_events(20)]
        self.assertEqual([m for m in msgs if m in (engine.QUIET_ON_TEXT, engine.QUIET_OFF_TEXT)],
                         [engine.QUIET_OFF_TEXT, engine.QUIET_ON_TEXT])

    def test_never_quiet_with_the_default_all_day_hours_or_outside_auto_mode(self):
        with self.at(3):
            self.assertFalse(engine.update_quiet(self.store))
            self.store.set_setting("apply_hours_start", 1)
            self.store.set_setting("apply_hours_end", 6)
            engine.save_profile(Profile())
            self.assertFalse(engine.update_quiet(self.store))
        self.assertFalse(notify.is_quiet())

    def test_the_minute_tick_switches_it_and_a_quiet_alert_still_reaches_the_feed(self):
        self.store.set_setting("apply_hours_start", 22)
        self.store.set_setting("apply_hours_end", 7)
        with self.at(2), mock.patch.object(engine, "setup_checklist", return_value=[]), \
                mock.patch.object(engine, "kick_auto_apply"), mock.patch.object(engine, "unpark_answered"):
            engine.apply_tick(self.store)
        self.assertTrue(notify.is_quiet())
        with mock.patch.object(notify, "OS_ENABLED", True), mock.patch.object(notify, "_os_alert") as os_alert, \
                mock.patch.object(notify, "_spawn", side_effect=lambda fn, *a: fn(*a)):
            notify.notify("Needs you", "A job needs you.", True)
        os_alert.assert_not_called()
        self.assertEqual(notify.alerts_since(0)[-1]["title"], "Needs you")

    def test_a_recent_check_is_reused_only_when_asked(self):
        with mock.patch.object(engine, "quiet_wanted", return_value=False) as wanted:
            engine.update_quiet(self.store)
            engine.update_quiet(self.store, max_age=30.0)
            self.assertEqual(wanted.call_count, 1)
            engine.update_quiet(self.store)
            self.assertEqual(wanted.call_count, 2)

    def test_a_worker_taking_a_job_checks_it_first(self):
        calls = []
        with mock.patch.object(engine, "update_quiet", side_effect=lambda store, profile=None, **kw: calls.append(store)):
            w = applyqueue.ApplyWorker()
            w.idle_exit_s = w.cap_poll_s = 0.05
            done = threading.Event()
            self.apply.run_apply = lambda job, answers, **kw: (done.set(), ("SUBMITTED", "auto-submitted"))[1]
            jid = self.add_job(1, "Backend Engineer")
            self.assertTrue(w.submit(self.store, jid, auto_submit=True, origin="auto"))
            self.assertTrue(done.wait(5))
            w.stop(5)
        self.assertIn(self.store, calls)
