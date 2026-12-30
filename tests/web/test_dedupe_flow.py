"""Engine flows with fakes only: one opening seen on an ATS board, a feed and a lead is stored once; unusual titles get their
description within a budget; resume suggestions. No network, no browser. Fictional companies only."""
from __future__ import annotations

import os
from unittest import mock

from jobwatch import dedupe, engine, notify
from jobwatch import matching as real_matching
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job
from tests.web.test_applyqueue import ago

ENG_DESC = "You will write production code in Python and do code reviews with the team. 2 years of experience."
SALES_DESC = ("You will own a sales quota, prospect new accounts, run demos for customers, negotiate contracts and close deals "
              "with enterprise buyers.")


def feed_copy(i, title="Backend Engineer", location="Bengaluru, India", posted="2026-12-10T08:30:00Z"):
    j = mk_job(i, title, source="remoteok", token="remoteok", location=location)
    j.url = j.apply_url = f"https://remoteok.example.com/jobs/{i}"
    j.posted = posted
    j.description = "Backend role at Acme Corp."
    return j


class CrossSourceTests(Base):
    def setUp(self):
        super().setUp()
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.board = [mk_job(1, "Backend Engineer")]
        self.src.boards[("greenhouse", "acme")] = self.board

    def sweep(self):
        """The market lane, then the feeds lane, as one result (each has its own lane now)."""
        from types import SimpleNamespace
        m, f = engine.run_market_sweep(self.store, Profile()), engine.run_feeds(self.store, Profile())
        both = {k: getattr(m, k) + getattr(f, k) for k in ("duplicates", "new", "strong", "errors")}
        return SimpleNamespace(summary=lambda: m.summary() + "; " + f.summary(), **both)

    def rows(self):
        return self.store.list_jobs(tiers=["strong", "stretch", "other", "excluded"])

    def test_feed_copy_in_the_same_sweep_folds_into_the_ats_row(self):
        self.src.feed_jobs = [feed_copy(9)]
        res = self.sweep()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["source"], rows[0]["posted_conf"], rows[0]["posted_ts"]),
                         ("greenhouse", "exact", "2026-12-10T08:30:00Z"))
        self.assertEqual(rows[0]["apply_url"], "https://example.com/acme/1/apply")
        self.assertEqual((res.duplicates, res.new), (1, 0))
        self.assertIn("1 duplicates merged", res.summary())
        self.assertEqual(self.store.get_setting("last_feeds")["duplicates"], 1)

    def test_feed_copy_in_a_later_sweep_is_not_new(self):
        self.sweep()
        notify.clear_feed()
        self.src.feed_jobs = [feed_copy(9)]
        self.store.set_setting("baselined", ["greenhouse:acme", "remoteok:remoteok"])
        res = self.sweep()
        self.assertEqual((len(self.rows()), res.new, res.strong, res.duplicates), (1, 0, 0, 1))
        self.assertEqual(self.rows()[0]["source"], "greenhouse")
        self.assertEqual(notify.alerts_since(0), [])
        again = self.sweep()
        self.assertEqual((len(self.rows()), again.new, again.duplicates), (1, 0, 1))

    def test_ats_board_found_later_upgrades_the_feed_row(self):
        self.src.market = []
        self.src.feed_jobs = [feed_copy(9, posted="2026-12-10")]
        self.sweep()
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.feed_jobs = []
        res = self.sweep()
        rows = self.rows()
        self.assertEqual((len(rows), res.duplicates), (1, 1))
        self.assertEqual(rows[0]["apply_url"], "https://example.com/acme/1/apply")
        self.assertEqual(rows[0]["url"], "https://example.com/acme/1")

    def test_different_locations_are_not_merged(self):
        self.src.feed_jobs = [feed_copy(9, location="Berlin, Germany")]
        res = self.sweep()
        self.assertEqual((len(self.rows()), res.duplicates), (2, 0))

    def test_a_failing_dedupe_falls_back_to_storing_the_group(self):
        self.src.feed_jobs = [feed_copy(9)]
        with mock.patch.object(dedupe, "dedupe_jobs", side_effect=RuntimeError("boom")):
            res = self.sweep()
        self.assertEqual((len(self.rows()), res.errors, res.duplicates), (2, 0, 0))
        self.assertTrue(any("duplicate check skipped" in e["message"] for e in self.store.recent_events(50)))

    def test_a_failing_index_falls_back_too(self):
        self.src.feed_jobs = [feed_copy(9)]
        with mock.patch.object(type(self.store), "identity_index", side_effect=RuntimeError("db")):
            res = self.sweep()
        self.assertEqual((len(self.rows()), res.errors), (2, 0))


