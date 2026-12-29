"""Copy and state honesty across the pages: the Settings Limits summary and its groups, one status card per page, the Needs you
"Why" line from the real stop reason, posting age instead of first-seen age, real control names, /start labels that follow the
state, numbers derived from the engine's constants, and how each top fit gets applied to."""
from __future__ import annotations

import re
import time
import unittest
from datetime import datetime, timedelta, timezone

from jobwatch import applyqueue, engine, sites
from jobwatch.ext.pairing import CODE_TTL_S
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _ext, _limits, _status
from jobwatch.web.views import applications as av
from jobwatch.web.views import dashboard as dv
from jobwatch.web.views import job_detail as jd
from jobwatch.web.views import jobs as jv
from jobwatch.web.views import needs as nv
from jobwatch.web.views import settings as sv
from jobwatch.web.views import start as stv
from jobwatch.web.views import welcome as wv

from tests.web.helpers import WebBase
from tests.web.pages.test_dashboard import full_vm, text_of
from tests.web.pages.test_start import journey
from tests.web.ui.lint import assert_clean_page

NOW = time.time()


def utc_text(days_ago: float) -> str:
    return (datetime.fromtimestamp(NOW, timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_text(hours_ago: float) -> str:
    return datetime.fromtimestamp(NOW - hours_ago * 3600).isoformat(timespec="seconds")


# --------------------------------------------------------------------------------------------------------- settings
class LimitsSummary(unittest.TestCase):
    def text(self, **kw):
        return " ".join(t for _l, t, _h in _limits.lines(_limits.LimitsVM(**kw)))

    def test_each_limit_is_the_sentence_the_engine_enforces(self):
        t = self.text(mode="auto", cap=40, cooldown_days=7, workers=10, vendor_limit=5, max_age=30)
        self.assertIn("At most 40 applications per day, counted from midnight. It counts applications that went out", t)
        self.assertIn("One application per company every 7 days", t)
        self.assertIn("Auto mode applies at any hour, every day.", t)
        self.assertIn("up to 10 applications at the same time", t)
        self.assertIn("At most 5 applications on the same application site", t)
        self.assertIn("jobs posted in the last 30 days", t)
        t = self.text(mode="review", cap=1, cooldown_days=0, hours_start=22, hours_end=7, days=0b0011111, night=True, workers=1)
        self.assertIn("At most 1 application per night, counted from 22:00. It counts forms filled for you", t)
        self.assertIn("No company cooldown", t)
        self.assertIn("between 22:00 and 07:00 by this computer's clock, on Mon, Tue, Wed, Thu, Fri.", t)
        self.assertIn("belong to the evening they started on", t)
        self.assertIn("No posting-age limit", t)
        self.assertIn("starts no application by itself", self.text(cap=0))

    def test_right_now_comes_from_the_getters_or_is_left_out(self):
        self.assertEqual(_limits.now_line(_limits.LimitsVM(mode="auto", cap=10, done=None)), "")
        # what is left comes from forecast.tonight (the Tonight card's limit), not cap minus done: before the window the count
        # may start again (the old "so 7 more can go out" read as a contradiction next to "About 10 from 22:00")
        line = _limits.now_line(_limits.LimitsVM(mode="auto", cap=10, done=3, window_text="Applying hours: next start 22:00.",
                                                 since="today", left=7, begin="22:00", end="07:00"))
        self.assertIn("3 applied today. The limit leaves 7 of 10 for 22:00 to 07:00.", line)
        self.assertIn("next start 22:00", line)
        line = _limits.now_line(_limits.LimitsVM(mode="auto", cap=10, done=6, since="since 22:00 on Sunday", left=10,
                                                 begin="22:00", end="07:00"))
        self.assertIn("6 applied since 22:00 on Sunday. The count starts again at 22:00, so the limit leaves 10 of 10", line)
        self.assertIn("leaves 0 of 2 until 07:00", _limits.now_line(_limits.LimitsVM(mode="review", cap=2, done=5, left=0,
                                                                                     open_now=True, end="07:00")))
        practice = _limits.now_line(_limits.LimitsVM(mode="auto", cap=10, done=0, practice=True, left=None))
        self.assertIn("practice fills never count against the daily limit", practice)
        self.assertNotIn("leaves", practice)


class SettingsPage(WebBase):
    def test_limits_on_top_groups_closed_and_every_field_kept(self):
        _, _, body = self.get("/settings")
        assert_clean_page(body)
        self.assertLess(body.index('id="limits"'), body.index('class="settings__group"'))
        cap = engine.load_profile().max_apply_per_day
        self.assertIn("At most %d applications per day" % cap, body)
        self.assertIn("every %d days" % engine.PACING_DEFAULTS["company_cooldown_days"], body)
        self.assertIn("At most %d applications on the same application site" % applyqueue.VENDOR_LIMIT, body)
        self.assertEqual(len(re.findall(r'<details class="settings__group" id="group-[a-z]+">', body)), len(sv.GROUPS))
        self.assertNotIn('class="settings__group" id="group-applying" open', body)
        for name in ("interval_minutes", "market_interval_minutes", "os_alerts", "daily_summary",
                     "company_cooldown_days", "apply_gap_min", "apply_gap_max", "apply_job_timeout_s", "max_apply_per_day",
                     "apply_workers", "apply_headless", "strict_captcha", "apply_hours_start", "apply_hours_end", "apply_days",
                     "apply_days_form", "enabled"):
            self.assertIn('name="%s"' % name, body, name)
        self.assertNotIn('name="followup_days"', body)         # the no-reply count was removed (2026-12-29)
        for anchor, _label in sv.INDEX:
            self.assertEqual(body.count('id="%s"' % anchor), 1, anchor)
        self.assertNotIn("looks like a person", body)
        self.assertIn("not hit in bursts", body)
        self.assertIn("1 to %d" % applyqueue.MAX_WORKERS, body)
        self.assertIn('max="%d"' % applyqueue.MAX_WORKERS, body.split('name="apply_workers"', 1)[1][:200])

    def test_a_section_waiting_for_you_stays_open_above_the_groups(self):
        vm = sv.settings_vm(None, [], True, True, (False, "timed out"), {}, "/tmp/x",
                            extension=_ext.ExtensionVM(code="ABCD-1234", code_until="14:15"))
        out = str(sv.render(Ctx(), vm))
        waiting = out.split('class="settings__waiting"', 1)[1].split('<details class="settings__group"', 1)[0]
        for anchor in ("extension", "run", "certificates"):
            self.assertIn('id="%s"' % anchor, waiting, anchor)
        self.assertIn("ABCD-1234", waiting)
        self.assertIn("The code works once, for %d minutes" % (CODE_TTL_S // 60), waiting)
        self.assertEqual(sv.needs_action(sv.settings_vm(None, [], False, True, None, {}, "")), ())


# --------------------------------------------------------------------------------------------------------- status card
class StatusCard(unittest.TestCase):
    RUNNER = "No browser is installed on this computer and the browser extension has not responded: open your browser."
    EXT = {"banner": True, "state": "waiting", "text": "Waiting for the extension: open your browser"}

    def card(self, st, here="/"):
        return str(_status.card(st, here, "x-status") or "")

    def test_runner_problem_is_said_once_with_one_action(self):
        out = self.card(_status.RunStatus("no_browser", self.RUNNER, self.EXT, "playwright", 2))
        t = text_of(out)
        self.assertEqual(t.count("open your browser"), 1, "the extension banner says what the blocker already says")
        self.assertIn("pip install playwright", t)
        self.assertIn("2 applications stopped because no browser was available", t)
        self.assertEqual(len(re.findall(r"<a ", out)), 1)
        self.assertIn('id="x-status">' + self.RUNNER, out)

    def test_other_blocker_keeps_the_extension_line_and_its_own_action(self):
        cap = engine.CAP_TEXT.format(done=10, cap=10)
        out = self.card(_status.RunStatus("daily_cap", cap, self.EXT), "/applications")
        self.assertIn(cap, text_of(out))
        self.assertIn("Waiting for the extension: open your browser.", text_of(out))
        self.assertIn('href="/settings#pacing"', out)
        self.assertEqual(self.card(_status.RunStatus()), "")
        self.assertNotIn("<a ", self.card(_status.RunStatus("needs_full", "Needs you is full."), "/needs-you"))

    def test_each_page_shows_one_card_and_no_separate_banner(self):
        q = dv.QueueLine(status_line=self.RUNNER, status_code="no_browser")
        dash = str(dv.render(Ctx(), full_vm(queues=q, ext_health=self.EXT)))
        apps = str(av.render(Ctx(), av.ApplicationsVM(status_line=self.RUNNER, status_code="no_browser", ext_health=self.EXT)))
        needs = str(nv.render(Ctx(), nv.NeedsVM(status_line=self.RUNNER, status_code="no_browser", ext_health=self.EXT)))
        for name, out in (("dashboard", dash), ("applications", apps), ("needs", needs)):
            self.assertEqual(out.count('class="notice status-card'), 1, name)
            self.assertEqual(text_of(out).count("has not responded"), 1, name)
            self.assertNotIn("Waiting for the extension: open your browser", text_of(out), name)


# --------------------------------------------------------------------------------------------------------- needs you
class NeedsWhy(unittest.TestCase):
    def why(self, **kw):
        return text_of(str(nv._why(nv.NeedItem(1, "Role", **kw))))

    def test_the_why_line_comes_from_the_stop_reason_not_the_prediction(self):
        t = self.why(note="The page asks to verify you are human.", reason="Standard form; every field can be filled.",
                     verdict="auto")
        self.assertIn("Why it stopped: A CAPTCHA only you can solve.", t)
        self.assertNotIn("every field can be filled", t)
        self.assertIn("The site emailed you a code to enter", self.why(note="waiting for the emailed security code"))
        self.assertNotIn("Why", self.why(note="missing: Expected salary [pay]", reason="Standard form", verdict="auto"))
        self.assertNotIn("every field", self.why(note="the form changed", reason="every field can be filled", verdict="auto"))
        self.assertIn("Why: 2 required question(s) need you", self.why(note="x", reason="2 required question(s) need you",
                                                                      verdict="assist"))


# --------------------------------------------------------------------------------------------------------- job age
class PostingAge(unittest.TestCase):
    def test_lists_show_the_posted_age_when_the_date_is_known(self):
        j = jv.JobRow(1, "Role", first_seen=local_text(6), posted_ts=utc_text(34.2), posted_conf="exact")
        short, title = jv.job_age(j, NOW)
        self.assertEqual(short, "34d")
        self.assertTrue(title.startswith("Posted "))
        self.assertEqual(jv.posted_phrase(j, NOW), "posted 34 days ago")
        self.assertEqual(jv.posted_phrase(jv.JobRow(1, "R", posted_ts=utc_text(3), posted_conf="inferred"), NOW),
                         "posted about 3 days ago")
        unknown = jv.JobRow(1, "Role", first_seen=local_text(6), posted_ts=utc_text(34), posted_conf="unknown")
        short, title = jv.job_age(unknown, NOW)
        self.assertEqual(short, "6h")
        self.assertIn("the posting date is not known", title)
        self.assertEqual(jv.posted_phrase(unknown, NOW), "")

    def test_the_wire_row_shows_the_posted_age(self):
        j = jv.JobRow(1, "Role", first_seen=local_text(6), posted_ts=utc_text(34.2), posted_conf="exact")
        w = jv.wire_job(Ctx(), j, NOW, "/jobs")
        self.assertEqual(w.age, "34d")
        self.assertTrue(w.age_title.startswith("Posted "))

    def test_job_detail_says_first_seen_only_without_a_date_and_names_the_company(self):
        known = jv.JobRow(4, "Engineer", company="Acme Corp", first_seen=local_text(6), posted_ts=utc_text(34.2), posted_conf="date_only")
        out = str(jd.render(Ctx(), jd.JobDetail(job=known, now=NOW)))
        self.assertIn("<title>Engineer at Acme Corp - jobwatch</title>", out)
        meta = text_of(out.split('class="job-detail__meta"', 1)[1].split("</p>", 1)[0])
        self.assertIn("posted 34 days ago", meta)
        self.assertNotIn("first seen", meta)
        undated = jv.JobRow(4, "Engineer", first_seen=local_text(6))
        meta = text_of(str(jd.render(Ctx(), jd.JobDetail(job=undated, now=NOW))).split('class="job-detail__meta"', 1)[1]
                       .split("</p>", 1)[0])
        self.assertIn("posting date unknown", meta)
        self.assertIn("first seen 6h ago", meta)


class RealControls(unittest.TestCase):
    def test_not_started_names_only_buttons_the_page_shows(self):
        for applyable in (True, False):
            j = jv.JobRow(4, "Engineer", url="https://example.com/j/4", applyable=applyable)
            out = str(jd.render(Ctx(), jd.JobDetail(job=j, now=NOW)))
            line = text_of(out.split('id="jd-app"', 1)[1].split("</section>", 1)[0])
            controls = re.findall(r"[Pp]ress ([A-Z][a-z]+(?: [a-z]+)?)", line)
            self.assertGreaterEqual(len(controls), 2, line)
            for control in controls:
                self.assertIn(">%s<" % control, out.replace('<span class="btn__label">', ">"), (applyable, control))
            self.assertEqual("Assisted apply" in line, applyable)


# --------------------------------------------------------------------------------------------------------- start
class StartLabels(unittest.TestCase):
    def stamps(self, **kw):
        out = str(stv.render(Ctx(), stv.start_vm(journey(**kw), {})))
        return out, re.findall(r'<h2 class="journey__title">([^<]+)</h2><span class="stamp[^"]*">([^<]+)</span>', out)

    def test_a_sweep_that_has_not_started_is_not_in_progress(self):
        out, st = self.stamps(sweep_done=False, sweep_running=False)
        self.assertEqual(dict(st)["First market sweep"], "Not started")
        self.assertIn("The first sweep has not started", out)
        _out, st = self.stamps(sweep_done=False, sweep_running=True)
        self.assertEqual(dict(st)["First market sweep"], "In progress")
        _out, st = self.stamps(apply={"started": True, "queued": 1, "done_today": 0, "cap": 10})
        self.assertEqual(dict(st)["Applying"], "Started")

    def test_no_button_that_cannot_do_anything(self):
        out, _st = self.stamps(counts={"strong": 0, "stretch": 0, "applyable_strong": 0, "total": 3})
        self.assertNotIn("top 0", out)
        self.assertNotIn("Start applying", out)
        out, _st = self.stamps(apply={"started": False, "queued": 0, "done_today": 10, "cap": 10})
        self.assertNotIn("Start applying", out)
        self.assertIn("daily cap is reached", out)


# --------------------------------------------------------------------------------------------------------- copy and numbers
class DerivedNumbers(unittest.TestCase):
    def test_welcome_uses_the_worker_limit_and_no_human_pace_claim(self):
        out = text_of(str(wv.render(Ctx(), wv.WelcomeVM())))
        self.assertIn("(1 to %d)" % applyqueue.MAX_WORKERS, out)
        for claim in ("one to six", "pace human", "looks like a person"):
            self.assertNotIn(claim, out)

    def test_extension_and_events_numbers_come_from_their_constants(self):
        from jobwatch.ext.health import SILENT_S
        self.assertIn("in the last %d minutes" % (SILENT_S // 60), _ext.ROUTING_TEXT)
        self.assertIn("The last %d things" % sv.EVENTS_SHOWN, str(sv._events(sv.SettingsVM())))
        number = {k: (lo, hi, d) for k, _l, lo, hi, d, _h in sv.PACING_NUMBERS}
        self.assertEqual(number["apply_workers"][1], applyqueue.MAX_WORKERS)
        self.assertEqual(number["company_cooldown_days"][2], engine.PACING_DEFAULTS["company_cooldown_days"])


class TopFitsShowHowTheyGetApplied(unittest.TestCase):
    def test_each_top_fit_carries_a_mark(self):
        rows = (jv.JobRow(1, "A", source="greenhouse", verdict="alert"), jv.JobRow(2, "B", source="greenhouse", site_level=sites.APPLIES),
                jv.JobRow(3, "C", source="workday", site_level=sites.ALERT))
        out = str(dv.render(Ctx(), full_vm(top=rows)))
        top = out.split('id="dash-top"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(re.findall(r'class="wire__mark[^"]*"[^>]*>([^<]+)<', top), ["apply yourself", "auto", "apply yourself"])


if __name__ == "__main__":
    unittest.main()
