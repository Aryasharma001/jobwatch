"""Domain-aware scoring (prefer / focus / off). Pure functions, fake data only."""
from __future__ import annotations

import unittest

from jobwatch import matching
from jobwatch.matching import job_domain_strengths, score
from jobwatch.models import Fit, Job, Profile

FINTECH = ("We build payment processing and lending products for banks and merchants: ledger, reconciliation, fraud detection "
           "and KYC. 2+ years of experience.")
HEALTH = ("Our platform helps clinicians and hospitals with electronic health records and telehealth so patients get better "
          "care. 2+ years of experience.")
PLAIN = "Build scalable APIs. 2+ years of experience. Benefits: health insurance, learning budget, travel reimbursement."


def job(title="Backend Engineer", desc=PLAIN, company="Acme Corp", posted="2026-12-01", **kw):
    return Job(source="greenhouse", company=company, token="acme", id="1", title=title, location="Bengaluru, India",
               description=desc, posted=posted, **kw)


def prof(**kw):
    base = dict(yoe=2.0, families=["backend"], locations=["India"], allow_remote=True)
    base.update(kw)
    return Profile(**base)


def core(f: Fit) -> tuple:
    """Everything except the informational `domains` field."""
    return (f.tier, f.score, f.level, f.families, f.required_yoe, f.reasons, f.needs_description)


JOBS = [job(), job(desc=FINTECH), job(desc=HEALTH), job(desc=None), job("Senior Backend Engineer", FINTECH),
        job("SDE 2", HEALTH), job("Platform Engineer", None), job("Sales Manager", FINTECH), job("Backend Intern", HEALTH),
        job("Frontend Engineer", FINTECH)]


class TestNoChangeWithoutDomains(unittest.TestCase):
    def test_off_or_empty_domains_is_identical_apart_from_domains(self):
        cmap = {"Acme Corp": {"fintech": 0.9}}
        for j in JOBS:
            base = score(j, prof())
            for p in (prof(domains=["fintech"], domain_mode="off"), prof(domains=[], domain_mode="prefer"),
                      prof(domains=[], domain_mode="focus"), prof(domains=["health"], domain_mode="off")):
                self.assertEqual(core(score(j, p)), core(base), (j.title, p.domain_mode, p.domains))
                self.assertEqual(core(score(j, p, company_domains=cmap)), core(base), (j.title, p.domain_mode))
            self.assertEqual(core(score(j, prof(), None)), core(base))

    def test_two_argument_call_still_works_and_fills_domains(self):
        f = score(job(desc=FINTECH), prof())
        self.assertIsInstance(f, Fit)
        self.assertEqual(f.domains, ["fintech"])
        self.assertEqual(score(job(), prof()).domains, [])

    def test_unknown_domain_keys_in_profile_are_ignored(self):
        j = job(desc=FINTECH)
        self.assertEqual(core(score(j, prof(domains=["not_a_domain"], domain_mode="focus"))), core(score(j, prof())))


class TestPrefer(unittest.TestCase):
    def test_matching_job_gains_score_and_reason(self):
        j = job(desc=FINTECH)
        base, boosted = score(j, prof()), score(j, prof(domains=["fintech"]))
        self.assertEqual(base.tier, "strong")
        self.assertEqual(boosted.tier, "strong")
        self.assertGreater(boosted.score, base.score)
        self.assertIn("matches your background: " + matching._domains.LABELS["fintech"], boosted.reasons)
        self.assertNotIn("matches your background: " + matching._domains.LABELS["fintech"], base.reasons)

    def test_non_matching_job_is_never_demoted(self):
        p = prof(domains=["fintech"], domain_mode="prefer")
        for j in JOBS:
            if "fintech" in score(j, prof()).domains:
                continue
            self.assertEqual(core(score(j, p)), core(score(j, prof())), j.title)

    def test_boost_is_bounded_by_tier_band(self):
        j = job(desc=FINTECH, posted="2099-01-01")
        f = score(j, prof(domains=["fintech"]))
        self.assertLessEqual(f.score, 100)
        for j in JOBS:
            f = score(j, prof(domains=["fintech", "health"]))
            if f.tier in matching._BANDS:
                floor, span = matching._BANDS[f.tier]
                self.assertTrue(floor <= f.score <= floor + span, (j.title, f.tier, f.score))

    def test_best_of_several_profile_domains(self):
        f = score(job(desc=HEALTH), prof(domains=["fintech", "health"]))
        self.assertIn("matches your background: " + matching._domains.LABELS["health"], f.reasons)


