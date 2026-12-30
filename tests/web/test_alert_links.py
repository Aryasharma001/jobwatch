"""Alerts open what they mention: a summary alert links to exactly its jobs (/?told=<key>; the Jobs page lists them under a plain
heading), the Windows popup asks "Open in jobwatch?" and Yes opens the alert's page, and a connected jobwatch page that shows
Chrome notifications (notify=1 on its live stream) takes the popup's place while the sound stays."""
from __future__ import annotations

import argparse
import re
import threading
import time
import types
import unittest
from datetime import datetime
from unittest import mock

from jobwatch import cli, engine, notify
from jobwatch.models import Company, Profile
from jobwatch.web.events import Hub
from jobwatch.web.routing import Req

from tests.web.helpers import Base
from tests.web.test_score_alerts import ScoreAlertBase, job

ALL_TIERS = ["strong", "stretch", "other", "excluded"]
AT_1015 = time.mktime((2026, 12, 30, 10, 15, 7, 0, 0, -1))


class ToldKeys(unittest.TestCase):
    def test_a_key_carries_its_local_time_and_anything_else_is_refused(self):
        key = notify.told_key(AT_1015)
        self.assertRegex(key, r"^20261230101507[0-9a-f]{4}$")
        self.assertGreater(len({notify.told_key(AT_1015) for _ in range(5)}), 1)
        self.assertEqual(notify.told_time(key), datetime(2026, 12, 30, 10, 15, 7))
        for bad in ("", "x", key[:-1], key + "0", "20261330101507abcd", "20261230101507ABCD", None, 5):
            self.assertIsNone(notify.told_time(bad), bad)
        self.assertEqual((notify.told_link(key), notify.told_link("")), ("/?told=" + key, "/"))


class StoreTold(Base):
    def ids(self, key):
        return sorted(r["id"] for r in self.store.list_jobs(told=key, tiers=ALL_TIERS))

    def test_each_batch_lists_exactly_its_jobs(self):
        a, b, c, d = (self.add_job(i, f"Backend Engineer {i}") for i in range(1, 5))
        k1, k2, k3 = (notify.told_key(AT_1015 + n) for n in range(3))
        self.assertEqual(self.store.mark_notified([a, b], told=k1), [a, b])
        self.assertEqual(self.store.mark_notified([b, c], told=k2), [c], "a job told before keeps its batch")
        self.assertEqual(self.store.mark_notified([d]), [d])
        self.store.set_told([d], k3)
        self.assertEqual((self.ids(k1), self.ids(k2), self.ids(k3)), ([a, b], [c], [d]))
        self.assertEqual(self.store.count_jobs(told=k1, tiers=ALL_TIERS), 2)
        self.assertEqual(self.store.count_jobs(), 4)


class SummaryLinks(ScoreAlertBase):
    def told_ids(self, link):
        m = re.fullmatch(r"/\?told=(\w+)", link)
        self.assertIsNotNone(m, link)
        return sorted(r["id"] for r in self.store.list_jobs(told=m.group(1), tiers=ALL_TIERS, limit=500))

    def test_a_first_sweep_summary_links_to_exactly_its_jobs(self):
        self.src.market = [Company("Globex", "greenhouse", "globex", tier="market"),
                           Company("Initech", "greenhouse", "initech", tier="market")]
        self.board([job(1, "Backend score 90"), job(2, "Backend score 85"), job(3, "Backend score 40")])
        self.board([job(1, "Backend score 95", "Initech", "initech")], "initech")
        self.sweep()
        [c] = self.rec.calls
        self.assertEqual((c["title"], c["kind"]), ("Strong matches found", "summary"))
        self.assertEqual(self.told_ids(c["link"]), sorted([self.jid(1), self.jid(2), self.jid(1, "initech")]))

    def test_a_rescore_summary_links_to_the_jobs_it_lifted_only(self):
        self.board([job(i, f"Backend {i} score 50") for i in range(1, 6)] + [job(9, "Backend score 95")])
        self.sweep()
        self.m.bump = 40
        self.rescore()
        first, lifted = self.rec.calls
        self.assertEqual(self.told_ids(first["link"]), [self.jid(9)])
        self.assertEqual(lifted["title"], "Strong matches found")
        self.assertEqual(self.told_ids(lifted["link"]), sorted(self.jid(i) for i in range(1, 6)))

    def test_more_new_jobs_links_to_exactly_the_jobs_that_had_no_popup(self):
        self.baseline()
        self.board([job(1, "Backend score 20")] + [job(i, f"Backend {i} score {90 + i}") for i in range(2, 7)])
        self.sweep()
        [more] = [c for c in self.rec.calls if c["title"] == "More new jobs"]
        quiet = [c["job_id"] for c in self.rec.calls if c["title"].startswith("Strong match") and not c["os_level"]]
        self.assertEqual(len(quiet), 2)
        self.assertEqual(self.told_ids(more["link"]), sorted(quiet))
        loud = [c for c in self.rec.calls if c["title"].startswith("Strong match") and c["os_level"]]
        self.assertTrue(all(c["link"] == "/job/%d" % c["job_id"] for c in loud), "a single job keeps its own page")


