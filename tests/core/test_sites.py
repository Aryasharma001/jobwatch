"""sites.py: the "Where jobwatch applies" table is derived from the code, so a change to APPLY_SOURCES, an `applyable` flag, the
runner's hard-stop lists or the deny list changes the rows. Mutations are made with mock.patch and the table is read again."""
from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest import mock

from jobwatch import sessions, sites, sources
from jobwatch.apply import forms, learned, runner
from jobwatch.ext import plan as ext_plan
from jobwatch.ext import queue as ext_queue
from jobwatch.sources import ats_gem, ats_greenhouse
from jobwatch.sources._common import OFF_LIMITS
from jobwatch.sites import ALERT, APPLIES, ASKS, FILLS, NEVER, SIGNED_IN, STOPS

ROOT = Path(__file__).resolve().parents[2]


def rows():
    return sites.site_levels()


def by_level(level, table=None):
    return [r for r in (table if table is not None else rows()) if r.level == level]


def keys(level, table=None):
    return {k for r in by_level(level, table) for k in r.sources}


def one(key, table=None):
    found = [r for r in (table if table is not None else rows()) if key in r.sources]
    assert len(found) == 1, (key, found)
    return found[0]


def patch_apply_sources(value):
    return mock.patch.multiple(runner, APPLY_SOURCES=value), mock.patch.multiple(forms, APPLY_SOURCES=value)


