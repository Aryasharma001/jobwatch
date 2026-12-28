"""db.Store tests: temp JOBWATCH_HOME, no network."""
from __future__ import annotations

import csv
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from jobwatch import db as dbmod
from jobwatch import paths
from jobwatch.db import Store
from jobwatch.matching import score
from jobwatch.models import APP_STATUSES, JOB_STATES, TIERS, Company, Fit, Job, Profile


def mk(i, title="Software Engineer I", company="Acme Corp", source="greenhouse", token="acme", location="Bengaluru, India", **kw):
    return Job(source=source, company=company, token=token, id=str(i), title=title, location=location,
               url=f"https://example.com/{token}/{i}", apply_url=f"https://example.com/{token}/{i}/apply", **kw)


def fit(tier="strong", sc=80, **kw):
    return Fit(tier=tier, score=sc, **kw)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def add(self, jobs, fits=None):
        fits = fits or [fit() for _ in jobs]
        return self.s.upsert_jobs(jobs, fits)


class TestSchema(StoreCase):
    def test_default_path_is_under_jobwatch_home(self):
        self.assertEqual(self.s.path, paths.db_path())
        self.assertTrue(Path(self._tmp.name, "jobwatch.db").exists())

    def test_wal_mode(self):
        mode = self.s._conn.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_migrations_are_idempotent_and_keep_data(self):
        ids = self.add([mk(1)])
        self.s.set_setting("k", {"a": 1})
        self.s.close()
        for _ in range(3):
            s2 = Store()
            self.assertEqual(s2.get_job(ids[0])["title"], "Software Engineer I")
            self.assertEqual(s2.get_setting("k"), {"a": 1})
            self.assertEqual(s2._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            s2.close()
        self.s = Store()

    def test_missing_column_is_added(self):
        extra = [("jobs", "extra_col", "TEXT DEFAULT 'x'")]
        self.s.close()
        with mock.patch.object(dbmod, "_ADDED_COLUMNS", extra):
            s2 = Store()
            cols = {r["name"] for r in s2._conn.execute("PRAGMA table_info(jobs)")}
            s2.close()
            s3 = Store()  # second run must not fail on the now-existing column
            s3.close()
        self.assertIn("extra_col", cols)
        self.s = Store()

    def test_explicit_path(self):
        p = Path(self._tmp.name) / "sub" / "x.db"
        s = Store(p)
        self.assertTrue(p.exists())
        s.close()

    def test_indexes_exist_for_listing(self):
        names = {r["name"] for r in self.s._conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        for n in ("ix_jobs_newest", "ix_jobs_score", "ix_jobs_state", "ix_jobs_company", "ix_jobs_source_token"):
            self.assertIn(n, names)


class TestCompanies(StoreCase):
    def test_add_list_remove(self):
        a = self.s.add_company(Company("Acme", "greenhouse", "acme"))
        b = self.s.add_company(Company("Globex", "lever", "globex", tier="market"))
        self.assertNotEqual(a, b)
        self.assertEqual([c.name for c in self.s.list_companies()], ["Acme", "Globex"])
        self.assertEqual([c.name for c in self.s.list_companies(tier="market")], ["Globex"])
        self.assertEqual([c.name for c in self.s.list_companies(tier="watch")], ["Acme"])
        self.s.remove_company("lever", "globex")
        self.assertEqual([c.name for c in self.s.list_companies()], ["Acme"])

    def test_duplicate_add_returns_same_id_and_keeps_enabled_flag(self):
        a = self.s.add_company(Company("Acme", "greenhouse", "acme"))
        self.s.set_company_enabled("greenhouse", "acme", False)
        again = self.s.add_company(Company("Acme Corp", "greenhouse", "ACME", enabled=True))
        self.assertEqual(a, again)
        self.assertEqual(self.s.list_companies(), [])
        self.assertEqual(len(self.s.list_companies(enabled_only=False)), 1)
        self.assertFalse(self.s.list_companies(enabled_only=False)[0].enabled)

    def test_enable_disable(self):
        self.s.add_company(Company("Acme", "greenhouse", "acme"))
        self.s.set_company_enabled("greenhouse", "acme", False)
        self.assertEqual(self.s.list_companies(), [])
        self.s.set_company_enabled("greenhouse", "acme", True)
        self.assertEqual(len(self.s.list_companies()), 1)

    def test_returns_company_dataclasses(self):
        self.s.add_company(Company("Acme", "ashby", "Acme", False, "market"))
        c = self.s.list_companies(enabled_only=False)[0]
        self.assertEqual(c, Company("Acme", "ashby", "Acme", False, "market"))


class TestUpsert(StoreCase):
    def test_returns_ids_of_new_rows_only(self):
        ids = self.add([mk(1), mk(2)])
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2)
        again = self.add([mk(1), mk(2), mk(3)])
        self.assertEqual(len(again), 1)
        self.assertEqual(self.s.get_job(again[0])["job_id"], "3")

    def test_duplicate_within_one_batch(self):
        ids = self.add([mk(1), mk(1)])
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.s.count_jobs(tiers=list(TIERS)), 1)

    def test_length_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            self.s.upsert_jobs([mk(1)], [])

    def test_bad_tier_rejected_and_rolls_back(self):
        with self.assertRaises(ValueError):
            self.s.upsert_jobs([mk(1), mk(2)], [fit(), Fit(tier="bogus", score=1)])
        self.assertEqual(self.s.count_jobs(tiers=list(TIERS)), 0)

    def test_fields_roundtrip(self):
        j = mk(7, title="Backend Engineer", location="Remote - India", salary="10-20 LPA", posted="2026-12-10",
               description="plain text", remote=True)
        f = Fit(tier="strong", score=91, level="mid", families=["backend"], required_yoe=3, reasons=["role: backend", "level mid fits"],
                needs_description=False)
        (i,) = self.s.upsert_jobs([j], [f])
        r = self.s.get_job(i)
        for k, v in dict(id=i, key=j.key, source="greenhouse", company="Acme Corp", token="acme", job_id="7", title="Backend Engineer",
                         location="Remote - India", url=j.url, apply_url=j.apply_url, posted="2026-12-10", remote=True,
                         salary="10-20 LPA", description="plain text", tier="strong", score=91, level="mid",
                         families=["backend"], required_yoe=3, reasons=["role: backend", "level mid fits"], state="new",
                         app_status="", app_note="", needs_description=False).items():
            self.assertEqual(r[k], v, k)
        self.assertTrue(r["first_seen"])

    def test_apply_url_defaults_to_url(self):
        j = Job("lever", "Acme", "acme", "1", "Software Engineer", url="https://x/1")
        (i,) = self.s.upsert_jobs([j], [fit()])
        self.assertEqual(self.s.get_job(i)["apply_url"], "https://x/1")

    def test_remote_is_derived_from_location_text(self):
        (i,) = self.add([mk(1, location="Remote - India")])
        (k,) = self.add([mk(2, location="Pune")])
        self.assertTrue(self.s.get_job(i)["remote"])
        self.assertFalse(self.s.get_job(k)["remote"])

    def test_existing_rows_keep_user_state_and_applications(self):
        (i,) = self.add([mk(1)], [fit("stretch", 50)])
        self.s.set_job_state(i, "saved")
        self.s.set_application(i, "FILLED", "filled by test", "shot.png")
        self.s.upsert_jobs([mk(1)], [fit("strong", 99, reasons=["changed"])])
        r = self.s.get_job(i)
        self.assertEqual(r["state"], "saved")
        self.assertEqual(r["app_status"], "FILLED")
        self.assertEqual(r["app_note"], "filled by test")
        self.assertEqual(len(self.s.list_applications()), 1)

    def test_not_rescored_unless_tier_goes_up(self):
        (i,) = self.add([mk(1)], [fit("stretch", 50, reasons=["orig"])])
        self.s.upsert_jobs([mk(1)], [fit("other", 20, reasons=["worse"])])
        r = self.s.get_job(i)
        self.assertEqual((r["tier"], r["score"], r["reasons"]), ("stretch", 50, ["orig"]))
        self.s.upsert_jobs([mk(1)], [fit("stretch", 77, reasons=["same tier"])])
        self.assertEqual(self.s.get_job(i)["score"], 50)
        self.s.upsert_jobs([mk(1)], [fit("strong", 85, level="mid", families=["backend"], reasons=["better"])])
        r = self.s.get_job(i)
        self.assertEqual((r["tier"], r["score"], r["reasons"], r["level"], r["families"]),
                         ("strong", 85, ["better"], "mid", ["backend"]))

    def test_existing_row_gets_missing_description_filled_but_not_overwritten(self):
        (i,) = self.add([mk(1)])
        self.s.upsert_jobs([mk(1, description="first")], [fit()])
        self.assertEqual(self.s.get_job(i)["description"], "first")
        self.s.upsert_jobs([mk(1, description="second")], [fit()])
        self.assertEqual(self.s.get_job(i)["description"], "first")

    def test_known_keys(self):
        self.add([mk(1), mk(2), mk(3, token="other", company="Globex"), mk(4, source="lever")])
        self.assertEqual(self.s.known_keys("greenhouse", "acme"), {"greenhouse:acme:1", "greenhouse:acme:2"})
        self.assertEqual(self.s.known_keys("greenhouse", "other"), {"greenhouse:other:3"})
        self.assertEqual(self.s.known_keys("lever", "acme"), {"lever:acme:4"})
        self.assertEqual(self.s.known_keys("ashby", "none"), set())

    def test_first_seen_is_not_overwritten(self):
        (i,) = self.add([mk(1)])
        first = self.s.get_job(i)["first_seen"]
        self.s._conn.execute("UPDATE jobs SET first_seen='2020-01-01T00:00:00' WHERE id=?", (i,))
        self.add([mk(1)])
        self.assertEqual(self.s.get_job(i)["first_seen"], "2020-01-01T00:00:00")
        self.assertTrue(first)

    def test_unicode_and_long_text(self):
        (i,) = self.add([mk(1, title="Ingénieur logiciel – नमस्ते \U0001F680", description="x" * 200000)])
        r = self.s.get_job(i)
        self.assertIn("\U0001F680", r["title"])
        self.assertEqual(len(r["description"]), 200000)

    def test_get_missing_job(self):
        self.assertIsNone(self.s.get_job(12345))


