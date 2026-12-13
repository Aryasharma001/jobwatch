"""Round 3b web tests: leads box, bulk import, Adzuna and pacing settings, Needs-you groups, verdict badge/filter, UNCONFIRMED,
honest stats card. The engine functions are faked, so these pass whether or not the engine side has landed."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from jobwatch import engine

from tests.web.helpers import HOSTILE, WebBase

ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"
SECRET = "k3y-SECRET-9f8e7d"
STATS = {"auto_submitted": 3, "filled_waiting": 2, "needs_you": 1, "alert_only": 5, "unconfirmed": 4, "total": 15}


def patch_engine(**fns):
    return mock.patch.multiple(engine, create=True, **fns)


class LeadsTests(WebBase):
    def test_add_leads_box_on_dashboard_and_jobs_with_honest_copy(self):
        for path in ("/", "/jobs"):
            _, _, body = self.get(path)
            self.assertIn('action="/leads/add"', body, path)
            self.assertIn('name="leads"', body, path)
            self.assertIn("never opened by jobwatch", body, path)
            self.assertIn(f'name="csrf" value="{self.app.token}"', body, path)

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
        self.assertIn("Auto", body)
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
        self.assertIn("Already on your watchlist", body)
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

        def save_adzuna(store, app_id, app_key):
            self.saved["adzuna"] = (app_id, app_key)
            return {"configured": bool(app_id and app_key), "app_id_masked": app_id[:2] + "****"}

        def adzuna_status(store):
            a = self.saved.get("adzuna", ("", ""))
            return {"configured": bool(a[0] and a[1]), "app_id_masked": a[0][:2] + "****" if a[0] else ""}

        def save_pacing(store, profile, **kw):
            if kw.get("apply_gap_min", 0) > kw.get("apply_gap_max", 999):
                raise ValueError("minimum gap is above the maximum")
            self.pacing.update(kw)
            self.saved["pacing"] = kw
            return dict(self.pacing)

        self.patch = patch_engine(save_adzuna=save_adzuna, adzuna_status=adzuna_status, get_pacing=lambda store: dict(self.pacing),
                                  save_pacing=save_pacing)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_adzuna_key_is_password_field_stored_via_engine_and_never_echoed(self):
        _, _, body = self.get("/settings")
        key = re.search(r'<input[^>]*\bname="app_key"[^>]*>', body).group(0)
        self.assertIn('type="password"', key)
        self.assertIn('value=""', key)
        self.assertIn("not set", body)
        s, h, rbody = self.post("/settings/adzuna", {"app_id": "abcd1234", "app_key": SECRET})
        self.assertEqual(s, 303)
        self.assertEqual(self.saved["adzuna"], ("abcd1234", SECRET))
        self.assertNotIn(SECRET, rbody)
        s, _, body = self.get("/settings")
        self.assertNotIn(SECRET, body)
        self.assertNotIn("abcd1234", body)
        self.assertIn("ab****", body)
        self.assertNotIn(SECRET, str(self.store.recent_events(100)))
        self.assertIn("Adzuna is now on", self.page_flash() or "Adzuna is now on")

    def test_adzuna_needs_both_fields_and_can_be_removed(self):
        s, h, _ = self.post("/settings/adzuna", {"app_id": "abcd", "app_key": ""})
        self.assertNotIn("adzuna", self.saved)
        self.assertIn("both", self.page_flash())
        self.post("/settings/adzuna", {"app_id": "abcd", "app_key": SECRET})
        self.post("/settings/adzuna", {"clear": "1"})
        self.assertEqual(self.saved["adzuna"], ("", ""))
        self.assertIn("not set", self.get("/settings")[2])

    def test_adzuna_exception_never_leaks_the_key(self):
        def boom(store, a, k):
            raise RuntimeError(f"bad key {k}")
        with patch_engine(save_adzuna=boom):
            self.post("/settings/adzuna", {"app_id": "abcd", "app_key": SECRET})
            self.assertNotIn(SECRET, self.page_flash())

    def test_pacing_form_values_and_save(self):
        _, _, body = self.get("/settings")
        for k, v in self.pacing.items():
            tag = re.search(rf'<input[^>]*\bname="{k}"[^>]*>', body).group(0)
            self.assertIn(f'value="{v}"', tag, k)
        s, h, _ = self.post("/settings/pacing", {"company_cooldown_days": "3", "apply_gap_min": "30", "apply_gap_max": "90",
                                                 "max_apply_per_day": "5"})
        self.assertEqual((s, h["Location"]), (303, "/settings#pacing"))
        self.assertEqual(self.saved["pacing"], {"company_cooldown_days": 3, "apply_gap_min": 30, "apply_gap_max": 90, "max_apply_per_day": 5})

    def test_pacing_validation_errors_are_shown_escaped(self):
        self.post("/settings/pacing", {"apply_gap_min": "100", "apply_gap_max": "10"})
        self.assertIn("minimum gap is above the maximum", self.page_flash())
        self.post("/settings/pacing", {"apply_gap_min": "<b>"})
        self.assertIn("whole numbers", self.page_flash())

    def test_settings_page_renders_when_engine_lacks_the_new_functions(self):
        with patch_engine(get_pacing=None, adzuna_status=None):
            self.assertEqual(self.get("/settings")[0], 200)


class NeedsGroupTests(WebBase):
    def test_grouped_by_category_with_reasons_and_in_order(self):
        notes = [("Essay job", "missing: Why us? [essay / free text (never invented)]"),
                 ("Captcha job", f"a CAPTCHA page is showing {HOSTILE}"),
                 ("Code job", "waiting for the security code step"),
                 ("Question job", "missing: Notice period [unknown question]"),
                 ("Other job", "something odd")]
        for i, (t, note) in enumerate(notes, 1):
            jid = self.add_job(i, f"Backend {t}")
            self.store.set_application(jid, "NEEDS_HUMAN", note)
        _, _, body = self.get("/needs-you")
        order = [body.index(f'id="needs-{k}"') for k in ("captcha", "code", "essay", "question", "other")]
        self.assertEqual(order, sorted(order))
        self.assertIn("Why us?", body)
        self.assertIn("CAPTCHA only you can solve", body)
        self.assertIn(ESC, body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("Reopen and apply", body)

    def test_stored_reason_is_shown(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "x")
        real = self.store.get_job
        self.store.get_job = lambda i: dict(real(i) or {}, apply_reason="visible CAPTCHA checkbox on the form")
        _, _, body = self.get("/needs-you")
        self.assertIn("Why: visible CAPTCHA checkbox on the form", body)
        self.assertIn('id="needs-captcha"', body)


class VerdictTests(WebBase):
    def _patch_store(self, support_filter=True):
        orig_list, orig_count = self.store.list_jobs, self.store.count_jobs

        def verdict_of(r):
            return "alert" if "Platform" in r["title"] else "auto"

        def lj(**kw):
            v = kw.pop("verdict", None)
            if v is not None and not support_filter:
                raise TypeError("unexpected keyword verdict")
            rows = [dict(r, apply_verdict=verdict_of(r), apply_reason=f"why <{verdict_of(r)}>") for r in orig_list(**kw)]
            return [r for r in rows if not v or r["apply_verdict"] == v]

        def cj(**kw):
            v = kw.pop("verdict", None)
            if v is not None and not support_filter:
                raise TypeError("unexpected keyword verdict")
            kw = {k: x for k, x in kw.items() if k not in ("sort", "limit", "offset")}
            return len(lj(verdict=v, **kw)) if v else orig_count(**kw)

        self.store.list_jobs, self.store.count_jobs = lj, cj

    def _jobs(self):
        self.add_job(1, "Backend Engineer")
        self.add_job(2, "Platform Engineer")

    def test_badge_with_reason_title_and_filter(self):
        self._jobs()
        self._patch_store()
        _, _, body = self.get("/jobs?tier=all")
        self.assertIn('class="stamp stamp--ok" title="why &lt;auto&gt;">Auto<', body)     # verdict stamp with the reason
        self.assertIn(">Apply yourself<", body)
        self.assertIn('name="verdict"', body)
        _, _, body = self.get("/jobs?tier=all&verdict=alert")
        self.assertIn("Platform Engineer", body)
        self.assertNotIn("Backend Engineer</a>", body)
        self.assertIn("Showing 1-1 of 1", body)

    def test_filter_falls_back_when_store_lacks_verdict_support(self):
        self._jobs()
        self._patch_store(support_filter=False)
        _, _, body = self.get("/jobs?tier=all&verdict=auto")
        self.assertIn("Backend Engineer", body)
        self.assertNotIn("Platform Engineer</a>", body)

    def test_unknown_verdict_is_ignored(self):
        self._jobs()
        self.assertEqual(self.get("/jobs?verdict=%3Cscript%3E")[0], 200)
        self.assertNotIn("<script>", self.get("/jobs?verdict=%3Cscript%3E")[2])


class UnconfirmedTests(WebBase):
    def test_unconfirmed_is_labelled_with_what_to_check(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "UNCONFIRMED", "no confirmation page seen")
        _, _, body = self.get("/applications")
        self.assertIn("Not confirmed", body)
        self.assertIn("check the confirmation email or the employer", body.replace("Check", "check"))
        _, _, body = self.get("/applications?status=UNCONFIRMED")
        self.assertIn("no confirmation page seen", body)
        self.assertIn("Check the confirmation email", self.get(f"/job/{jid}")[2])


class StatsCardTests(WebBase):
    def test_card_on_dashboard_and_start_with_honest_wording(self):
        with patch_engine(apply_stats=lambda store: dict(STATS)):
            for path in ("/", "/start"):
                _, _, body = self.get(path)
                self.assertIn("What jobwatch did by itself", body, path)
                for k in ("auto_submitted", "filled_waiting", "needs_you", "unconfirmed", "alert_only"):
                    self.assertIn(f"<strong>{STATS[k]}</strong>", body, (path, k))
                self.assertIn("stay with you", body)
                card = body.split('id="stats-card"')[1].split("</section>")[0]
                self.assertNotIn("98", card)     # (scoped to the card: content-hashed asset URLs may contain any digits)
                self.assertNotIn("%", re.sub(r"%[0-9A-Fa-f]{2}", "", card))

    def test_card_left_out_when_engine_lacks_it_or_fails(self):
        with patch_engine(apply_stats=None):
            self.assertNotIn("What jobwatch did by itself", self.get("/")[2])

        def boom(store):
            raise RuntimeError("x")
        with patch_engine(apply_stats=boom):
            s, _, body = self.get("/start")
            self.assertEqual(s, 200)
            self.assertNotIn("What jobwatch did by itself", body)


class CsrfTests(WebBase):
    def test_new_post_routes_require_csrf(self):
        for path in ("/leads/add", "/companies/import", "/settings/adzuna", "/settings/pacing"):
            self.assertEqual(self.post(path, {"leads": "x", "names": "x"}, token=False)[0], 403, path)
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