class Derivation(unittest.TestCase):
    def test_the_source_lists_agree_with_each_other(self):
        self.assertEqual(set(runner.APPLY_SOURCES), set(forms.APPLY_SOURCES))
        self.assertEqual(set(runner.APPLY_SOURCES), set(sources.APPLYABLE), "APPLY_SOURCES and the applyable flags must agree")

    def test_every_ats_vendor_has_exactly_one_row(self):
        table = rows()
        for key in sources.ATS:
            self.assertEqual(sum(key in r.sources for r in table), 1, key)

    def test_every_apply_source_applies_by_itself_unless_it_is_assist_only(self):
        expect = {k for k in runner.APPLY_SOURCES if k not in runner.ASSIST_ONLY_SOURCES}
        self.assertEqual(keys(APPLIES), expect)
        self.assertEqual(expect, {"greenhouse", "ashby", "lever", "recruitee"})
        self.assertEqual(keys(FILLS), {k for k in runner.APPLY_SOURCES if k in runner.ASSIST_ONLY_SOURCES})
        self.assertIn("workable", keys(FILLS))

    def test_every_source_that_is_not_applyable_is_alert_only(self):
        for key, mod in sources.ATS.items():
            if not mod.INFO.applyable:
                self.assertEqual(one(key).level, ALERT, key)
        for key, mod in sources.FEEDS.items():
            self.assertFalse(mod.INFO.applyable)
            self.assertEqual(one(key).level, ALERT, key)

    def test_the_runner_hard_stop_vendors_are_alert_only_with_the_runners_reason(self):
        for key, why in runner._ALERT_SOURCES.items():
            row = one(key)
            self.assertEqual(row.level, ALERT, key)
            self.assertIn(why.rstrip("."), row.notes, key)
        for key in ("smartrecruiters", "workday", "icims", "taleo", "successfactors", "darwinbox", "zohorecruit"):
            self.assertIn(key, keys(ALERT))

    def test_every_hard_stop_host_rule_is_covered_by_a_row(self):
        table = rows()
        alert = by_level(ALERT, table)
        for rx, _why in runner._ALERT_HOSTS:
            if rx.search("linkedin.com"):
                continue
            named = [k for r in alert for k in (r.key,) + r.sources if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(k), rx.pattern)]
            self.assertTrue(named, "no alert-only row names the host rule %s" % rx.pattern)

    def test_the_deny_listed_boards_ask_to_sign_in_until_the_owner_dismisses_them(self):
        names = list(dict.fromkeys(OFF_LIMITS.values()))
        self.assertEqual(sorted(names), sorted(["LinkedIn", "Indeed", "Naukri", "Glassdoor", "Instahyre", "Wellfound", "Cutshort"]))
        self.assertEqual(by_level(NEVER), [])
        ask = by_level(ASKS)
        self.assertEqual(len(ask), 1)
        self.assertEqual(list(ask[0].sources), names)
        for name in names:
            self.assertEqual(sum(name in r.label for r in rows()), 1, name)
        dismissed = sites.site_levels(sessions={k: "dismissed" for k in sessions.SITES})
        never = by_level(NEVER, dismissed)
        self.assertEqual(len(never), 1)
        self.assertEqual(list(never[0].sources), names)
        self.assertIn("terms forbid automation", never[0].notes)
        self.assertEqual(by_level(ASKS, dismissed), [])
        for name in names:
            self.assertEqual(sum(name in r.label for r in dismissed), 1, name)

    def test_a_site_that_is_on_applies_in_the_signed_in_session(self):
        table = sites.site_levels(sessions={"naukri": "on", "indeed": "dismissed", "host:acme.wd5.myworkdayjobs.com": "on",
                                            "host:jobs.initech.example": "off"})
        on = by_level(SIGNED_IN, table)
        self.assertEqual(len(on), 1)
        self.assertEqual(on[0].sources, ("Naukri", "acme.wd5.myworkdayjobs.com"))
        self.assertEqual(by_level(NEVER, table)[0].sources, ("Indeed",))
        self.assertNotIn("Naukri", by_level(ASKS, table)[0].sources)
        self.assertNotIn("jobs.initech.example", " ".join(r.label for r in table))

    def test_the_deny_list_matches_the_extension_and_the_runner(self):
        js = (ROOT / "extension" / "src" / "shared" / "denylist.js").read_text(encoding="utf-8")
        brands = set(re.findall(r'"([a-z]+)"', re.search(r"DENIED_BRANDS = Object\.freeze\(\[(.*?)\]\)", js, re.S).group(1)))
        self.assertEqual(brands, set(OFF_LIMITS) - {"lnkd"})
        for host in re.findall(r'"([a-z.]+)"', re.search(r"DENIED_HOSTS = Object\.freeze\(\[(.*?)\]\)", js, re.S).group(1)):
            self.assertTrue(ext_queue.off_limits_url("https://" + host + "/x"), host)
        for key in OFF_LIMITS:
            self.assertTrue(ext_queue.off_limits_url("https://www.%s.com/jobs/1" % key), key)
            if key != "lnkd":
                verdict, _ = runner.preflight({"source": "greenhouse", "url": "https://www.%s.com/jobs/1" % key})
                self.assertEqual(verdict, "alert", key)

    def test_stops_for_you_rows_come_from_the_gates_that_exist(self):
        stops = {r.key: r for r in by_level(STOPS)}
        self.assertEqual(set(stops), {"stops-captcha", "stops-code", "stops-account", "stops-question"})
        self.assertEqual(stops["stops-captcha"].how.lower().rstrip("."), ext_plan.CAPTCHA_REASON.lower())
        self.assertEqual(stops["stops-code"].how.lower().rstrip("."), ext_plan.CODE_REASON.lower())
        for key, why in runner._ALERT_SOURCES.items():
            if re.search(r"account|log ?in", why, re.I):
                self.assertIn(sites.label_of(key), stops["stops-account"].notes)
        self.assertIn("essay / free text (never invented)", stops["stops-question"].notes)

    def test_the_extension_has_the_gates_the_table_describes(self):
        captcha = (ROOT / "extension" / "src" / "shared" / "captcha.js").read_text(encoding="utf-8")
        gate = (ROOT / "extension" / "src" / "content" / "gate.js").read_text(encoding="utf-8")
        for needle in ("CAPTCHA_TEXT", "CODE_TEXT", "hcaptcha", "recaptcha", "detectChallenge"):
            self.assertIn(needle, captcha)
        for needle in ("captcha", "codeGate"):
            self.assertIn(needle, gate)
        self.assertNotIn("submitAllowed", gate, "the extension only fills: nothing in it decides to press Submit")

    def test_the_extension_claim_for_alert_sites_is_true(self):
        job = {"id": 1, "source": "workday", "token": "acme/wd5/x", "job_id": "9", "company": "Acme",
               "url": "https://acme.wd5.myworkdayjobs.com/x/job/1", "apply_url": "https://acme.wd5.myworkdayjobs.com/x/job/1"}
        body = {"url": job["apply_url"], "fields": [{"ref": "f1", "kind": "text", "required": True, "label": "First name",
                                                     "signals": {"label": "First name"}}]}
        got = ext_plan.build(job, body, {"first_name": "Ada"})
        self.assertEqual((got["verdict"], got["submit_allowed"]), ("assist", False))
        self.assertIn("never submits", one("workday").notes)

    def test_rows_are_ordered_by_level_and_have_every_field(self):
        table = sites.site_levels(sessions={"naukri": "on", "indeed": "dismissed"})
        order = [sites.LEVELS.index(r.level) for r in table]
        self.assertEqual(order, sorted(order))
        for r in table:
            self.assertTrue(r.key and r.label and r.how and r.notes, r)
        self.assertEqual(len({r.key for r in table}), len(table))
        self.assertEqual(set(r.level for r in table), set(sites.LEVELS))


