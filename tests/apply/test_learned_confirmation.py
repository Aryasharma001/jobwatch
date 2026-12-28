"""Learned confirmations (apply/learned.py) as pure logic: the privacy-safe signature of a confirmation the person completed by hand,
how it is merged, aged and used for detection (runner.verify_submitted, _success_note, wait_for_outcome) and promotion
(runner.preflight, the sites table). A dict stands in for the store; no browser, no network."""
from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from jobwatch import sites
from jobwatch.apply import learned, runner
from jobwatch.apply.forms import APPLY_SOURCES

TODAY = "2026-12-28"
SEEN_ON = "2026-12-20"
BREEZY = {"source": "breezy", "token": "acme", "job_id": "0c0000000001", "url": "https://acme.breezy.hr/p/0c0000000001-software-engineer",
          "apply_url": ""}
FORM = "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply"
DONE = "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply/done"
NEVER = ("teamtailor", "personio", "pinpoint", "keka", "freshteam", "jazzhr", "jobvite")
PRIVATE = ("acme", "software", "engineer", "test user", "test@example.com", "0c0000000001", "initech", "?", "#", "ref=")


class FakeStore:
    """get_setting / set_setting with the JSON round trip of the real store."""

    def __init__(self, **settings):
        self.data = {k: json.dumps(v) for k, v in settings.items()}

    def get_setting(self, key, default=None):
        return json.loads(self.data[key]) if key in self.data else default

    def set_setting(self, key, value):
        self.data[key] = json.dumps(value)


def sig(**over):
    s = {"first_seen": SEEN_ON, "last_seen": SEEN_ON, "count": 1, "shape": "*.breezy.hr/p/{id}/apply/done", "same_page": False,
         "phrase": "thank you for applying", "form_gone": True, "panel": False, "check": "", "auto": 0}
    s.update(over)
    return s


def proof(url=DONE, start=FORM, text="Thank you for applying! We will be in touch.", form_gone=True, check="", posted=True):
    return {"text": text, "url": url, "start_url": start, "form_gone": form_gone, "check": check, "posted": posted}


class LearnedState(unittest.TestCase):
    """Every test starts and ends with nothing learned (the module state is shared by the runner and the sites table)."""

    def setUp(self):
        learned.reset()
        self.addCleanup(learned.reset)

    def learn(self, trust=True, today=TODAY, demoted=None, **sigs):
        store = FakeStore(**{learned.SEEN_PREFIX + k: v for k, v in sigs.items()}, **{learned.TRUST_KEY: 1 if trust else 0})
        for k, d in (demoted or {}).items():
            store.set_setting(learned.DEMOTED_PREFIX + k, d)
        learned.load(store, today)
        return store


class Shapes(unittest.TestCase):
    def test_vendor_addresses_keep_only_the_vendor_domain_and_plain_words(self):
        cases = {
            "https://acme.breezy.hr/p/0c0000000001-software-engineer/apply/thanks?ref=x#top": "*.breezy.hr/p/{id}/apply/thanks",
            "https://apply.workable.com/acme/j/F88446C814/apply/": "*.workable.com/{name}/j/{id}/apply",
            "https://jobs.jobvite.com/acme/job/oFxzAfw5/apply": "*.jobvite.com/{name}/job/{id}/apply",
            "https://acme.pinpointhq.com/en/postings/9a231bce-c943-4c57-a9ee-ebcc977c1a1c/applications/new":
                "*.pinpointhq.com/en/postings/{id}/applications/new",
            "https://boards.greenhouse.io/acme/jobs/123/confirmation": "*.greenhouse.io/{name}/jobs/{id}/confirmation",
            "http://127.0.0.1:8123/acme/j/AB12/apply/done": "127.0.0.1/{name}/j/{id}/apply/done",
        }
        for url, want in cases.items():
            with self.subTest(url=url):
                self.assertEqual(learned.url_shape(url), want)

    def test_no_company_job_person_or_query_value_is_ever_in_a_shape(self):
        urls = ["https://acme.breezy.hr/p/0c0000000001-software-engineer/apply/done?name=Test%20User&email=test@example.com",
                "https://apply.workable.com/initech/j/ABC123/apply/success?candidate=test@example.com",
                "https://jobs.jobvite.com/acme-corp/job/xyz/apply/thanks#Test User"]
        for url in urls:
            shape = learned.url_shape(url)
            self.assertTrue(shape, url)
            for word in PRIVATE:
                self.assertNotIn(word, shape.lower(), url)

    def test_a_company_site_or_a_bad_address_has_no_shape(self):
        for url in ("https://careers.acme.example/thanks", "https://acme.com/apply/done", "ftp://acme.breezy.hr/x", "", None,
                    "not a url", "https://[bad/x", "https://evilbreezy.hr/p/1/apply"):
            with self.subTest(url=url):
                self.assertEqual(learned.url_shape(url), "")

    def test_shape_matching(self):
        shape = "*.breezy.hr/p/{id}/apply/done"
        self.assertTrue(learned.shape_matches(shape, "https://globex.breezy.hr/p/0d0000000002-data-engineer/apply/done/"))
        self.assertFalse(learned.shape_matches(shape, "https://globex.breezy.hr/p/0d0000000002-data-engineer/apply"))
        self.assertFalse(learned.shape_matches(shape, "https://globex.breezy.hr/p/0d0000000002-data-engineer/apply/thanks"))
        self.assertFalse(learned.shape_matches(shape, "https://globex.breezy.hr/p/0d0000000002/x/apply/done"))
        self.assertFalse(learned.shape_matches(shape, "https://apply.workable.com/p/0d0000000002/apply/done"))
        self.assertFalse(learned.shape_matches("", DONE))
        self.assertTrue(learned.shape_matches("*.workable.com/{name}/j/{id}/apply/done", "https://apply.workable.com/careers/j/X1/apply/done"))