class TestFocus(unittest.TestCase):
    def test_strong_outside_domains_drops_to_stretch(self):
        j = job(desc=HEALTH)
        self.assertEqual(score(j, prof()).tier, "strong")
        f = score(j, prof(domains=["fintech"], domain_mode="focus"))
        self.assertEqual(f.tier, "stretch")
        self.assertIn("outside your domains", f.reasons)
        self.assertTrue(40 <= f.score <= 69)

    def test_no_domain_signal_is_neutral(self):
        j = job(desc=PLAIN)
        self.assertEqual(core(score(j, prof(domains=["fintech"], domain_mode="focus"))), core(score(j, prof())))

    def test_matching_job_stays_strong_and_is_boosted(self):
        j = job(desc=FINTECH)
        f = score(j, prof(domains=["fintech"], domain_mode="focus"))
        self.assertEqual(f.tier, "strong")
        self.assertGreater(f.score, score(j, prof()).score)

    def test_only_strong_is_demoted_never_below_stretch_and_never_excluded(self):
        p = prof(domains=["fintech"], domain_mode="focus")
        for j in JOBS:
            base, f = score(j, prof()), score(j, p)
            if base.tier == "strong" and f.domains and "fintech" not in f.domains:
                self.assertEqual(f.tier, "stretch", j.title)
            elif base.tier != "strong":
                self.assertEqual(f.tier, base.tier, j.title)
        ex = score(job("Sales Manager", HEALTH), p)
        self.assertEqual((ex.tier, ex.score), ("excluded", 0))


class TestCompanyPrior(unittest.TestCase):
    def test_company_prior_at_reduced_weight(self):
        j = job(desc=None)
        cmap = {"Acme Corp": {"fintech": 0.9}}
        self.assertEqual(job_domain_strengths(j), {})
        self.assertAlmostEqual(job_domain_strengths(j, cmap)["fintech"], 0.63, places=3)
        f = score(j, prof(domains=["fintech"]), company_domains=cmap)
        self.assertEqual(f.domains, ["fintech"])
        self.assertTrue(any(r.startswith("matches your background") for r in f.reasons))

    def test_job_signal_beats_weaker_prior_and_prior_of_other_company_is_ignored(self):
        j = job(desc=FINTECH)
        own = job_domain_strengths(j)["fintech"]
        self.assertEqual(job_domain_strengths(j, {"Acme Corp": {"fintech": 0.1}})["fintech"], own)
        self.assertEqual(job_domain_strengths(job(desc=None), {"Other Co": {"fintech": 0.9}}), {})

    def test_bad_prior_values_are_tolerated(self):
        cmap = {"Acme Corp": {"fintech": "x", "nope": 0.9, "health": 0.5}}
        self.assertEqual(set(job_domain_strengths(job(desc=None), cmap)), {"health"})

    def test_focus_uses_prior_as_signal(self):
        j = job(desc=PLAIN)
        f = score(j, prof(domains=["fintech"], domain_mode="focus"), company_domains={"Acme Corp": {"health": 0.9}})
        self.assertEqual(f.tier, "stretch")
        self.assertEqual(f.domains, ["health"])

    def test_top_two_domains(self):
        f = score(job(desc=FINTECH + " " + HEALTH + " Checkout, shopping cart and marketplace sellers."), prof())
        self.assertEqual(len(f.domains), 2)


if __name__ == "__main__":
    unittest.main()