class Mutations(unittest.TestCase):
    def test_adding_a_vendor_to_apply_sources_changes_the_table(self):
        before = rows()
        self.assertEqual(one("gem", before).level, ALERT)
        a, b = patch_apply_sources(runner.APPLY_SOURCES + ("gem",))
        with a, b, mock.patch.object(ats_gem.INFO, "applyable", True):
            after = rows()
        self.assertEqual(one("gem", after).level, APPLIES)
        self.assertEqual(keys(APPLIES, after), keys(APPLIES, before) | {"gem"})

    def test_a_vendor_in_apply_sources_that_is_not_applyable_is_not_listed_as_applying(self):
        a, b = patch_apply_sources(runner.APPLY_SOURCES + ("gem",))
        with a, b:
            row = one("gem")
        self.assertEqual(row.level, ALERT)
        self.assertIn("switched off", row.notes)

    def test_removing_a_vendor_from_apply_sources_makes_it_alert_only(self):
        a, b = patch_apply_sources(tuple(k for k in runner.APPLY_SOURCES if k != "lever"))
        with a, b:
            self.assertEqual(one("lever").level, ALERT)

    def test_flipping_an_applyable_flag_changes_the_row(self):
        with mock.patch.object(ats_greenhouse.INFO, "applyable", False):
            self.assertEqual(one("greenhouse").level, ALERT)
        self.assertEqual(one("greenhouse").level, APPLIES)

    def test_adding_an_assist_only_vendor_moves_it_to_fills_the_form(self):
        with mock.patch.dict(runner.ASSIST_ONLY_SOURCES, {"ashby": "Ashby is not verified"}):
            row = one("ashby")
        self.assertEqual(row.level, FILLS)
        self.assertIn("Ashby is not verified", row.notes)

    def test_a_learned_and_trusted_vendor_applies_by_itself_with_the_date(self):
        state = {"seen": {}, "promoted": {"breezy": "2026-12-20"}, "probe": frozenset()}
        with mock.patch.object(learned, "_state", state):
            row = one("breezy")
            self.assertEqual(row.level, APPLIES)
            self.assertIn("Learned from your own application on 2026-12-20", row.notes)
            self.assertEqual(keys(FILLS), {k for k in runner.APPLY_SOURCES if k in runner.ASSIST_ONLY_SOURCES} - {"breezy"})
        row = one("breezy")
        self.assertEqual(row.level, FILLS)
        self.assertIn(runner.ASSIST_ONLY_SOURCES["breezy"].split(":")[0], row.notes)

    def test_changing_the_hard_stop_list_changes_the_table(self):
        with mock.patch.dict(runner._ALERT_SOURCES, {"ashby": "Ashby now needs an account to apply"}):
            row = one("ashby")
            self.assertEqual(row.level, ALERT)
            self.assertIn("Ashby now needs an account to apply", row.notes)
            self.assertIn("Ashby", [r for r in rows() if r.key == "stops-account"][0].notes)
        extra = (re.compile(r"(^|\.)acmehire\.com$"), "Acmehire's apply flow is not automated")
        with mock.patch.object(runner, "_ALERT_HOSTS", runner._ALERT_HOSTS + [extra]):
            added = [r for r in rows() if r.key == "acmehire"]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].level, ALERT)
        self.assertIn("Acmehire's apply flow is not automated", added[0].notes)
        self.assertFalse([r for r in rows() if r.key == "acmehire"])

    def test_adding_a_deny_listed_board_changes_the_never_row(self):
        with mock.patch.dict(OFF_LIMITS, {"monster": "Monster"}):
            never = by_level(NEVER)
        self.assertEqual(len(never), 1)
        self.assertIn("Monster", never[0].label)
        self.assertFalse(any("Monster" in r.label for r in rows()))