class LeadDuplicateTests(Base):
    def setUp(self):
        super().setUp()
        self.existing = self.add_job(1, "Backend Engineer")
        copy = mk_job("a1b2", "Backend Engineer", source="lever", token="acme")
        copy.posted = ago(days=1)
        self.copy = copy
        self.src.resolve_lead = lambda lead, location="": [self.copy]

    def test_add_leads_reports_the_stored_job(self):
        out = engine.add_leads(self.store, Profile(), "Backend Engineer at Acme Corp")
        self.assertEqual(out[0]["status"], "found")
        self.assertEqual([j["id"] for j in out[0]["jobs"]], [self.existing])
        self.assertEqual(self.store.count_jobs(), 1)

    def test_discover_text_does_not_count_the_copy_as_new(self):
        text = "Backend Engineer - Acme Corp\nhttps://jobs.lever.co/acme/a1b2\n"
        out = engine.discover_text(self.store, Profile(), text, resolve=lambda lead: [self.copy],
                                   careers=lambda *a, **k: [])
        self.assertEqual((out["jobs"], out["new"]), (1, 0))
        self.assertEqual(self.store.count_jobs(), 1)
        self.assertEqual(notify.alerts_since(0), [])


class UnusualTitleTests(Base):
    def setUp(self):
        super().setUp()
        engine.matching = lambda: real_matching
        self.descs = {}
        self.src.get_description = self.describe

    def describe(self, job):
        self.src.desc_calls.append(job.key)
        return self.descs.get(job.title, "")

    def stored(self, i, title, posted):
        j = mk_job(i, title)
        j.posted = posted
        return self.store.upsert_jobs([j], [real_matching.score(j, Profile())])[0]

    def test_budget_caps_fetches_newest_first(self):
        ids = [self.stored(i, f"Code Wrangler {i}", ago(days=i)) for i in range(45)]
        self.descs = {f"Code Wrangler {i}": SALES_DESC for i in range(45)}
        self.assertEqual(engine.unusual_status(self.store), {"pending": 45, "fetched_last_sweep": 0})
        self.store.set_setting("unusual_desc_budget", 40)
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(len(self.src.desc_calls), 40)
        self.assertEqual(sorted(self.src.desc_calls), sorted(f"greenhouse:acme:{i}" for i in range(40)))
        self.assertEqual(self.store.get_job(ids[0])["tier"], "excluded")
        self.assertEqual(self.store.get_job(ids[44])["tier"], "other")
        self.assertEqual(engine.unusual_status(self.store), {"pending": 5, "fetched_last_sweep": 40})
        self.assertEqual(notify.alerts_since(0), [])

    def test_budget_setting_is_clamped(self):
        for raw, want in ((5000, 2000), (500, 500), (-3, 0), ("x", engine.UNUSUAL_DESC_BUDGET), (7, 7)):
            self.store.set_setting("unusual_desc_budget", raw)
            self.assertEqual(engine._unusual_budget(self.store), want)
        self.store.set_setting("unusual_desc_budget", 0)
        self.stored(1, "Code Wrangler", ago(days=1))
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(self.src.desc_calls, [])

    def test_stored_unusual_title_is_promoted_and_alerted_once(self):
        jid = self.stored(1, "Code Wrangler", ago(days=1))
        sales = self.stored(2, "Technologist", ago(days=2))
        self.descs = {"Code Wrangler": ENG_DESC, "Technologist": SALES_DESC}
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(self.store.get_job(jid)["tier"], "stretch")
        self.assertEqual(self.store.get_job(sales)["tier"], "excluded")
        alerts = notify.alerts_since(0)
        self.assertEqual([(a["job_id"], a["loud"]) for a in alerts], [(jid, False)])
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(len(notify.alerts_since(0)), 1)
        self.assertEqual(len(self.src.desc_calls), 2)
        self.assertEqual(engine.unusual_status(self.store), {"pending": 0, "fetched_last_sweep": 0})

    def test_new_unusual_title_is_fetched_once_and_alerted_once(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_watch_cycle(self.store, Profile())
        self.descs = {"Code Wrangler": ENG_DESC}
        self.src.boards[("greenhouse", "acme")].append(mk_job(2, "Code Wrangler"))
        res = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual((res.new, res.stretch), (1, 1))
        engine.run_market_sweep(self.store, Profile())
        # job 1: read on its board's first scan
        self.assertEqual(self.src.desc_calls, ["greenhouse:acme:1", "greenhouse:acme:2"])
        self.assertEqual(len(notify.alerts_since(0)), 1)

    def test_first_scan_fetches_unusual_titles_but_never_excluded_ones(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.descs = {"Technologist": ENG_DESC}
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Technologist"), mk_job(2, "Account Executive"),
                                                    mk_job(3, "Data Wizard")]
        res = engine.run_watch_cycle(self.store, Profile())
        self.assertEqual(res.baselined, 1)
        self.assertEqual(sorted(self.src.desc_calls), ["greenhouse:acme:1", "greenhouse:acme:3"])
        tiers = {r["title"]: r["tier"] for r in self.store.list_jobs(tiers=["strong", "stretch", "other", "excluded"])}
        self.assertEqual(tiers, {"Technologist": "stretch", "Account Executive": "excluded", "Data Wizard": "other"})
        self.assertEqual(notify.alerts_since(0), [])

    def test_an_empty_description_is_not_fetched_twice_in_one_sweep(self):
        self.src.market = [Company("Acme Corp", "greenhouse", "acme", tier="market")]
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Code Wrangler")]
        engine.run_market_sweep(self.store, Profile())
        self.assertEqual(self.src.desc_calls, ["greenhouse:acme:1"])
        self.assertEqual(engine.unusual_status(self.store), {"pending": 1, "fetched_last_sweep": 1})


class ResumeSuggestionTests(Base):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.tmp, "resume.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Test User\ntest@example.com | github.com/testuser\nBengaluru, India\n\nExperience\n"
                    "Software Engineer, Acme Corp\nJan 2022 - Present\n- Built services in Python.\n\n"
                    "Software Engineer, Globex\n2019 - 2021\n\nEducation\n"
                    "B.Tech in Computer Science, Example Institute of Technology, 2019\n"
                    "B.Sc in Mathematics, Sample University, 2019\n\nSkills\nPython (3 years), SQL (4 years)\n")
        self.apply.answers = {"rules": [], "resume_path": path, "city": "Pune", "email": "test@example.com"}

    def test_lists_only_unconfirmed_suggestions_for_empty_answers(self):
        got = engine.resume_suggestions(self.store)
        self.assertTrue(got["has_resume"])
        keys = [i["key"] for i in got["items"]]
        self.assertIn("university", keys)
        self.assertNotIn("city", keys)
        item = next(i for i in got["items"] if i["key"] == "university")
        self.assertEqual(set(item), {"key", "label", "value_preview", "confidence", "evidence", "needs_confirmation"})
        self.assertEqual((item["label"], item["value_preview"], item["needs_confirmation"]),
                         ("University", "Example Institute of Technology", True))
        self.assertTrue(all(len(i["value_preview"]) <= engine.PREVIEW_CHARS for i in got["items"]))

    def test_accept_saves_chosen_keys_only_and_never_overwrites(self):
        flash = engine.accept_resume_suggestions(self.store, ["university", "city", "nosuch"])
        self.assertEqual(self.apply.answers["university"], "Example Institute of Technology")
        self.assertEqual(self.apply.answers["city"], "Pune")
        self.assertNotIn("degree", self.apply.answers)
        self.assertIn("Saved 1 answer(s)", flash)
        self.assertIn("2 unknown suggestion(s) ignored", flash)
        blob = flash + repr(self.store.recent_events(20))
        for secret in ("Example Institute", "test@example.com", "Pune", "Acme Corp", "Python"):
            self.assertNotIn(secret, blob)
        self.assertNotIn("university", [i["key"] for i in engine.resume_suggestions(self.store)["items"]])
        self.assertIn("Nothing was saved", engine.accept_resume_suggestions(self.store, []))

    def test_location_parts_are_offered_with_their_labels(self):
        path = os.path.join(self.tmp, "place.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("Test User\nSeattle, WA 98101 | test@example.com\n\nExperience\nSoftware Engineer, Acme Corp\nJan 2022 - Present\n")
        self.apply.answers = {"rules": [], "resume_path": path, "region": "", "postal_code": ""}
        items = {i["key"]: i for i in engine.resume_suggestions(self.store)["items"]}
        self.assertEqual((items["region"]["label"], items["region"]["value_preview"]), ("State or region", "Washington"))
        self.assertEqual((items["postal_code"]["label"], items["postal_code"]["value_preview"]), ("Postal code", "98101"))
        self.assertEqual((items["city"]["label"], items["country"]["value_preview"]), ("City", "United States"))
        flash = engine.accept_resume_suggestions(self.store, ["region", "postal_code"])
        self.assertEqual((self.apply.answers["region"], self.apply.answers["postal_code"]), ("Washington", "98101"))
        self.assertIn("State or region, Postal code", flash)
        self.assertEqual(self.apply.answers.get("city"), None)

    def test_no_resume_and_failures_never_raise(self):
        self.apply.answers = {"rules": []}
        self.assertEqual(engine.resume_suggestions(self.store), {"has_resume": False, "items": []})
        self.apply.load_answers = mock.Mock(side_effect=RuntimeError("disk"))
        self.assertEqual(engine.resume_suggestions(self.store), {"has_resume": False, "items": []})
        self.assertIn("Could not save", engine.accept_resume_suggestions(self.store, ["yoe"]))

    def test_labels_and_previews(self):
        self.assertEqual(engine._suggestion_label("rule:python"), "Years of experience with python")
        self.assertEqual(engine._preview([{"match": "x", "answer": "3", "kind": "text"}]), "3")
        self.assertEqual(len(engine._preview("x" * 200)), engine.PREVIEW_CHARS)
