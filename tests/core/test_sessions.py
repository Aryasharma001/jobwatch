"""sessions.py: which site a job is on, the per-site settings, the notification rules and the rows. A real Store in a temp
home; nothing is fetched and no browser opens. Also: jobwatch's anonymous HTTP client still refuses every signed-in board."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("JOBWATCH_NO_OS_NOTIFY", "1")

from jobwatch import net, notify, sessions  # noqa: E402
from jobwatch.apply import forms, linkedin, runner  # noqa: E402
from jobwatch.models import Profile  # noqa: E402
from jobwatch.sources._common import OFF_LIMITS  # noqa: E402


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-sessions-")
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp
        notify.OS_ENABLED = False
        notify.clear_feed()
        from jobwatch.db import Store
        self.store = Store()

    def tearDown(self):
        self.store.close()
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)


class SiteKey(unittest.TestCase):
    def test_known_boards_by_their_own_hosts_only(self):
        for url, key in (("https://www.naukri.com/job-listings-backend-engineer-acme-1", "naukri"),
                         ("https://in.indeed.com/viewjob?jk=abc", "indeed"), ("https://www.linkedin.com/jobs/view/1/", "linkedin"),
                         ("https://www.glassdoor.co.in/job-listing/x", "glassdoor"), ("https://wellfound.com/jobs/1", "wellfound"),
                         ("https://angel.co/company/acme/jobs/1", "wellfound"), ("https://cutshort.io/job/x", "cutshort"),
                         ("https://www.instahyre.com/job-1/", "instahyre")):
            self.assertEqual(sessions.site_key(url), key, url)
        for url in ("https://linkedin.com.evil.example/jobs/view/1", "https://naukri.example/x", "https://lnkd.in/abc",
                    "https://www.indeed.co.uk/viewjob?jk=1"):
            self.assertEqual(sessions.site_key(url), "", url)

    def test_tenants_of_shared_hosts_are_one_site_each_and_other_hosts_their_domain(self):
        self.assertEqual(sessions.site_key("https://careers-americas.icims.com/jobs/1/job"), "host:careers-americas.icims.com")
        self.assertEqual(sessions.site_key("https://acme.wd5.myworkdayjobs.com/x/job/1"), "host:acme.wd5.myworkdayjobs.com")
        self.assertNotEqual(sessions.site_key("https://globex.wd1.myworkdayjobs.com/y"),
                            sessions.site_key("https://acme.wd5.myworkdayjobs.com/x"))
        self.assertEqual(sessions.site_key("https://jobs.acme.example/careers/1"), "host:acme.example")
        self.assertEqual(sessions.site_key("https://careers.initech.co.uk/apply"), "host:initech.co.uk")

    def test_never_a_filled_vendor_http_a_port_a_user_an_ip_or_a_private_name(self):
        hosts = [d for ds in runner.VENDOR_DOMAINS.values() for d in ds]
        self.assertEqual(set(runner.VENDOR_DOMAINS), set(forms.APPLY_SOURCES))
        for d in hosts:
            self.assertEqual(sessions.site_key(f"https://acme.{d}/jobs/1"), "", d)
            self.assertEqual(sessions.site_key(f"https://{d}/acme/jobs/1"), "", d)
        for url in ("http://jobs.acme.example/1", "https://jobs.acme.example:8443/1", "https://user@jobs.acme.example/1",
                    "https://127.0.0.1/x", "https://10.0.0.5/x", "https://[::1]/x", "https://localhost/x", "https://x.localhost/a",
                    "https://intranet.local/a", "https://hr.internal/a", "https://jobs.acme.example\\@evil.example/",
                    "https://jobs.acme.example/\x00", "", None, "not a link"):
            self.assertEqual(sessions.site_key(url), "", url)

    def test_site_for_job_reads_the_apply_address_then_the_posting(self):
        self.assertEqual(sessions.site_for_job({"source": "greenhouse", "url": "https://www.naukri.com/x-1"}), "")
        self.assertEqual(sessions.site_for_job({"source": "workday", "url": "https://acme.wd5.myworkdayjobs.com/x/job/1",
                                                "apply_url": "https://acme.wd5.myworkdayjobs.com/x/job/1/apply"}),
                         "host:acme.wd5.myworkdayjobs.com")
        lead = {"source": "site", "url": "https://remote.example/jobs/1", "apply_url": "https://jobs.acme.example/apply/1"}
        self.assertEqual(sessions.site_for_job(lead), "host:acme.example")
        self.assertEqual(sessions.address(lead), "https://jobs.acme.example/apply/1")
        vendor = dict(lead, apply_url="https://boards.greenhouse.io/acme/jobs/1")
        self.assertEqual((sessions.site_for_job(vendor), sessions.address(vendor)), ("", ""))
        plain = dict(lead, apply_url="http://jobs.acme.example/apply/1")
        self.assertEqual((sessions.site_for_job(plain), sessions.address(plain)), ("host:remote.example", lead["url"]))
        self.assertEqual(sessions.site_for_job({"source": "site", "url": "http://127.0.0.1:8000/1"}), "")

    def test_a_bot_wall_is_never_a_site(self):
        for url in ("https://jobs.smartrecruiters.com/Globex/123", "https://careers.smartrecruiters.com/Globex"):
            self.assertEqual(sessions.site_key(url), "", url)
        job = {"source": "smartrecruiters", "url": "https://jobs.smartrecruiters.com/Globex/123",
               "apply_url": "https://jobs.smartrecruiters.com/Globex/123"}
        self.assertEqual(sessions.site_for_job(job), "")
        self.assertEqual(sessions.site_for_job(dict(job, source="site")), "")

    def test_tenants_have_their_vendor(self):
        self.assertEqual(sessions.family_of("host:acme.wd5.myworkdayjobs.com"), "Workday")
        self.assertEqual(sessions.family_of("host:careers-acme.icims.com"), "iCIMS")
        for key in ("host:acme.example", "naukri", "host:myworkdayjobs.com.evil.example"):
            self.assertEqual(sessions.family_of(key), "", key)

    def test_jobs_of_the_broad_feeds_and_feed_hosts_are_on_no_site(self):
        from jobwatch import sources
        self.assertTrue({"remoteok", "weworkremotely", "himalayas", "jobicy", "workingnomads", "remotive", "arbeitnow",
                         "hn_hiring"} <= set(sources.FEEDS))
        for name in sources.FEEDS:
            for apply_url in ("https://jobs.acme.example/apply/1", "https://www.naukri.com/job-listings-x-1",
                              "https://acme.wd5.myworkdayjobs.com/x/job/1"):
                job = {"source": name, "url": "https://feed.example/jobs/1", "apply_url": apply_url}
                self.assertEqual((sessions.site_for_job(job), sessions.address(job)), ("", ""), (name, apply_url))
        # every address the feed modules read from or link to is no site either, whatever the job's source says
        for name, mod in sources.FEEDS.items():
            hosts = set(re.findall(r"https://([a-z0-9.-]+\.[a-z]{2,})", Path(mod.__file__).read_text(encoding="utf-8")))
            self.assertTrue(hosts, name)
            for host in hosts:
                self.assertEqual(sessions.site_key(f"https://{host}/jobs/1"), "", (name, host))
                self.assertEqual(sessions.site_for_job({"source": "site", "url": f"https://{host}/item?id=1"}), "", host)
        self.assertEqual(sessions.site_key("https://news.ycombinator.com/item?id=1"), "")
        self.assertEqual(sessions.site_key("https://www.ycombinator.com.evil.example/x"), "host:evil.example")

    def test_labels(self):
        self.assertEqual(sessions.label_of("naukri"), "Naukri")
        self.assertEqual(sessions.label_of("host:acme.wd5.myworkdayjobs.com"), "acme.wd5.myworkdayjobs.com")
        self.assertEqual([s.label for s in sessions.SITES.values()], list(dict.fromkeys(OFF_LIMITS.values())))
        for s in sessions.SITES.values():
            self.assertTrue(s.terms_note.endswith(".") and s.label in s.terms_note)
            self.assertTrue(s.sign_in_url.startswith("https://") and sessions.site_key(s.sign_in_url) == s.key, s.key)
            self.assertEqual(sessions.site_key(s.home_url), s.key)
            self.assertTrue(s.search)
        self.assertEqual({s.cap_default for k, s in sessions.SITES.items() if k != "linkedin"}, {20})
        self.assertEqual(sessions.cap_default("host:acme.example"), 10)

    def test_a_pasted_link_must_be_one_page_of_that_site(self):
        self.assertEqual(sessions.job_link("www.naukri.com/job-listings-x-1?src=a#top", "naukri"),
                         "https://www.naukri.com/job-listings-x-1?src=a")
        for lead in ("https://www.naukri.com/", "https://www.indeed.com/viewjob?jk=1", "http://www.naukri.com/x",
                     "Backend Engineer at Acme", "https://naukri.com.evil.example/x"):
            self.assertEqual(sessions.job_link(lead, "naukri"), "", lead)
        a = sessions.link_job("naukri", "https://www.naukri.com/job-listings-x-1")
        b = sessions.link_job("naukri", "https://www.naukri.com/job-listings-x-2")
        self.assertEqual((a.source, a.token, a.title, a.company), ("naukri", "naukri", "Naukri job", ""))
        self.assertNotEqual(a.key, b.key)
        self.assertTrue(sessions.placeholder({"source": "naukri", "title": "Naukri job", "url": a.url}))
        host = sessions.link_job("host:acme.example", "https://jobs.acme.example/1", title="Backend Engineer")
        self.assertEqual((host.source, host.token, host.title), (sessions.SITE_SOURCE, "host:acme.example", "Backend Engineer"))

    def test_wide_takes_every_tier_and_keeps_the_owners_filters(self):
        p = Profile(auto_scope="strong", exclude_words=["sales"], max_posting_age_days=7, locations=["Pune"])
        w = sessions.wide(p)
        self.assertEqual((w.auto_scope, w.exclude_words, w.max_posting_age_days, w.locations), ("all", ["sales"], 7, ["Pune"]))
        self.assertEqual(p.auto_scope, "strong")


class Settings(StoreBase):
    def test_defaults_and_the_states(self):
        d = sessions.get(self.store, "naukri")
        self.assertEqual((d["state"], d["cap"], d["paused_until"], d["signed_in_at"]), ("off", 20, 0.0, ""))
        self.assertFalse(sessions.is_on(self.store, "naukri"))
        sessions.accept(self.store, "naukri")
        self.assertTrue(sessions.is_on(self.store, "naukri"))
        self.assertEqual(sessions.on_keys(self.store), ["naukri"])
        sessions.dismiss(self.store, "naukri")
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "dismissed")
        sessions.turn_off(self.store, "naukri")
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "off")
        self.assertEqual(self.store.get_setting("session:naukri")["state"], "off")
        with self.assertRaises(ValueError):
            sessions.accept(self.store, "host:")
        with self.assertRaises(ValueError):
            sessions.accept(self.store, "nowhere")

    def test_signed_in_and_out_and_the_pause(self):
        self.assertFalse(sessions.is_signed_out(self.store, "indeed"))
        sessions.mark_signed_out(self.store, "indeed")
        self.assertTrue(sessions.is_signed_out(self.store, "indeed"))
        sessions.mark_signed_in(self.store, "indeed")
        self.assertFalse(sessions.is_signed_out(self.store, "indeed"))
        until = sessions.pause(self.store, "indeed", 1000.0)
        self.assertEqual(until, 1000.0 + sessions.PAUSE_S)
        self.assertTrue(sessions.paused(self.store, "indeed", 1000.0 + 6 * 3600 - 1))
        self.assertFalse(sessions.paused(self.store, "indeed", 1000.0 + 6 * 3600 + 1))

    def test_the_daily_cap_is_checked(self):
        self.assertEqual(sessions.set_cap(self.store, "host:acme.example", "4"), 4)
        self.assertEqual(sessions.cap(self.store, "host:acme.example"), 4)
        for bad in ("-1", "51", "2.5", "many", ""):
            with self.assertRaises(ValueError, msg=bad):
                sessions.set_cap(self.store, "naukri", bad)
        self.assertEqual(sessions.cap(self.store, "naukri"), 20)
        self.store.set_setting("session:naukri", {"cap": 999, "state": "bogus", "paused_until": "soon"})
        self.assertEqual((sessions.cap(self.store, "naukri"), sessions.get(self.store, "naukri")["state"]), (20, "off"))

    def test_linkedin_uses_its_own_settings(self):
        sessions.accept(self.store, "linkedin")
        self.assertTrue(linkedin.enabled(self.store))
        self.assertEqual(sessions.get(self.store, "linkedin")["state"], "on")
        sessions.set_cap(self.store, "linkedin", 7)
        self.assertEqual(linkedin.max_per_day(self.store), 7)
        sessions.pause(self.store, "linkedin", 50.0)
        self.assertEqual(linkedin.paused_until(self.store), 50.0 + linkedin.PAUSE_S)
        sessions.turn_off(self.store, "linkedin")
        self.assertFalse(linkedin.enabled(self.store))
        self.assertEqual(sessions.get(self.store, "linkedin")["state"], "off")
        linkedin.save_settings(self.store, linkedin_apply="1")
        self.assertEqual(sessions.get(self.store, "linkedin")["state"], "on")
        self.assertEqual(sessions.profile_dir("linkedin"), Path(self.tmp) / "linkedin-browser")

    def test_profile_dirs_are_safe_folders_inside_the_home(self):
        base = (Path(self.tmp) / "site-browsers").resolve()
        seen = set()
        for key in ("naukri", "host:acme.wd5.myworkdayjobs.com", "host:" + "a" * 60 + ".example", "host:x--y.example"):
            d = sessions.profile_dir(key).resolve()
            self.assertEqual(d.parent, base, key)
            self.assertTrue(d.is_dir())
            self.assertRegex(d.name, r"^[a-z0-9][a-z0-9._-]*$")
            self.assertLessEqual(len(d.name), 80)
            seen.add(d)
        self.assertEqual(len(seen), 4)
        for bad in ("../etc", "host:../../x", "", "host:acme.example/../x"):
            with self.assertRaises(ValueError, msg=bad):
                sessions.profile_dir(bad)

    def test_rows_list_known_boards_and_host_sites_with_settings_without_private_data(self):
        sessions.accept(self.store, "host:acme.wd5.myworkdayjobs.com")
        rows = sessions.rows(self.store)
        self.assertEqual([r["key"] for r in rows][:7], list(sessions.SITES))
        host = rows[-1]
        self.assertEqual((host["key"], host["state"], host["cap"], host["today"], host["signed_in"]),
                         ("host:acme.wd5.myworkdayjobs.com", "on", 10, 0, None))
        text = repr(rows)
        self.assertNotIn(self.tmp, text)
        self.assertNotIn("browser", text)
        self.assertTrue(all(r["state_text"] and r["label"] for r in rows))


class Asking(StoreBase):
    def test_an_off_site_is_asked_once_and_again_only_a_day_after_it_was_turned_off(self):
        self.assertTrue(sessions.ask_due(self.store, "naukri"))
        entry = sessions.alert(self.store, "naukri", 3)
        self.assertEqual(entry["kind"], "session")
        self.assertEqual(entry["title"], "Sign in to Naukri")
        self.assertIn("3 jobs wait on Naukri. Sign in there once in jobwatch's Naukri window and jobwatch applies to them for "
                      "you.", entry["message"])
        self.assertIn(sessions.SITES["naukri"].terms_note, entry["message"])
        self.assertEqual(sessions.get(self.store, "naukri")["state"], "asked")
        self.assertFalse(sessions.ask_due(self.store, "naukri"))
        sessions.dismiss(self.store, "naukri")
        self.assertFalse(sessions.ask_due(self.store, "naukri"))
        sessions.turn_off(self.store, "naukri")
        self.assertFalse(sessions.ask_due(self.store, "naukri"))
        later = (datetime.now() + timedelta(hours=25)).timestamp()
        self.assertTrue(sessions.ask_due(self.store, "naukri", later))
        self.assertIn("1 job waits on Naukri", sessions.alert_text("naukri", 1))

    def test_an_on_site_is_asked_again_once_per_sign_out(self):
        sessions.accept(self.store, "indeed")
        self.assertFalse(sessions.ask_due(self.store, "indeed"))
        sessions.note_signed_out(self.store, "indeed", 2)
        feed = [a for a in notify.alerts_since(0) if a["kind"] == "session"]
        self.assertEqual(len(feed), 1)
        self.assertIn("not signed in any more", feed[0]["message"])
        self.assertEqual(sessions.get(self.store, "indeed")["state"], "on")
        sessions.note_signed_out(self.store, "indeed", 2)
        self.assertEqual(len([a for a in notify.alerts_since(0) if a["kind"] == "session"]), 1)
        sessions.mark_signed_in(self.store, "indeed")
        sessions.note_signed_out(self.store, "indeed", 1)
        self.assertEqual(len([a for a in notify.alerts_since(0) if a["kind"] == "session"]), 2)

    def test_quiet_mode_keeps_the_alert_in_the_feed_only(self):
        notify.reset_limits()
        notify.set_quiet(True)
        self.addCleanup(notify.set_quiet, False)
        self.addCleanup(notify.reset_limits)
        with mock.patch.object(notify, "OS_ENABLED", True), mock.patch.object(notify, "_spawn") as spawn:
            sessions.alert(self.store, "glassdoor", 2)
            spawn.assert_not_called()
        self.assertEqual([a["title"] for a in notify.alerts_since(0)], ["Sign in to Glassdoor"])
        self.assertEqual(notify.limit_stats()["quiet_skipped"], 1)


class SignedOutNotes(unittest.TestCase):
    def test_workday_and_icims_tenants_park_with_the_tenant_sign_in_words(self):
        from jobwatch.apply import siteflows
        for key in ("host:acme.wd5.myworkdayjobs.com", "host:careers-acme.icims.com"):
            self.assertEqual(sessions.signed_out_note(key), siteflows.TENANT_SIGNIN_NOTE.format(host=key[5:]), key)
            self.assertEqual(sessions.signed_out_note(key), siteflows.signed_out_note(key), key)
        self.assertEqual(sessions.signed_out_note("host:acme.example"), sessions.SIGNED_OUT_NOTE.format(label="acme.example"))
        self.assertEqual(sessions.signed_out_note("host:myworkdayjobs.com.evil.example"),
                         sessions.SIGNED_OUT_NOTE.format(label="myworkdayjobs.com.evil.example"))
        self.assertEqual(sessions.signed_out_note("naukri"), sessions.SIGNED_OUT_NOTE.format(label="Naukri"))
        self.assertEqual(sessions.signed_out_note("linkedin"), linkedin.SIGNED_OUT_NOTE)


class AnonymousClient(StoreBase):
    def test_the_http_client_still_refuses_every_signed_in_board_even_when_it_is_on(self):
        for key in sessions.SITES:
            sessions.accept(self.store, key)
        boom = AssertionError("a request was attempted")
        with mock.patch.object(net.socket, "getaddrinfo", side_effect=boom), \
                mock.patch.object(net.urllib.request.OpenerDirector, "open", side_effect=boom), \
                mock.patch.object(net.subprocess, "run", side_effect=boom), mock.patch.object(net, "MIN_SPACING", 0), \
                net.allow_private():
            for site in sessions.SITES.values():
                for url in (site.sign_in_url, site.home_url, f"https://www.{site.hosts[0]}/jobs/1"):
                    with self.assertRaises(net.HttpError, msg=url) as cm:
                        net.http_get(url)
                    self.assertEqual(cm.exception.status, net.BLOCKED, url)
                    with self.assertRaises(net.HttpError, msg=url):
                        net.get_json(url)


if __name__ == "__main__":
    unittest.main()