class TestListJobs(StoreCase):
    def setUp(self):
        super().setUp()
        self.today = datetime.now().strftime("%Y-%m-%d")
        d = lambda n: (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        rows = [
            (mk(1, "Backend Engineer I", "Acme Corp", location="Bengaluru, India", posted=d(1)),
             Fit("strong", 90, "entry", ["backend"], 1, ["a"])),
            (mk(2, "Senior Backend Engineer", "Acme Corp", location="Pune", posted=d(10)),
             Fit("other", 20, "senior", ["backend"], 6, ["b"])),
            (mk(3, "Frontend Engineer II", "Globex", "lever", "globex", "Remote - India", posted=d(3), remote=True),
             Fit("other", 30, "mid", ["frontend"], None, ["c"])),
            (mk(4, "Software Engineer", "Globex", "lever", "globex", "London, UK", posted=d(2)),
             Fit("stretch", 55, None, ["generic"], None, ["d"])),
            (mk(5, "Full Stack Engineer II", "Example Labs", "ashby", "initech", "Gurugram", posted=d(5)),
             Fit("stretch", 60, "mid", ["fullstack"], 3, ["e"])),
            (mk(6, "Sales Engineer", "Example Labs", "ashby", "initech", "Pune", posted=d(0)), Fit("excluded", 0, None, [], None, ["f"])),
            (mk(7, "ML Platform Engineer", "Hooli_Co", "lever", "hooli", "Hyderabad", posted=""),
             Fit("strong", 80, "senior", ["ml", "backend"], 5, ["g"])),
        ]
        self.ids = self.add([r[0] for r in rows], [r[1] for r in rows])
        self.by = {r[0].id: i for r, i in zip(rows, self.ids)}

    def titles(self, **kw):
        return [r["title"] for r in self.s.list_jobs(**kw)]

    def jids(self, **kw):
        return [r["job_id"] for r in self.s.list_jobs(**kw)]

    def test_default_hides_excluded(self):
        self.assertNotIn("Sales Engineer", self.titles())
        self.assertEqual(self.s.count_jobs(), 6)
        self.assertEqual(self.s.count_jobs(tiers=list(TIERS)), 7)
        self.assertEqual(self.jids(tiers=["excluded"]), ["6"])

    def test_tier_filter(self):
        self.assertEqual(sorted(self.jids(tiers=["strong"])), ["1", "7"])
        self.assertEqual(sorted(self.jids(tiers="stretch")), ["4", "5"])
        self.assertEqual(sorted(self.jids(tiers=["strong", "stretch"])), ["1", "4", "5", "7"])

    def test_sort_by_score(self):
        self.assertEqual(self.jids(sort="score"), ["1", "7", "5", "4", "3", "2"])

    def _sd(self, jid):
        return self.s._conn.execute("SELECT sort_date FROM jobs WHERE job_id=?", (jid,)).fetchone()[0]

    def test_newest_orders_by_posted_date_then_discovery(self):
        got = [self._sd(j) for j in self.jids(sort="newest")]
        self.assertEqual(got, sorted(got, reverse=True))
        self.assertEqual(self.jids(sort="newest")[0], "7")  # undated job is dated by first_seen = today

    def test_unknown_sort_falls_back_to_newest(self):
        self.assertEqual(self.jids(sort="bogus"), self.jids(sort="newest"))

    def test_pagination(self):
        allj = self.jids(sort="score")
        self.assertEqual(self.jids(sort="score", limit=2), allj[:2])
        self.assertEqual(self.jids(sort="score", limit=2, offset=2), allj[2:4])
        self.assertEqual(self.jids(sort="score", limit=2, offset=5), allj[5:])
        self.assertEqual(self.jids(limit=0), [])
        self.assertEqual(self.jids(offset=100), [])
        self.assertEqual(self.s.count_jobs(limit=1, offset=3, sort="score"), 6)  # paging args ignored by count

    def test_text_search(self):
        self.assertEqual(sorted(self.jids(q="backend")), ["1", "2"])
        self.assertEqual(self.jids(q="BACKEND senior"), ["2"])     # case-insensitive, all words must match
        self.assertEqual(sorted(self.jids(q="globex")), ["3", "4"])  # company
        self.assertEqual(self.jids(q="london"), ["4"])             # location
        self.assertEqual(self.jids(q="%"), [])                     # wildcards are literal
        self.assertEqual(self.jids(q="hooli_co"), ["7"])
        self.assertEqual(self.jids(q="hooli%co"), [])
        self.assertEqual(self.jids(q="'; DROP TABLE jobs; --"), [])
        self.assertEqual(self.s.count_jobs(), 6)

    def test_company_source_level_family(self):
        self.assertEqual(sorted(self.jids(company="acme corp")), ["1", "2"])
        self.assertEqual(sorted(self.jids(source="lever")), ["3", "4", "7"])
        self.assertEqual(sorted(self.jids(level="senior")), ["2", "7"])
        self.assertEqual(sorted(self.jids(level=["entry", "mid"])), ["1", "3", "5"])
        self.assertEqual(sorted(self.jids(family="backend")), ["1", "2", "7"])
        self.assertEqual(self.jids(family="ml"), ["7"])
        self.assertEqual(self.jids(family="back"), [])  # exact family token, not a substring

    def test_location_filter_understands_synonyms_and_india(self):
        self.assertEqual(self.jids(location="Bangalore"), ["1"])
        self.assertEqual(self.jids(location="bengaluru"), ["1"])
        self.assertEqual(self.jids(location="Gurgaon"), ["5"])
        self.assertEqual(sorted(self.jids(location="India")), ["1", "2", "3", "5", "7"])
        self.assertEqual(self.jids(location="london"), ["4"])

    def test_remote_filter(self):
        self.assertEqual(self.jids(remote=True), ["3"])
        self.assertEqual(len(self.jids(remote=False)), 5)

    def test_state_filter(self):
        self.s.set_job_state(self.by["1"], "saved")
        self.s.set_job_state(self.by["2"], "dismissed")
        self.assertEqual(self.jids(states=["saved"]), ["1"])
        self.assertEqual(self.jids(states="dismissed"), ["2"])
        self.assertEqual(sorted(self.jids(states=["new", "seen"])), ["3", "4", "5", "7"])
        self.assertEqual(self.s.count_jobs(states=["saved", "dismissed"]), 2)

    def test_since_filter(self):
        cut = (datetime.now() - timedelta(days=4)).strftime("%Y-%m-%d")
        self.assertEqual(sorted(self.jids(since=cut)), ["1", "3", "4", "7"])  # undated job counts by first_seen (today)
        self.assertEqual(sorted(self.jids(since=cut + "T00:00:00")), ["1", "3", "4", "7"])
        self.assertEqual(sorted(self.jids(since=self.today, tiers=list(TIERS))), ["6", "7"])

    def test_since_is_a_time_window_not_a_calendar_day(self):
        now = datetime.now(timezone.utc)
        stamp = lambda h: (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        a, b = self.add([mk(20, posted=stamp(2)), mk(21, posted=stamp(30))])
        day = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")      # what the web 'last 24 hours' sends
        got = [r["id"] for r in self.s.list_jobs(since=day, limit=100)]
        self.assertIn(a, got)
        self.assertNotIn(b, got)

    def test_combined_filters_and_count_agree(self):
        kw = dict(tiers=["strong", "stretch", "other"], location="India", q="engineer", sort="score")
        self.assertEqual(self.s.count_jobs(**kw), len(self.s.list_jobs(limit=1000, **kw)))
        self.assertEqual(self.s.count_jobs(company="Globex", location="india"), 1)

    def test_rows_have_contract_fields(self):
        r = self.s.list_jobs(limit=1, sort="score")[0]
        for k in ("id", "key", "source", "company", "token", "job_id", "title", "location", "url", "apply_url", "posted", "remote",
                  "salary", "description", "tier", "score", "level", "families", "required_yoe", "reasons", "state", "first_seen",
                  "app_status", "app_note"):
            self.assertIn(k, r)
        self.assertIsInstance(r["families"], list)
        self.assertIsInstance(r["reasons"], list)
        self.assertIsInstance(r["remote"], bool)

    def test_list_rows_show_application_status(self):
        self.s.set_application(self.by["1"], "NEEDS_HUMAN", "needs answers")
        r = [x for x in self.s.list_jobs() if x["job_id"] == "1"][0]
        self.assertEqual((r["app_status"], r["app_note"]), ("NEEDS_HUMAN", "needs answers"))


class TestStateAndDescription(StoreCase):
    def test_set_job_state(self):
        (i,) = self.add([mk(1)])
        for st in JOB_STATES:
            self.s.set_job_state(i, st)
            self.assertEqual(self.s.get_job(i)["state"], st)
        with self.assertRaises(ValueError):
            self.s.set_job_state(i, "bogus")

    def test_update_description_and_rescore(self):
        (i,) = self.add([mk(1, "Software Engineer")], [Fit("stretch", 50, None, ["generic"], None, ["level not stated"], True)])
        self.s.update_description(i, "We want 1+ years of experience", Fit("strong", 88, None, ["generic"], 1, ["asks 1+ yrs"], False))
        r = self.s.get_job(i)
        self.assertEqual((r["description"], r["tier"], r["score"], r["required_yoe"], r["needs_description"]),
                         ("We want 1+ years of experience", "strong", 88, 1, False))

    def test_update_description_without_fit_keeps_fit_clears_flag(self):
        (i,) = self.add([mk(1)], [Fit("stretch", 50, needs_description=True)])
        self.s.update_description(i, "text")
        r = self.s.get_job(i)
        self.assertEqual((r["tier"], r["score"], r["needs_description"], r["description"]), ("stretch", 50, False, "text"))

    def test_rescore_all(self):
        j1, j2 = mk(1, "Software Engineer I"), mk(2, "Staff Engineer")
        ids = self.add([j1, j2], [score(j1, Profile(yoe=2)), score(j2, Profile(yoe=2))])
        self.s.set_job_state(ids[0], "saved")
        self.assertEqual(self.s.get_job(ids[1])["tier"], "other")
        n = self.s.rescore_all(lambda j: score(j, Profile(yoe=12, families=["generic"])))
        self.assertEqual(n, 2)
        self.assertEqual(self.s.get_job(ids[1])["tier"], "strong")
        self.assertEqual(self.s.get_job(ids[0])["state"], "saved")


class TestApplications(StoreCase):
    def test_history_and_latest_status(self):
        (i,) = self.add([mk(1, title="Backend Engineer", location="Pune")])
        self.s.set_application(i, "QUEUED")
        self.s.set_application(i, "NEEDS_HUMAN", "missing: notice period")
        self.s.set_application(i, "FILLED", "ok", "/tmp/s.png")
        self.assertEqual(self.s._conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 3)
        r = self.s.get_job(i)
        self.assertEqual((r["app_status"], r["app_note"], r["app_screenshot"]), ("FILLED", "ok", "/tmp/s.png"))
        apps = self.s.list_applications()
        self.assertEqual(len(apps), 1)  # latest per job
        self.assertEqual((apps[0]["status"], apps[0]["company"], apps[0]["title"]), ("FILLED", "Acme Corp", "Backend Engineer"))
        self.assertEqual(self.s.list_applications(status="FILLED")[0]["job_id"], i)
        self.assertEqual(self.s.list_applications(status="NEEDS_HUMAN"), [])

    def test_invalid_status_and_unknown_job(self):
        (i,) = self.add([mk(1)])
        with self.assertRaises(ValueError):
            self.s.set_application(i, "WHATEVER")
        with self.assertRaises(ValueError):
            self.s.set_application(99999, "FILLED")
        self.assertEqual(self.s._conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 0)

    def test_all_contract_statuses_accepted(self):
        (i,) = self.add([mk(1)])
        for st in APP_STATUSES:
            self.s.set_application(i, st)
        self.assertEqual(self.s.get_job(i)["app_status"], APP_STATUSES[-1])

    def test_applications_today(self):
        ids = self.add([mk(1), mk(2), mk(3), mk(4)])
        self.assertEqual(self.s.applications_today(), 0)
        self.s.set_application(ids[0], "FILLED")
        self.s.set_application(ids[0], "SUBMITTED")   # same job counted once
        self.s.set_application(ids[1], "SUBMITTED")
        self.s.set_application(ids[2], "NEEDS_HUMAN")
        self.s.set_application(ids[3], "ERROR")
        self.assertEqual(self.s.applications_today(), 2)
        yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE applications SET time=?", (yesterday,))
        self.assertEqual(self.s.applications_today(), 0)

    def test_export_tracker_csv(self):
        ids = self.add([mk(1, "Backend Engineer", location="Pune"), mk(2, "SDE 1, \"Payments\", India")],
                       [fit("strong", 90), fit("stretch", 55)])
        self.s.set_application(ids[0], "FILLED", "note, with comma")
        self.s.set_application(ids[1], "ERROR", "line1\nline2")
        out = Path(self._tmp.name) / "export" / "t.csv"
        got = self.s.export_tracker_csv(out)
        self.assertEqual(got, out)
        with open(out, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["time", "company", "title", "location", "url", "fit", "status", "note", "last_event", "outcome",
                                   "outcome_date"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1:], ["Acme Corp", "Backend Engineer", "Pune", "https://example.com/acme/1/apply", "strong", "FILLED",
                                       "note, with comma", "note, with comma", "", ""])
        self.assertEqual(rows[2][2], 'SDE 1, "Payments", India')
        self.assertEqual(rows[2][7], "line1\nline2")
        self.assertEqual((rows[1][8], rows[2][8]), ("note, with comma", "line1 line2"))

    def test_set_application_refreshes_default_csv(self):
        (i,) = self.add([mk(1)])
        self.s.set_application(i, "SUBMITTED", "done")
        p = Path(self._tmp.name) / "applications.csv"
        self.assertEqual(p, paths.tracker_csv_path())
        self.assertTrue(p.exists())
        self.assertIn("SUBMITTED", p.read_text(encoding="utf-8-sig"))

    def test_parallel_status_writes_leave_one_whole_csv_and_no_temp_files(self):
        ids = self.add([mk(i) for i in range(1, 9)])
        errors = []

        def work(job_id):
            try:
                for status in ("FILLED", "SUBMITTED"):
                    self.s.set_application(job_id, status, "ok")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=work, args=(i,)) for i in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.s.flush_tracker()
        p = paths.tracker_csv_path()
        with open(p, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 1 + 2 * len(ids))
        self.assertEqual(sorted(x.name for x in p.parent.glob("applications.csv*")), ["applications.csv"])

    def test_two_exports_never_write_at_the_same_time(self):
        self.add([mk(1)])
        gate, state = threading.Event(), {"active": 0, "peak": 0, "first": True}
        lock, real_writer = threading.Lock(), csv.writer

        class Slow:
            def __init__(self, f):
                self.w = real_writer(f)

            def writerow(self, row):
                with lock:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                    hold, state["first"] = state["first"], False
                if hold:
                    gate.wait(5)
                self.w.writerow(row)
                with lock:
                    state["active"] -= 1

        with mock.patch.object(dbmod.csv, "writer", Slow):
            a = threading.Thread(target=self.s.export_tracker_csv)
            a.start()
            while state["peak"] < 1:
                time.sleep(0.01)
            b = threading.Thread(target=self.s.export_tracker_csv)
            b.start()
            time.sleep(0.3)
            gate.set()
            a.join()
            b.join()
        self.assertEqual(state["peak"], 1)
        self.assertEqual(sorted(x.name for x in paths.tracker_csv_path().parent.glob("applications.csv*")), ["applications.csv"])

    def test_export_with_no_applications_writes_header(self):
        p = self.s.export_tracker_csv()
        self.assertEqual(p.read_text(encoding="utf-8-sig").strip(),
                         "time,company,title,location,url,fit,status,note,last_event,outcome,outcome_date")


class TestSettingsEventsStats(StoreCase):
    def test_settings_json_roundtrip(self):
        self.assertIsNone(self.s.get_setting("nope"))
        self.assertEqual(self.s.get_setting("nope", 5), 5)
        for v in [1, 2.5, "text", True, None, [1, "a"], {"a": {"b": [1, 2]}}, "éन"]:
            self.s.set_setting("k", v)
            self.assertEqual(self.s.get_setting("k", "DEFAULT"), v)
        self.s.set_setting("k", "last")
        self.assertEqual(self.s.get_setting("k"), "last")
        with self.assertRaises(TypeError):
            self.s.set_setting("bad", object())
        self.assertEqual(self.s.get_setting("k"), "last")

    def test_events(self):
        for i in range(5):
            self.s.log_event("info" if i % 2 else "error", f"msg {i}")
        ev = self.s.recent_events(3)
        self.assertEqual([e["message"] for e in ev], ["msg 4", "msg 3", "msg 2"])  # newest first
        self.assertEqual({"id", "time", "level", "message"}, set(ev[0]))
        self.assertEqual(ev[0]["level"], "error")
        self.assertEqual(len(self.s.recent_events()), 5)
        self.assertEqual(self.s.recent_events(0), [])

    def test_events_are_pruned(self):
        with mock.patch.object(dbmod, "_MAX_EVENTS", 100):
            for i in range(1100):
                self.s.log_event("info", str(i))
        n = self.s._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertLess(n, 700)
        self.assertEqual(self.s.recent_events(1)[0]["message"], "1099")

    def test_stats(self):
        st = self.s.stats()
        self.assertEqual(st["total"], 0)
        self.assertEqual(st["by_tier"], {t: 0 for t in TIERS})
        self.assertIsNone(st["last_cycle"])
        ids = self.add([mk(1), mk(2), mk(3), mk(4)], [fit("strong"), fit("stretch"), fit("other"), fit("excluded", 0)])
        old = (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds")
        self.s._conn.execute("UPDATE jobs SET first_seen=? WHERE id=?", (old, ids[2]))
        self.s.set_application(ids[0], "NEEDS_HUMAN")
        self.s.set_application(ids[1], "SUBMITTED")
        self.s.set_setting("last_cycle", {"at": "now", "new": 2})
        self.s.add_company(Company("Acme", "greenhouse", "acme"))
        st = self.s.stats()
        self.assertEqual(st["total"], 4)
        self.assertEqual(st["total_visible"], 3)
        self.assertEqual(st["by_tier"], {"strong": 1, "stretch": 1, "other": 1, "excluded": 1})
        self.assertEqual(st["new_today"], 3)
        self.assertEqual(st["new_today_by_tier"]["other"], 0)
        self.assertEqual(st["applications_by_status"], {"NEEDS_HUMAN": 1, "SUBMITTED": 1})
        self.assertNotIn("needs_you", st)                 # the one Needs you set is queuesets.queue_sets
        self.assertEqual(st["applications_today"], 1)
        self.assertEqual(st["companies"], 1)
        self.assertEqual(st["last_cycle"], {"at": "now", "new": 2})
        self.assertEqual(st["by_state"], {"new": 3})

    def test_jobs_found_per_day(self):
        self.assertEqual(self.s.jobs_found_per_day(5), [0, 0, 0, 0, 0])
        ids = self.add([mk(i) for i in range(1, 7)], [fit(), fit("stretch"), fit("other"), fit("excluded", 0), fit(), fit()])
        today = datetime.now().date()
        for jid, ago in ((ids[1], 2), (ids[4], 4), (ids[5], 30)):     # 30 days ago is outside the window
            when = datetime.combine(today - timedelta(days=ago), datetime.min.time()).replace(hour=23, minute=59)
            self.s._conn.execute("UPDATE jobs SET first_seen=? WHERE id=?", (when.isoformat(timespec="seconds"), jid))
        days = self.s.jobs_found_per_day(5)
        self.assertEqual(days, [1, 0, 1, 0, 2])                         # oldest first; today: strong + other, excluded not counted
        self.assertEqual(self.s.jobs_found_per_day(5, today=today - timedelta(days=2)), [0, 0, 1, 0, 1])
        self.assertEqual(self.s.jobs_found_per_day(0), [])
        self.assertEqual(len(self.s.jobs_found_per_day(14)), 14)

    def test_application_history_newest_first(self):
        a, b = self.add([mk(1), mk(2)])
        self.assertEqual(self.s.application_history(a), [])
        self.assertEqual(self.s.application_history(99999), [])
        self.s.set_application(a, "QUEUED", "queued")
        self.s.set_application(b, "SUBMITTED", "other job")
        self.s.set_application(a, "NEEDS_HUMAN", "missing: Notice period")
        self.s.set_application(a, "SUBMITTED", "done", screenshot="shot.png")
        rows = self.s.application_history(a)
        self.assertEqual([(r["status"], r["note"]) for r in rows],
                         [("SUBMITTED", "done"), ("NEEDS_HUMAN", "missing: Notice period"), ("QUEUED", "queued")])
        self.assertEqual(set(rows[0]), {"status", "note", "screenshot", "time"})
        self.assertEqual(rows[0]["screenshot"], "shot.png")
        self.assertTrue(rows[0]["time"])
        self.assertEqual([r["status"] for r in self.s.application_history(a, limit=1)], ["SUBMITTED"])


class TestConcurrency(StoreCase):
    def test_threads_share_the_store(self):
        errors, new_ids = [], []
        lock = threading.Lock()

        def writer(n):
            try:
                for k in range(30):
                    ids = self.s.upsert_jobs([mk(n * 1000 + k, token=f"t{n}"), mk(k, token="shared")], [fit(), fit()])
                    with lock:
                        new_ids.extend(ids)
                    self.s.log_event("info", f"w{n} {k}")
                    self.s.set_setting(f"w{n}", k)
            except BaseException as e:  # pragma: no cover
                errors.append(e)

        def reader():
            try:
                for _ in range(60):
                    self.s.list_jobs(limit=20, sort="score")
                    self.s.count_jobs()
                    self.s.stats()
            except BaseException as e:  # pragma: no cover
                errors.append(e)

        ts = [threading.Thread(target=writer, args=(n,)) for n in range(4)] + [threading.Thread(target=reader) for _ in range(3)]
        [t.start() for t in ts]
        [t.join(60) for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(len(new_ids), len(set(new_ids)), "no id may be reported as new twice")
        self.assertEqual(len(new_ids), 4 * 30 + 30)  # 120 per-thread rows + 30 shared rows, each inserted exactly once
        self.assertEqual(self.s.count_jobs(), 150)

    def test_second_store_instance_on_same_file(self):
        (i,) = self.add([mk(1)])
        s2 = Store()
        self.addCleanup(s2.close)
        s2.set_job_state(i, "saved")
        self.assertEqual(self.s.get_job(i)["state"], "saved")
        self.assertEqual(s2.upsert_jobs([mk(1)], [fit()]), [])


class TestScale(StoreCase):
    def test_listing_tens_of_thousands_is_fast(self):
        p = Profile()
        titles = ["Software Engineer", "Backend Engineer II", "Senior Software Engineer", "Frontend Engineer", "SDE 1", "Sales Engineer"]
        locs = ["Bengaluru", "Remote - Brazil", "Pune, India", "Remote", "London"]
        jobs = [mk(i, titles[i % 6], f"Co{i % 200}", token=f"co{i % 200}", location=locs[i % 5],
                   posted=f"2026-12-{1 + i % 11:02d}") for i in range(30000)]
        fits = [score(j, p) for j in jobs]
        t0 = time.time()
        self.assertEqual(len(self.s.upsert_jobs(jobs, fits)), 30000)
        t_ins = time.time() - t0
        t0 = time.time()
        for kw in (dict(), dict(sort="score"), dict(sort="score", tiers=["strong", "stretch"]), dict(q="backend pune"),
                   dict(company="co7", sort="score"), dict(location="bangalore"), dict(since="2026-12-09", sort="score")):
            self.s.list_jobs(limit=50, **kw)
            self.s.count_jobs(**kw)
        t_q = time.time() - t0
        self.assertLess(t_ins, 20)
        self.assertLess(t_q, 3.0, f"14 list/count queries over 30k rows took {t_q:.2f}s")
        t0 = time.time()
        self.assertEqual(self.s.upsert_jobs(jobs, fits), [])
        self.assertLess(time.time() - t0, 20)


_V1_JOBS = """CREATE TABLE jobs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, source TEXT NOT NULL, company TEXT NOT NULL DEFAULT '',
    token TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', apply_url TEXT NOT NULL DEFAULT '',
    posted TEXT NOT NULL DEFAULT '', sort_date TEXT NOT NULL DEFAULT '', remote INTEGER NOT NULL DEFAULT 0,
    salary TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'other', score INTEGER NOT NULL DEFAULT 0, level TEXT,
    families TEXT NOT NULL DEFAULT '[]', required_yoe INTEGER, reasons TEXT NOT NULL DEFAULT '[]',
    needs_description INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'new', first_seen TEXT NOT NULL DEFAULT '',
    last_seen TEXT NOT NULL DEFAULT '', app_status TEXT NOT NULL DEFAULT '', app_note TEXT NOT NULL DEFAULT '',
    description TEXT)"""


class TestDomainsColumn(StoreCase):
    def test_old_v1_database_is_migrated_and_keeps_data(self):
        import sqlite3
        path = Path(self._tmp.name) / "old" / "jobwatch.db"
        path.parent.mkdir()
        c = sqlite3.connect(str(path))
        c.execute(_V1_JOBS)
        c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("INSERT INTO jobs(key, source, company, token, job_id, title, tier, score, state) "
                  "VALUES('greenhouse:acme:1','greenhouse','Acme Corp','acme','1','Backend Engineer','strong',88,'saved')")
        c.execute("INSERT INTO settings VALUES('k', '{\"a\": 1}')")
        c.execute("PRAGMA user_version=1")
        c.commit()
        c.close()
        s = Store(path)
        try:
            row = s.list_jobs()[0]
            self.assertEqual((row["title"], row["state"], row["score"], row["domains"]), ("Backend Engineer", "saved", 88, []))
            self.assertEqual(s.get_setting("k"), {"a": 1})
            self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            self.assertEqual(s.count_jobs(domain="fintech"), 0)
            s.update_description(row["id"], "text", Fit("strong", 90, domains=["fintech"]))
            self.assertEqual(s.get_job(row["id"])["domains"], ["fintech"])
            self.assertEqual(s.upsert_jobs([mk(2)], [fit(domains=["health"])]), [2])
        finally:
            s.close()
        s = Store(path)          # second open: migration is idempotent
        self.assertEqual(s.count_jobs(domain="fintech"), 1)
        s.close()

    def test_domains_roundtrip_and_filter(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)], [fit(domains=["fintech", "ecommerce"]), fit(domains=["health"]), fit()])
        self.assertEqual(self.s.get_job(a)["domains"], ["fintech", "ecommerce"])
        self.assertEqual(self.s.get_job(c)["domains"], [])
        self.assertEqual([r["id"] for r in self.s.list_jobs(domain="fintech")], [a])
        self.assertEqual([r["id"] for r in self.s.list_jobs(domain="ecommerce")], [a])
        self.assertEqual(self.s.count_jobs(domain="health"), 1)
        self.assertEqual(self.s.count_jobs(domain=""), 3)
        self.assertEqual(self.s.count_jobs(domain=["health", "fintech"]), 2)
        self.assertEqual(self.s.count_jobs(domain="fin"), 0)        # whole keys only
        for r in self.s.list_jobs():
            self.assertIsInstance(r["domains"], list)

    def test_upgrade_rescore_and_rescore_all_write_domains(self):
        (i,) = self.add([mk(1)], [fit("stretch", 50)])
        self.s.upsert_jobs([mk(1)], [fit("strong", 80, domains=["media"])])
        self.assertEqual(self.s.get_job(i)["domains"], ["media"])
        n = self.s.rescore_all(lambda j: Fit("other", 20, domains=["gaming"]), chunk=1)
        self.assertEqual(n, 1)
        self.assertEqual(self.s.get_job(i)["domains"], ["gaming"])

    def test_rescore_all_in_chunks_covers_every_row(self):
        ids = self.add([mk(i) for i in range(1, 12)], [fit("other", 20) for _ in range(11)])
        seen = []
        n = self.s.rescore_all(lambda j: (seen.append(j.id), Fit("strong", 77))[1], chunk=4)
        self.assertEqual(n, 11)
        self.assertEqual(sorted(seen, key=int), [str(i) for i in range(1, 12)])
        self.assertTrue(all(self.s.get_job(i)["score"] == 77 for i in ids))

    def test_company_names_and_sample(self):
        self.add([mk(1, company="Acme Corp", description="x" * 50), mk(2, company="acme corp", token="a2"),
                  mk(3, company="Globex", token="g"), mk(4, company="", token="e")])
        names = self.s.company_names()
        self.assertEqual(set(names), {"Acme Corp", "acme corp", "Globex"})      # empty names are left out
        self.assertEqual(names[-1], "Globex")                                      # case-insensitive order
        sample = self.s.company_job_sample("ACME CORP")
        self.assertEqual(len(sample), 2)
        self.assertEqual(set(sample[0]), {"company", "title", "description", "location"})
        short = self.s.company_job_sample("Acme Corp", limit=5, max_chars=10)
        self.assertTrue(all(len(r["description"] or "") <= 10 for r in short))
        self.assertEqual(len(self.s.company_job_sample("Acme Corp", limit=1)), 1)
        self.assertEqual(self.s.company_job_sample("Nobody"), [])

    def test_engaged_domains(self):
        a, b, c, d = self.add([mk(1), mk(2), mk(3), mk(4)], [fit(domains=["fintech"]), fit(domains=["health", "media"]),
                                                             fit(domains=["gaming"]), fit(domains=["travel"])])
        self.assertEqual(self.s.engaged_domains(), [])
        self.s.set_job_state(a, "saved")
        self.s.set_job_state(b, "applied_manually")
        self.s.set_application(c, "SUBMITTED")
        self.s.set_application(d, "ERROR")           # failed attempts teach nothing
        self.assertEqual(sorted(map(tuple, self.s.engaged_domains())), [("fintech",), ("gaming",), ("health", "media")])

    def test_apply_candidates(self):
        a, b, c, d, e, f, g = self.add(
            [mk(1), mk(2), mk(3), mk(4), mk(5, source="lever", token="l"), mk(6), mk(7)],
            [fit("strong", 90), fit("strong", 95), fit("strong", 80), fit("stretch", 60), fit("strong", 99), fit("strong", 85),
             fit("strong", 70)])
        self.s.set_job_state(c, "dismissed")
        self.s.set_application(f, "QUEUED")
        self.s.set_job_state(g, "applied_manually")
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"])], [b, a])
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse", "lever"], limit=2)], [e, b])
        self.assertEqual(self.s.apply_candidates([]), [])



_V2_JOBS = """CREATE TABLE jobs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, source TEXT NOT NULL, company TEXT NOT NULL DEFAULT '',
    token TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', apply_url TEXT NOT NULL DEFAULT '',
    posted TEXT NOT NULL DEFAULT '', sort_date TEXT NOT NULL DEFAULT '', remote INTEGER NOT NULL DEFAULT 0,
    salary TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'other', score INTEGER NOT NULL DEFAULT 0, level TEXT,
    families TEXT NOT NULL DEFAULT '[]', required_yoe INTEGER, reasons TEXT NOT NULL DEFAULT '[]',
    needs_description INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'new', first_seen TEXT NOT NULL DEFAULT '',
    last_seen TEXT NOT NULL DEFAULT '', app_status TEXT NOT NULL DEFAULT '', app_note TEXT NOT NULL DEFAULT '',
    description TEXT, domains TEXT NOT NULL DEFAULT '[]')"""


class TestVerdictColumns(StoreCase):
    def test_old_v2_database_is_migrated_and_keeps_data(self):
        import sqlite3
        path = Path(self._tmp.name) / "v2" / "jobwatch.db"
        path.parent.mkdir()
        c = sqlite3.connect(str(path))
        c.execute(_V2_JOBS)
        c.execute("CREATE TABLE applications(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, status TEXT NOT NULL, "
                  "note TEXT NOT NULL DEFAULT '', screenshot TEXT NOT NULL DEFAULT '', time TEXT NOT NULL)")
        c.execute("INSERT INTO jobs(key, source, company, token, job_id, title, tier, score, state, domains) "
                  "VALUES('greenhouse:acme:1','greenhouse','Acme Corp','acme','1','Backend Engineer','strong',88,'saved',"
                  "'[\"fintech\"]')")
        c.execute("INSERT INTO applications(job_id, status, note, time) VALUES(1, 'FILLED', 'old row', '2026-12-01T10:00:00')")
        c.execute("PRAGMA user_version=2")
        c.commit()
        c.close()
        s = Store(path)
        try:
            self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            row = s.get_job(1)
            self.assertEqual((row["title"], row["state"], row["domains"], row["app_status"]),
                             ("Backend Engineer", "saved", ["fintech"], "FILLED"))
            self.assertEqual((row["apply_verdict"], row["apply_reason"]), ("", ""))
            self.assertEqual(s.count_jobs(verdict="alert"), 0)
            s.set_verdict(1, "alert", "apply yourself")
            self.assertEqual([r["id"] for r in s.list_jobs(verdict="alert")], [1])
        finally:
            s.close()
        s = Store(path)          # idempotent second open keeps the verdict
        try:
            self.assertEqual(s.get_job(1)["apply_verdict"], "alert")
        finally:
            s.close()

    def test_verdict_setters_filter_and_validation(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)])
        self.s.set_verdict(a, "auto")
        self.s.set_verdicts_by_key({"greenhouse:acme:2": ("alert", "needs an account"), "greenhouse:acme:3": ("bogus", "x")})
        self.assertEqual(self.s.get_job(b)["apply_reason"], "needs an account")
        self.assertEqual(self.s.get_job(c)["apply_verdict"], "")
        self.assertEqual(self.s.count_jobs(verdict=["auto", "alert"]), 2)
        self.assertEqual([r["id"] for r in self.s.list_jobs(verdict="auto")], [a])
        with self.assertRaises(ValueError):
            self.s.set_verdict(a, "maybe")
        self.assertEqual(self.s.job_id_for_key("greenhouse:acme:2"), b)
        self.assertIsNone(self.s.job_id_for_key("nope"))

    def test_alert_only_count_and_latest_status_counts(self):
        a, b, c, d = self.add([mk(1), mk(2), mk(3), mk(4)], [fit(), fit("stretch", 50), fit("other", 10), fit()])
        for i in (a, b, c, d):
            self.s.set_verdict(i, "alert")
        self.s.set_application(d, "QUEUED")
        self.assertEqual(self.s.count_alert_only(), 2)          # strong + stretch without an application row
        self.s.set_application(d, "UNCONFIRMED")
        self.s.set_application(a, "SUBMITTED")
        self.assertEqual(self.s.latest_status_counts(), {"UNCONFIRMED": 1, "SUBMITTED": 1})
        self.assertEqual(self.s.applications_today(), 2)         # unconfirmed submissions count towards the cap

    def test_recent_application_companies_and_identities(self):
        a, b, c = self.add([mk(1, company="Acme Corp"), mk(2, company="Globex", token="g"), mk(3, company="Example Labs", token="i")])
        self.s.set_application(a, "FILLED")
        self.s.set_application(b, "QUEUED")
        self.s.set_application(b, "ERROR")                       # latest row is a failure: no cooldown
        self.s.set_job_state(c, "applied_manually")
        since = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
        self.assertEqual(self.s.recent_application_companies(since), {"acme corp"})
        future = (datetime.now() + timedelta(days=1)).isoformat(timespec="seconds")
        self.assertEqual(self.s.recent_application_companies(future), set())
        self.assertEqual(sorted(r["company"] for r in self.s.applied_job_identities()), ["Acme Corp", "Example Labs", "Globex"])


