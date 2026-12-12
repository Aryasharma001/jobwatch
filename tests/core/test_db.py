"""db.Store tests: temp JOBWATCH_HOME, no network."""
from __future__ import annotations

import csv
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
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
        d = lambda n: (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731
        rows = [
            (mk(1, "Backend Engineer I", "Acme Corp", location="Bengaluru, India", posted=d(1)),
             Fit("strong", 90, "entry", ["backend"], 1, ["a"])),
            (mk(2, "Senior Backend Engineer", "Acme Corp", location="Pune", posted=d(10)),
             Fit("other", 20, "senior", ["backend"], 6, ["b"])),
            (mk(3, "Frontend Engineer II", "Globex", "lever", "globex", "Remote - India", posted=d(3), remote=True),
             Fit("other", 30, "mid", ["frontend"], None, ["c"])),
            (mk(4, "Software Engineer", "Globex", "lever", "globex", "London, UK", posted=d(2)),
             Fit("stretch", 55, None, ["generic"], None, ["d"])),
            (mk(5, "Full Stack Engineer II", "Initech", "ashby", "initech", "Gurugram", posted=d(5)),
             Fit("stretch", 60, "mid", ["fullstack"], 3, ["e"])),
            (mk(6, "Sales Engineer", "Initech", "ashby", "initech", "Pune", posted=d(0)), Fit("excluded", 0, None, [], None, ["f"])),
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
        self.assertEqual(rows[0], ["time", "company", "title", "location", "url", "fit", "status", "note"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1:], ["Acme Corp", "Backend Engineer", "Pune", "https://example.com/acme/1/apply", "strong", "FILLED",
                                       "note, with comma"])
        self.assertEqual(rows[2][2], 'SDE 1, "Payments", India')
        self.assertEqual(rows[2][7], "line1\nline2")

    def test_set_application_refreshes_default_csv(self):
        (i,) = self.add([mk(1)])
        self.s.set_application(i, "SUBMITTED", "done")
        p = Path(self._tmp.name) / "applications.csv"
        self.assertEqual(p, paths.tracker_csv_path())
        self.assertTrue(p.exists())
        self.assertIn("SUBMITTED", p.read_text(encoding="utf-8-sig"))

    def test_export_with_no_applications_writes_header(self):
        p = self.s.export_tracker_csv()
        self.assertEqual(p.read_text(encoding="utf-8-sig").strip(), "time,company,title,location,url,fit,status,note")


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
        self.assertEqual(st["needs_you"], 1)
        self.assertEqual(st["applications_today"], 1)
        self.assertEqual(st["companies"], 1)
        self.assertEqual(st["last_cycle"], {"at": "now", "new": 2})
        self.assertEqual(st["by_state"], {"new": 3})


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


if __name__ == "__main__":
    unittest.main()
