"""Jobs that wait on a signed-in site (not on an answer), what Needs you offers them, the card line of a host whose sign-in need
is unknown, the reason on an alert-only job's page and the queue numbers of the pool and of the lanes (docs/SESSIONS.md)."""
from __future__ import annotations

import re
import time
from unittest import mock

from jobwatch import engine, sessionlane, sessions
from jobwatch.apply import generic
from jobwatch.models import Job, Profile
from jobwatch.web.routes import sessions as sessions_routes
from jobwatch.web.views import _sessions as view
from jobwatch.web.views import needs as needs_view

from tests.web.helpers import mk_job
from tests.web.pages.test_applications import assert_classes_styled
from tests.web.pages.test_search import assert_post_forms_carry_csrf
from tests.web.pages.test_sessions_ui import FakeLanes, SessionsBase
from tests.web.ui.lint import assert_clean_page

HOST = "host:example.com"
ELSEWHERE = "Press Open posting"


class ParkedJobs(SessionsBase):
    def parked(self, site="naukri", note=None, mode="auto"):
        self.mode(mode)
        sessions.accept(self.store, site)
        jid = self.job(1, site=site)
        self.store.set_application(jid, "NEEDS_HUMAN", note if note is not None else sessions.signed_out_note(site))
        return jid

    def article(self, jid):
        body = self.get("/needs-you")[2].replace("&#x27;", "'")
        assert_clean_page(body)
        assert_post_forms_carry_csrf(self, body)
        assert_classes_styled(self, body)
        m = re.search(r'<article class="need".*?id="need-%d".*?</article>' % jid, body, re.S)
        self.assertIsNotNone(m, "the job is not in Needs you")
        return m.group(0)

    def test_a_signed_out_park_offers_the_sites_sign_in_not_apply_now(self):
        sessions.mark_signed_out(self.store, "naukri")
        art = self.article(self.parked())
        self.assertIn('action="/sessions/naukri/signin"', art)
        self.assertIn(">Sign in<", art)
        self.assertIn("In Auto mode jobwatch then applies to this job by itself.", art)
        for gone in ("All questions are answered now", "Apply now", 'action="/needs-you/'):
            self.assertNotIn(gone, art)
        self.post("/sessions/naukri/signin", {"next": "/needs-you"})
        self.assertEqual(self.lanes.calls, [("sign_in", "naukri")])

    def test_a_site_turned_off_since_offers_turn_on(self):
        jid = self.parked()
        sessions.turn_off(self.store, "naukri")
        art = self.article(jid)
        self.assertIn('action="/sessions/naukri/accept"', art)
        self.assertNotIn("Apply now", art)

    def test_the_open_sign_in_window_offers_im_signed_in(self):
        jid = self.parked()
        row = view.SiteState(key="naukri", label="Naukri", state="on", signed_in=False, signing_in=True)
        with mock.patch.object(sessions_routes, "state_vm", return_value=view.SessionsVM((row,))):
            art = self.article(jid)
        self.assertIn('action="/sessions/naukri/signed-in"', art)
        self.assertIn("I'm signed in", art)

    def test_a_tenant_account_step_offers_its_hosts_sign_in(self):
        host = "host:acme.wd5.myworkdayjobs.com"
        sessions.accept(self.store, host)
        jid = self.job(1, site=host)
        self.store.set_application(jid, "NEEDS_HUMAN", sessions.signed_out_note(host))
        art = self.article(jid)
        self.assertIn('action="/sessions/%s/signin"' % host, art)
        self.assertNotIn("Apply now", art)

    def test_a_security_check_pause_names_the_end_and_offers_no_reopen(self):
        jid = self.parked(note=sessionlane.CHALLENGE_NOTE.format(label="Naukri"))
        until = sessions.pause(self.store, "naukri", time.time())
        art = self.article(jid)
        self.assertIn("Paused until %s." % time.strftime("%H:%M", time.localtime(until)), art)
        self.assertIn("by itself", art)
        for gone in ("Reopen and apply", "then click Submit", "Apply now", 'action="/sessions/naukri/signin"'):
            self.assertNotIn(gone, art)

    def test_a_security_step_that_cannot_be_reopened_names_a_real_control(self):
        jid = self.parked(note=generic.CODE_NOTE)
        art = self.article(jid)
        self.assertNotIn("Reopen and apply", art)
        self.assertNotIn("then click Submit", art)
        self.assertIn(ELSEWHERE, art)
        self.assertIn("Mark applied", art)
        self.assertIn("Open posting", art.split('class="actions need__tools"')[1])
        self.assertIn('href="/job/%d"' % jid, art)

    def test_an_answered_job_on_a_pool_site_keeps_its_apply_now(self):
        jid = self.add_job(50, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [unknown question]")
        art = self.article(jid)
        self.assertNotIn('action="/sessions/', art)
        self.assertIn("Notice period", art)

    def test_a_job_that_pressed_submit_is_never_offered_sign_in(self):
        jid = self.parked()
        with mock.patch.object(engine, "submit_clicked", return_value=True):
            art = self.article(jid)
        self.assertNotIn('action="/sessions/naukri/signin"', art)


class HostCardLine(SessionsBase):
    def test_a_host_with_an_unknown_sign_in_need_says_so(self):
        for i in (1, 2, 3):
            self.job(i, site=HOST, company="Firm %d" % i)
        for path in ("/", "/needs-you"):
            body = self.get(path)[2]
            card = re.search(r'<div class="notice sessions-card notice--info">.*?</ul>', body, re.S).group(0)
            self.assertIn("jobwatch applies to 3 jobs on example.com in its own window; sign in there if it asks you to.",
                          card)
            self.assertNotIn("Sign in there once", card)
            self.assertIn('action="/sessions/%s/accept"' % HOST, card)
        sec = self.section(self.get("/settings")[2])     # the Settings row of a host that is off says it waits for you
        self.assertIn("3 jobs wait on example.com. Turn it on and jobwatch applies to them in its own window; sign in there if "
                      "it asks you to.", sec)

    def test_a_vendors_tenant_and_a_board_keep_the_sign_in_line(self):
        self.job(1)
        for i in (2, 3, 4):
            self.job(i, site="host:acme.wd5.myworkdayjobs.com", company="Firm %d" % i)
        card = re.search(r'<div class="notice sessions-card notice--info">.*?</ul>', self.get("/")[2], re.S).group(0)
        self.assertIn("1 job waits on Naukri. Sign in there once and jobwatch applies to it.", card)
        self.assertIn("3 jobs wait on acme.wd5.myworkdayjobs.com. Sign in there once", card)

    def test_the_view_counts_one_job_in_the_singular(self):
        self.assertEqual(view.host_line("a.example.com", 1),
                         "jobwatch applies to 1 job on a.example.com in its own window; sign in there if it asks you to.")


class AlertJobPage(SessionsBase):
    def page(self, job):
        jid = self.store.upsert_jobs([job], [self.match.score(job, Profile())])[0]
        body = self.get("/job/%d" % jid)[2].replace("&#x27;", "'")
        assert_clean_page(body)
        assert_classes_styled(self, body)
        return body

    def test_an_atlassian_job_says_why_it_is_alert_only(self):
        j = mk_job(1, "Software Engineer", source="atlassian", token="atlassian", company="Acme Corp")
        j.url = j.apply_url = "https://www.atlassian.com/company/careers/details/1"
        body = self.page(j)
        self.assertIn("sends applications to an iCIMS site, which requires an account to apply", body)

    def test_a_smartrecruiters_job_says_why_it_is_alert_only(self):
        j = mk_job(2, "Software Engineer", source="smartrecruiters", token="acme", company="Acme Corp")
        j.url = j.apply_url = "https://jobs.smartrecruiters.com/acme/2"
        self.assertIn("behind DataDome bot protection", self.page(j))

    def test_an_atlassian_job_with_an_icims_address_names_the_site_it_belongs_to(self):
        j = mk_job(3, "Software Engineer", source="atlassian", token="atlassian", company="Acme Corp")
        j.url = "https://www.atlassian.com/company/careers/details/3"
        j.apply_url = "https://acme.icims.com/jobs/3/software-engineer/job"
        body = self.page(j)
        self.assertIn("This job's application is on acme.icims.com. Turn acme.icims.com on under Settings", body)

    def test_a_job_on_a_site_that_is_on_has_no_alert_reason(self):
        sessions.accept(self.store, "naukri")
        jid = self.job(1)
        body = self.get("/job/%d" % jid)[2]
        self.assertNotIn("belongs", body)
        self.assertNotIn("This job's application is on", body)


class NotStartedLine(SessionsBase):
    def line(self, jid):
        body = self.get("/job/%d" % jid)[2]
        return re.sub(r"<[^>]+>", "", body.split('id="jd-app"', 1)[1].split("</section>", 1)[0])

    def test_a_board_that_asks_does_not_say_jobwatch_cannot_fill_it(self):
        jid = self.job(1)
        line = self.line(jid)
        self.assertIn("Sign in to the site above and jobwatch applies in its own window", line)
        self.assertNotIn("cannot fill", line)

    def test_a_board_that_is_on_says_jobwatch_applies_by_itself(self):
        sessions.accept(self.store, "naukri")
        line = self.line(self.job(1))
        self.assertIn("In Auto mode jobwatch applies to this job by itself in its own window", line)
        self.assertNotIn("cannot fill", line)

    def test_a_site_without_a_signed_in_row_still_says_so(self):
        j = mk_job(2, "Software Engineer", source="smartrecruiters", token="acme")
        j.url = j.apply_url = "https://jobs.smartrecruiters.com/acme/2"
        jid = self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]
        self.assertIn("jobwatch cannot fill this site", self.line(jid))


