"""One number per thing on every page, each labelled with the period it covers (counts.py is the one source): a synthetic
22:00-07:00 night served by the real web app and read the next evening at 20:30. Last night, the dashboard (Last night card,
Last 24 hours, tiles, the Applying panel, the Tonight card), Applications and Settings, Limits show the same figure for the same
bucket; practice fills and jobs you marked as applied have their own words wherever they are listed; the job page says what can
really be done; the overnight checklist names Auto mode, Playwright and the start at sign-in; Before tonight and Needs you group
the same questions; and the safety fixes of /profile/once and safe_next."""
from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import counts, engine, forecast, power, report
from jobwatch.web.routing import safe_next
from jobwatch.web.views import _overnight, _tonight
from jobwatch.web.views import last_night as night_view

from tests.web.helpers import Q, WebBase

# (status, note, minutes after 22:00, company): one job each, like the synthetic night of the product review
NIGHT = (("SUBMITTED", "auto-submitted: confirmation seen", 30), ("SUBMITTED", "auto-submitted: confirmation seen", 60),
         ("SUBMITTED", "auto-submitted: confirmation seen", 90), ("SUBMITTED", "marked as applied by you", 100),
         ("UNCONFIRMED", "the form went away without a confirmation", 120),
         ("UNCONFIRMED", "the form went away without a confirmation", 130),
         ("FILLED", engine.PRACTICE_NOTE, 140), ("FILLED", engine.PRACTICE_NOTE, 150),
         ("FILLED", "filled, not submitted; screenshot: x.png", 160),
         ("NEEDS_HUMAN", "missing: Notice period [question]", 170), ("NEEDS_HUMAN", "missing: Notice period [question]", 180),
         ("NEEDS_HUMAN", "missing: CAPTCHA [captcha]", 190), ("ERROR", "browser error: page crashed", 200),
         ("ERROR", "timeout: the page stopped responding", 210), ("NO_BROWSER", "no browser available", 220),
         ("SKIPPED", "the posting was closed", 230))


def main_of(body: str) -> str:
    return body.split("<main", 1)[1].split("</main>", 1)[0]


def text_of(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split()).replace("( ", "(")


def ledger_cells(html: str) -> dict:
    """{row label: number} of the Last night counts ledger."""
    part = html.split('id="night-counts"', 1)[1].split("</section>", 1)[0]
    return {k: int(v) for k, v in re.findall(r"<strong>([^<]+)</strong>.*?</td><td class=\"num\">(\d+)</td>", part, re.S)}


def section_of(html: str, sid: str) -> str:
    return html.split('id="%s"' % sid, 1)[1].split("</section>", 1)[0]


class SyntheticNight(WebBase):
    """The night 22:00-07:00 that ended this morning, read at 20:30."""

    def setUp(self):
        super().setUp()
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        self.now = today.replace(hour=20, minute=30)
        self.night0 = today - timedelta(hours=2)                 # yesterday 22:00
        clock = mock.patch.object(engine, "clock", return_value=self.now.timestamp())
        clock.start()
        self.addCleanup(clock.stop)
        p = engine.load_profile()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        engine.save_pacing(self.store, p, apply_hours_start=22, apply_hours_end=7)
        self.ids = []
        for i, (status, note, minutes) in enumerate(NIGHT, start=1):
            jid = self.add_job(i, "Backend Engineer %d" % i, token="t%d" % i, company="Firm %d" % i)
            self.store.set_application(jid, status, note)
            self.at(jid, self.night0 + timedelta(minutes=minutes))
            self.ids.append(jid)
        self.store.set_setting(power.SINCE_KEY, (self.night0 - timedelta(days=3)).isoformat(timespec="seconds"))
        self.store.set_setting(power.ALIVE_KEY, self.now.isoformat(timespec="seconds"))

    def at(self, jid: int, when: datetime) -> None:
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE id=(SELECT MAX(id) FROM applications WHERE job_id=?)",
                       (when.isoformat(timespec="seconds"), jid))

    def gap(self, a: datetime, b: datetime) -> None:
        self.store.log_event("warn", power.GAP_TEXT.format(start=a, end=b))
        with self.store._tx() as db:
            db.execute("UPDATE events SET time=? WHERE id=(SELECT MAX(id) FROM events)", (b.isoformat(timespec="seconds"),))

    def report(self) -> dict:
        since, until = report.period_for_night(self.now, 22, 7)
        return report.last_night(self.store, since, until, self.now.timestamp())


