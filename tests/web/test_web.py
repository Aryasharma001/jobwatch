from __future__ import annotations

import json
import re
import unittest
from html.parser import HTMLParser

from jobwatch import engine, notify, paths
from jobwatch.models import Company, Profile

from tests.web.helpers import HOSTILE, Q, WebBase, mk_job

ESC = "&lt;script&gt;alert(1)&lt;/script&gt;"
PAGES = ["/", "/jobs", "/jobs?tier=all", "/needs-you", "/applications", "/companies", "/profile", "/settings", "/onboarding",
         "/api/status", "/api/alerts", "/applications.csv", "/static/app.css", "/static/js/main.js", "/welcome", "/start", "/api/journey"]


class _Strict(HTMLParser):
    """Collects <script> tags so tests can assert nobody injected one."""

    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs).get("src"))


def script_srcs(html):
    p = _Strict()
    p.feed(html)
    return p.scripts


class PageTests(WebBase):
    def test_every_page_returns_200(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "SUBMITTED", "ok")
        for path in PAGES + [f"/job/{jid}"]:
            status, headers, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body, path)

    def test_unknown_page_404_and_bad_job(self):
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.get("/job/99999")[0], 404)

    def test_today_redirects_to_setup_until_profile_exists(self):
        paths.profile_path().unlink()
        status, headers, _ = self.get("/")
        self.assertEqual((status, headers["Location"]), (303, "/setup"))
        self.assertEqual(self.get("/welcome")[0], 200)

    def test_html_pages_have_security_headers_and_only_own_script(self):
        status, headers, body = self.get("/")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        srcs = script_srcs(body)                       # the Ledger shell: theme-boot + one module, nothing else
        self.assertEqual((len(srcs), srcs[0], srcs[1].split("?")[0]), (2, "/static/js/theme-boot.js", "/static/js/main.js"))

    def test_dashboard_shows_state_counts_and_job_board_buttons(self):
        engine.save_profile(Profile(families=["ml", "backend"], locations=["Pune"]))
        _, _, body = self.get("/")
        self.assertIn("data-live-big", body)           # the live status panel (was the legacy "hero-state")
        self.assertIn('data-count="needs_you"', body)
        for host in ("linkedin.com/jobs/search", "naukri.com", "indeed.com", "glassdoor.com", "wellfound.com", "instahyre.com",
                     "cutshort.io"):
            self.assertIn(host, body)
        self.assertIn("machine%20learning%20engineer", body)
        self.assertIn("Pune", body)
        self.assertIn("Search other job boards", body)
        self.assertIn('href="/search#boards"', body)
        self.assertNotIn("cannot read", body.split('id="dash-portals"', 1)[1].split("</section>", 1)[0])
        self.assertNotIn("r3600", body)

    # ------------------------------------------------------------------------------------------ escaping
    def test_hostile_strings_are_escaped_everywhere(self):
        title = f'{HOSTILE}"\'><img src=x onerror=alert(2)>'
        jid = self.add_job(1, "Backend Engineer")
        j = mk_job(2, title, company=f'{HOSTILE} Co', location="<b>Nowhere</b>")
        fit = self.match.score(j, Profile())
        fit.reasons = [f"reason {HOSTILE}"]
        jid2 = self.store.upsert_jobs([j], [fit])[0]
        self.store.set_application(jid2, "NEEDS_HUMAN", f"note {HOSTILE}")
        self.store.log_event("warn", f"event {HOSTILE}")
        notify.notify(f"alert {HOSTILE}", f"msg {HOSTILE}", True, link="/jobs", os_level=False)
        self.store.add_company(Company(f"Evil {HOSTILE}", "greenhouse", "evil"))
        self.apply.missing = [Q(f"Why? {HOSTILE}", "select", [f"opt {HOSTILE}"])]
        self.apply.answers["rules"] = [{"match": HOSTILE, "answer": HOSTILE}]
        engine.save_profile(Profile(current_title=f"Title {HOSTILE}", locations=[HOSTILE]))
        self.apply.answers["first_name"] = f'"><script>alert(3)</script>'
        for path in ["/", "/jobs?tier=all", f"/jobs?tier=all&q={HOSTILE}", f"/job/{jid2}", "/needs-you", "/applications", "/companies",
                     "/profile", "/settings", "/onboarding", "/welcome", "/start", f"/jobs?company={HOSTILE}&location={HOSTILE}"]:
            status, _, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertNotIn(HOSTILE, body, path)
            self.assertNotIn("<img src=x", body, path)
            srcs = script_srcs(body)                                        # the Ledger shell: theme-boot + one module
            self.assertEqual((len(srcs), srcs[0], srcs[1].split("?")[0]), (2, "/static/js/theme-boot.js", "/static/js/main.js"), path)
        self.assertIn(ESC, self.get(f"/job/{jid2}")[2])
        self.assertIn(ESC, self.get("/settings")[2])
        self.assertIn(ESC, self.get("/companies")[2])
        self.assertIn(ESC, self.get("/needs-you")[2])

    def test_flash_message_is_escaped(self):
        self.store.add_company(Company("X", "greenhouse", "x"))
        self.post("/companies/add", {"text": " "})   # flash only, no escaping risk; now hostile flash via add + detect error
        self.src.detect = lambda text: (_ for _ in ()).throw(RuntimeError(HOSTILE))
        self.post("/companies/add", {"text": "zzz"})
        _, _, body = self.get("/companies")
        self.assertNotIn(HOSTILE, body)

    # ------------------------------------------------------------------------------------------------ csrf
    def test_post_without_or_with_wrong_token_is_rejected(self):
        jid = self.add_job(1, "Backend Engineer")
        for tok in (False, "wrong"):
            status, _, _ = self.post(f"/job/{jid}/dismissed", {}, token=tok)
            self.assertEqual(status, 403)
        self.assertEqual(self.store.get_job(jid)["state"], "new")
        status, headers, _ = self.post(f"/job/{jid}/dismissed", {"next": "/jobs"})
        self.assertEqual((status, headers["Location"]), (303, "/jobs"))
        self.assertEqual(self.store.get_job(jid)["state"], "dismissed")

    def test_every_mutating_route_requires_csrf(self):
        jid = self.add_job(1, "Backend Engineer")
        for path in ["/onboarding", "/profile", "/settings", "/settings/test-alert", "/settings/check-now", "/settings/insecure",
                     "/settings/preflight", f"/job/{jid}/saved", f"/job/{jid}/apply", f"/needs-you/{jid}", "/companies/add",
                     "/companies/remove", "/companies/market", "/api/check-path", "/profile/domains", "/start/apply"]:
            self.assertEqual(self.post(path, {"x": "1"}, token=False)[0], 403, path)

    def test_get_cannot_mutate(self):
        jid = self.add_job(1, "Backend Engineer")
        self.assertEqual(self.get(f"/job/{jid}/dismissed")[0], 404)
        self.assertEqual(self.store.get_job(jid)["state"], "new")

    def test_csrf_header_works_for_api(self):
        status, _, body = self.post("/api/check-path", {"path": "/definitely/not/here.pdf"}, token=False,
                                    extra={"X-CSRF-Token": self.app.token})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"exists": False, "empty": False})

    def test_foreign_host_header_rejected_dns_rebinding(self):
        self.assertEqual(self.raw("/", host="evil.example.com")[0], 403)
        self.assertEqual(self.raw("/api/status", host="evil.example.com:8765")[0], 403)
        self.assertEqual(self.raw("/api/status", host=f"localhost:{self.port}")[0], 200)

    def test_foreign_origin_rejected(self):
        s, _, _ = self.post("/settings/test-alert", {}, extra={"Origin": "http://evil.example.com"})
        self.assertEqual(s, 403)

    def test_null_origin_ok_only_with_valid_token(self):
        # browsers send "Origin: null" on same-origin form posts under a no-referrer policy
        s, _, _ = self.post("/settings/test-alert", {}, extra={"Origin": "null"})
        self.assertNotEqual(s, 403)
        s, _, _ = self.post("/settings/test-alert", {"csrf": "wrong"}, token=False, extra={"Origin": "null"})
        self.assertEqual(s, 403)

    def test_referrer_policy_is_same_origin(self):
        _, headers, _ = self.get("/")
        self.assertEqual(headers.get("Referrer-Policy"), "same-origin")

    def test_open_redirect_blocked(self):
        jid = self.add_job(1, "Backend Engineer")
        for bad in ("//evil.com", "https://evil.com", "/\\evil.com", "javascript:alert(1)"):
            _, headers, _ = self.post(f"/job/{jid}/saved", {"next": bad})
            self.assertEqual(headers["Location"], "/", bad)

    def test_server_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_no_path_traversal_on_static(self):
        for p in ["/static/../models.py", "/static/..%2fmodels.py", "/static/%2e%2e/models.py", "/static/..\\models.py",
                  "/static/.hidden", "/static/nope.js", "/static/"]:
            self.assertEqual(self.raw(p)[0], 404, p)
        self.assertEqual(self.get("/static/js/main.js")[0], 200)

    # ------------------------------------------------------------------------------------------------ jobs
    def seed(self):
        self.ids = {
            "strong": self.add_job(1, "Backend Engineer", company="Alpha", token="alpha"),
            "stretch": self.add_job(2, "Platform Engineer", company="Beta", token="beta", source="lever"),
            "other": self.add_job(3, "Senior Distinguished Wizard", company="Gamma", token="gamma", location="Berlin, Germany"),
            "excluded": self.add_job(4, "Sales Manager", company="Delta", token="delta"),
            "remote": self.add_job(5, "Backend Remote Engineer", company="Eps", token="eps", location="Remote", remote=True,
                                   source="remoteok"),
        }

    def test_default_view_is_strong_plus_stretch_with_show_all_hint(self):
        self.seed()
        _, _, body = self.get("/jobs")
        self.assertIn("Backend Engineer", body)
        self.assertIn("Platform Engineer", body)
        self.assertNotIn("Senior Distinguished Wizard", body)
        self.assertNotIn("Sales Manager", body)
        self.assertIn("Show all software jobs", body)
        self.assertIn("1 more software jobs are hidden", body)

    def test_show_all_includes_other_but_not_excluded(self):
        self.seed()
        _, _, body = self.get("/jobs?tier=all")
        self.assertIn("Senior Distinguished Wizard", body)
        self.assertNotIn("Sales Manager", body)
        self.assertNotIn("more software jobs are hidden", body)

    def test_filters(self):
        self.seed()
        self.assertNotIn("Platform Engineer", self.get("/jobs?tier=strong")[2])
        body = self.get("/jobs?tier=stretch")[2]
        self.assertIn("Platform Engineer", body)
        self.assertNotIn("Backend Engineer", body)
        body = self.get("/jobs?tier=all&q=wizard")[2]
        self.assertIn("Senior Distinguished Wizard", body)
        self.assertNotIn("Platform Engineer", body)
        body = self.get("/jobs?tier=all&company=Gamma")[2]
        self.assertIn("Gamma", body)
        self.assertNotIn("Alpha", body)
        body = self.get("/jobs?tier=all&source=lever")[2]
        self.assertIn("Platform Engineer", body)
        self.assertNotIn("Backend Engineer</a>", body)
        body = self.get("/jobs?tier=all&remote=1")[2]
        self.assertIn("Backend Remote Engineer", body)
        self.assertNotIn("Platform Engineer", body)
        body = self.get("/jobs?tier=all&location=Berlin")[2]
        self.assertIn("Wizard", body)
        self.assertNotIn("Platform Engineer", body)
        body = self.get("/jobs?tier=all&family=devops")[2]
        self.assertIn("Platform Engineer", body)
        self.assertNotIn("Wizard", body)
        body = self.get("/jobs?tier=all&level=senior")[2]
        self.assertIn("Wizard", body)
        self.assertNotIn("Platform Engineer", body)
        self.assertIn("Backend Engineer", self.get("/jobs?tier=all&since=30")[2] + self.get("/jobs?tier=all")[2])

    def test_bad_filter_values_do_not_break_the_page(self):
        self.seed()
        for q in ["tier=zzz", "page=abc", "page=-5", "page=999", "sort=drop", "view=zzz", "family=zzz", "since=zzz", "q=%25%5C_'--"]:
            self.assertEqual(self.get("/jobs?" + q)[0], 200, q)

    def test_sorting(self):
        self.seed()
        _, _, body = self.get("/jobs?tier=all&sort=score")
        self.assertLess(body.index("Backend Engineer"), body.index("Platform Engineer"))
        self.assertLess(body.index("Platform Engineer"), body.index("Senior Distinguished Wizard"))
        self.assertEqual(self.get("/jobs?tier=all&sort=newest")[0], 200)

    def test_pagination(self):
        for i in range(60):
            self.add_job(i, f"Backend Engineer {i:02d}", token="bulk")
        _, _, p1 = self.get("/jobs?sort=newest")
        _, _, p3 = self.get("/jobs?sort=newest&page=3")
        self.assertIn("page 1 of 3", p1)
        self.assertIn("page=2", p1)
        self.assertEqual(p1.count('class="wire__row'), 25)
        self.assertEqual(p3.count('class="wire__row'), 10)
        self.assertIn("page 3 of 3", p3)
        self.assertNotIn("Next page", p3)
        self.assertIn("Next page", p1)

    def test_job_buttons_assisted_apply_only_for_applyable_sources(self):
        self.seed()
        _, _, body = self.get("/jobs?tier=all")
        row = lambda title: body[body.index(title):body.index("</li>", body.index(title))]    # one wire row
        strong, stretch = self.ids["strong"], self.ids["stretch"]
        self.assertIn(f'action="/job/{strong}/apply"', row("Backend Engineer</a>"))       # greenhouse
        self.assertNotIn(f'action="/job/{stretch}/apply"', row("Platform Engineer</a>"))  # lever = alert only
        for label in ("Open posting", "Save", "Not interested: Platform Engineer, "):
            self.assertIn(label, row("Platform Engineer</a>"))
        self.assertIn('rel="noopener noreferrer"', row("Backend Engineer</a>"))
        greenhouse, lever = self.get(f"/job/{strong}")[2], self.get(f"/job/{stretch}")[2]   # the detail has every action
        self.assertIn("Assisted apply", greenhouse)
        self.assertIn(f'action="/job/{strong}/apply"', greenhouse)
        self.assertNotIn(f'action="/job/{stretch}/apply"', lever)
        for label in ("Open posting", "Mark applied", "Save", "Not interested"):
            self.assertIn(label, lever)

    def test_job_actions_change_state_and_views(self):
        self.seed()
        jid = self.ids["strong"]
        self.post(f"/job/{jid}/saved", {"next": "/jobs"})
        self.assertEqual(self.store.get_job(jid)["state"], "saved")
        self.assertIn("Backend Engineer</a>", self.get("/jobs?view=saved")[2])
        self.post(f"/job/{jid}/dismissed", {})
        self.assertNotIn("Backend Engineer</a>", self.get("/jobs")[2].split("Backend Remote")[0])
        self.assertIn("Not interested", self.get("/jobs?view=dismissed")[2])
        self.post(f"/job/{jid}/seen", {})
        self.assertEqual(self.store.get_job(jid)["state"], "seen")
        self.post(f"/job/{jid}/applied", {})
        j = self.store.get_job(jid)
        self.assertEqual((j["state"], j["app_status"]), ("applied_manually", "SUBMITTED"))
        self.assertIn("Backend Engineer", self.get("/applications?status=")[2])

    def test_assisted_apply_runs_for_applyable_and_refuses_alert_only(self):
        self.seed()
        s, _, _ = self.post(f"/job/{self.ids['strong']}/apply", {"next": "/jobs"})
        self.assertEqual(s, 303)
        engine.APPLY.wait_idle(10)
        self.assertEqual(len(self.apply.runs), 1)
        self.assertFalse(self.apply.runs[0]["auto_submit"])          # a human always reviews UI-started applications
        self.assertEqual(self.store.get_job(self.ids["strong"])["app_status"], "FILLED")
        self.post(f"/job/{self.ids['stretch']}/apply", {})              # lever
        self.assertIn("cannot fill applications", self.page_flash())
        engine.APPLY.wait_idle(10)
        self.assertEqual(len(self.apply.runs), 1)

    def test_job_detail_shows_reasons_and_description(self):
        jid = self.add_job(1, "Backend Engineer", desc="A <b>great</b> role")
        self.store.update_description(jid, "A <b>great</b> role\nLine two")
        _, _, body = self.get(f"/job/{jid}")
        self.assertIn("backend role", body)
        self.assertIn("&lt;b&gt;great&lt;/b&gt; role", body)

    # --------------------------------------------------------------------------------------- needs you
    def test_needs_you_form_saves_rules_and_applies(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "2 question(s)")
        self.apply.missing = [Q("Notice period? *", "text"), Q("Are you over 18", "bool"), Q("Optional extra", "text", required=False)]
        _, _, body = self.get("/needs-you")
        self.assertIn("Notice period?", body)
        self.assertIn("remember this answer", body)
        self.assertIn("skip: leave blank", body)
        self.assertIn("Save answers and apply now", body)
        self.apply.missing = []      # once answered, the planner has nothing missing
        s, headers, _ = self.post(f"/needs-you/{jid}", {
            "n": "3", "label_0": "Notice period? *", "kind_0": "text", "q_0": "30 days", "remember_0": "1",
            "label_1": "Are you over 18", "kind_1": "bool", "q_1": "yes",
            "label_2": "Optional extra", "kind_2": "text", "skip_2": "1", "remember_2": "1"})
        self.assertEqual((s, headers["Location"]), (303, "/needs-you"))
        engine.APPLY.wait_idle(10)
        added = {m: (a, k) for m, a, k in self.apply.rules_added}
        self.assertEqual(added[re.escape("notice period?")], ("30 days", "text"))
        self.assertEqual(added[re.escape("optional extra")], ("__skip__", "text"))
        self.assertNotIn(re.escape("are you over 18"), added)               # not remembered: used for this run only
        run = self.apply.runs[0]
        self.assertTrue(any(r["match"] == re.escape("are you over 18") and r["answer"] is True for r in run["rules"]))
        self.assertEqual(self.store.get_job(jid)["app_status"], "FILLED")
        # the saved regexes really match the label the resolver will see
        self.assertTrue(re.search(re.escape("notice period?"), "notice period?", re.I))

    def test_needs_you_empty_state_and_dismissed_jobs_hidden(self):
        self.assertIn("Nothing needs you.", self.get("/needs-you")[2])
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "a CAPTCHA page")       # waits for you: the badge counts it
        self.assertRegex(self.get("/jobs")[2], r'<span class="count" data-needs-count>1</span>')
        self.store.set_job_state(jid, "dismissed")
        self.assertIn("Nothing needs you.", self.get("/needs-you")[2])
        self.assertRegex(self.get("/jobs")[2], r"<span class=\"count\" data-needs-count hidden>0</span>")
        self.assertEqual(json.loads(self.get("/api/status")[2])["counts"]["needs_you"], 0)
        self.assertRegex(self.get("/applications?status=")[2], r"<span>All</span><span class=\"chip__count\">0<")
        self.assertRegex(self.get("/applications?status=")[2],
                         r"status=NEEDS_HUMAN[^>]*><span>Needs you</span><span class=\"chip__count\">0<")

    def test_needs_you_reports_unreadable_form(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "x")

        def bad(job, answers):
            raise RuntimeError("HTTP 500 with secret details")
        self.apply.build_plan = bad
        _, _, body = self.get("/needs-you")
        self.assertIn("Could not read the form", body)
        self.assertNotIn("secret details", body)

    def test_needs_badge_in_nav(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "a CAPTCHA page")       # Waiting for you: the badge counts it
        _, _, body = self.get("/jobs")
        self.assertRegex(body, r'<span class="count" data-needs-count>1</span>')    # the rail badge live.js keeps fresh

    # ------------------------------------------------------------------------------------- applications
    def test_applications_tracker_and_csv(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "SUBMITTED", "done")
        _, _, body = self.get("/applications?status=")
        self.assertIn("Backend Engineer", body)
        self.assertIn("Download CSV", body)
        self.assertNotIn("Backend Engineer", self.get("/applications?status=NEEDS_HUMAN")[2].split("<table")[-1])
        status, headers, csv_body = self.get("/applications.csv")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertIn("Backend Engineer", csv_body)

    # ---------------------------------------------------------------------------------------- companies
    def test_companies_add_toggle_remove_market(self):
        self.src.detect = lambda text: []
        self.post("/companies/add", {"text": "Nowhere Inc"})
        self.assertIn("No public job board found", self.page_flash())
        self.src.detected = [Company("Acme Corp", "greenhouse", "acme"), Company("Acme Corp", "lever", "acme")]
        self.src.detect = lambda text: list(self.src.detected)
        s, _, _ = self.post("/companies/add", {"text": "Acme Corp"})
        self.assertEqual(s, 303)
        comps = self.store.list_companies(enabled_only=False)
        self.assertEqual(sorted(c.ats for c in comps), ["greenhouse", "lever"])
        self.assertIn("Acme Corp", self.get("/companies")[2])
        self.post("/companies/disable", {"ats": "lever", "token": "acme"})
        self.assertEqual([c.ats for c in self.store.list_companies(enabled_only=True)], ["greenhouse"])
        self.post("/companies/enable", {"ats": "lever", "token": "acme"})
        self.assertEqual(len(self.store.list_companies(enabled_only=True)), 2)
        self.post("/companies/remove", {"ats": "lever", "token": "acme"})
        self.assertEqual([c.ats for c in self.store.list_companies(enabled_only=False)], ["greenhouse"])
        self.src.market = [Company(f"M{i}", "greenhouse", f"m{i}", tier="market") for i in range(7)]
        self.app.market_size = None
        body = self.get("/companies")[2]
        self.assertIn("7 companies", body)
        self.assertIn("ON", body)
        self.post("/companies/market", {"enabled": "0"})
        self.assertFalse(self.store.get_setting("market_enabled", True))
        self.assertIn("OFF", self.get("/companies")[2])

    # -------------------------------------------------------------------------------- profile + answers
    def test_onboarding_saves_profile_and_answers(self):
        paths.profile_path().unlink()
        s, headers, _ = self.post("/onboarding", {
            "current_title": "Engineer", "yoe": "3.5", "families": ["backend", "ml", "bogus"], "locations": "Pune, India, pune",
            "allow_remote": "1", "auto_mode": "review", "max_apply_per_day": "5", "ans_present": "1", "ans_first_name": "Test",
            "ans_last_name": "User", "ans_email": "test@example.com", "ans_resume_path": '"/definitely/missing.pdf"'})
        self.assertEqual((s, headers["Location"]), (303, "/start"))
        p = engine.load_profile()
        self.assertEqual((p.yoe, p.families, p.locations, p.allow_remote), (3.5, ["backend", "ml"], ["Pune", "India"], True))
        self.assertEqual((engine.auto_mode(p), p.max_apply_per_day, p.allow_intern), ("review", 5, False))
        self.assertEqual(self.apply.answers["first_name"], "Test")
        self.assertEqual(self.apply.answers["resume_path"], "/definitely/missing.pdf")   # quotes from "copy as path" stripped
        self.assertIn("resume file was not found", self.page_flash())
        self.assertEqual(self.get("/")[0], 200)

    def test_resume_exists_check(self):
        real = paths.home() / "resume.pdf"
        real.write_bytes(b"%PDF-1.4")
        _, _, body = self.post("/api/check-path", {"path": str(real)})
        self.assertEqual(json.loads(body), {"exists": True, "empty": False})
        self.assertEqual(json.loads(self.post("/api/check-path", {"path": ""})[2])["empty"], True)
        self.assertEqual(json.loads(self.post("/api/check-path", {"path": str(paths.home())})[2])["exists"], False)   # directory
        self.apply.answers["resume_path"] = str(real)
        self.assertIn("file found", self.get("/profile")[2])
        self.apply.answers["resume_path"] = "/nope/x.pdf"
        self.assertIn("NOT found", self.get("/profile")[2])
        self.assertNotIn("%PDF", self.get("/profile")[2])    # contents are never read

    def test_profile_validation_and_tristate_answers(self):
        self.complete_setup()                 # Auto mode is refused until Setup is complete
        before = engine.load_profile().yoe
        for bad in ("abc", "-1", "99"):
            s, headers, _ = self.post("/profile", {"yoe": bad})
            self.assertEqual(s, 303)
            self.assertIn("between 0 and 60", self.page_flash())
        self.assertEqual(engine.load_profile().yoe, before)
        self.post("/profile", {"yoe": "4", "families": ["backend"], "locations": "India", "auto_mode": "auto", "ans_present": "1",
                               "ans_authorized_to_work": "yes", "ans_needs_sponsorship": "no", "ans_willing_to_relocate": "",
                               "ans_consent": "1"})
        a = self.apply.answers
        self.assertEqual((a["authorized_to_work"], a["needs_sponsorship"], a["willing_to_relocate"], a["consent"]), (True, False, None, True))
        self.assertEqual(a["yoe"], 4.0)
        p = engine.load_profile()
        self.assertTrue(p.auto_apply and p.auto_submit)
        self.assertEqual(a["rules"], [])   # rules survive saves

    def test_profile_change_triggers_rescore_only_when_matching_fields_change(self):
        from unittest import mock
        with mock.patch.object(engine, "rescore_async") as r:
            self.post("/profile", {"yoe": "7", "families": ["backend"], "locations": "India", "auto_mode": "off"})
            self.assertEqual(r.call_count, 1)
            self.post("/profile", {"yoe": "7", "families": ["backend"], "locations": "India", "auto_mode": "review"})
            self.assertEqual(r.call_count, 1)

    def test_saving_profile_keeps_existing_rules(self):
        self.apply.answers["rules"] = [{"match": "x", "answer": "y"}]
        self.post("/profile", {"yoe": "2", "ans_present": "1"})
        self.assertEqual(self.apply.answers["rules"], [{"match": "x", "answer": "y"}])
        self.assertIn("Remembered answers (1)", self.get("/profile")[2])

    # ------------------------------------------------------------------------------------------ settings
    def test_settings_intervals_clamped(self):
        self.post("/settings", {"interval_minutes": "0", "market_interval_minutes": "5"})
        p = engine.load_profile()
        self.assertEqual((p.interval_minutes, p.market_interval_minutes), (1.0, 15.0))
        self.post("/settings", {"interval_minutes": "20", "market_interval_minutes": "180", "os_alerts": "1"})
        p = engine.load_profile()
        self.assertEqual((p.interval_minutes, p.market_interval_minutes), (20.0, 180.0))

    def test_test_alert_lands_in_feed_and_api(self):
        _, _, before = self.get("/api/alerts")
        last = json.loads(before)["latest"]
        self.post("/settings/test-alert", {})
        data = json.loads(self.get(f"/api/alerts?after={last}")[2])
        self.assertEqual(len(data["alerts"]), 1)
        self.assertTrue(data["alerts"][0]["loud"])
        self.assertEqual(json.loads(self.get(f"/api/alerts?after={data['latest']}")[2])["alerts"], [])
        self.assertIn("test alert", self.get("/")[2])

    def test_insecure_toggle_has_warning_and_flips_net_state(self):
        from jobwatch import net
        self.addCleanup(net.set_insecure, False)
        body = self.get("/settings")[2]
        self.assertIn("Warning", body)
        self.assertIn("Skip certificate checks", body)
        self.post("/settings/insecure", {"enabled": "1"})
        self.assertTrue(net._state["insecure"])
        self.assertTrue(self.store.get_setting("insecure"))
        self.assertIn("checks SKIPPED", self.get("/settings")[2])
        self.post("/settings/insecure", {"enabled": "0"})
        self.assertFalse(net._state["insecure"])

    def test_check_now_without_scheduler_is_explained_and_with_scheduler_forwards(self):
        self.post("/settings/check-now", {})
        self.assertIn("not running", self.page_flash())
        calls = []
        self.app.scheduler = type("S", (), {"run_now": lambda s, k="watch": calls.append(k),
                                            "status": lambda s: {"running": True, "state": "waiting", "next_watch_at": 1, "server_time": 1}})()
        self.post("/settings/check-now", {})
        self.post("/settings/market-now", {})
        self.assertEqual(calls, ["watch", "market"])
        status = json.loads(self.get("/api/status")[2])
        self.assertEqual(status["scheduler"]["state"], "waiting")

    def test_status_api_shape(self):
        s = json.loads(self.get("/api/status")[2])
        for k in ("server_time", "scheduler", "applying", "counts"):
            self.assertIn(k, s)
        for k in ("new_today", "strong_total", "needs_you", "applied_today", "cap", "total"):
            self.assertIn(k, s["counts"])

    def test_events_are_shown_and_answers_never_logged(self):
        self.post("/profile", {"yoe": "2", "ans_present": "1", "ans_phone": "+91 99999 11111", "ans_first_name": "Secretname"})
        self.assertNotIn("Secretname", json.dumps(self.store.recent_events(200)))
        self.assertNotIn("99999", json.dumps(self.store.recent_events(200)))


if __name__ == "__main__":
    unittest.main()
