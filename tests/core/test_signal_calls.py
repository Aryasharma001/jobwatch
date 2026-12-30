"""Every scoring call passes the company signal (companysignal.lookup), a dream change invalidates it and re-scores, and one
full re-score runs at startup when matching.SCORE_VERSION changed. companysignal is faked here (another module owns it)."""
from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

import jobwatch
from jobwatch import engine
from jobwatch.models import Company, Fit, Profile

from tests.web.helpers import Base, mk_job


class SignalMatching:
    SCORE_VERSION = 7

    def __init__(self):
        self.signals = []

    def score(self, job, profile, company_domains=None, *, signal=None):
        self.signals.append((job.company, signal))
        boost = 8 if signal and signal.get("dream") else 0
        return Fit("strong", 80 + boost, families=["backend"])


def fake_signal_module():
    m = types.ModuleType("jobwatch.companysignal")
    m.calls, m.invalidated = [], []

    def lookup(store, company, source="", token=""):
        m.calls.append((company, source, token))
        return {"dream": store.is_dream(company=company, source=source, token=token), "tier": None, "rating": None,
                "community": "", "sources": []}
    m.lookup = lookup
    m.invalidate = lambda: m.invalidated.append(1)
    return m


class SignalTests(Base):
    def setUp(self):
        super().setUp()
        self.match = SignalMatching()
        engine.matching = lambda: self.match
        self.cs = fake_signal_module()
        for p in (mock.patch.dict(sys.modules, {"jobwatch.companysignal": self.cs}),
                  mock.patch.object(jobwatch, "companysignal", self.cs, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_scans_and_rescore_pass_the_signal(self):
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.market = [Company("Globex", "ashby", "globex", tier="market")]
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        self.src.boards[("ashby", "globex")] = [mk_job(2, "Backend Engineer", source="ashby", token="globex", company="Globex")]
        engine.run_dream_scout(self.store, Profile())
        engine.run_market_sweep(self.store, Profile())
        got = dict(self.match.signals)
        self.assertTrue(got["Acme Corp"]["dream"])
        self.assertFalse(got["Globex"]["dream"])
        self.assertIn(("Acme Corp", "greenhouse", "acme"), self.cs.calls)
        self.match.signals.clear()
        engine.rescore_async(self.store, Profile()).join(10)
        self.assertEqual({c for c, s in self.match.signals if s is not None}, {"Acme Corp", "Globex"})
        acme = self.store.list_jobs(company="Acme Corp")[0]
        self.assertEqual(acme["score"], 88)
        self.assertEqual(self.store.get_setting(engine.SCORE_VERSION_KEY), 7)

    def test_dream_changes_invalidate_and_rescore(self):
        started = []
        with mock.patch.object(engine, "rescore_async", side_effect=lambda store, profile: started.append(store)):
            with mock.patch("jobwatch.sources.careers_page.verdict", return_value={
                    "kind": "ats", "boards": [(Company("Acme Corp", "greenhouse", "acme"), 3)], "url": "", "name": "Acme Corp",
                    "text": "Greenhouse board found: 3 open roles. Checked every 5 minutes.", "roles": 0}):
                got = engine.add_dream(self.store, "Acme Corp")
            self.assertTrue(got["ok"])
            self.assertEqual((len(self.cs.invalidated), len(started)), (1, 1))
            self.assertTrue(self.store.is_dream(source="greenhouse", token="acme"))
            engine.remove_dream(self.store, "greenhouse", "acme")
            self.assertEqual((len(self.cs.invalidated), len(started)), (2, 2))
            self.assertFalse(self.store.is_dream(source="greenhouse", token="acme"))
            self.src.resolve_company = lambda name: [Company(name, "lever", name.lower())]
            engine.import_companies(self.store, "Globex\nInitech")
            self.assertEqual((len(self.cs.invalidated), len(started)), (3, 3))

    def test_one_full_rescore_at_startup_when_the_score_version_changed(self):
        self.store.upsert_jobs([mk_job(1, "Backend Engineer")], [Fit("other", 10)])
        t = engine.rescore_on_version(self.store, Profile())
        self.assertIsNotNone(t)
        t.join(10)
        self.assertEqual(self.store.get_setting(engine.SCORE_VERSION_KEY), 7)
        self.assertEqual(self.store.list_jobs()[0]["tier"], "strong")
        self.assertIsNone(engine.rescore_on_version(self.store, Profile()))       # same version: nothing to do
        self.match.SCORE_VERSION = 8
        with mock.patch.object(engine, "rescore_async") as again:
            from jobwatch.scheduler import Scheduler
            s = Scheduler(self.store, load_profile=Profile, watch_fn=lambda *a, **k: None, market_fn=lambda *a, **k: None,
                          feeds_fn=lambda *a, **k: None, jitter=0, tick=0.01, first_market_delay=999, first_feeds_delay=999)
            s.start()
            s.stop()
        again.assert_called_once()

    def test_scoring_works_without_the_signal_module(self):
        for p in (mock.patch.dict(sys.modules, {"jobwatch.companysignal": None}),
                  mock.patch.object(jobwatch, "companysignal", None, create=True)):
            p.start()
            self.addCleanup(p.stop)
        delattr(jobwatch, "companysignal")
        self.store.add_company(Company("Acme Corp", "greenhouse", "acme"))
        self.src.boards[("greenhouse", "acme")] = [mk_job(1, "Backend Engineer")]
        engine.run_dream_scout(self.store, Profile())
        self.assertEqual(self.match.signals, [("Acme Corp", None)])
        engine.dream_changed(self.store).join(10)       # nothing to invalidate: still re-scores, never raises


if __name__ == "__main__":
    unittest.main()