class TestPostingTime(StoreCase):
    def row(self, i):
        return self.s._conn.execute("SELECT posted, posted_ts, posted_conf, sort_date FROM jobs WHERE id=?", (i,)).fetchone()

    def test_columns_are_filled_in_utc(self):
        a, b, c = self.add([mk(1, posted="2026-12-10T08:30:00-08:00"), mk(2, posted="2026-12-10"), mk(3, posted="")])
        self.assertEqual(tuple(self.row(a)), ("2026-12-10T08:30:00-08:00", "2026-12-10T16:30:00Z", "exact", "2026-12-10T16:30:00Z"))
        self.assertEqual(tuple(self.row(b))[1:], ("2026-12-10T00:00:00Z", "date_only", "2026-12-10T00:00:00Z"))
        r = self.row(c)
        self.assertEqual((r["posted_ts"], r["posted_conf"]), ("", "unknown"))
        first_seen = self.s.get_job(c)["first_seen"]
        self.assertEqual(r["sort_date"], datetime.fromisoformat(first_seen).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual((self.s.get_job(a)["posted_ts"], self.s.get_job(a)["posted_conf"]), ("2026-12-10T16:30:00Z", "exact"))

    def test_same_day_jobs_order_by_time_of_day(self):
        late, early = self.add([mk(1, posted="2026-12-10T07:00:00Z"), mk(2, posted="2026-12-10T21:00:00Z")])
        self.assertEqual([r["id"] for r in self.s.list_jobs(sort="newest")], [early, late])

    def test_offset_times_compare_in_utc(self):
        a, b = self.add([mk(1, posted="2026-12-10T23:00:00-08:00"), mk(2, posted="2026-12-11T05:00:00+05:30")])
        self.assertEqual([r["id"] for r in self.s.list_jobs(sort="newest")], [a, b])   # 07:00Z on the 11th beats 23:30Z on the 10th

    def test_unknown_date_falls_back_to_first_seen(self):
        old_dated, undated = self.add([mk(1, posted="2026-11-01T10:00:00Z"), mk(2, posted="not a date")])
        new_dated = self.add([mk(3, posted=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))])[0]
        self.assertEqual([r["id"] for r in self.s.list_jobs(sort="newest")][-1], old_dated)
        self.assertEqual(set(r["id"] for r in self.s.list_jobs(sort="newest")[:2]), {undated, new_dated})

    def test_future_and_epoch_zero_dates_count_as_unknown(self):
        a, b = self.add([mk(1, posted="2099-01-01T00:00:00Z"), mk(2, posted="0")])
        self.assertEqual((self.row(a)["posted_conf"], self.row(b)["posted_conf"]), ("unknown", "unknown"))
        self.assertFalse(self.row(a)["sort_date"].startswith("2099"))

    def test_later_real_date_upgrades_an_unknown_one_only(self):
        (i,) = self.add([mk(1, posted="")])
        self.assertEqual(self.add([mk(1, posted="2026-12-09T10:00:00Z")]), [])
        self.assertEqual(tuple(self.row(i)), ("2026-12-09T10:00:00Z", "2026-12-09T10:00:00Z", "exact", "2026-12-09T10:00:00Z"))
        self.add([mk(1, posted="2026-12-12T10:00:00Z")])                  # a known date is never overwritten
        self.assertEqual(self.row(i)["posted_ts"], "2026-12-09T10:00:00Z")
        self.add([mk(1, posted="")])
        self.assertEqual(self.row(i)["posted_conf"], "exact")

    def test_apply_candidates_best_fit_first(self):
        now = datetime.now(timezone.utc)
        five_days = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        an_hour = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        best_old, good_new = self.add([mk(1, posted=five_days), mk(2, posted=an_hour)], [fit("strong", 98), fit("strong", 87)])
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"])], [best_old, good_new])
        self.assertEqual(self.s.apply_candidates(["greenhouse"])[0]["posted_conf"], "exact")

    def test_apply_candidates_ties_on_score_go_to_the_newest_posting_then_the_higher_id(self):
        old, new_a, new_b = self.add(
            [mk(1, posted="2026-12-01T10:00:00Z"), mk(2, posted="2026-12-12T10:00:00Z"), mk(3, posted="2026-12-12T10:00:00Z")],
            [fit("strong", 90), fit("strong", 90), fit("strong", 90)])
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"])], [new_b, new_a, old])

    def test_apply_candidates_min_score_applies_to_fresh_jobs_and_to_retries(self):
        low, high, low_retry = self.add([mk(1), mk(2), mk(3)], [fit("strong", 72), fit("strong", 90), fit("strong", 72)])
        self.s.set_application(low_retry, "QUEUED")
        self.s.set_application(low_retry, "ERROR", "page crashed")
        later = "2999-01-01T00:00:00"
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"], min_score=80)], [high])
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"], retry_before=later, min_score=80)], [high])
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"], retry_before=later, min_score=0)],
                         [high, low_retry, low])

    def test_v3_database_without_posting_columns_is_backfilled(self):
        import sqlite3
        path = Path(self._tmp.name) / "v3" / "jobwatch.db"
        path.parent.mkdir()
        c = sqlite3.connect(str(path))
        c.execute(_V2_JOBS[:-1] + ", apply_verdict TEXT NOT NULL DEFAULT '', apply_reason TEXT NOT NULL DEFAULT '')")
        for n, (posted, seen) in enumerate([("2026-12-10T08:30:00+05:30", "2026-12-10T09:00:00"), ("", "2026-12-11T09:00:00"),
                                            ("Wed, 09 Dec 2026 10:00:00 +0000", "2026-12-09T12:00:00")], 1):
            c.execute("INSERT INTO jobs(key, source, token, job_id, title, tier, score, posted, sort_date, first_seen) "
                      "VALUES(?, 'greenhouse', 'acme', ?, 'Backend Engineer', 'strong', 80, ?, ?, ?)",
                      (f"greenhouse:acme:{n}", str(n), posted, seen[:10], seen))
        c.execute("PRAGMA user_version=3")
        c.commit()
        c.close()
        s = Store(path)
        try:
            self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            rows = {r["job_id"]: r for r in s._conn.execute("SELECT job_id, posted_ts, posted_conf, sort_date FROM jobs")}
            self.assertEqual((rows["1"]["posted_ts"], rows["1"]["posted_conf"]), ("2026-12-10T03:00:00Z", "exact"))
            self.assertEqual((rows["3"]["posted_ts"], rows["3"]["sort_date"]), ("2026-12-09T10:00:00Z", "2026-12-09T10:00:00Z"))
            seen_utc = datetime(2026, 12, 11, 9, 0).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.assertEqual((rows["2"]["posted_ts"], rows["2"]["posted_conf"], rows["2"]["sort_date"]), ("", "unknown", seen_utc))
            self.assertEqual(s.upsert_jobs([mk(2, posted="2026-12-11T01:00:00Z")], [fit()]), [])
            self.assertEqual(s.get_job(2)["posted_ts"], "2026-12-11T01:00:00Z")
        finally:
            s.close()
        Store(path).close()


