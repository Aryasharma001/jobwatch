"""Dashboard (/) on the Ledger UI: markup lint on every scenario, hostile data in every view-model field, honest briefing wording,
real numbers from the store, the setup banner and Playwright note, CSS coverage, and the rail-footer overflow fix."""
from __future__ import annotations

import re
import time
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import applyqueue, engine
from jobwatch.discovery import boards
from jobwatch.models import Profile
from jobwatch.web.routes import dashboard as route
from jobwatch.web.ui.components import AlertItem, FunnelStep
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import dashboard as dv

from tests.web.helpers import WebBase
from tests.web.pages.test_jobs import hostile_row, unstyled
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

CSS = Path(__file__).resolve().parents[3] / "src" / "jobwatch" / "web" / "static" / "css"


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html))


def full_vm(**over) -> dv.DashboardVM:
    h = hostile
    base = dict(now=time.time(), unseen_strong=14, needs_you=5,
                needs=tuple(dv.NeedItem(i, h("need"), h("co"), h("note")) for i in range(3)), new_strong_today=4,
                submitted_week=2, found_per_day=tuple(range(14)),
                funnel=(FunnelStep(h("found"), 220, "/jobs?tier=all"), FunnelStep("Strong", 52), FunnelStep("Queued", 0)),
                did=((h("key"), 3), ("auto_submitted", 2)), top=(hostile_row(1), hostile_row(2, state="saved")),
                alerts=(AlertItem(2, h("when"), h("alert"), h("msg"), "javascript:alert(1)", True), AlertItem(1, "13:40", "t", "m", "/job/1")),
                apply=dv.ApplyState("auto", 2, 3, 2, 4, 10, h("current"), True, 1), setup=h("setup"), network_problem=h("net"),
                total_jobs=220, last_check=h("last"),
                portals=(dv.Portal(h("site"), h("label"), "https://example.com/?q=\"'><script>"),
                         dv.Portal(h("site2"), h("label2"), "javascript:alert(1)")))
    base.update(over)
    return dv.DashboardVM(**base)


