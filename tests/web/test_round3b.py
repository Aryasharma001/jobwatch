"""Round 3b web tests: leads results, bulk import, no key fields in Settings, the Unconfirmed label, the CSRF of the newer routes.
The engine functions are faked, so these pass whether or not the engine side has landed."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import engine

from tests.web.helpers import HOSTILE, WebBase

ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"
SECRET = "k3y-SECRET-9f8e7d"


def patch_engine(**fns):
    return mock.patch.multiple(engine, create=True, **fns)


class LeadsTests(WebBase):
    def test_results_are_escaped_and_off_limits_is_explained_without_any_fetch(self):
        calls = []

        def fake(store, profile, blob):
            calls.append(blob)
            return [{"lead": f"Engineer at {HOSTILE}", "status": "found", "site": "", "message": f"Found {HOSTILE}",
                     "jobs": [{"id": 7, "title": f"T {HOSTILE}", "company": "Acme Corp", "url": "https://example.com/x", "tier": "strong",
                               "score": 80, "verdict": "auto"}]},
                    {"lead": "https://www.linkedin.com/jobs/view/1", "status": "off_limits", "site": "LinkedIn", "message": "Not fetched.", "jobs": []},
                    {"lead": "Nobody", "status": "not_found", "site": "", "message": "No board found.", "jobs": []},
                    {"lead": "Boom", "status": "error", "site": "", "message": "Could not check.", "jobs": []}]

        with patch_engine(add_leads=fake):
            s, h, body = self.post("/leads/add", {"leads": "Engineer at Acme Corp\nhttps://www.linkedin.com/jobs/view/1"})
        self.assertEqual(s, 200)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(HOSTILE, body)
        self.assertIn(ESC, body)
        self.assertIn("LinkedIn pages are never fetched by jobwatch", body)
        self.assertIn("employer", body)
        self.assertIn('href="/job/7"', body)
        self.assertNotIn(">Auto<", body, "no apply verdicts any more")
        self.assertIn("1 of 4 lines", body)
        self.assertEqual((self.src.fetch_calls, self.src.desc_calls), (0, []))     # the web layer itself fetches nothing

    def test_engine_error_missing_engine_and_empty_blob_flash(self):
        s, h, _ = self.post("/leads/add", {"leads": "   "})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertIn("Paste at least one job", self.page_flash())
        with patch_engine(add_leads=None):
            s, h, _ = self.post("/leads/add", {"leads": "x"})
            self.assertEqual(s, 303)
            self.assertIn("not available", self.page_flash())

        def boom(*a):
            raise RuntimeError("secret internals")
        with patch_engine(add_leads=boom):
            s, h, _ = self.post("/leads/add", {"leads": "x"})
            self.assertEqual(s, 303)
            flash = self.page_flash()
            self.assertIn("RuntimeError", flash)
            self.assertNotIn("secret internals", flash)

    def test_blob_is_capped(self):
        seen = []
        with patch_engine(add_leads=lambda st, pr, blob: seen.append(len(blob)) or []):
            self.post("/leads/add", {"leads": "a" * 50_000})
        self.assertEqual(seen, [20_000])


class ImportTests(WebBase):
    def test_import_shows_per_name_results_escaped(self):
        def fake(store, blob):
            return [{"name": "Acme Corp", "status": "added", "boards": ["greenhouse:acme"]},
                    {"name": "Old Co", "status": "exists", "boards": []},
                    {"name": HOSTILE, "status": "not_found", "boards": []}]
        with patch_engine(import_companies=fake):
            s, _, body = self.post("/companies/import", {"names": "Acme Corp\nOld Co"})
        self.assertEqual(s, 200)
        self.assertIn("greenhouse:acme", body)
        self.assertIn("Already a dream company", body)
        self.assertIn("No public job board found", body)
        self.assertIn(ESC, body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("1 of 3 companies added", body)

    def test_companies_page_has_import_form_and_missing_engine_is_graceful(self):
        _, _, body = self.get("/companies")
        self.assertIn('action="/companies/import"', body)
        self.assertIn('name="names"', body)
        with patch_engine(import_companies=None):
            s, h, _ = self.post("/companies/import", {"names": "Acme Corp"})
            self.assertEqual((s, h["Location"]), (303, "/companies"))
        s, h, _ = self.post("/companies/import", {"names": ""})
        self.assertEqual(s, 303)


class SettingsTests(WebBase):
    def setUp(self):
        super().setUp()
        self.saved = {}
        self.pacing = {"company_cooldown_days": 7, "apply_gap_min": 20, "apply_gap_max": 60, "max_apply_per_day": 10}

        def save_pacing(store, profile, **kw):
            if kw.get("apply_gap_min", 0) > kw.get("apply_gap_max", 999):
                raise ValueError("minimum gap is above the maximum")
            self.pacing.update(kw)
            self.saved["pacing"] = kw
            return dict(self.pacing)

        self.patch = patch_engine(get_pacing=lambda store: dict(self.pacing), save_pacing=save_pacing)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_settings_asks_for_no_key_or_account(self):
        _, _, body = self.get("/settings")
        self.assertNotIn('type="password"', body)
        self.assertNotRegex(body, r"(?i)adzuna|brave search api|api key")
        s, _, _ = self.post("/settings/adzuna", {"app_id": "abcd1234", "app_key": SECRET})
        self.assertEqual(s, 404)

    def test_settings_page_renders_when_engine_lacks_the_new_functions(self):
        with patch_engine(get_pacing=None):
            self.assertEqual(self.get("/settings")[0], 200)


class UnconfirmedTests(WebBase):
    def test_a_submit_with_no_confirmation_says_what_to_check(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "UNCONFIRMED", "submitted by you", via="you")
        _, _, body = self.get("/applications")
        self.assertIn("Submitted by you", body)
        self.assertIn("no confirmation page yet. Check your email.", body)
        self.assertIn('href="/job/%d"' % jid, body)


class CsrfTests(WebBase):
    def test_new_post_routes_require_csrf(self):
        for path in ("/leads/add", "/companies/import", "/settings/pacing"):
            self.assertEqual(self.post(path, {"leads": "x", "names": "x"}, token=False)[0], 403, path)
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