class AppBase(Base):
    def setUp(self):
        super().setUp()
        from jobwatch.web.app import App
        engine.save_profile(Profile(current_title="Engineer"))
        self.app = App(self.store)
        self.addCleanup(self.app.events.stop)

    def page(self, path, **query):
        resp = self.app.handle(Req("GET", path, {k: [v] for k, v in query.items()}, {}, {}))
        return resp.status, resp.body.decode("utf-8")


class ToldView(AppBase):
    def listed(self, body):
        return sorted({int(x) for x in re.findall(r'data-href="/job/(\d+)"', body)})

    def test_the_jobs_of_one_alert_whatever_the_default_filters_except_not_interested(self):
        a = self.add_job(1, "Backend Engineer", company="Acme Corp")
        b = self.add_job(2, "Sales Manager", company="Globex")            # excluded: outside the default filters
        c = self.add_job(3, "Backend Developer", company="Initech")
        d = self.add_job(4, "Go Engineer", company="Firm 1")
        self.add_job(5, "Platform Engineer", company="Globex")               # not in the alert
        self.store.set_job_state(c, "applied_manually")                      # Hide applied would hide it
        self.store.set_job_state(d, "dismissed")                             # Not interested stays out
        key = notify.told_key(AT_1015)
        self.store.mark_notified([a, b, c, d], told=key)
        status, body = self.page("/", told=key)
        self.assertEqual(status, 200)
        self.assertEqual(self.listed(body), sorted([a, b, c]))
        self.assertIn("From the alert on 30 Dec at 10:15: 3 jobs", body)
        self.assertIn("1 you marked Not interested is left out.", body)
        self.assertRegex(body, r'<a [^>]*href="/"[^>]*>(<[^>]+>)*Show all jobs')

    def test_an_alert_from_today_says_only_the_time_and_a_bad_key_is_the_usual_page(self):
        a = self.add_job(1, "Backend Engineer")
        key = notify.told_key()
        self.store.mark_notified([a], told=key)
        body = self.page("/", told=key)[1]
        self.assertIn("From the alert at %s: 1 job<" % notify.told_time(key).strftime("%H:%M"), body)
        for bad in ("x", key + "1"):
            body = self.page("/", told=bad)[1]
            self.assertNotIn("From the alert", body)
            self.assertIn("jobs fit your profile", body)


class SettingsSwitch(AppBase):
    def test_the_alerts_section_has_the_chrome_notifications_switch(self):
        body = self.page("/settings")[1]
        section = body[body.index('id="checking"'):body.index('id="run"')]
        self.assertIn("Show alerts as Chrome notifications", section)
        self.assertRegex(section, r'<input [^>]*type="checkbox"[^>]*data-browser-alerts')


class LiveStreamFlag(AppBase):
    def test_a_stream_opened_with_notify_1_counts_as_a_page_that_shows_alerts(self):
        hub = Hub(lambda: {}, lambda after: [], lambda: 0, poll=0.01)
        self.addCleanup(hub.stop)
        a = hub.open(notify=False)
        self.assertFalse(hub.notifying())
        b = hub.open(notify=True)
        self.assertTrue(hub.notifying())
        hub.close(b)
        self.assertFalse(hub.notifying())
        hub.close(a)

    def test_the_app_reads_the_flag_from_the_query(self):
        plain = self.app.api_events(Req("GET", "/api/events", {}, {}, {}))
        self.assertFalse(self.app.events.notifying())
        shows = self.app.api_events(Req("GET", "/api/events", {"notify": ["1"]}, {}, {}))
        self.assertEqual(shows.status, 200)
        self.assertTrue(self.app.events.notifying())
        shows.close()
        plain.close()
        self.assertFalse(self.app.events.notifying())


class FeedPop(unittest.TestCase):
    def setUp(self):
        notify.reset_limits()
        self.addCleanup(notify.reset_limits)

    def test_pop_marks_the_alerts_shown_outside_the_page(self):
        cases = [(dict(loud=True), True), (dict(loud=False), False), (dict(loud=True, os_level=False), False)]
        with mock.patch.object(notify, "OS_ENABLED", False):
            for kw, want in cases:
                self.assertEqual(notify.notify("t", "m", **kw)["pop"], want, kw)
            notify.set_quiet(True)
            self.assertFalse(notify.notify("t", "m", True)["pop"], "quiet hours")
            notify.set_quiet(False)