class Phrases(unittest.TestCase):
    def test_only_the_success_wording_is_kept(self):
        self.assertEqual(learned.phrase("Thank you for applying, Test User, to Acme Corp!"), "thank you for applying")
        self.assertEqual(learned.phrase("We\u2019ve received your application. Good luck"), "we've received your application")
        self.assertEqual(learned.phrase("Your Application has been submitted."), "application has been submitted")
        self.assertEqual(learned.phrase("Thank you for your interest in Acme"), "")
        self.assertEqual(learned.phrase(None), "")


class Observations(unittest.TestCase):
    def test_a_new_confirmation_page(self):
        got = learned.observation(proof(), TODAY)
        self.assertEqual(got, {"first_seen": TODAY, "last_seen": TODAY, "count": 1, "shape": "*.breezy.hr/p/{id}/apply/done",
                               "same_page": False, "phrase": "thank you for applying", "form_gone": True, "panel": False,
                               "check": "", "auto": 0})

    def test_a_panel_on_the_forms_own_address(self):
        got = learned.observation(proof(url=FORM + "?step=2", text="Application Submitted"), TODAY)
        self.assertEqual((got["same_page"], got["panel"], got["phrase"]), (True, True, "application submitted"))

    def test_nothing_recognisable_is_not_learned(self):
        self.assertIsNone(learned.observation(proof(url=FORM, text="Great, talk soon"), TODAY))
        self.assertIsNone(learned.observation("not a record", TODAY))
        self.assertIsNone(learned.observation(proof(url="https://careers.acme.example/x", text="See you"), TODAY))

    def test_a_confirmation_on_a_company_site_keeps_only_the_wording(self):
        got = learned.observation(proof(url="https://careers.acme.example/thank-you"), TODAY)
        self.assertEqual((got["shape"], got["phrase"]), ("", "thank you for applying"))

    def test_the_signature_holds_no_page_text_and_only_known_checks(self):
        got = learned.observation(proof(text="Thank you for applying, Test User (test@example.com) at Acme Corp", check="weird"), TODAY)
        flat = json.dumps(got).lower()
        for word in PRIVATE:
            self.assertNotIn(word, flat)
        self.assertEqual(got["check"], "")
        self.assertEqual(learned.observation(proof(check="challenge"), TODAY)["check"], "challenge")


