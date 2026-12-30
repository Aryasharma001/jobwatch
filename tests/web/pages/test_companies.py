"""Companies page (views/companies.py, routes/companies.py): registry list, market switch, add company / leads / bulk import forms, the
two result pages, company actions with `next`, hostile data and the CSS coverage of every class the pages emit."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine
from jobwatch.models import Company
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import companies as view

from tests.web.helpers import HOSTILE, WebBase
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
from tests.web.ui.test_css import bundle, strip_comments

ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"


def assert_classes_styled(test: unittest.TestCase, html: str) -> None:
    css = strip_comments(bundle())
    used = {c for m in re.findall(r'\sclass="([^"]*)"', html) for c in m.split()}
    missing = sorted(c for c in used if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))
    test.assertEqual(missing, [], "classes with no rule in the css bundle")


def patch_engine(**fns):
    return mock.patch.multiple(engine, create=True, **fns)


class CompaniesPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = Preview("full").__enter__()
        cls.body = cls.p.get("/companies")[2]

    @classmethod
    def tearDownClass(cls):
        cls.p.__exit__(None, None, None)

    def test_page_is_clean_without_inline_style_and_every_class_is_styled(self):
        assert_clean_page(self.body)
        self.assertNotIn(" style=", self.body)
        assert_no_injection(self.body, expect_amp=False)
        assert_classes_styled(self, self.body)

    def test_registry_lists_exactly_the_watchlist(self):
        watch = self.p.store.list_companies(enabled_only=False, tier="watch")
        region = self.body.split('id="watchlist"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(region.count('action="/companies/remove"'), len(watch))
        for c in watch:
            self.assertIn(c.token, region)
        self.assertIn("%d on your list, %d being checked" % (len(watch), sum(1 for c in watch if c.enabled)), region)

    def test_market_switch_shows_registry_size_and_state(self):
        self.assertIn('<strong class="fig">312 companies</strong>', self.body)
        self.assertIn('<span class="stamp stamp--ok">ON</span>', self.body)
        self.assertIn('name="enabled" value="0"', self.body)
        self.assertIn("Turn the market sweep off", self.body)

    def test_all_three_add_forms_keep_their_urls_and_field_names(self):
        for action, field in (("/companies/add", "text"), ("/leads/add", "leads"), ("/companies/import", "names")):
            form = self.body.split('action="%s"' % action, 1)[1].split("</form>", 1)[0]
            self.assertIn('name="csrf"', form, action)
            self.assertIn('name="%s"' % field, form, action)
            self.assertIn(" required", form, action)
        self.assertIn('name="next" value="/companies"', self.body.split('action="/leads/add"', 1)[1].split("</form>", 1)[0])

    def test_leads_panel_states_the_honest_limit(self):
        self.assertIn("Indeed, Naukri and similar pages are never opened by jobwatch", self.body)

    def test_enable_disable_remove_forms_are_in_place_and_removal_asks(self):
        self.assertRegex(self.body, r'<form method="post" action="/companies/(disable|enable)" class="inline-form" data-enhance>')
        self.assertIn('data-confirm="Remove this company from your watchlist?"', self.body)


class CompaniesOtherScenariosTest(unittest.TestCase):
    def test_empty_scenario_and_fresh_scenario_render(self):
        for scenario in ("empty", "fresh"):
            with Preview(scenario) as p:
                s, _h, body = p.get("/companies")
                self.assertEqual(s, 200, scenario)
                assert_clean_page(body)
                assert_classes_styled(self, body)

    def test_empty_watchlist_shows_an_empty_state_with_a_way_to_add(self):
        out = str(view.render(Ctx(token="t", path="/companies"), view.CompaniesVM((), None, False)))
        assert_clean_page(out)
        self.assertIn("Your personal watchlist is empty.", out)
        self.assertIn("a registry of companies", out)
        self.assertIn('<span class="stamp stamp--muted">OFF</span>', out)
        self.assertIn("Turn the market sweep on", out)
        self.assertIn('name="enabled" value="1"', out)
        self.assertNotIn("<table", out)


class CompaniesRoutesTest(WebBase):
    def test_disabled_rows_are_muted_and_offer_turn_on(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme", enabled=False))
        self.store.add_company(Company("Market Co", "greenhouse", "mkt", tier="market"))
        body = self.get("/companies")[2]
        self.assertIn('<tr class="is-muted">', body)
        self.assertIn('action="/companies/enable"', body)
        self.assertIn('<span class="stamp stamp--muted">Off</span>', body)
        self.assertNotIn("mkt", body.split('id="watchlist"', 1)[1].split("</section>", 1)[0])

    def test_actions_redirect_to_next_and_refuse_open_redirects(self):
        self.store.add_company(Company("Acme Corp", "lever", "acme"))
        s, h, _ = self.post("/companies/disable", {"ats": "lever", "token": "acme", "next": "/companies"})
        self.assertEqual((s, h["Location"]), (303, "/companies"))
        self.assertFalse(self.store.list_companies(enabled_only=False)[0].enabled)
        s, h, _ = self.post("/companies/enable", {"ats": "lever", "token": "acme", "next": "//evil.example"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertTrue(self.store.list_companies(enabled_only=False)[0].enabled)
        self.assertEqual(self.app._flash[0], "Updated.")
        s, h, _ = self.post("/companies/remove", {"ats": "lever", "token": "acme"})
        self.assertEqual((s, h["Location"]), (303, "/companies"))
        self.assertEqual(self.store.list_companies(enabled_only=False), [])
        self.assertEqual(self.app._flash[0], "Removed from your watchlist.")

    def test_add_company_flashes_and_schedules_a_check(self):
        self.app.scheduler = mock.Mock()
        self.src.detected = [Company("Acme Corp", "greenhouse", "acme")]
        s, h, _ = self.post("/companies/add", {"text": "Acme Corp", "next": "/companies"})
        self.assertEqual((s, h["Location"]), (303, "/companies"))
        self.assertIn("Added: Acme Corp (greenhouse)", self.app._flash[0])
        self.app.scheduler.run_now.assert_called_once_with("watch")
        self.post("/companies/add", {"text": "  "})
        self.assertIn("Type a company name", self.app._flash[0])
        self.assertEqual(self.app._flash[1], "warn")

    def test_unknown_action_is_404_and_import_is_not_swallowed_by_the_action_route(self):
        self.assertEqual(self.post("/companies/nothing")[0], 404)
        self.assertEqual(self.get("/companies/add")[0], 404)
        s, _h, body = self.post("/companies/import", {"names": "Acme Corp"})   # the faked engine may lack it: still never a 404
        self.assertIn(s, (200, 303))

    def test_market_switch_round_trip(self):
        self.post("/companies/market", {"enabled": "0", "next": "/companies"})
        body = self.get("/companies")[2]
        self.assertIn('<span class="stamp stamp--muted">OFF</span>', body)
        self.post("/companies/market", {"enabled": "1"})
        self.assertIn('<span class="stamp stamp--ok">ON</span>', self.get("/companies")[2])

    def test_hostile_company_stays_escaped_everywhere_on_the_page(self):
        self.store.add_company(Company(hostile("name"), hostile("ats"), hostile("token")))
        body = self.get("/companies")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn(ESC, body)

    # ---------------------------------------------------------------------------------------------- result pages
    def test_leads_result_page_is_clean_escaped_and_explains_off_limits_sites(self):
        calls = []

        def fake(store, profile, blob):
            calls.append(blob)
            job = {"id": 7, "title": hostile("T"), "company": "Acme Corp", "tier": "strong", "score": 80, "verdict": "auto"}
            return [{"lead": hostile("lead"), "status": "found", "site": "", "message": hostile("msg"), "jobs": [job, "junk"]},
                    {"lead": "https://www.linkedin.com/jobs/view/1", "status": "off_limits", "site": "LinkedIn", "message": "Not fetched.", "jobs": []},
                    {"lead": "Nobody", "status": "not_found", "site": "", "message": "No board found.", "jobs": []},
                    {"lead": "Boom", "status": "error", "site": "", "message": "Could not check.", "jobs": []}, "junk"]

        with patch_engine(add_leads=fake):
            s, h, body = self.post("/leads/add", {"leads": "Engineer at Acme Corp"})
        self.assertEqual((s, len(calls)), (200, 1))
        self.assertIn("no-store", h["Cache-Control"])
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("1 of 4 lines turned into jobs", body)
        for word in ("Found", "Not found", "Not fetched", "Could not check"):
            self.assertIn(">%s</span>" % word, body)
        self.assertIn("LinkedIn pages are never fetched by jobwatch", body)
        self.assertIn('href="/job/7"', body)
        self.assertIn('<span class="stamp stamp--ok" title="jobwatch can fill this form">Auto</span>', body)
        self.assertIn('aria-current="page"', body.split('href="/matches"', 1)[1].split("</a>", 1)[0] + ">")   # rail: Matches
        assert_classes_styled(self, body)
        self.assertEqual((self.src.fetch_calls, self.src.desc_calls), (0, []))

    def test_leads_errors_flash_and_go_back_to_next(self):
        s, h, _ = self.post("/leads/add", {"leads": "   ", "next": "/companies"})
        self.assertEqual((s, h["Location"]), (303, "/companies"))
        self.assertIn("Paste at least one job", self.app._flash[0])
        with patch_engine(add_leads=None):
            s, h, _ = self.post("/leads/add", {"leads": "x"})
            self.assertEqual((s, h["Location"]), (303, "/"))
        with patch_engine(add_leads=mock.Mock(side_effect=RuntimeError("secret internals"))):
            s, _h, _ = self.post("/leads/add", {"leads": "x", "next": "/companies"})
            self.assertEqual(s, 303)
            self.assertIn("RuntimeError", self.app._flash[0])
            self.assertNotIn("secret internals", self.app._flash[0])

    def test_leads_blob_is_capped(self):
        seen = []
        with patch_engine(add_leads=lambda st, pr, blob: seen.append(len(blob)) or []):
            s, _h, body = self.post("/leads/add", {"leads": "a" * 50_000})
        self.assertEqual(seen, [20_000])
        self.assertEqual(s, 200)
        assert_clean_page(body)
        self.assertIn("0 of 0 lines", body)
        self.assertIn("Nothing was looked up.", body)

    def test_import_result_page_counts_all_names_and_escapes_everything(self):
        results = [{"name": "Acme Corp", "status": "added", "boards": ["greenhouse:acme", hostile("board")]},
                   {"name": "Old Co", "status": "exists", "boards": []},
                   {"name": hostile("name"), "status": "not_found", "boards": []}, "junk"]
        self.app.scheduler = mock.Mock()
        with patch_engine(import_companies=lambda store, names: results):
            s, _h, body = self.post("/companies/import", {"names": "Acme Corp\nOld Co"})
        self.assertEqual(s, 200)
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("1 of 3 companies added", body)
        for word in ("Added", "Already on your watchlist", "No public job board found"):
            self.assertIn(">%s</span>" % word, body)
        self.assertIn("greenhouse:acme", body)
        self.app.scheduler.run_now.assert_called_once_with("watch")
        assert_classes_styled(self, body)

    def test_import_errors_flash_and_redirect(self):
        for fns, data in (({"import_companies": mock.Mock(return_value=[])}, {"names": ""}), ({"import_companies": None}, {"names": "Acme Corp"}),
                          ({"import_companies": mock.Mock(side_effect=ValueError("secret"))}, {"names": "Acme Corp"})):
            with patch_engine(**fns):
                s, h, _ = self.post("/companies/import", data)
            self.assertEqual((s, h["Location"]), (303, "/companies"))
        self.assertIn("ValueError", self.app._flash[0])
        self.assertNotIn("secret", self.app._flash[0])

    def test_every_post_needs_the_csrf_token_and_no_get_exists(self):
        for path in ("/leads/add", "/companies/import", "/companies/add", "/companies/market", "/companies/remove"):
            self.assertEqual(self.post(path, {"leads": "x", "names": "x"}, token=False)[0], 403, path)
        for path in ("/leads/add", "/companies/import"):
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
