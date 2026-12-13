"""domains.py tests: lexicon precision, aggregation and user-domain inference. Fake data only, no network."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from jobwatch import domains as D
from jobwatch.db import Store
from jobwatch.matching import score
from jobwatch.models import Job, Profile

FINTECH_DESC = ("Acme Corp builds payment processing and lending products for banks and merchants. You will work on our "
                "ledger, reconciliation and fraud detection services, and help us meet KYC requirements.")
HEALTH_DESC = ("Our platform helps clinicians and hospitals manage electronic health records and telehealth visits, so "
               "patients get better care. HIPAA compliance matters here.")
ECOM_DESC = "Build the checkout and shopping cart for our online marketplace used by millions of shoppers and sellers."
GENERIC_DESC = (
    "About the role: build scalable APIs in Java and Python, participate in code reviews, own CI/CD and continuous delivery. "
    "Experience with cloud infrastructure is a plus. Benefits: health insurance, dental insurance, vision insurance, mental "
    "health support, wellness stipend, learning budget, travel reimbursement, parental leave and stock options. Follow us on "
    "social media. Education: Bachelor's degree. Travel up to 10%. Must be a team player. We are an equal opportunity "
    "employer and provide reasonable accommodations. Work from home two days a week. Deliver work in a timely fashion and "
    "improve latency by orders of magnitude. Bank holidays off.")


def mkjob(i=1, title="Backend Engineer", desc=None, company="Acme Corp"):
    return Job(source="greenhouse", company=company, token="acme", id=str(i), title=title, location="Bengaluru, India",
               description=desc)


class TestLexicon(unittest.TestCase):
    def test_taxonomy_shape(self):
        self.assertGreaterEqual(len(D.DOMAINS), 12)
        self.assertLessEqual(len(D.DOMAINS), 16)
        for k in ("ecommerce", "fintech", "health", "edtech", "travel", "logistics", "media", "gaming", "devtools", "security",
                  "enterprise", "ai_data", "telecom", "mobility"):
            self.assertIn(k, D.DOMAINS)
            self.assertTrue(D.LABELS[k])
        self.assertEqual(set(D.LABELS), set(D.DOMAINS))

    def test_data_file_term_counts_and_no_ignore_overlap(self):
        raw = json.loads(D._DATA.read_text(encoding="utf-8"))
        ignore = {" ".join(D._tokens(p)) for p in raw["ignore"]}
        for k, v in raw["domains"].items():
            terms = [" ".join(D._tokens(t)) for t in v["terms"]]
            self.assertTrue(25 <= len(terms) <= 60, (k, len(terms)))
            self.assertEqual(len(terms), len(set(terms)), k)
            self.assertFalse(set(terms) & ignore, k)
            for t in terms:   # bare filler words would make "two distinct terms" meaningless
                self.assertNotIn(t, {"the", "and", "for", "with", "team", "work", "data", "cloud", "security", "learning",
                                     "health", "travel", "platform", "software", "product", "customers", "users"}, k)

    def test_single_term_never_classifies(self):
        for text in ["We process payments.", "Payments, payments and more payments.", "Join our hospitality team",
                     "Help patients", "Our marketplace", "We love gaming", "Telecom", "logistics logistics logistics"]:
            self.assertEqual(D.classify_text(text), {}, text)

    def test_two_distinct_terms_classify(self):
        self.assertIn("fintech", D.classify_text("payments and lending"))
        self.assertIn("health", D.classify_text("patients and clinicians"))
        self.assertEqual(D.classify_text("payments", min_hits=1).keys(), {"fintech"})

    def test_generic_posting_with_benefits_boilerplate_is_neutral(self):
        self.assertEqual(D.classify_text(GENERIC_DESC), {})
        self.assertEqual(D.job_domains(mkjob(desc=GENERIC_DESC)), {})

    def test_word_boundaries(self):
        # "bank" inside "banking" is a different word, "ehr" must not match inside "behring", "cart" not inside "cartography"
        self.assertEqual(D.classify_text("cartography and behring"), {})
        self.assertEqual(D.classify_text("the carting of the cartridges and shoppingmall"), {})
        self.assertIn("ecommerce", D.classify_text("shopping cart checkout"))

    def test_phrases_hyphens_plurals_and_case(self):
        self.assertIn("ecommerce", D.classify_text("E-Commerce marketplaces"))
        self.assertIn("ecommerce", D.classify_text("e commerce and online marketplaces"))
        self.assertIn("logistics", D.classify_text("LAST-MILE delivery partners and Warehouses"))
        self.assertIn("health", D.classify_text("Pharmacies and hospitals"))

    def test_longest_match_counts_a_phrase_once(self):
        # "payment processing" is one term; with nothing else it is still a single hit
        self.assertEqual(D.classify_text("payment processing"), {})

    def test_ignore_phrases_do_not_count(self):
        self.assertEqual(D.classify_text("health insurance, life insurance and comprehensive healthcare"), {})
        self.assertEqual(D.classify_text("data streaming and stream processing, streaming data pipelines"), {})

    def test_strength_grows_with_evidence_and_is_bounded(self):
        two = D.classify_text("payments and lending")["fintech"]
        many = D.classify_text(FINTECH_DESC)["fintech"]
        self.assertLess(two, many)
        self.assertLessEqual(many, 1.0)
        self.assertGreater(two, 0.0)

    def test_unicode_and_empty(self):
        self.assertEqual(D.classify_text(""), {})
        self.assertEqual(D.classify_text(None), {})
        self.assertIn("ecommerce", D.classify_text("Plataforma de e-commerce: checkout, carrito, marketplace élève"))

    def test_huge_text_is_fine(self):
        self.assertIn("fintech", D.classify_text(FINTECH_DESC + " x" * 200000))


class TestJobAndCompany(unittest.TestCase):
    def test_job_domains_uses_title_description_and_company_name(self):
        self.assertIn("fintech", D.job_domains(mkjob(desc=FINTECH_DESC)))
        self.assertEqual(D.job_domains(mkjob(title="Backend Engineer, Payments")), {})       # one term only
        # a company-name hit counts as one distinct term
        self.assertIn("fintech", D.job_domains(mkjob(title="Backend Engineer, Payments", company="Acme Pay")))
        self.assertIn("health", D.job_domains({"title": "Engineer", "description": "patients", "company": "Acme Health"}))

    def test_benefit_phrases_in_company_name_still_count_as_name(self):
        self.assertIn("fintech", D.classify_name("Acme Insurance"))

    def test_classify_name(self):
        self.assertEqual(D.classify_name("Acme Corp"), {})
        self.assertEqual(set(D.classify_name("Acme Health")), {"health"})
        self.assertEqual(set(D.classify_name("First Acme Bank")), {"fintech"})
        self.assertEqual(set(D.classify_name("Acme Logistics")), {"logistics"})
        self.assertEqual(D.classify_name(""), {})

    def test_company_aggregation(self):
        jobs = [mkjob(i, desc=FINTECH_DESC) for i in range(5)] + [mkjob(9, desc=ECOM_DESC)]
        agg = D.company_domains(jobs)
        self.assertIn("fintech", agg)
        self.assertNotIn("ecommerce", agg)            # a single job of six is not the company's domain
        self.assertGreater(agg["fintech"], 0.5)
        self.assertEqual(D.top_domains(agg), ["fintech"])

    def test_company_aggregation_accepts_dicts_and_handles_empty(self):
        self.assertEqual(D.company_domains([]), {})
        self.assertEqual(D.company_domains([{"title": "Engineer", "description": None}]), {})
        one = D.company_domains([{"title": "Engineer", "description": HEALTH_DESC}])
        self.assertIn("health", one)

    def test_missing_descriptions_do_not_dilute(self):
        jobs = [mkjob(1, desc=HEALTH_DESC), mkjob(2, desc=HEALTH_DESC)] + [mkjob(i) for i in range(3, 20)]
        self.assertIn("health", D.company_domains(jobs))

    def test_normalize_company(self):
        for a in ["Acme Corp", "ACME Corp.", "Acme Technologies Pvt. Ltd.", "The Acme Company", "acme", "Acme, Inc."]:
            self.assertEqual(D.normalize_company(a), "acme", a)
        self.assertEqual(D.normalize_company("Acme & Sons"), "acme and sons")
        self.assertEqual(D.normalize_company("Labs"), "labs")        # never normalise a name to nothing


class TestInferUserDomains(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOBWATCH_HOME": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store()
        self.addCleanup(self.s.close)

    def store_company(self, name, desc, n=4, start=0):
        jobs = [mkjob(start + i, desc=desc, company=name) for i in range(n)]
        self.s.upsert_jobs(jobs, [score(j, Profile()) for j in jobs])

    def test_employer_found_in_store_uses_its_jobs(self):
        self.store_company("Acme Corp", FINTECH_DESC)
        self.assertEqual(D.infer_user_domains(self.s, Profile(past_employers=["ACME corp."])), ["fintech"])

    def test_employer_found_with_explicit_company_map(self):
        self.store_company("Acme Corp", FINTECH_DESC)
        cmap = {"Acme Corp": {"health": 0.8}}
        self.assertEqual(D.infer_user_domains(self.s, Profile(past_employers=["Acme"]), company_map=cmap), ["health"])

    def test_unknown_employer_falls_back_to_its_name(self):
        self.assertEqual(D.infer_user_domains(self.s, Profile(past_employers=["Globex Health"])), ["health"])
        self.assertEqual(D.infer_user_domains(self.s, Profile(past_employers=["Globex"])), [])

    def test_empty_profile_is_a_valid_empty_answer(self):
        self.assertEqual(D.infer_user_domains(self.s, Profile()), [])
        self.assertEqual(D.infer_user_domains(None, Profile()), [])

    def test_current_title_contributes(self):
        self.assertEqual(D.infer_user_domains(self.s, Profile(current_title="Backend Engineer, Payments")), ["fintech"])
        self.assertEqual(D.infer_user_domains(self.s, Profile(current_title="Software Engineer II")), [])

    def test_learning_from_saved_and_applied_jobs(self):
        self.store_company("Initech", HEALTH_DESC, n=4)
        rows = self.s.list_jobs(company="Initech")
        self.assertEqual(D.infer_user_domains(self.s, Profile()), [])
        for r in rows[:3]:
            self.s.set_job_state(r["id"], "saved")
        self.assertEqual(D.infer_user_domains(self.s, Profile()), ["health"])

    def test_combined_order_and_limit(self):
        self.store_company("Acme Corp", FINTECH_DESC)
        self.store_company("Globex", HEALTH_DESC, start=100)
        p = Profile(past_employers=["Acme Corp", "Globex", "Initrode Logistics"])
        got = D.infer_user_domains(self.s, p)
        self.assertEqual(set(got), {"fintech", "health", "logistics"})
        self.assertEqual(len(D.infer_user_domains(self.s, p, limit=2)), 2)
        self.assertEqual(D.infer_user_domains(self.s, p, limit=0), [])

    def test_weak_secondary_signal_is_dropped(self):
        cmap = {"Acme Corp": {"fintech": 0.9, "ai_data": 0.31}}
        self.store_company("Acme Corp", FINTECH_DESC)
        self.assertEqual(D.infer_user_domains(self.s, Profile(past_employers=["Acme Corp"]), company_map=cmap), ["fintech"])

    def test_broken_store_never_raises(self):
        class Broken:
            def __getattr__(self, name):
                raise RuntimeError("down")
        self.assertEqual(D.infer_user_domains(Broken(), Profile(past_employers=["Globex Health"])), ["health"])


if __name__ == "__main__":
    unittest.main()