class DashboardViewTest(unittest.TestCase):
    def setUp(self):
        self.ctx = Ctx(token="tok", path="/", needs_count=5)

    def test_hostile_data_everywhere_is_escaped_and_clean(self):
        out = str(dv.render(self.ctx, full_vm()))
        assert_clean_page(out)
        assert_no_injection(out)
        for hook in ("data-alert-feed", 'data-count="needs_you"', "data-keynav", "data-live-big", 'class="spark"'):
            self.assertIn(hook, out)
        self.assertEqual(out.count("data-live "), 2)                    # rail + panel; live.js updates every block
        self.assertNotIn('href="javascript:', out)

    def test_job_board_card_has_a_safe_wording_and_one_link_per_board(self):
        out = str(dv.render(self.ctx, full_vm()))
        card = out.split('id="dash-portals"', 1)[1].split("</section>", 1)[0]
        t = text_of(card)
        self.assertIn("Search other job boards", t)
        self.assertIn(boards.PRIVACY, t)
        self.assertIn('href="/search#boards"', card)
        self.assertNotIn("cannot read", t)
        self.assertEqual(card.count('target="_blank"'), 1)              # the javascript: portal is dropped
        self.assertNotIn("javascript:", card)
        self.assertNotIn("<script>", card)
        self.assertNotIn("Search other job boards", str(dv.render(self.ctx, full_vm(portals=()))))

    def test_portal_links_come_from_the_profile_for_the_past_day(self):
        links = route.portal_links(Profile(families=["data"], locations=["Remote", "Pune"], allow_remote=True))
        self.assertEqual([p.site for p in links],
                         ["LinkedIn", "Indeed", "Naukri", "Glassdoor", "Wellfound", "Instahyre", "Cutshort"])
        self.assertTrue(all(p.label == "data engineer" for p in links))
        self.assertIn("f_TPR=r86400", links[0].url)
        self.assertIn("location=Pune", links[0].url)
        self.assertEqual(route.portal_links(Profile(families=[], current_title="")), ())

    def test_empty_view_model(self):
        out = str(dv.render(self.ctx, dv.DashboardVM(now=time.time())))
        assert_clean_page(out)
        t = text_of(out)
        self.assertIn("No jobs stored yet.", t)
        self.assertIn("No strong or stretch fits yet.", t)
        self.assertIn('id="dash-top"', out)
        self.assertIn("No alerts yet.", t)
        self.assertIn("No check has finished yet.", t)
        self.assertNotIn("need you", t.split("Applying")[0])             # no needs-you strip at zero
        self.assertNotIn("Where your applications stand", t)             # engine without apply_stats: block left out
        self.assertNotIn("Finish setup", t)

    def test_briefing_wording_follows_the_numbers(self):
        def s(**kw):
            return text_of(str(dv.sentence(dv.DashboardVM(now=0, total_jobs=10, **kw))))
        self.assertEqual(s(unseen_strong=14, needs_you=3), "Since you last looked, 14 new strong fits arrived and 3 things need you.")
        self.assertEqual(s(unseen_strong=1, needs_you=1), "Since you last looked, 1 new strong fit arrived and 1 thing needs you.")
        self.assertEqual(s(unseen_strong=2), "Since you last looked, 2 new strong fits arrived. Nothing needs you right now.")
        self.assertEqual(s(needs_you=2), "No new strong fits since you last looked, but 2 things need you.")
        self.assertIn("Nothing new since you last looked", s())
        self.assertIn("first sweep is reading the market", text_of(str(dv.sentence(dv.DashboardVM(now=0, sweep_running=True)))))
        self.assertIn('class="fig fig--signal"', str(dv.sentence(dv.DashboardVM(now=0, total_jobs=1, needs_you=2))))

    def test_honest_applying_block(self):
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 2, 3, 4, 1, 10)))))
        self.assertIn("Applying now: 2, waiting: 3. Up to 4 at a time.", t)
        self.assertIn("Applied today: 1 of 10", t)
        self.assertNotIn("Playwright", t)
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("review", browser_missing=True, no_browser=2)))))
        self.assertIn("Playwright, which is not installed", t)
        self.assertIn("2 applications stopped because no browser was available", t)
        self.assertNotIn("at a time", t)
        self.assertNotRegex(t, r"\d+ ?%")                                # no percentages we cannot back

    def test_the_applying_block_says_why_waiting_jobs_do_not_start(self):
        why = engine.CAP_TEXT.format(done=10, cap=10)
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 0, 4, 10, 10, 10, hold=why)))))
        self.assertIn(why, t)
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 3, 4, 10, 1, 10, hold=applyqueue.VENDOR_REASON)))))
        self.assertIn("Waiting for other applications to the same site to finish.", t)
        out = str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 0, 4, 10, 10, 10, hold=hostile("why")))))
        assert_no_injection(out)
        for quiet in (dv.ApplyState("auto", 0, 0, 10, 10, 10, hold=why), dv.ApplyState("auto", 2, 3, 10, 1, 10)):
            self.assertNotIn("Daily limit reached", text_of(str(dv.render(self.ctx, full_vm(apply=quiet)))))
        said = full_vm(apply=dv.ApplyState("auto", 0, 4, 10, 10, 10, hold=why), queues=dv.QueueLine(status_line=why))
        self.assertEqual(text_of(str(dv.render(self.ctx, said))).count("Daily limit reached"), 1, "said once, not twice")

    def test_an_idle_queue_always_says_why(self):
        idle = "No new jobs that can be applied to automatically yet."
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 0, 0, 10, 1, 10, idle=idle)))))
        self.assertIn(idle, t)
        t = text_of(str(dv.render(self.ctx, full_vm(apply=dv.ApplyState("auto", 1, 0, 10, 1, 10, idle=idle)))))
        self.assertNotIn(idle, t)

    def test_every_class_is_styled(self):
        out = str(dv.render(self.ctx, full_vm())) + str(dv.render(self.ctx, dv.DashboardVM(now=time.time())))
        self.assertEqual(unstyled(out), [])


class Scenarios(unittest.TestCase):
    def test_full(self):
        with Preview("full") as p:
            s, _, body = p.get("/")
            self.assertEqual(s, 200)
            assert_clean_page(body)
            self.assertNotIn("<script>alert", body)
            self.assertNotIn("Finish setup", body)
            unseen = p.store.count_jobs(tiers=["strong"], states=["new"])
            needs = p.store.stats()["applications_by_status"]["NEEDS_HUMAN"]
            self.assertIn("Since you last looked, %d new strong fits arrived and %d things need you." % (unseen, needs), text_of(body))
            self.assertIn('class="needs-strip"', body)
            self.assertIn("Where your applications stand", body)
            self.assertEqual(body.count('class="wire__row'), 5)            # top five fits
            self.assertEqual(body.count('id="dash-top"'), 1)
            self.assertRegex(body, r"<title>Jobs found per day, last 14 days: (\d+, ){13}\d+</title>")
            self.assertEqual(unstyled(body), [])

    def test_empty_shows_setup_and_empty_states(self):
        with Preview("empty") as p:
            s, _, body = p.get("/")
            self.assertEqual(s, 200)
            assert_clean_page(body)
            t = text_of(body)
            self.assertIn("Finish setup.", t)
            self.assertIn("No jobs stored yet.", t)
            self.assertIn("No strong or stretch fits yet.", t)
            self.assertEqual(body.count('id="dash-top"'), 1)
            self.assertNotIn('class="needs-strip"', body)

    def test_fresh_redirects_to_setup(self):
        with Preview("fresh") as p:
            s, h, _ = p.get("/")
            self.assertEqual((s, h["location"]), (303, "/setup"))


