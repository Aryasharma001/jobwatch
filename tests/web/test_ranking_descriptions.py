"""Descriptions are read before ranking and queueing: a first scan of an applyable board fetches the descriptions of its strong
and stretch jobs (strong first, within the cycle's budget), and the market sweep backfills stored strong/stretch rows of applyable
sources that still have none (newest first). Fakes only: no network."""
from __future__ import annotations

from unittest import mock

from jobwatch import engine, notify
from jobwatch import matching as real_matching
from jobwatch.models import Company, Profile

from tests.web.helpers import Base, mk_job
from tests.web.test_applyqueue import ago

DESC = "2+ years of experience with Python, REST APIs and code reviews."


class DescribeFirst(Base):
    def setUp(self):
        super().setUp()
        engine.matching = lambda: real_matching
        self.calls = []
        self.src.get_description = self.describe
        self.profile = Profile(yoe=3.0, families=["backend"], locations=["India"])

    def describe(self, job):
        self.calls.append(job.key)
        return DESC

    def stored(self, i, title, posted, source="greenhouse", desc=None, state=None):
        j = mk_job(i, title, source=source, token=source, desc=desc)
        j.posted = posted
        jid = self.store.upsert_jobs([j], [real_matching.score(j, self.profile)])[0]
        if state:
            self.store.set_job_state(jid, state)
        return jid


class ProfileTests(Base):
    def test_stack_words_are_saved_with_the_profile(self):
        engine.save_profile(Profile(stack_words=["Go", "Postgres", "Kafka"]))
        self.assertEqual(engine.load_profile().stack_words, ["Go", "Postgres", "Kafka"])


class FirstScanTests(DescribeFirst):
    def test_strong_and_stretch_jobs_of_an_applyable_board_are_described_on_the_first_scan(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.store.add_company(Company("Globex", "lever", "beta"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Frontend Engineer"),
                                                    mk_job(3, "Full Stack Engineer")]
        self.src.boards[("lever", "beta")] = [mk_job(4, "Backend Engineer", source="lever", token="beta", company="Globex")]
        res = engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(res.baselined, 2)
        self.assertEqual(self.calls, ["greenhouse:acme:1"])
        rows = {r["key"]: r for r in self.store.list_jobs()}
        self.assertEqual((rows["greenhouse:acme:1"]["tier"], rows["greenhouse:acme:1"]["description"]), ("strong", DESC))
        self.assertIsNone(rows["lever:beta:4"]["description"])
        self.assertEqual(notify.alerts_since(0), [])

    def test_strong_jobs_spend_the_budget_first(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer"), mk_job(2, "Software Engineer II, Backend")]
        with mock.patch.object(engine, "DESC_BUDGET", 1):
            engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(self.calls, ["greenhouse:acme:2"])

    def test_later_scans_still_describe_every_new_job_that_needs_it(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Frontend Engineer")]
        engine.run_watch_cycle(self.store, self.profile)
        self.src.boards[("greenhouse", "acme")].append(mk_job(2, "Full Stack Engineer"))
        engine.run_watch_cycle(self.store, self.profile)
        self.assertEqual(self.calls, ["greenhouse:acme:2"])


class BackfillTests(DescribeFirst):
    def test_stored_matches_without_a_description_are_backfilled_newest_first(self):
        newest = self.stored(1, "Backend Engineer", ago(days=1))
        older = self.stored(2, "Software Engineer II, Backend", ago(days=3))
        self.stored(3, "Backend Engineer", ago(days=1), desc=DESC)
        self.stored(4, "Backend Engineer", ago(days=1), state="dismissed")
        self.stored(5, "Backend Engineer", ago(days=1), source="lever")
        self.stored(6, "Frontend Engineer", ago(days=1))
        with mock.patch.object(engine, "DESC_BUDGET", 1):
            engine.run_market_sweep(self.store, self.profile)
        self.assertEqual(self.calls, ["greenhouse:greenhouse:1"])
        self.assertEqual((self.store.get_job(newest)["description"], self.store.get_job(newest)["tier"]), (DESC, "strong"))
        engine.run_market_sweep(self.store, self.profile)
        self.assertEqual(self.calls, ["greenhouse:greenhouse:1", "greenhouse:greenhouse:2"])
        self.assertEqual(self.store.get_job(older)["description"], DESC)
        engine.run_market_sweep(self.store, self.profile)
        self.assertEqual(len(self.calls), 2)

    def test_an_empty_answer_is_not_asked_again_soon(self):
        self.src.get_description = lambda job: (self.calls.append(job.key), "")[1]
        self.stored(1, "Backend Engineer", ago(days=1))
        engine.run_market_sweep(self.store, self.profile)
        engine.run_market_sweep(self.store, self.profile)
        self.assertEqual(self.calls, ["greenhouse:greenhouse:1"])

    def test_the_store_query(self):
        a = self.stored(1, "Backend Engineer", ago(days=2))
        b = self.stored(2, "Backend Engineer", ago(days=1))
        self.stored(3, "Backend Engineer", ago(days=1), source="lever")
        self.assertEqual([r["id"] for r in self.store.fits_without_description(["greenhouse"])], [b, a])
        self.assertEqual([r["id"] for r in self.store.fits_without_description(["greenhouse"], limit=1)], [b])
        self.assertEqual([r["id"] for r in self.store.fits_without_description(
            ["greenhouse"], skip_keys={"greenhouse:greenhouse:2"})], [a])
        self.assertEqual(self.store.fits_without_description([]), [])
