"""The lane trusts the flow's verdict for a verification step: a code heading after it is no security check (no site pause)."""
from __future__ import annotations

from jobwatch import sessions
from jobwatch.apply import generic
from tests.web.test_sessions_lane import SITE, LaneBase


class VerificationStepIsNoSiteCheck(LaneBase):
    def test_a_code_heading_after_a_verification_step_does_not_pause_the_site(self):
        self.on()
        note = generic.VERIFY_NOTE.format(button="Continue")

        def code_box(page, kw):
            page.headings = ["Enter the verification code we sent"]       # reads as a challenge to read_state
            return "NEEDS_HUMAN", note

        self.flow.before = code_box
        jid = self.job(1)
        self.send(jid)
        self.wait()
        self.assertEqual(self.app(jid), ("NEEDS_HUMAN", note))
        self.assertFalse(sessions.paused(self.store, SITE))
        self.assertIsNone(sessions.get(self.store, SITE).get("signed_out_at") or None)

    def test_the_same_heading_after_another_stop_still_pauses_the_site(self):
        self.on()

        def other(page, kw):
            page.headings = ["Enter the verification code we sent"]
            return "NEEDS_HUMAN", "missing: Notice period [notice period]"

        self.flow.before = other
        self.send(self.job(2))
        self.wait()
        self.assertTrue(sessions.paused(self.store, SITE))


class WorkdaySiteHosts(LaneBase):
    def test_myworkdaysite_tenants_park_with_the_tenant_sign_in_note(self):
        from jobwatch.apply import siteflows
        for host in ("acme.wd5.myworkdayjobs.com", "acme.wd3.myworkdaysite.com"):
            self.assertEqual(sessions.signed_out_note("host:" + host), siteflows.TENANT_SIGNIN_NOTE.format(host=host))