class QueueNumbers(SessionsBase):
    def status(self, pool, lanes=None):
        st = {"auto": {"queued": pool[0], "running": pool[1], "waiting_refill": False},
              "needs": {"count": 0, "next_job_id": None}, "caps": {"auto": 50, "needs": 50}, "stalled": 0, "filled": 0}
        if lanes is not None:
            st["lanes"] = {"queued": lanes[0], "running": lanes[1]}
        return st

    def queues(self, path, st):
        with mock.patch.object(engine, "queue_status", return_value=st):
            body = self.get(path)[2]
        assert_clean_page(body)
        m = re.search(r'id="(?:needs|dash)-queues".*?</dl>', body, re.S)
        self.assertIsNotNone(m, path)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(0))).strip()

    def test_the_pool_is_shown_against_its_limit_and_the_lanes_apart(self):
        for path in ("/", "/needs-you"):
            text = self.queues(path, self.status((4, 1), (3, 2)))
            self.assertIn("Auto queue 4 waiting, 1 running, 5 of 50", text, path)
            self.assertIn("Signed-in sites 3 waiting, 2 running", text, path)

    def test_no_lane_row_without_lane_jobs(self):
        for path in ("/", "/needs-you"):
            self.assertNotIn("Signed-in sites", self.queues(path, self.status((4, 1), (0, 0))), path)

    def test_the_old_shape_still_reads_as_the_pool(self):
        for path in ("/", "/needs-you"):
            text = self.queues(path, self.status((4, 1)))
            self.assertIn("Auto queue 4 waiting, 1 running, 5 of 50", text, path)
            self.assertNotIn("Signed-in sites", text, path)