class RightNow(unittest.TestCase):
    OK = {"state": "ok", "text": "Extension connected"}
    UNPAIRED = {"state": "unpaired", "text": "Not paired"}

    def test_each_mode_says_what_it_means(self):
        off = sites.right_now("off", False, self.OK)
        review = sites.right_now("review", False, self.OK)
        auto = sites.right_now("auto", False, self.OK)
        self.assertIn("Applying is off", off)
        self.assertIn("Review mode is on, so jobs on these sites are filled and left for you to submit", review)
        self.assertIn("Auto mode is on", auto)
        self.assertIn("submitted when every required answer is known", auto)
        self.assertEqual(len({off, review, auto}), 3)
        self.assertEqual(sites.right_now("nonsense", False, self.OK), off)

    def test_the_extension_state_is_part_of_the_line(self):
        self.assertIn("Browser extension: Extension connected.", sites.right_now("review", False, self.OK))
        waiting = {"state": "waiting", "text": "Waiting for the extension: open your browser"}
        self.assertIn("Waiting for the extension: open your browser.", sites.right_now("auto", False, waiting))
        self.assertIn("not paired", sites.right_now("auto", False, self.UNPAIRED))

    def test_a_missing_browser_is_said(self):
        self.assertIn("No browser is installed on this computer, so forms are filled by the extension only",
                      sites.right_now("review", True, self.OK))
        self.assertIn("nothing can be filled yet", sites.right_now("auto", True, self.UNPAIRED))
        self.assertNotIn("No browser", sites.right_now("off", True, self.UNPAIRED))
        self.assertNotIn("No browser", sites.right_now("auto", False, self.UNPAIRED))
        self.assertTrue(sites.right_now("auto", False, None))


class Summary(unittest.TestCase):
    def test_counts_and_wording(self):
        table = rows()
        counts = sites.level_counts(table)
        self.assertEqual(counts[APPLIES], 4)
        self.assertEqual(counts[FILLS], 9)
        self.assertEqual((counts[ASKS], counts[NEVER], counts[SIGNED_IN]), (1, 0, 0))
        self.assertEqual(sum(counts.values()), len(table))
        text = sites.summary(table)
        self.assertEqual(text, "4 sites apply by itself, 9 fill and hand off, %d alert only." % counts[ALERT])

    def test_singular(self):
        one_each = [sites.SiteRow("a", "A", APPLIES, "h"), sites.SiteRow("b", "B", FILLS, "h"), sites.SiteRow("c", "C", ALERT, "h")]
        self.assertEqual(sites.summary(one_each), "1 site applies by itself, 1 fills and hands off, 1 alert only.")
        self.assertEqual(sites.summary([]), "0 sites apply by itself, 0 fill and hand off, 0 alert only.")


class ForJob(unittest.TestCase):
    def test_a_known_source(self):
        row = sites.for_job({"source": "greenhouse", "url": "https://boards.greenhouse.io/acme/jobs/1"})
        self.assertEqual((row.key, row.level), ("greenhouse", APPLIES))
        self.assertEqual(sites.for_job({"source": "workable", "url": "https://apply.workable.com/acme/j/1"}).level, FILLS)
        self.assertEqual(sites.for_job({"source": "workday", "url": "https://acme.wd5.myworkdayjobs.com/x"}).level, ALERT)

    def test_a_source_that_is_not_in_the_table_is_alert_only(self):
        for job in ({"source": "brandnew", "url": "https://jobs.example.com/1"}, {"source": ""}, {}):
            row = sites.for_job(job)
            self.assertEqual(row.level, ALERT, job)
            self.assertTrue(row.label and row.how)

    def test_a_deny_listed_link_asks_to_sign_in_until_dismissed_whatever_the_source(self):
        job = {"source": "greenhouse", "url": "https://www.linkedin.com/jobs/view/1"}
        self.assertEqual((sites.for_job(job).level, sites.for_job(job).label), (ASKS, "LinkedIn"))
        row = sites.for_job(job, sessions={"linkedin": "dismissed"})
        self.assertEqual((row.level, row.label), (NEVER, "LinkedIn"))
        naukri = {"source": "naukri", "url": "https://www.naukri.com/job-listings-backend-engineer-1"}
        self.assertEqual(sites.for_job(naukri, sessions={"naukri": "on"}).level, SIGNED_IN)
        self.assertEqual(sites.for_job(naukri, sessions={"naukri": "dismissed"}).level, NEVER)

    def test_a_job_of_a_host_site_that_is_on_applies_in_the_signed_in_session(self):
        job = {"source": "workday", "url": "https://acme.wd5.myworkdayjobs.com/x/job/1"}
        self.assertEqual(sites.for_job(job).level, ALERT)
        row = sites.for_job(job, sessions={"host:acme.wd5.myworkdayjobs.com": "on"})
        self.assertEqual((row.level, row.label), (SIGNED_IN, "acme.wd5.myworkdayjobs.com"))
        self.assertEqual(sites.for_job(job, sessions={"host:acme.wd5.myworkdayjobs.com": "asked"}).level, ALERT)

    def test_a_vendor_job_on_a_hard_stop_host_is_alert_only(self):
        row = sites.for_job({"source": "greenhouse", "url": "https://x.com/1", "apply_url": "https://acme.icims.com/jobs/1"})
        self.assertEqual(row.level, ALERT)
        self.assertIn("iCIMS", row.notes)


if __name__ == "__main__":
    unittest.main()