class LastNightRows(SyntheticNight):
    def test_every_row_is_its_bucket_and_the_rows_add_up_to_the_jobs(self):
        r = self.report()
        cells = ledger_cells(main_of(self.get("/last-night")[2]))
        want = {night_view.label(b): n for b, n in r["buckets"].items() if n or b in night_view.ALWAYS}
        self.assertEqual(cells, want)
        self.assertEqual(sum(cells.values()), r["jobs"])
        self.assertEqual(r["jobs"], len(NIGHT))
        self.assertEqual((cells["Sent and confirmed by the site"], cells["Marked as applied by you"]), (3, 1))
        self.assertEqual(cells["Could not start a browser"], 1)

    def test_marked_by_you_is_never_called_confirmed_and_no_browser_has_its_sentence(self):
        m = main_of(self.get("/last-night")[2])
        marked = m.split("<strong>Marked as applied by you</strong>", 1)[1].split("</tr>", 1)[0]
        self.assertNotIn("site showed a confirmation", marked)
        self.assertIn("jobwatch saw no confirmation from the site", marked)
        nb = m.split("<strong>Could not start a browser</strong>", 1)[1].split("</tr>", 1)[0]
        self.assertIn("Chrome could not start or was missing: these did not run.", nb)
        self.assertIn('href="/applications?status=NO_BROWSER"', nb)

    def test_the_practice_sentence_is_shown_once(self):
        m = text_of(main_of(self.get("/last-night")[2]))
        self.assertEqual(m.count("2 forms were filled for practice; nothing was sent."), 1)

    def test_a_job_still_queued_at_the_end_gets_its_row(self):
        jid = self.add_job(99, "Platform Engineer", token="t99", company="Firm 99")
        self.store.set_application(jid, "QUEUED", "queued for auto-apply")
        self.at(jid, self.night0 + timedelta(hours=8))
        cells = ledger_cells(main_of(self.get("/last-night")[2]))
        self.assertEqual(cells["Waiting or running"], 1)
        self.assertEqual(sum(cells.values()), len(NIGHT) + 1)

    def test_every_row_link_is_an_all_time_list_and_says_so_or_the_list_of_now(self):
        m = main_of(self.get("/last-night")[2])
        for words in re.findall(r'class="night__see">([^<]+)</a>', m):
            self.assertTrue(words.endswith(", every date") or words.endswith(" now"), words)

    def test_the_gap_comes_before_any_count(self):
        self.gap(self.night0 + timedelta(hours=4, minutes=10), self.night0 + timedelta(hours=9, minutes=30))
        m = main_of(self.get("/last-night")[2])
        line = "jobwatch was running for 4 h 10 min of the 9 h window: the rest it was not running or the computer was asleep."
        self.assertIn(line, m)
        self.assertIn("Not running or asleep from 02:10 to 07:00.", m)
        self.assertLess(m.index(line), m.index('id="night-counts"'))
        self.assertLess(m.index(line), m.index("night__headline"))
        self.assertEqual(text_of(m).count(line), 1, "the report's headline is not repeated under it")
        card = section_of(main_of(self.get("/")[2]), "dash-night")
        self.assertLess(card.index(line), card.index("night-card__headline"))

    def test_no_gap_says_nothing_about_coverage(self):
        self.assertNotIn("night__coverage", main_of(self.get("/last-night")[2]))


