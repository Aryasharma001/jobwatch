"""The browser extension and discovery across pages: Settings (pair once, revoke, the Brave key never echoed, discovery form),
Send to extension on Needs you and the job detail (paired, unpaired, off-limits, queue.add False, cancel, 404s), the two queues
and the Next button on Needs you (newest posting first, no re-sort), and the dashboard queue line."""
from __future__ import annotations

import dataclasses
import re
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.ext import pairing
from jobwatch.ext import queue as ext_queue
from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _discovery, _ext
from jobwatch.web.views import needs as needs_view

from tests.web.helpers import HOSTILE, WebBase, mk_job
from tests.web.pages.test_search import assert_post_forms_carry_csrf
from tests.web.pages.test_welcome import assert_ledger_page, scenario_pages
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

ORIGIN = "chrome-extension://" + "abcdefghijklmnop" * 2
BRAVE = "BSAk3y-SECRET_9f8e7d6c5b"
QUEUES = {"auto": {"queued": 7, "running": 2, "waiting_refill": False}, "needs": {"count": 3, "next_job_id": None}}


def pair(store) -> str:
    return pairing.redeem(store, pairing.mint_code(store), ORIGIN)


class BridgeBase(WebBase):
    def need(self, i=1, title="Backend Engineer", note="a CAPTCHA page is showing", **kw):
        jid = self.add_job(i, title, **kw)
        self.store.set_application(jid, "NEEDS_HUMAN", note)
        return jid

    def linkedin_job(self, i=50):
        j = dataclasses.replace(mk_job(i, "Backend Engineer"), url="https://www.linkedin.com/jobs/view/%d" % i,
                                apply_url="https://www.linkedin.com/jobs/view/%d/apply" % i)
        jid = self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]
        self.store.set_application(jid, "NEEDS_HUMAN", "a CAPTCHA page is showing")
        return jid