class Merging(unittest.TestCase):
    def test_a_weaker_observation_never_replaces_a_stronger_one_but_is_counted(self):
        weak = learned.observation(proof(url=FORM, text="Application submitted", form_gone=False), "2026-12-27")
        got = learned.merge(sig(), weak)
        self.assertEqual({k: got[k] for k in ("shape", "same_page", "phrase", "form_gone")},
                         {k: sig()[k] for k in ("shape", "same_page", "phrase", "form_gone")})
        self.assertEqual((got["count"], got["first_seen"], got["last_seen"]), (2, SEEN_ON, "2026-12-27"))
        self.assertLess(learned.strength(weak), learned.strength(sig()))

    def test_an_observation_as_strong_replaces_the_signals(self):
        new = learned.observation(proof(url="https://acme.breezy.hr/p/0c0000000001-x/apply/thanks"), TODAY)
        got = learned.merge(sig(), new)
        self.assertEqual((got["shape"], got["count"]), ("*.breezy.hr/p/{id}/apply/thanks", 2))

    def test_a_check_that_ever_showed_is_kept(self):
        self.assertEqual(learned.merge(sig(check="challenge"), learned.observation(proof(), TODAY))["check"], "challenge")

    def test_malformed_stored_values_are_never_trusted(self):
        for bad in (None, "x", {}, sig(first_seen="yesterday"), sig(count=0), sig(count="many"), sig(last_seen="2026-13-40")):
            with self.subTest(bad=bad):
                self.assertIsNone(learned._valid(bad))
        cleaned = learned._valid(sig(shape="Acme Corp / Test User", phrase="Acme Corp hired you", check="nope"))
        self.assertEqual((cleaned["shape"], cleaned["phrase"], cleaned["check"]), ("", "", ""))


class Promotion(LearnedState):
    def test_a_trusted_promotable_vendor_with_a_fresh_signature_is_promoted(self):
        self.learn(breezy=sig())
        self.assertEqual(learned.promoted_on("breezy"), SEEN_ON)
        self.assertEqual(runner.preflight(BREEZY), ("auto", ""))
        self.assertTrue(learned.probing("breezy"))

    def test_trust_off_keeps_assist(self):
        self.learn(trust=False, breezy=sig())
        self.assertEqual(learned.promoted_on("breezy"), "")
        self.assertEqual(runner.preflight(BREEZY), ("assist", runner.ASSIST_ONLY_SOURCES["breezy"]))
        self.assertTrue(learned.seen("breezy"))                   # detection still uses it

    def test_only_workable_and_breezy_can_be_promoted(self):
        self.assertEqual(learned.PROMOTABLE, {"workable", "breezy"})
        self.learn(**{k: sig() for k in APPLY_SOURCES})
        self.assertEqual(set(learned.current()["promoted"]), {"workable", "breezy"})
        for key in NEVER:
            with self.subTest(key=key):
                self.assertEqual(runner.preflight({"source": key, "url": "https://example.com/x"})[0], "assist")

    def test_stale_dropped_back_or_checked_signatures_are_not_promoted(self):
        old = (date.fromisoformat(TODAY) - timedelta(days=learned.STALE_DAYS + 1)).isoformat()
        edge = (date.fromisoformat(TODAY) - timedelta(days=learned.STALE_DAYS)).isoformat()
        self.learn(breezy=sig(first_seen=old, last_seen=old))
        self.assertEqual((learned.promoted_on("breezy"), learned.seen("breezy")), ("", None))
        self.learn(breezy=sig(first_seen=edge, last_seen=edge))
        self.assertEqual(learned.promoted_on("breezy"), edge)
        self.learn(breezy=sig(), demoted={"breezy": TODAY})
        self.assertEqual(runner.preflight(BREEZY)[0], "assist")
        self.learn(breezy=sig(check="challenge"))
        self.assertEqual(runner.preflight(BREEZY)[0], "assist")

    def test_every_plan_gate_still_holds_a_promoted_vendor(self):
        self.learn(breezy=sig())
        q = SimpleNamespace(label="Do you live near one of our offices?")
        missing = SimpleNamespace(missing=[q], captcha="", categories=lambda: {"unknown question": [q.label]})
        self.assertEqual(runner.preflight(BREEZY, missing)[0], "assist")
        box = SimpleNamespace(missing=[], captcha="recaptcha-checkbox")
        self.assertEqual(runner.preflight(BREEZY, box), ("assist", "the form has a visible CAPTCHA checkbox (recaptcha): you tick "
                                                                   "it and click Submit"))
        self.assertEqual(runner.preflight(BREEZY, SimpleNamespace(missing=[], captcha="")), ("auto", ""))

    def test_the_probe_ends_with_a_second_observation_or_a_confirmed_automatic_one(self):
        self.learn(breezy=sig(count=2))
        self.assertFalse(learned.probing("breezy"))
        self.learn(breezy=sig(auto=1))
        self.assertFalse(learned.probing("breezy"))

    def test_a_store_that_cannot_be_read_learns_nothing(self):
        self.learn(breezy=sig())
        broken = mock.Mock()
        broken.get_setting.side_effect = RuntimeError("database is locked")
        learned.load(broken, TODAY)
        self.assertEqual((learned.promoted_on("breezy"), learned.seen("breezy")), ("", None))