class SamePeriodSameNumber(SyntheticNight):
    def test_today_is_the_cap_day_and_every_page_says_the_same(self):
        today = counts.today_counts(self.store, self.now)
        applied = today["applied"]
        self.assertEqual(applied, 6)                       # 3 confirmed + 1 marked + 2 not confirmed: practice never counts
        since = "since 22:00 on %s" % self.night0.strftime("%A")
        dash = text_of(main_of(self.get("/")[2]))
        self.assertIn("Applied %s: %d of 10" % (since, applied), dash)
        apps = text_of(main_of(self.get("/applications?status=")[2]))
        self.assertIn("Since 22:00 on %s: %d applied, as the daily limit of 10 counts them (3 sent and confirmed by the site, "
                      "1 marked as applied by you, 2 sent but not confirmed)" % (self.night0.strftime("%A"), applied), apps)
        limits = text_of(section_of(main_of(self.get("/settings")[2]), "limits"))
        self.assertIn("%d applied %s." % (applied, since), limits)
        self.assertNotIn("more can go out", limits)

    def test_limits_and_tonight_use_the_same_figure(self):
        plan = forecast.tonight(self.store)
        left = plan["cap"]["left"]
        self.assertEqual(left, 10, "a new cap day starts at 22:00")
        limits = text_of(section_of(main_of(self.get("/settings")[2]), "limits"))
        self.assertIn("The count starts again at 22:00, so the limit leaves %d of 10 for 22:00 to 07:00." % left, limits)
        tonight = text_of(section_of(main_of(self.get("/")[2]), "dash-tonight"))
        self.assertIn(plan["limit_text"], tonight)

    def test_practice_on_says_practice_never_counts(self):
        engine.save_pacing(self.store, engine.load_profile(), rehearsal=1)
        limits = text_of(section_of(main_of(self.get("/settings")[2]), "limits"))
        self.assertIn("practice fills never count against the daily limit", limits)
        self.assertNotIn("leaves", limits)

    def test_last_24_hours_and_last_night_agree_on_every_bucket_over_the_same_period(self):
        engine.save_pacing(self.store, engine.load_profile(), apply_hours_start=0, apply_hours_end=0)
        for jid in self.ids:                              # every row inside the last 24 hours
            self.at(jid, self.now - timedelta(hours=1))
        body = main_of(self.get("/")[2])
        day = section_of(body, "dash-day")
        tallies = {k: int(v) for k, v in re.findall(r'<dt class="tally__label">([^<]+)</dt><dd class="tally__value">'
                                                    r'(?:<a [^>]*>)?<strong[^>]*>(\d+)', day)}
        cells = ledger_cells(main_of(self.get("/last-night")[2]))
        self.assertEqual(tallies, cells)
        self.assertEqual(tallies["Marked as applied by you"], 1)

    def test_tiles_and_panels_say_now_and_split_practice(self):
        body = main_of(self.get("/")[2])
        self.assertIn("Needs you now", body)
        self.assertRegex(text_of(body), r"Submitted, last 7 days 4 3 confirmed by the site, 1 marked as applied by you")
        stand = section_of(body, "stats-card")
        self.assertIn("Where your applications stand now", stand)
        self.assertIn("<strong>1</strong> filled, waiting for your Submit click", stand)
        self.assertIn("<strong>2</strong> filled for practice (nothing sent)", stand)
        went = section_of(body, "dash-coverage")
        self.assertIn("<strong>1</strong> filled, waiting for your Submit click", went)
        self.assertIn("<strong>2</strong> filled for practice (nothing sent)", went)

    def test_the_coverage_ready_row_is_the_forecasts_ready(self):
        ready = forecast.tonight(self.store)["ready"]
        with mock.patch.object(engine, "coverage", return_value=[{"key": "ready", "label": "ready now, not queued yet",
                                                                  "count": ready + 50, "href": "", "extra": ()}]):
            went = section_of(main_of(self.get("/")[2]), "dash-coverage")
        self.assertIn("<strong>%d</strong> ready now, not queued yet" % ready, went)
        self.assertNotIn("<strong>%d</strong>" % (ready + 50), went)