class FakeUser32:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def MessageBoxW(self, owner, text, title, flags):    # noqa: N802 (the Windows name)
        self.calls.append((text, title, flags))
        return self.answer


class WindowsPopup(unittest.TestCase):
    YES, NO = 6, 7

    def setUp(self):
        notify.reset_limits()
        self.addCleanup(notify.reset_limits)
        self.addCleanup(notify.serve_at, 0)
        self.user32, self.opened, self.beeps = FakeUser32(self.YES), [], []
        fake_os = types.SimpleNamespace(name="nt", environ={})
        for p in (mock.patch.object(notify, "os", fake_os), mock.patch.object(notify, "OS_ENABLED", True),
                  mock.patch.object(notify, "_spawn", lambda fn, *a: fn(*a)),
                  mock.patch("ctypes.windll", types.SimpleNamespace(user32=self.user32), create=True),
                  mock.patch.object(notify.webbrowser, "open", self.opened.append),
                  mock.patch.object(notify, "_win_beeps", self.beeps.append)):
            p.start()
            self.addCleanup(p.stop)

    def alert(self, link="", job_id=None, kind="job"):
        notify.notify("Strong matches found", "jobwatch found 12 jobs.", True, link=link, job_id=job_id, kind=kind)
        self.assertTrue(notify._popup_lock.acquire(timeout=10), "the popup never closed")
        notify._popup_lock.release()

    def test_yes_opens_the_alerts_page_in_the_browser(self):
        notify.serve_at(8799)
        self.alert("/?told=20261230101507abcd", kind="summary")
        [(text, title, flags)] = self.user32.calls
        self.assertEqual(title, "Strong matches found")
        self.assertTrue(text.endswith("\n\nOpen in jobwatch?"), text)
        self.assertEqual(flags & 0x4, 0x4, "Yes and No")
        self.assertEqual(flags & 0x40000, 0x40000, "topmost")
        self.assertEqual(self.opened, ["http://127.0.0.1:8799/?told=20261230101507abcd"])
        self.assertEqual(self.beeps, [True])

    def test_no_opens_nothing(self):
        notify.serve_at(8799)
        self.user32.answer = self.NO
        self.alert("/job/4")
        self.assertEqual(len(self.user32.calls), 1)
        self.assertEqual(self.opened, [])

    def test_a_job_without_a_local_link_opens_its_page_and_nothing_else_opens_jobs(self):
        notify.serve_at(8799)
        self.alert("https://example.com/acme/1", job_id=7)
        self.alert()
        self.assertEqual(self.opened, ["http://127.0.0.1:8799/job/7", "http://127.0.0.1:8799/"])
        self.assertEqual(notify.page_url("", "7"), "http://127.0.0.1:8799/", "an odd job id never breaks the alert")

    def test_without_the_port_the_popup_only_says_ok(self):
        self.alert("/job/4")
        [(text, _title, flags)] = self.user32.calls
        self.assertEqual((text, flags & 0x4), ("jobwatch found 12 jobs.", 0))
        self.assertEqual(self.opened, [])

    def test_a_page_that_shows_chrome_notifications_takes_the_popups_place_and_the_sound_stays(self):
        notify.serve_at(8799, lambda: True)
        self.alert("/job/4")
        self.assertEqual((self.user32.calls, self.opened, self.beeps), ([], [], [True]))
        notify.serve_at(8799, lambda: False)
        self.alert("/job/4")
        self.assertEqual(len(self.user32.calls), 1)


class StartTellsTheServerPort(Base):
    def test_run_gives_notify_the_real_port_and_the_page_check(self):
        made = {}

        class Srv:
            server_address = ("127.0.0.1", 8799)

            def serve_forever(self, poll_interval=0.5):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        def make_server(app, port):
            made["app"] = app
            return Srv()

        sched = mock.MagicMock()
        args = argparse.Namespace(once=False, port=8765, no_browser=True, insecure=False)
        lock = mock.MagicMock()
        self.addCleanup(notify.serve_at, 0)
        with mock.patch("jobwatch.web.server.make_server", make_server), \
                mock.patch("jobwatch.scheduler.Scheduler", return_value=sched), \
                mock.patch("jobwatch.net.preflight", return_value=(True, "ok")), mock.patch("builtins.print"):
            self.assertEqual(cli._run(args, lock), 0)
        made["app"].events.stop()
        self.assertEqual(notify._server["port"], 8799)
        self.assertEqual(notify._server["pages"], made["app"].events.notifying)
        threading.Event().wait(0.05)


if __name__ == "__main__":
    unittest.main()