class StoreWrites(LearnedState):
    def test_capture_stores_a_signature_counts_and_clears_a_drop_back(self):
        store = FakeStore(**{learned.TRUST_KEY: 1, learned.DEMOTED_PREFIX + "breezy": "2026-12-01"})
        got, first = learned.capture(store, "breezy", proof(), TODAY)
        self.assertTrue(first)
        self.assertEqual(store.get_setting(learned.SEEN_PREFIX + "breezy"), got)
        self.assertFalse(store.get_setting(learned.DEMOTED_PREFIX + "breezy"))
        self.assertEqual(learned.promoted_on("breezy"), TODAY)
        flat = json.dumps(store.data).lower()
        for word in PRIVATE:
            self.assertNotIn(word, flat)
        again, first = learned.capture(store, "breezy", proof(url=FORM, text="Application submitted", form_gone=False), TODAY)
        self.assertEqual((first, again["count"], again["shape"]), (False, 2, got["shape"]))

    def test_nothing_is_captured_for_a_site_without_a_filler_or_an_empty_record(self):
        store = FakeStore()
        self.assertEqual(learned.capture(store, "workday", proof(), TODAY), (None, False))
        self.assertEqual(learned.capture(store, "breezy", proof(url=FORM, text="ok"), TODAY), (None, False))
        self.assertEqual(store.data, {})

    def test_demote_and_auto_confirmed(self):
        store = self.learn(breezy=sig())
        learned.auto_confirmed(store, "breezy", TODAY)
        self.assertEqual(store.get_setting(learned.SEEN_PREFIX + "breezy")["auto"], 1)
        self.assertFalse(learned.probing("breezy"))
        learned.demote(store, "breezy", TODAY)
        self.assertEqual(store.get_setting(learned.DEMOTED_PREFIX + "breezy"), TODAY)
        self.assertEqual(runner.preflight(BREEZY)[0], "assist")

    def test_rows_say_plainly_where_each_vendor_stands(self):
        old = (date.fromisoformat(TODAY) - timedelta(days=200)).isoformat()
        store = FakeStore(**{learned.TRUST_KEY: 1, learned.SEEN_PREFIX + "breezy": sig(),
                             learned.SEEN_PREFIX + "workable": sig(first_seen=old, last_seen=old),
                             learned.SEEN_PREFIX + "teamtailor": sig()})
        rows = {r["source"]: r for r in learned.rows(store, TODAY)}
        self.assertEqual(set(rows), {"breezy", "workable", "teamtailor"})
        self.assertTrue(rows["breezy"]["promoted"])
        self.assertIn("learned from your own application on %s" % SEEN_ON, rows["breezy"]["text"])
        self.assertTrue(rows["workable"]["stale"])
        self.assertIn("more than 180 days ago", rows["workable"]["text"])
        dropped = FakeStore(**{learned.TRUST_KEY: 1, learned.SEEN_PREFIX + "breezy": sig(), learned.DEMOTED_PREFIX + "breezy": TODAY})
        again = {r["source"]: r for r in learned.rows(dropped, TODAY)}
        self.assertEqual(again["breezy"]["demoted"], TODAY)
        self.assertIn("Back to filling the form", again["breezy"]["text"])
        self.assertIn("always waits for you to submit", rows["teamtailor"]["text"])
        self.assertEqual(rows["breezy"]["label"], "Breezy")
        store.set_setting(learned.TRUST_KEY, 0)
        self.assertIn("Switch on trusting", {r["source"]: r for r in learned.rows(store, TODAY)}["breezy"]["text"])