class TonightCard(SyntheticNight):
    def test_no_bare_figure_until_the_share_is_measured(self):
        card = section_of(main_of(self.get("/")[2]), "dash-tonight")
        self.assertNotIn("tonight__n", card)
        self.assertIn("is not measured yet", card)

    def test_measured_share_gives_by_itself_and_need_you(self):
        for k in range(20):
            self.store.add_attempt(self.ids[k % len(self.ids)], "server", "greenhouse", k % 4 == 0,
                                   [] if k % 4 == 0 else ["missing_required:Notice period"], [], 1, 2, 1, 2)
        f = forecast.tonight(self.store)
        card = text_of(section_of(main_of(self.get("/")[2]), "dash-tonight"))
        self.assertIn("About %d applications go out by themselves" % f["expected_by_itself"], card)
        self.assertIn("About %d will stop on a question and need you." % f["expected_need_you"], card)

    def test_review_mode_offers_the_switch_to_auto_with_its_csrf(self):
        self.complete_setup()                 # Auto mode is refused until Setup is complete
        p = engine.load_profile()
        engine.set_auto_mode(p, "review")
        engine.save_profile(p)
        card = section_of(main_of(self.get("/")[2]), "dash-tonight")
        self.assertIn('action="/start/mode"', card)
        self.assertIn('name="auto_mode" value="auto"', card)
        self.assertIn('name="csrf" value="%s"' % self.app.token, card)
        self.assertIn(_tonight.AUTO_TEXT[:40], card)
        s, h, _ = self.post("/start/mode", {"auto_mode": "auto", "next": "/"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(engine.auto_mode(engine.load_profile()), "auto")
        self.assertNotIn('action="/start/mode"', section_of(main_of(self.get("/")[2]), "dash-tonight"))
        self.assertEqual(self.post("/start/mode", {"auto_mode": "auto", "next": "//example.com"})[1]["Location"], "/")


class PracticeAndMarkedWords(SyntheticNight):
    def test_applications_rows(self):
        body = main_of(self.get("/applications?status=")[2])
        practice = body.split('href="/job/%d"' % self.ids[6], 1)[1].split("</tr>", 1)[0]
        self.assertIn("Practice fill: nothing was sent.", practice)
        self.assertIn('href="/job/%d#jd-log"' % self.ids[6], practice)
        self.assertIn(">Practice fill</span>", practice)
        self.assertNotIn("waiting for you to submit", practice)
        marked = body.split('href="/job/%d"' % self.ids[3], 1)[1].split("</tr>", 1)[0]
        self.assertIn(">Marked applied by you</span>", marked)
        auto = body.split('href="/job/%d"' % self.ids[0], 1)[1].split("</tr>", 1)[0]
        self.assertIn(">Submitted</span>", auto)

    def test_dashboard_and_jobs_list_practice_fills_with_the_chip(self):
        for jid in self.ids:
            self.store.set_job_state(jid, "seen")
        jobs = main_of(self.get("/jobs?tier=all&view=all")[2])
        row = jobs.split('href="/job/%d"' % self.ids[6], 1)[1].split("</li>", 1)[0]
        self.assertIn(">Practice fill</span>", row)
        self.assertNotIn("Filled, waiting for you to submit", row)
        dash = main_of(self.get("/")[2])
        self.assertNotIn('Filled, waiting for you to submit</span>', section_of(dash, "dash-top").replace(
            'href="/job/%d"' % self.ids[8], ""))

    def test_job_page_follows_the_real_state(self):
        practice = text_of(main_of(self.get("/job/%d" % self.ids[6])[2]))
        self.assertIn("Filled for practice; nothing was sent.", practice)
        self.assertNotIn("click Submit there", practice)
        self.assertNotIn("in your browser window", practice)
        waiting = text_of(main_of(self.get("/job/%d" % self.ids[8])[2]))
        self.assertIn("its browser window is closed now. Press Assisted apply", waiting)
        self.assertNotIn("The form is filled in your browser window", waiting)


class Checklist(WebBase):
    def test_auto_mode_playwright_and_sign_in(self):
        from jobwatch.web.routes import dashboard as dr
        with mock.patch.object(dr, "runner_notice", return_value="playwright"):
            body = main_of(self.get("/start")[2])
        part = section_of(body, _overnight.ANCHOR)
        self.assertIn("Choose Auto mode in", part)
        self.assertIn('href="/profile#applying"', part)
        self.assertIn("<code>pip install playwright</code>", part)
        self.assertIn("does not start by itself when you sign in to Windows", part)
        with mock.patch.object(dr, "runner_notice", return_value=""):
            part = section_of(main_of(self.get("/welcome")[2]), _overnight.ANCHOR)
        self.assertNotIn("pip install playwright", part)
        p = engine.load_profile()
        engine.set_auto_mode(p, "auto")
        engine.save_profile(p)
        self.assertIn("Auto mode is on", section_of(main_of(self.get("/start")[2]), _overnight.ANCHOR))


class QuestionsAgree(WebBase):
    """G9: the questions the planner stops on (fake planner) are grouped the same on Before tonight and Needs you."""

    def test_before_tonight_counts_the_questions_needs_you_shows(self):
        for i in (1, 2):
            jid = self.add_job(i, "Backend Engineer %d" % i, token="t%d" % i, company="Firm %d" % i)
            self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [question]")
        self.apply.missing = [Q("Notice period", "text"), Q("Expected start date", "text")]
        before = main_of(self.get("/before-tonight")[2])          # first: no form plan was read yet
        listed = sorted(set(re.findall(r'href="/needs-you\?ask=[\w-]+#asked-q-([\w-]+)"', before)))
        needs = main_of(self.get("/needs-you")[2])
        shown = sorted(set(re.findall(r'id="asked-q-([\w-]+)"', needs)))
        self.assertEqual(len(shown), 2)
        self.assertEqual(listed, shown)
        self.assertEqual(re.findall(r"frees (\d+) jobs?", before), ["2", "2"])


class OnceAndNext(WebBase):
    def test_unicode_digits_are_refused(self):
        self.apply.answers["current_fixed_ctc"] = "1500000"
        self.post("/profile/once", {"current_fixed_ctc": "\u0661\u0662\u0663\u0664\u0665"})
        self.assertEqual(self.apply.answers["current_fixed_ctc"], "1500000")
        self.post("/profile/once", {"skill_years": "Python: \u0664"})
        self.assertNotIn("Python", self.apply.answers.get("skill_years", ""))
        self.assertIn("write the years with the digits 0 to 9", self.get("/profile")[2])

    def test_every_line_refused_keeps_the_saved_value_and_shows_the_refusals(self):
        self.apply.answers["skill_years"] = "Java: 2"
        self.post("/profile/once", {"skill_years": "not a skill line"})
        self.assertEqual(self.apply.answers["skill_years"], "Java: 2")
        self.assertIn("&quot;not a skill line&quot;", self.get("/before-tonight")[2])
        self.post("/profile/once", {"skill_years": ""})
        self.assertNotIn("skill_years", self.apply.answers, "an empty field still clears it")

    def test_safe_next_refuses_control_characters(self):
        for bad in ("/\t/example.com", "/\x00x", "/a\x7f", "/\n/example.com"):
            self.assertEqual(safe_next(bad), "/", repr(bad))
        self.assertEqual(safe_next("/before-tonight#once"), "/before-tonight#once")
        s, h, _ = self.post("/profile/once", {"skill_years": "Python: 4", "next": "/\t/example.com"})
        self.assertEqual((s, h["Location"]), (303, "/"))


if __name__ == "__main__":
    unittest.main()