class TestIdentityIndex(StoreCase):
    def test_index_maps_every_layer_with_one_query(self):
        from jobwatch import dedupe
        gh = Job("greenhouse", "Acme Corp", "acme", "1", "Sr. Backend Engineer", location="Bengaluru, India",
                 url="https://example.com/acme/1", apply_url="https://boards.greenhouse.io/acme/jobs/1")
        a, b = self.add([gh, mk(2, source="remoteok", token="remoteok", location="Remote")])
        sql = []
        self.s._conn.set_trace_callback(sql.append)
        try:
            idx = self.s.identity_index()
        finally:
            self.s._conn.set_trace_callback(None)
        self.assertEqual(len([q for q in sql if q.lstrip().upper().startswith("SELECT")]), 1)
        self.assertEqual(idx[("key", "greenhouse:acme:1")], a)
        self.assertEqual(idx[("ats", "greenhouse", "acme", "1")], a)
        self.assertEqual(idx[dedupe.canonical_url("https://example.com/acme/1")], a)
        self.assertEqual(idx[("acme", "senior backend engineer", dedupe.norm_location("Bengaluru, India"))], a)
        self.assertEqual(idx[("acme", "software engineer 1", "remote")], b)
        self.assertEqual(idx[("meta", b)], (dedupe.RANK_FEED, "unknown"))

    def test_index_window_uses_last_seen(self):
        a = self.add([mk(1)])[0]
        self.s._conn.execute("UPDATE jobs SET last_seen=? WHERE id=?", ((datetime.now() - timedelta(days=200)).isoformat(), a))
        self.assertEqual(self.s.identity_index(days=120), {})
        self.assertEqual(self.s.identity_index(days=365)[("key", "greenhouse:acme:1")], a)

    def test_index_feeds_dedupe(self):
        from jobwatch import dedupe
        self.add([mk(1, title="Backend Engineer")])
        dup = Job("remoteok", "Acme Corp.", "remoteok", "9", "Backend Engineer", location="Bengaluru, India")
        r = dedupe.dedupe_jobs([dup, mk(2, title="Frontend Engineer")], self.s.identity_index())
        self.assertEqual(([j.key for j in r.kept], [w for _, w, _ in r.dropped]), (["greenhouse:acme:2"], ["stored:identity"]))