class Detection(LearnedState):
    def test_already_applied_is_judged_before_any_success_wording(self):
        text = "You've already applied for this job. Thank you for applying! Your application has been submitted."
        self.assertFalse(runner.verify_submitted(text, ""))
        self.assertFalse(runner.verify_submitted(text, "https://jobs.lever.co/acme/1/thanks", "lever"))
        self.assertTrue(runner.verify_submitted("Thank you for applying!", ""))
        page = SimpleNamespace(url=DONE)
        self.assertFalse(runner._succeeded(page, text, FORM, "breezy"))
        self.assertTrue(runner._succeeded(page, "Thank you for applying!", FORM, "breezy"))

    def test_the_learned_shape_counts_only_with_the_form_gone_and_a_new_address(self):
        self.assertFalse(runner.verify_submitted("Great, talk soon", DONE, "breezy", form_gone=True, start_url=FORM))
        self.learn(trust=False, breezy=sig())
        self.assertTrue(runner.verify_submitted("Great, talk soon", DONE, "breezy", form_gone=True, start_url=FORM))
        self.assertFalse(runner.verify_submitted("Great, talk soon", DONE, "breezy", form_gone=False, start_url=FORM))
        self.assertFalse(runner.verify_submitted("Great, talk soon", DONE, "breezy", form_gone=True, start_url=DONE))
        self.assertFalse(runner.verify_submitted("Great, talk soon", DONE, "workable", form_gone=True, start_url=FORM))
        self.assertFalse(runner.verify_submitted("You've already applied", DONE, "breezy", form_gone=True, start_url=FORM))
        self.learn(trust=False, breezy=sig(same_page=True))
        self.assertFalse(runner.verify_submitted("Great, talk soon", DONE, "breezy", form_gone=True, start_url=FORM))

    def test_success_note_and_the_form_still_showing(self):
        self.learn(trust=False, breezy=sig())
        page = SimpleNamespace(url=DONE)
        with mock.patch.object(runner, "_still_on_form", return_value=False):
            self.assertEqual(runner._success_note(page, "Great, talk soon", FORM, "breezy"),
                             "recognised from the confirmation you completed on %s" % SEEN_ON)
            self.assertEqual(runner._success_note(page, "Thank you for applying", FORM, "breezy"), "")
            self.assertIsNone(runner._success_note(SimpleNamespace(url=FORM), "Great", FORM, "breezy"))
        with mock.patch.object(runner, "_still_on_form", return_value=True):
            self.assertIsNone(runner._success_note(page, "Great, talk soon", FORM, "breezy"))

    def test_wait_for_outcome_says_how_it_recognised_the_page(self):
        self.learn(trust=False, breezy=sig())
        page = SimpleNamespace(url=DONE, inner_text=lambda sel, timeout=None: "Great, talk soon", evaluate=lambda *a, **k: False)
        events = []
        with mock.patch.object(runner, "_still_on_form", return_value=False), mock.patch.object(runner, "POLL_S", 0.01):
            self.assertEqual(runner.wait_for_outcome(page, 1, lambda lvl, msg: events.append((lvl, msg)), FORM, "breezy"), "success")
        self.assertEqual(events, [("info", "the application went through: recognised from the confirmation you completed on %s"
                                   % SEEN_ON)])
        with mock.patch.object(runner, "_still_on_form", return_value=True), mock.patch.object(runner, "POLL_S", 0.01):
            self.assertEqual(runner.wait_for_outcome(page, 0.05, lambda *a: None, FORM, "breezy"), "timeout")

    def test_wait_for_outcome_notes_a_check_that_showed(self):
        page = SimpleNamespace(url=FORM, inner_text=lambda sel, timeout=None: "Verify you are human", evaluate=lambda *a, **k: False)
        seen = {}
        with mock.patch.object(runner, "POLL_S", 0.01):
            self.assertEqual(runner.wait_for_outcome(page, 0.05, lambda *a: None, FORM, "breezy", stop_on_gate=True, seen=seen),
                             "challenge")
        self.assertEqual(seen, {"check": "challenge"})


class SitesTable(LearnedState):
    def test_a_promoted_vendor_applies_by_itself_with_the_date(self):
        self.learn(breezy=sig())
        row = next(r for r in sites.site_levels() if "breezy" in r.sources)
        self.assertEqual(row.level, sites.APPLIES)
        self.assertIn("Learned from your own application on %s" % SEEN_ON, row.notes)
        self.assertEqual(sites.for_job(dict(BREEZY, company="Acme Corp")).level, sites.APPLIES)
        counts = sites.level_counts(sites.site_levels())
        self.assertEqual((counts[sites.APPLIES], counts[sites.FILLS]), (5, 8))

    def test_an_unpromoted_vendor_keeps_its_reason(self):
        self.learn(trust=False, breezy=sig(), teamtailor=sig())
        for key in ("breezy", "teamtailor"):
            row = next(r for r in sites.site_levels() if key in r.sources)
            self.assertEqual(row.level, sites.FILLS)
            self.assertIn(runner.ASSIST_ONLY_SOURCES[key].split(":")[0], row.notes)
            self.assertNotIn("Learned from", row.notes)

    def test_promotion_does_not_change_the_extension_hosts(self):
        before = sites.extension_host_patterns()
        self.learn(breezy=sig(), workable=sig(), jobvite=sig())
        self.assertEqual(sites.extension_host_patterns(), before)


if __name__ == "__main__":
    unittest.main()