class DashboardRoute(WebBase):
    def test_playwright_note_follows_the_install(self):
        with mock.patch.object(route, "browser_missing", return_value=True), \
                mock.patch.object(route.engine, "playwright_installed", return_value=False):
            self.assertIn("pip install playwright", self.get("/")[2])
        with mock.patch.object(route, "browser_missing", return_value=True), \
                mock.patch.object(route.engine, "playwright_installed", return_value=True):
            body = self.get("/")[2]
            self.assertNotIn("pip install playwright", body)
            self.assertIn("python -m playwright install chromium", body)
        with mock.patch.object(route, "browser_missing", return_value=False):
            self.assertNotIn("pip install playwright", self.get("/")[2])

    def test_dashboard_degrades_when_status_and_journey_sources_fail(self):
        # Every engine/store call behind App.status() and App.journey() raises: the page still renders, with zeros.
        boom = RuntimeError("boom-detail")
        self.app.scheduler = mock.Mock(**{"status.side_effect": boom})
        with mock.patch.object(route.engine.APPLY, "status", side_effect=boom), \
                mock.patch.object(route.engine, "journey", side_effect=boom, create=True), \
                mock.patch.object(route.engine, "apply_stats", side_effect=boom, create=True), \
                mock.patch.object(self.store, "stats", side_effect=boom), \
                mock.patch.object(self.store, "applications_today", side_effect=boom), \
                mock.patch.object(self.store, "get_setting", side_effect=boom):
            s, _, body = self.get("/")
        self.assertEqual(s, 200)
        assert_clean_page(body)
        self.assertNotIn("boom-detail", body)
        self.assertIn("data-live", body)                                  # the shell's status block still renders

    def test_check_now_form_and_leads_box(self):
        body = self.get("/dashboard")[2]
        self.assertIn('action="/settings/check-now"', body)
        self.assertIn('<input type="hidden" name="next" value="/">', body)
        self.assertIn('action="/leads/add"', body)

    def test_numbers_come_from_the_store(self):
        a = self.add_job(1, "Backend Engineer")
        b = self.add_job(2, "Backend Engineer Two")
        self.store.set_application(a, "SUBMITTED", "done")
        self.store.set_application(b, "NEEDS_HUMAN", "missing: Notice period")
        self.store.set_job_state(b, "seen")
        t = text_of(self.get("/")[2])
        self.assertIn("Since you last looked, 1 new strong fit arrived and 1 thing needs you.", t)
        self.assertIn("missing: Notice period", t)                      # needs-you strip lists the item
        # counts.night_counts of 7 days; "done" is not a jobwatch submit note, so it is marked by you, never "confirmed"
        self.assertRegex(t, r"Submitted, last 7 days\s*1\s*0 confirmed by the site, 1 marked as applied by you")
        self.assertRegex(t, r"Found\s*2\s*Strong\s*2\s*Queued\s*2\s*Submitted\s*1")

    def test_found_per_day_counts_by_first_seen(self):
        self.add_job(1, "Backend Engineer")
        days = route.found_per_day(self.store)
        self.assertEqual((len(days), days[-1], sum(days)), (14, 1, 1))
        self.assertEqual(route.found_per_day(object()), ())             # no table access: sparkline left out

    def test_setup_banner_logic(self):
        self.assertEqual(route.setup_text({"stage": "ready"}), "")
        self.assertEqual(route.setup_text({"stage": "sweep", "profile_done": False}), "")
        self.assertIn("5 of 50 companies", route.setup_text({"stage": "sweep", "sweep_running": True, "progress": [5, 50]}))
        self.assertEqual(route.setup_text({"stage": "sweep"}), "Your first market sweep has not finished yet.")

    def test_dashboard_survives_failing_feeds(self):
        # The calls this route makes itself are guarded; app.status()/journey() (and engine.auto_mode inside it) belong to the app and are not patched here.
        with mock.patch.object(route.notify, "alerts_since", side_effect=RuntimeError("x")), \
                mock.patch.object(route, "found_per_day", return_value=()):
            s, _, body = self.get("/")
        self.assertEqual(s, 200)
        self.assertIn("No alerts yet.", body)
        self.assertNotIn('class="spark"', body)


class RailFooter(unittest.TestCase):
    """The rail footer never widens the rail: tools wrap instead of clipping, the sweep detail wraps."""

    def test_footer_rules(self):
        layout = (CSS / "layout.css").read_text(encoding="utf-8")
        foot = layout.split(".rail__foot {", 1)[1].split("}", 1)[0]
        self.assertIn("grid-template-columns: minmax(0, 1fr);", foot)
        tools = layout.split(".rail__tools {", 1)[1].split("}", 1)[0]
        self.assertIn("flex-wrap: wrap", tools)
        self.assertNotIn("1fr 1fr", layout)
        tool = layout.split("  .tool {", 1)[1].split("&:hover", 1)[0]
        self.assertIn("max-inline-size: 100%", tool)
        sweep = (CSS / "components" / "sweep.css").read_text(encoding="utf-8")
        self.assertIn("overflow-wrap: anywhere", sweep.split(".sweep__detail {", 1)[1].split("}", 1)[0])


if __name__ == "__main__":
    unittest.main()