class TestUpgradeJob(StoreCase):
    def row(self, i):
        return self.s._conn.execute("SELECT key, url, apply_url, posted, posted_ts, posted_conf, sort_date, description FROM jobs "
                                    "WHERE id=?", (i,)).fetchone()

    def test_better_source_replaces_urls_and_keeps_key(self):
        a = self.add([mk(1, source="remoteok", token="remoteok")])[0]
        ats_url = "https://job-boards.greenhouse.io/acme/jobs/1"
        self.assertTrue(self.s.upgrade_job(a, url=ats_url, apply_url=ats_url, source_rank=3))
        r = self.row(a)
        self.assertEqual((r["key"], r["url"], r["apply_url"]), ("remoteok:remoteok:1", ats_url, ats_url))
        self.assertFalse(self.s.upgrade_job(a, url="https://other.example.com/1", apply_url="https://other.example.com/1",
                                            source_rank=2))
        self.assertEqual(self.row(a)["url"], ats_url)

    def test_equal_or_worse_source_never_replaces_urls(self):
        a = self.add([mk(1)])[0]
        before = tuple(self.row(a))
        self.assertFalse(self.s.upgrade_job(a, url="https://x.example.com/1", apply_url="https://x.example.com/1", source_rank=3))
        self.assertFalse(self.s.upgrade_job(a, url="https://x.example.com/1", source_rank=1))
        self.assertFalse(self.s.upgrade_job(a, url="", apply_url="", description="", posted=""))
        self.assertEqual(tuple(self.row(a)), before)

    def test_posting_time_only_improves(self):
        a, b = self.add([mk(1, posted=""), mk(2, posted="2026-12-10T08:00:00Z")])
        self.assertTrue(self.s.upgrade_job(a, posted="2026-12-09", posted_conf="date_only"))
        self.assertEqual(tuple(self.row(a))[3:7], ("2026-12-09", "2026-12-09T00:00:00Z", "date_only", "2026-12-09T00:00:00Z"))
        self.assertTrue(self.s.upgrade_job(a, posted="2026-12-09T10:15:00Z", posted_conf="exact"))
        self.assertEqual(self.row(a)["posted_conf"], "exact")
        self.assertFalse(self.s.upgrade_job(a, posted="2026-12-01", posted_conf="date_only"))
        self.assertFalse(self.s.upgrade_job(b, posted="2026-12-01T00:00:00Z", posted_conf="exact"))
        self.assertFalse(self.s.upgrade_job(b, posted="3 days ago", posted_conf="inferred"))
        self.assertEqual(self.row(b)["posted_ts"], "2026-12-10T08:00:00Z")
        self.assertFalse(self.s.upgrade_job(a, posted="not a date"))

    def test_explicit_posted_ts(self):
        a = self.add([mk(1, posted="")])[0]
        self.assertTrue(self.s.upgrade_job(a, posted="2026-12-09T10:15:00+05:30", posted_ts="2026-12-09T04:45:00Z",
                                           posted_conf="exact"))
        self.assertEqual((self.row(a)["posted_ts"], self.row(a)["sort_date"]), ("2026-12-09T04:45:00Z", "2026-12-09T04:45:00Z"))

    def test_description_fills_and_grows_but_never_blanks(self):
        a = self.add([mk(1)])[0]
        self.assertTrue(self.s.upgrade_job(a, description="short text"))
        self.assertFalse(self.s.upgrade_job(a, description="tiny"))
        self.assertFalse(self.s.upgrade_job(a, description=""))
        self.assertTrue(self.s.upgrade_job(a, description="a much longer description text"))
        self.assertEqual(self.row(a)["description"], "a much longer description text")

    def test_blank_url_is_filled(self):
        a = self.add([Job("remoteok", "Acme Corp", "remoteok", "1", "Backend Engineer")])[0]
        self.assertTrue(self.s.upgrade_job(a, url="https://example.com/1", apply_url="https://example.com/1/apply"))
        self.assertEqual((self.row(a)["url"], self.row(a)["apply_url"]), ("https://example.com/1", "https://example.com/1/apply"))

    def test_unknown_job(self):
        self.assertFalse(self.s.upgrade_job(999, description="x"))