class ExtensionSettings(BridgeBase):
    def test_unpaired_offers_pairing_with_the_disclosure(self):
        body = self.get("/settings")[2]
        sec = body.split('id="extension"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Not paired", sec)
        self.assertIn('action="/settings/extension/pair"', sec)
        self.assertNotIn('action="/settings/extension/revoke"', sec)
        self.assertIn("reads the application form", sec)
        self.assertIn("only when you press its Send this results page button", sec)
        self.assertIn("Chrome and Edge only", sec)
        self.assertIn('href="#extension"', body)
        assert_post_forms_carry_csrf(self, body)

    def test_pairing_code_is_shown_once_and_is_the_live_one(self):
        self.assertEqual(self.post("/settings/extension/pair", token=False)[0], 403)
        s, h, _ = self.post("/settings/extension/pair", {"next": "/settings"})
        self.assertEqual((s, h["Location"]), (303, "/settings#extension"))
        first = self.get("/settings")[2]
        m = re.search(r'<p class="ext-code__value"[^>]*>([A-Z0-9]{8})</p>', first)
        self.assertIsNotNone(m)
        code = m.group(1)
        self.assertIn("10 minutes", first)
        self.assertIn("Pairing code ready", first)
        assert_clean_page(first)
        second = self.get("/settings")[2]
        self.assertNotIn(code, second)
        self.assertNotIn("ext-code__value", second)
        token = pairing.redeem(self.store, code, ORIGIN)
        self.assertTrue(token)
        third = self.get("/settings")[2]
        self.assertNotIn(token, third)
        self.assertIn("Paired", third)
        self.assertIn(ORIGIN, third)
        self.assertIn('action="/settings/extension/revoke"', third)
        self.assertIn('data-confirm="Revoke the extension?', third)

    def test_revoke(self):
        token = pair(self.store)
        self.assertEqual(self.post("/settings/extension/revoke", token=False)[0], 403)
        s, h, _ = self.post("/settings/extension/revoke")
        self.assertEqual((s, h["Location"]), (303, "/settings#extension"))
        self.assertFalse(pairing.check_token(self.store, token))
        self.assertEqual(self.app._flash[1], "ok")
        self.assertIn("Not paired", self.get("/settings")[2])

    def test_mint_failure_is_a_warning(self):
        with mock.patch.object(pairing, "mint_code", side_effect=RuntimeError("x")):
            self.post("/settings/extension/pair")
        self.assertEqual(self.app._flash, ("Could not make a pairing code (RuntimeError).", "warn"))


class DiscoverySettings(BridgeBase):
    def form(self, **over):
        d = {"enabled": "1", "brave_api_key": BRAVE, "window": "24h", "ats": ["greenhouse", "lever"]}
        d.update(over)
        return d

    def test_key_is_saved_but_never_rendered_or_flashed(self):
        s, h, _ = self.post("/settings/discovery", self.form())
        self.assertEqual((s, h["Location"]), (303, "/settings#discovery"))
        self.assertNotIn(BRAVE, self.app._flash[0])
        self.assertEqual(self.app._flash[1], "ok")
        body = self.get("/settings")[2]
        self.assertNotIn(BRAVE, body)
        self.assertNotIn(BRAVE[:12], body)
        self.assertIn("Key saved", body)
        self.assertRegex(body, r'<input type="password" value="" class="control" id="disc-key" name="brave_api_key"')
        self.assertIn('name="clear_key"', body)
        self.assertRegex(body, r'<option value="24h" selected>')
        self.assertRegex(body, r'name="ats" value="lever" checked')
        self.assertRegex(body, r'name="ats" value="ashby">')
        self.assertTrue(engine.discovery_status(self.store)["has_key"])
        assert_clean_page(body)

    def test_blank_key_keeps_it_and_clear_removes_it(self):
        self.post("/settings/discovery", self.form())
        self.post("/settings/discovery", self.form(brave_api_key=""))
        self.assertTrue(engine.discovery_status(self.store)["has_key"])
        self.post("/settings/discovery", self.form(brave_api_key="", clear_key="1"))
        self.assertFalse(engine.discovery_status(self.store)["has_key"])
        self.assertIn("No key", self.get("/settings")[2])

    def test_values_are_filtered_before_the_engine_and_its_message_is_scrubbed(self):
        with mock.patch.object(engine, "save_discovery", return_value="saved with %s inside" % BRAVE) as fn:
            self.post("/settings/discovery", self.form(window="forever", ats=["lever", "bogus", "lever"], enabled=""))
        kw = fn.call_args.kwargs
        self.assertEqual((kw["enabled"], kw["window"], kw["ats"], kw["brave_api_key"]), (False, "week", ["lever"], BRAVE))
        self.assertNotIn(BRAVE, self.app._flash[0])
        with mock.patch.object(engine, "save_discovery", return_value="") as fn:
            self.post("/settings/discovery", self.form(clear_key="1"))
        self.assertEqual(fn.call_args.kwargs["brave_api_key"], "-")
        self.assertEqual(self.app._flash[0], "Discovery settings saved.")
        with mock.patch.object(engine, "save_discovery", side_effect=ValueError("bad %s" % BRAVE)):
            self.post("/settings/discovery", self.form())
        self.assertEqual(self.app._flash[1], "warn")
        self.assertNotIn(BRAVE, self.app._flash[0])

    def test_csrf_and_missing_engine(self):
        self.assertEqual(self.post("/settings/discovery", self.form(), token=False)[0], 403)
        self.assertFalse(engine.discovery_status(self.store)["has_key"])
        with mock.patch.object(engine, "save_discovery", None):
            self.post("/settings/discovery", self.form())
        self.assertIn("not available", self.app._flash[0])
        with mock.patch.object(engine, "discovery_status", None):
            body = self.get("/settings")[2]
        self.assertIn("Discovery is not available in this install.", body)

    def test_status_shows_budget_last_run_and_notes_escaped(self):
        st = {"enabled": True, "provider": "brave", "has_key": True, "window": "4h", "ats": ["lever", hostile("a")],
              "per_day": 60, "used_today": 12, "last_run": "2026-12-13T09:30:00", "last_added": 6, "notes": [hostile("note")]}
        with mock.patch.object(engine, "discovery_status", return_value=st):
            body = self.get("/settings")[2]
        sec = body.split('id="discovery"', 1)[1].split("</section>", 1)[0]
        self.assertIn("12 of 60 searches", sec)
        self.assertIn('<meter class="meter" value="12" min="0" max="60"', sec)
        self.assertIn("2026-12-13 09:30, 6 added", sec)
        self.assertIn("note &lt;script&gt;", sec)
        assert_no_injection(body, expect_amp=False)
        self.assertIn("Without a key discovery still works", sec)

    def test_view_lists_only_offered_boards(self):
        opts = (_discovery.AtsOption("lever", "Lever", "jobs.lever.co"),)
        out = _discovery.settings_section(Ctx(token="t"), _discovery.DiscoveryVM(available=True, options=opts, ats=("lever",)))
        self.assertEqual(len(re.findall(r'name="ats"', out)), 1)
        self.assertIn("jobs.lever.co", out)


class SendToExtension(BridgeBase):
    def test_unpaired_items_are_disabled_with_a_reason_and_post_refuses(self):
        jid = self.need()
        body = self.get("/needs-you")[2]
        self.assertRegex(body, r'<button class="btn btn--sm" type="button" disabled aria-describedby="ext-why-%d"' % jid)
        self.assertIn('href="/settings#extension"', body)
        assert_clean_page(body)
        s, h, _ = self.post("/job/%d/extension" % jid, {"next": "/needs-you"})
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        self.assertEqual(self.app._flash[1], "warn")
        self.assertEqual(ext_queue.list(self.store), [])

    def test_send_wait_cancel_round_trip(self):
        pair(self.store)
        jid = self.need()
        body = self.get("/needs-you")[2]
        self.assertIn('action="/job/%d/extension"' % jid, body)
        self.assertEqual(self.post("/job/%d/extension" % jid, token=False)[0], 403)
        s, h, _ = self.post("/job/%d/extension" % jid, {"next": "/needs-you"})
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        self.assertEqual(self.app._flash[1], "ok")
        self.assertEqual(ext_queue.list(self.store), [jid])
        body = self.get("/needs-you")[2]
        self.assertIn(_ext.WAITING, body)
        self.assertIn('action="/job/%d/extension/cancel"' % jid, body)
        detail = self.get("/job/%d" % jid)[2]
        self.assertIn(_ext.WAITING, detail)
        assert_clean_page(detail)
        s, h, _ = self.post("/job/%d/extension/cancel" % jid, {"next": "//evil.example.com"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(ext_queue.list(self.store), [])
        self.assertNotIn(_ext.WAITING, self.get("/needs-you")[2])

    def test_off_limits_site_is_disabled_and_queue_add_false_is_a_warning(self):
        pair(self.store)
        jid = self.linkedin_job()
        body = self.get("/needs-you")[2]
        self.assertIn("jobwatch never automates LinkedIn", body)
        self.assertNotIn('action="/job/%d/extension"' % jid, body)
        self.post("/job/%d/extension" % jid)
        self.assertEqual(self.app._flash[1], "warn")
        self.assertIn("never automates", self.app._flash[0])
        self.assertEqual(ext_queue.list(self.store), [])
        other = self.need(2)
        with mock.patch.object(ext_queue, "add", return_value=False):
            self.post("/job/%d/extension" % other, {"next": "/job/%d" % other})
        self.assertEqual(self.app._flash[1], "warn")
        self.assertIn("not a plain https site address", self.app._flash[0])
        self.assertNotIn("never automates", self.app._flash[0])

    def test_unknown_jobs_are_404(self):
        pair(self.store)
        for path in ("/job/99999/extension", "/job/99999/extension/cancel"):
            self.assertEqual(self.post(path)[0], 404, path)
        self.assertEqual(self.get("/job/99999")[0], 404)
        self.assertEqual(self.get("/job/1/extension")[0], 404)

    def test_job_detail_offers_it_only_while_help_is_possible(self):
        pair(self.store)
        jid = self.add_job(3, "Backend Engineer")
        self.assertIn('action="/job/%d/extension"' % jid, self.get("/job/%d" % jid)[2])
        self.store.set_application(jid, "SUBMITTED", "done")
        self.assertNotIn('/extension"', self.get("/job/%d" % jid)[2])

    def test_unpaired_job_detail_shows_the_disabled_control_only_where_it_needs_you(self):
        plain, waiting = self.add_job(4, "Backend Engineer"), self.need(5)
        self.assertNotIn("Browser extension", self.get("/job/%d" % plain)[2].split("<main", 1)[1])
        body = self.get("/job/%d" % waiting)[2]
        self.assertIn('aria-describedby="ext-why-%d"' % waiting, body)
        self.assertIn("Settings, Browser extension", body)
        assert_clean_page(body)


class NeedsQueues(BridgeBase):
    def test_both_queues_are_shown_from_the_engine(self):
        self.need()
        with mock.patch.object(engine, "queue_status", return_value=QUEUES):
            body = self.get("/needs-you")[2]
        line = body.split('id="needs-queues"', 1)[1].split("</dl>", 1)[0]
        self.assertRegex(line, r'Auto queue</dt><dd class="tally__value"><strong class="fig">7</strong> waiting, '
                               r'<strong class="fig">2</strong> running')
        self.assertRegex(line, r'Needs you</dt><dd class="tally__value"><strong class="fig fig--signal">3</strong>')
        self.assertNotIn('action="/needs-you/next"', body)          # no next id: no button

    def test_empty_queue_still_shows_the_line(self):
        body = self.get("/needs-you")[2]
        self.assertIn("Nothing needs you.", body)
        self.assertIn('id="needs-queues"', body)
        self.assertNotIn('action="/needs-you/next"', body)

    def test_next_submits_the_engine_pick_to_the_assist_lane_only_on_click(self):
        a, b = self.need(1, "Backend Engineer"), self.need(2, "Backend Engineer II")
        q = engine.queue_status(self.store)
        self.assertEqual(q["needs"]["count"], 2)
        with mock.patch.object(engine.APPLY, "submit", return_value=True) as submit:
            body = self.get("/needs-you")[2]
            submit.assert_not_called()
            self.assertIn('action="/needs-you/next"', body)
            assert_post_forms_carry_csrf(self, body)
            self.assertEqual(self.post("/needs-you/next", token=False)[0], 403)
            submit.assert_not_called()
            s, h, _ = self.post("/needs-you/next")
        self.assertEqual((s, h["Location"]), (303, "/needs-you"))
        submit.assert_called_once()
        self.assertEqual(submit.call_args.args[1], q["needs"]["next_job_id"])
        self.assertIn(submit.call_args.args[1], (a, b))
        self.assertEqual(submit.call_args.kwargs, {"origin": "ui"})
        self.assertEqual(self.app._flash[1], "ok")

    def test_next_with_nothing_waiting_or_already_running(self):
        with mock.patch.object(engine.APPLY, "submit") as submit:
            self.post("/needs-you/next")
        submit.assert_not_called()
        self.assertEqual(self.app._flash, ("Nothing is waiting for you right now.", "info"))
        self.need()
        with mock.patch.object(engine.APPLY, "submit", return_value=False):
            self.post("/needs-you/next")
        self.assertEqual(self.app._flash[1], "info")

    def test_newest_posting_first_and_the_view_keeps_that_order(self):
        new = self.need(1, "Backend Engineer New")          # asked about first, so only the posting date can put it on top
        old = self.need(2, "Backend Engineer Old")
        with self.store._tx() as db:
            db.execute("UPDATE jobs SET posted='2026-11-01', posted_ts='2026-11-01T00:00:00', sort_date='2026-11-01' WHERE id=?", (old,))
            db.execute("UPDATE jobs SET posted='2026-12-12', posted_ts='2026-12-12T00:00:00', sort_date='2026-12-12' WHERE id=?", (new,))
        body = self.get("/needs-you")[2]
        self.assertLess(body.index('id="need-%d"' % new), body.index('id="need-%d"' % old))
        items = tuple(needs_view.NeedItem(i, "R%d" % i, note="a CAPTCHA page") for i in (5, 1, 9))
        out = needs_view.render(Ctx(token="t"), needs_view.NeedsVM(items))
        self.assertEqual(re.findall(r'id="need-(\d+)"', out), ["5", "1", "9"])

    def test_hostile_company_is_escaped_on_the_controls(self):
        pair(self.store)
        jid = self.need(1, hostile("title"), company=hostile("co"))
        self.post("/job/%d/extension" % jid)
        body = self.get("/needs-you")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)


class DashboardQueues(BridgeBase):
    def test_queue_line_with_discovery(self):
        st = {"enabled": True, "last_run": "2026-12-13T09:30:00", "last_added": 6}
        with mock.patch.object(engine, "queue_status", return_value=QUEUES), \
                mock.patch.object(engine, "discovery_status", return_value=st):
            body = self.get("/")[2]
        line = body.split('id="dash-queues"', 1)[1].split("</dl>", 1)[0]
        self.assertIn('<strong class="fig">7</strong> waiting', line)
        self.assertIn('href="/needs-you"', line)
        self.assertIn("last run 2026-12-13 09:30, 6 added", line)
        self.assertIn('href="/search"', line)
        assert_clean_page(body)

    def test_discovery_off_or_missing(self):
        self.assertIn(">off<", self.get("/")[2].split('id="dash-queues"', 1)[1].split("</dl>", 1)[0])
        with mock.patch.object(engine, "discovery_status", None):
            line = self.get("/")[2].split('id="dash-queues"', 1)[1].split("</dl>", 1)[0]
        self.assertNotIn("Discovery", line)

    def test_broken_queue_status_degrades_to_zeros(self):
        with mock.patch.object(engine, "queue_status", side_effect=RuntimeError("x")):
            s, _h, body = self.get("/")
        self.assertEqual(s, 200)
        self.assertIn('id="dash-queues"', body)


class PreviewStates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = scenario_pages(["/settings", "/needs-you", "/"])

    def test_every_page_renders_clean_in_every_scenario(self):
        for (sc, path), (status, _h, body) in self.pages.items():
            with self.subTest(scenario=sc, path=path):
                if sc == "fresh" and path == "/":
                    self.assertEqual(status, 303)
                    continue
                self.assertEqual(status, 200)
                assert_ledger_page(self, body, sc + path)
                assert_post_forms_carry_csrf(self, body)

    def test_full_preview_is_paired_with_a_queued_job_and_discovery_on(self):
        settings = self.pages[("full", "/settings")][2]
        self.assertIn("Paired", settings)
        self.assertIn("Key saved", settings)
        self.assertNotIn("preview-placeholder-key", settings)
        needs = self.pages[("full", "/needs-you")][2]
        self.assertIn(_ext.WAITING, needs)
        self.assertIn('action="/needs-you/next"', needs)
        self.assertRegex(needs, r'<strong class="fig">4</strong> waiting, <strong class="fig">1</strong> running')
        self.assertIn("last run", self.pages[("full", "/")][2])

    def test_empty_preview_is_unpaired(self):
        self.assertIn("Not paired", self.pages[("empty", "/settings")][2])
        self.assertIn("No key", self.pages[("empty", "/settings")][2])


if __name__ == "__main__":
    unittest.main()