if __name__ == "__main__":
    unittest.main()


class TestQueueQueries(StoreCase):
    def test_latest_applications_has_one_row_per_job_with_the_job_state(self):
        a, b = self.add([mk(1), mk(2)], [fit("strong", 90), fit("strong", 75)])
        self.s.set_application(a, "QUEUED", "waiting to start")
        self.s.set_application(a, "NEEDS_HUMAN", "missing: x [captcha]")
        self.s.set_application(b, "FILLED")
        self.s.set_job_state(a, "dismissed")
        rows = {r["job_id"]: r for r in self.s.latest_applications()}
        self.assertEqual(set(rows), {a, b})
        self.assertEqual((rows[a]["status"], rows[a]["state"], rows[a]["id"], rows[a]["score"]), ("NEEDS_HUMAN", "dismissed", a, 90))
        self.assertEqual(rows[b]["status"], "FILLED")
        for key in ("note", "time", "company", "title", "tier", "posted_ts", "posted_conf", "first_seen", "apply_verdict", "url"):
            self.assertIn(key, rows[a])

    def test_reset_stale_queued_releases_only_old_queued_rows_nothing_works_on(self):
        old, live, fresh, done = self.add([mk(1), mk(2), mk(3), mk(4)])
        for j in (old, live, fresh):
            self.s.set_application(j, "QUEUED", "waiting to start")
        self.s.set_application(done, "QUEUED")
        self.s.set_application(done, "SUBMITTED")
        stale = (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds")
        with self.s._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE job_id IN (?, ?)", (stale, old, live))
        self.assertEqual(self.s.reset_stale_queued({live}, 15 * 60), [old])
        self.assertEqual(self.s.get_job(old)["app_status"], "ERROR")
        self.assertEqual(self.s.get_job(old)["app_note"], dbmod.STALE_QUEUED_NOTE)
        self.assertEqual([self.s.get_job(j)["app_status"] for j in (live, fresh, done)], ["QUEUED", "QUEUED", "SUBMITTED"])
        self.assertEqual(self.s.reset_stale_queued({live}, 15 * 60), [])                 # nothing left to release
        self.assertEqual(sorted(self.s.reset_stale_queued(set(), 0)), sorted([live, fresh]))

    def test_alert_jobs_are_strong_alert_verdict_untouched_and_best_first(self):
        a, b, c, d, e, f, g = self.add([mk(i) for i in range(1, 8)],
                                       [fit("strong", 95), fit("strong", 97), fit("strong", 80), fit("stretch", 99),
                                        fit("strong", 91), fit("strong", 92), fit("strong", 93)])
        for j in (a, b, c, d, e, f):
            self.s.set_verdict(j, "alert", "Workday: apply on the site")
        self.s.set_verdict(g, "auto", "")
        self.s.set_job_state(c, "dismissed")
        self.s.set_job_state(e, "saved")
        self.s.set_application(f, "SKIPPED", "apply yourself")
        self.assertEqual([r["id"] for r in self.s.alert_jobs()], [b, a, e])             # stretch, dismissed, with a row, auto: out
        self.assertEqual([r["id"] for r in self.s.alert_jobs(limit=2)], [b, a])
        self.s.set_job_state(b, "applied_manually")
        self.assertEqual([r["id"] for r in self.s.alert_jobs()], [a, e])
        self.assertEqual(self.s.latest_applications()[0]["status"], "SKIPPED")          # alert_jobs wrote nothing
        self.assertEqual(len(self.s.latest_applications()), 1)


class TestNotInterested(StoreCase):
    def counts(self):
        return self.s.latest_status_counts()

    def history(self, job_id):
        return [h["status"] for h in self.s.application_history(job_id)]

    def test_reject_appends_row_and_leaves_counts(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)])
        self.s.set_application(a, "NEEDS_HUMAN", "missing: Salary [question]")
        self.s.set_application(b, "QUEUED", "waiting to start")
        self.s.set_job_state(c, "saved")
        self.assertEqual(self.counts(), {"NEEDS_HUMAN": 1, "QUEUED": 1})
        self.assertTrue(self.s.reject_job(a, "wrong_role"))
        self.assertTrue(self.s.reject_job(c))
        job = self.s.get_job(a)
        self.assertEqual((job["state"], job["app_status"]), ("dismissed", "NOT_INTERESTED"))
        self.assertIn("wrong role", job["app_note"])
        self.assertEqual(self.history(a), ["NOT_INTERESTED", "NEEDS_HUMAN"])
        self.assertEqual(self.counts(), {"NOT_INTERESTED": 1, "QUEUED": 1})            # it left Needs you
        self.assertEqual((self.s.get_job(c)["state"], self.history(c)), ("dismissed", []))   # no row, none made up
        self.assertFalse(self.s.reject_job(a))                                          # again: nothing changes
        self.assertEqual(self.history(a), ["NOT_INTERESTED", "NEEDS_HUMAN"])
        self.assertFalse(self.s.reject_job(999))
        row = self.s._conn.execute("SELECT dismiss_reason, dismissed_from FROM jobs WHERE id=?", (a,)).fetchone()
        self.assertEqual((row[0], row[1]), ("wrong_role", "new"))
        self.assertEqual(self.s._conn.execute("SELECT dismissed_from FROM jobs WHERE id=?", (c,)).fetchone()[0], "saved")

    def test_unknown_reason_is_stored_as_none_and_final_rows_are_never_replaced(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)])
        for jid, status in ((a, "SUBMITTED"), (b, "UNCONFIRMED")):
            self.s.set_application(jid, status, "x")
            self.s.reject_job(jid, "<b>")
            self.assertEqual(self.history(jid), [status])
        self.s.reject_job(c, "<b>")
        self.assertEqual(self.s._conn.execute("SELECT dismiss_reason FROM jobs WHERE id=?", (c,)).fetchone()[0], "")
        self.assertEqual(self.counts(), {"SUBMITTED": 1, "UNCONFIRMED": 1})

    def test_restore_roundtrip(self):
        a, b, c = self.add([mk(1), mk(2), mk(3)])
        self.s.set_job_state(a, "saved")
        self.s.set_application(a, "NEEDS_HUMAN", "missing: Salary [question]")
        self.s.set_application(a, "ERROR", "could not read the form")
        self.s.reject_job(a, "other")
        self.assertTrue(self.s.restore_job(a))
        job = self.s.get_job(a)
        self.assertEqual((job["state"], job["app_status"], job["app_note"]), ("saved", "ERROR", "could not read the form"))
        self.assertEqual(self.history(a), ["ERROR", "NOT_INTERESTED", "ERROR", "NEEDS_HUMAN"])
        self.assertEqual(self.s._conn.execute("SELECT dismiss_reason, dismissed_from FROM jobs WHERE id=?", (a,)).fetchone()[:], ("", ""))
        self.assertFalse(self.s.restore_job(a))                                         # not dismissed any more
        self.s.reject_job(b)                                                            # never had a row
        self.assertTrue(self.s.restore_job(b))
        self.assertEqual((self.s.get_job(b)["state"], self.history(b)), ("new", []))
        self.s.set_job_state(c, "dismissed")                                            # dismissed the old way: no saved state
        self.assertTrue(self.s.restore_job(c))
        self.assertEqual(self.s.get_job(c)["state"], "seen")
        self.assertFalse(self.s.restore_job(999))

    def test_restore_after_a_real_submit_adds_nothing(self):
        a, = self.add([mk(1)])
        self.s.set_application(a, "QUEUED", "waiting to start")
        self.s.reject_job(a)
        self.s.set_application(a, "SUBMITTED", "auto-submitted")        # the worker had already clicked Submit
        self.assertEqual(self.history(a), ["SUBMITTED", "NOT_INTERESTED", "QUEUED"])
        self.s.restore_job(a)
        self.assertEqual(self.history(a), ["SUBMITTED", "NOT_INTERESTED", "QUEUED"])

    def test_set_application_ignored_when_dismissed(self):
        a, = self.add([mk(1)])
        self.s.set_application(a, "QUEUED", "waiting to start")
        self.s.reject_job(a)
        for late in ("QUEUED", "NEEDS_HUMAN", "FILLED", "ERROR", "NO_BROWSER", "SKIPPED"):
            self.s.set_application(a, late, "late write from a worker")
        self.assertEqual(self.history(a), ["NOT_INTERESTED", "QUEUED"])
        self.assertEqual(self.s.get_job(a)["app_status"], "NOT_INTERESTED")
        self.s.set_application(a, "UNCONFIRMED", "submitted, then stopped")                # a real outcome is still recorded
        self.assertEqual(self.history(a)[0], "UNCONFIRMED")
        with self.assertRaises(ValueError):
            self.s.set_application(a, "BOGUS")
        with self.assertRaises(ValueError):
            self.s.set_application(999, "QUEUED")

    def test_not_interested_is_an_application_status_and_an_event_in_the_csv(self):
        self.assertIn("NOT_INTERESTED", APP_STATUSES)
        a, = self.add([mk(1)])
        self.s.set_application(a, "NEEDS_HUMAN", "missing: Salary [question]")
        self.s.reject_job(a, "wrong_location")
        with open(self.s.export_tracker_csv(), encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual([r[6] for r in rows[1:]], ["NEEDS_HUMAN", "NOT_INTERESTED"])

    def test_cooldown_and_candidates_forget_a_rejected_job(self):
        a, b = self.add([mk(1), mk(2, company="Globex")])
        self.s.set_application(a, "QUEUED", "waiting to start")
        since = "2000-01-01T00:00:00"
        self.assertEqual(self.s.recent_application_companies(since), {"acme corp"})
        self.s.reject_job(a)
        self.assertEqual(self.s.recent_application_companies(since), set())
        self.assertEqual([r["id"] for r in self.s.apply_candidates(["greenhouse"])], [b])

    def test_a_dismissed_job_is_an_applied_identity(self):
        a, b = self.add([mk(1), mk(2, company="Globex")])
        self.assertEqual(self.s.applied_job_identities(), [])
        self.s.reject_job(a)
        self.assertEqual([r["id"] for r in self.s.applied_job_identities()], [a])

    def test_reject_company_is_one_call_and_only_takes_waiting_rows(self):
        a, b, c, d, e, f = self.add([mk(i, company=co) for i, co in
                                     enumerate(["Acme Corp", "ACME corp.", "Acme Corp", "Acme Corp", "Acme Corp", "Globex"], 1)])
        self.s.set_application(b, "NEEDS_HUMAN", "missing: Salary [question]")
        self.s.set_application(c, "QUEUED", "waiting to start")
        self.s.set_application(d, "SUBMITTED", "auto-submitted")
        self.s.set_application(e, "ERROR", "could not read the form")
        self.s.set_application(f, "NEEDS_HUMAN", "missing: Salary [question]")
        res = self.s.reject_company(a, "company")
        self.assertEqual((res["changed"], res["added"], res["company"]), (True, True, "Acme Corp"))
        self.assertEqual(sorted(res["others"]), [b, c])
        self.assertEqual(self.s.suppressed_companies(), ["acme corp"])
        self.assertEqual([self.s.get_job(i)["state"] for i in (a, b, c, d, e, f)],
                         ["dismissed", "dismissed", "dismissed", "new", "new", "new"])
        self.assertEqual(self.counts(), {"NOT_INTERESTED": 2, "SUBMITTED": 1, "ERROR": 1, "NEEDS_HUMAN": 1})
        again = self.s.reject_company(d, "")
        self.assertEqual((again["changed"], again["added"], again["others"]), (True, False, []))
        self.assertEqual(self.s.reject_company(999)["company"], "")

    def test_suppressed_list_is_normalised_deduplicated_and_removable(self):
        self.assertTrue(self.s.suppress_company("  Acme   Corp. "))
        self.assertFalse(self.s.suppress_company("ACME corp"))
        self.assertFalse(self.s.suppress_company("!!!"))
        self.assertEqual(self.s.suppressed_companies(), ["acme corp"])
        self.assertEqual(dbmod.norm_company("Acme, Corp (US)"), "acme corp us")
        self.assertFalse(self.s.unsuppress_company("Globex"))
        self.assertTrue(self.s.unsuppress_company("Acme Corp"))
        self.assertEqual(self.s.suppressed_companies(), [])

    def test_migration_v5_to_v6_backfills(self):
        import sqlite3
        path = Path(self._tmp.name) / "v5" / "jobwatch.db"
        s = Store(path)
        ids = [i for i in s.upsert_jobs([mk(n) for n in range(1, 8)], [fit() for _ in range(7)])]
        queued, needs, done, error, alive, bare, hand = ids
        s.set_application(queued, "QUEUED", "waiting to start")
        s.set_application(needs, "NEEDS_HUMAN", "missing: Salary [question]")
        s.set_application(done, "SUBMITTED", "auto-submitted")
        s.set_application(error, "ERROR", "could not read the form")
        s.set_application(alive, "QUEUED", "waiting to start")
        s.set_application(hand, "NEEDS_HUMAN", "missing: Salary [question]")
        s.close()
        c = sqlite3.connect(str(path))
        c.execute("ALTER TABLE jobs DROP COLUMN dismiss_reason")
        c.execute("ALTER TABLE jobs DROP COLUMN dismissed_from")
        c.execute("UPDATE jobs SET state='dismissed' WHERE id IN (?,?,?,?,?)", (queued, needs, done, error, bare))
        c.execute("UPDATE jobs SET state='applied_manually' WHERE id=?", (hand,))
        c.execute("PRAGMA user_version=5")
        c.commit()
        c.close()
        for _ in range(3):                                                              # idempotent
            s = Store(path)
            try:
                self.assertEqual(s._conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
                cols = {r["name"] for r in s._conn.execute("PRAGMA table_info(jobs)")}
                self.assertTrue({"dismiss_reason", "dismissed_from"} <= cols)
                hist = {i: [h["status"] for h in s.application_history(i)] for i in ids}
                self.assertEqual(hist[queued], ["NOT_INTERESTED", "QUEUED"])
                self.assertEqual(hist[needs], ["NOT_INTERESTED", "NEEDS_HUMAN"])
                self.assertEqual(hist[done], ["SUBMITTED"])                              # final: left alone
                self.assertEqual(hist[error], ["ERROR"])
                self.assertEqual(hist[alive], ["QUEUED"])                                # not dismissed
                self.assertEqual(hist[bare], [])
                self.assertEqual(hist[hand], ["NEEDS_HUMAN"])                            # applied by hand, not dismissed
                self.assertEqual(s.get_job(queued)["app_status"], "NOT_INTERESTED")
                self.assertEqual(s.get_job(queued)["state"], "dismissed")
                self.assertEqual({r["job_id"] for r in s.latest_applications() if r["status"] == "NOT_INTERESTED"}, {queued, needs})
            finally:
                s.close()
