from __future__ import annotations

import unittest
from unittest import mock

from jobwatch import matching
from jobwatch.matching import DescriptionVerdict, classify_by_description, score, title_families, title_signal
from jobwatch.models import FAMILIES, Job, Profile
from jobwatch.sources._common import is_unusual_title, looks_engineering, weak_tech_hint

ABOUT = "About Acme Corp\nAcme Corp builds tools for teams around the world. We are a friendly company of 200 people.\n"
BENEFITS = ("Benefits\nHealth, dental and vision insurance. Mental health days. Generous parental leave. Home office budget.\n"
            "Equal opportunity\nAcme Corp is an equal opportunity employer. We welcome applicants regardless of race, gender or age.\n")

_NON_ENG = {
    "sales": ["You will own a quota and close deals with mid-market customers.",
              "Cold calling and outbound prospecting are a daily part of the role.",
              "Build a pipeline of leads and keep the CRM up to date.",
              "Earn uncapped commission on every renewal you sign.",
              "Meet revenue targets each quarter and report forecasts to your manager.",
              "Use spreadsheets and our cloud-based CRM to track opportunities."],
    "nurse": ["Provide bedside patient care on a busy surgical ward.",
              "Administer medication and monitor patients after procedures.",
              "Document care in the electronic health records system.",
              "Work twelve hour shifts including weekends and nights.",
              "Educate patients and families about recovery plans.",
              "Current nursing license required."],
    "recruiter": ["Partner with hiring managers to plan recruiting for open roles.",
                  "Own sourcing candidates through job boards and referrals.",
                  "Run phone screens and coordinate interview loops.",
                  "Keep our applicant tracking system accurate.",
                  "Talent acquisition experience at a fast growing company is a plus.",
                  "Build great relationships with candidates and agencies."],
    "warehouse": ["Pick and pack customer orders accurately in our warehouse.",
                  "Operate a forklift safely after certification.",
                  "Lift up to 50 lbs repeatedly during your shift.",
                  "Scan inventory using handheld devices.",
                  "Keep loading docks clean and organised.",
                  "Morning and evening shifts available."],
    "marketing": ["Plan and run paid campaigns across search and social media.",
                  "Own brand guidelines and the content calendar.",
                  "Write copy for landing pages and press releases.",
                  "Analyse campaign results with spreadsheets and dashboards; basic SQL is a plus.",
                  "Grow organic traffic through SEO.",
                  "Work with designers on brand awareness launches."],
    "hr": ["Run payroll for 400 employees across three countries.",
           "Own benefits administration and the HRIS.",
           "Handle employee relations cases with care and discretion.",
           "Lead onboarding new hires and maintain HR policies.",
           "Prepare monthly headcount reports in Excel.",
           "Support managers with performance review cycles."],
    "support": ["Answer customer inquiries by email, chat and phone.",
                "Work the ticket queue in Zendesk and meet response time goals.",
                "Resolve customer issues and escalate bugs to the product team.",
                "Write help center articles for common questions.",
                "Track churn signals and flag at risk accounts to customer success.",
                "Shifts cover evenings in the US time zone."],
    "accounting": ["Own accounts payable and accounts receivable.",
                   "Prepare monthly reconciliation of bank statements.",
                   "Process invoices and expense reports.",
                   "Support the annual audit with documentation.",
                   "Bookkeeping experience with standard accounting software.",
                   "Assist with payroll journal entries."],
}
_ENG = {
    "backend": ["You will design and build microservices in Go and Python.",
                "Write clean, well-tested code and review pull requests from teammates.",
                "Own REST APIs used by millions of requests a day.",
                "Work with PostgreSQL, Redis and Kafka in a distributed systems environment.",
                "Improve CI/CD pipelines and write unit tests and integration tests.",
                "Debug production systems and take part in on-call."],
    "frontend": ["Build user interfaces in React and TypeScript.",
                 "Write maintainable code with strong unit tests.",
                 "Own our design system and UI components.",
                 "Improve web performance and accessibility across the app.",
                 "Review pull requests and pair with designers.",
                 "Ship features through CI/CD several times a day."],
    "data": ["Design and implement data pipelines with Airflow and dbt.",
             "Model data in Snowflake and BigQuery for analytics teams.",
             "Write Python and SQL every day in a shared codebase.",
             "Operate Spark jobs and Kafka streams in AWS.",
             "Add automated tests and code review to the data platform.",
             "Use git, Docker and Terraform to ship changes."],
    "ml": ["Train and evaluate machine learning models with PyTorch.",
           "Build model serving infrastructure in Python and Kubernetes.",
           "Work on LLMs, NLP and fine-tuning for search.",
           "Write production code and review pull requests.",
           "Run experiments on GPUs and track them with version control.",
           "Strong grasp of algorithms and data structures."],
    "devops": ["Run Kubernetes clusters on AWS and GCP.",
               "Manage infrastructure as code with Terraform and Helm.",
               "Own CI/CD with Jenkins and GitHub Actions.",
               "Build observability with Prometheus and Grafana.",
               "Write Python and Bash automation in our codebase.",
               "Lead incident response and improve on-call."],
    "mobile": ["Build iOS apps in Swift and SwiftUI.",
               "Ship Android features in Kotlin.",
               "Write unit tests and integration tests for mobile apps.",
               "Review pull requests and keep the codebase healthy.",
               "Work with REST APIs and GraphQL APIs from our backend team.",
               "Use git and CI/CD to release weekly."],
    "embedded": ["Develop firmware in embedded C and C++ for microcontrollers.",
                 "Write device drivers for I2C and UART peripherals on an RTOS.",
                 "Debug hardware and software issues with oscilloscopes.",
                 "Review code and maintain our git codebase.",
                 "Automate tests with Python.",
                 "Work on the Linux kernel for our gateway."],
    "qa": ["Build test automation with Playwright and Cypress.",
           "Write automated tests and maintain our test frameworks.",
           "Create test plans and regression testing suites.",
           "Integrate tests into CI/CD and review pull requests.",
           "Write Python and TypeScript code every day.",
           "Debug flaky tests in our codebase."],
    "security": ["Perform application security reviews and threat modelling.",
                 "Run penetration testing against our web apps.",
                 "Fix vulnerabilities in our Go and Python codebase.",
                 "Teach secure coding and the OWASP top ten.",
                 "Build security tooling with Kubernetes and Docker.",
                 "Review pull requests for security issues."],
    "generic": ["Write code across our product, from APIs to internal tools.",
                "Review pull requests and share knowledge in code reviews.",
                "Design and implement new services with the team.",
                "Use Python, SQL and git daily.",
                "Contribute to system design discussions and design docs.",
                "Refactor legacy code and add unit tests."],
}


def _corpus(groups, n=40):
    keys, out = sorted(groups), []
    for i in range(n):
        lines = groups[keys[i % len(keys)]]
        k = 3 + i % 3
        start = (i // len(keys)) % len(lines)
        body = "\n".join(lines[(start + j) % len(lines)] for j in range(k))
        out.append((ABOUT if i % 2 else "") + "Responsibilities\n" + body + "\n" + (BENEFITS if i % 3 == 0 else ""))
    return out


NON_ENG_CORPUS = _corpus(_NON_ENG)
ENG_CORPUS = _corpus(_ENG)
CODING = ("What you'll do\nWrite code in Python and Go to fix customer-reported bugs in our codebase.\nReview pull requests and add "
          "unit tests.\nBuild internal APIs and debug production systems.\n")
TICKETS = ("What you'll do\nWork the ticket queue in Zendesk and answer customer inquiries.\nResolve customer issues by phone and "
           "email.\nEscalate tickets to the product team and track churn risk.\n")


def job(title, desc=None, location="Bengaluru, India"):
    return Job(source="greenhouse", company="Acme Corp", token="acme", id="1", title=title, location=location, description=desc)


def prof(**kw):
    base = dict(yoe=3.0, families=["backend"], locations=["India"], allow_remote=True)
    base.update(kw)
    return Profile(**base)


class TestTitleSignal(unittest.TestCase):
    FAMILY = ["Software Engineer", "Backend Developer", "SDE 2", "Data Engineer", "ML Engineer", "iOS Developer", "SRE",
              "Member of Technical Staff", "Technical Staff Member II", "Analyst Programmer", "Senior Platform Engineer", "Firmware Engineer", "QA Engineer", "Full Stack Developer"]
    EXCLUDED = ["Account Executive", "Mechanical Engineer", "Recruiter", "Sales Engineer", "Marketing Manager", "Product Manager",
                "Customer Success Engineer", "Technical Writer", "Data Analyst", "Civil Engineer", "Payroll Specialist", "Nurse",
                "Warehouse Associate", "Chef", "Store Manager", "Digital Marketing Specialist", "Financial Analyst",
                "Electrical Engineer", "Talent Partner", "Solutions Architect", "Barista", "HR Business Partner", "", "   "]
    UNKNOWN = ["Technologist", "Code Wrangler", "Platform Specialist", "Support Engineer", "Integration Specialist",
               "Systems Specialist", "Automation Specialist", "Cloud Specialist", "Hacker in Residence",
               "Digital Builder", "Technical Consultant", "Network Specialist", "Data Wizard",
               "Partner Engineer", "Compliance Engineer", "Cyber Analyst", "Integration Architect", "Cloud Technologist",
               "Systems Analyst"]

    def test_table(self):
        for t in self.FAMILY:
            self.assertEqual(title_signal(t), "family", t)
        for t in self.EXCLUDED:
            self.assertEqual(title_signal(t), "excluded", t)
        for t in self.UNKNOWN:
            self.assertEqual(title_signal(t), "unknown", t)
        self.assertGreaterEqual(len(self.FAMILY + self.EXCLUDED + self.UNKNOWN), 50)

    def test_consistent_with_title_families(self):
        for t in self.FAMILY + self.EXCLUDED + self.UNKNOWN:
            self.assertEqual(title_signal(t) == "family", bool(title_families(t)), t)

    def test_never_raises(self):
        for t in (None, "", "\x00\x01", "x" * 100000, "日本語のタイトル"):
            self.assertIn(title_signal(t), ("family", "excluded", "unknown"))


class TestClassifyByDescription(unittest.TestCase):
    def test_precision_guard_non_engineering_all_none(self):
        self.assertEqual(len(NON_ENG_CORPUS), 40)
        for i, d in enumerate(NON_ENG_CORPUS):
            self.assertIsNone(classify_by_description("Specialist", d), (i, d))

    def test_recall_engineering_at_least_90_percent(self):
        self.assertEqual(len(ENG_CORPUS), 40)
        hits = [classify_by_description("Technologist", d) for d in ENG_CORPUS]
        self.assertGreaterEqual(sum(v is not None for v in hits), 36)
        for v in hits:
            if v is not None:
                self.assertIsInstance(v, DescriptionVerdict)
                self.assertTrue(v.families and set(v.families) <= set(FAMILIES))
                self.assertTrue(v.evidence)

    def test_families_picked_from_keywords(self):
        self.assertIn("backend", classify_by_description("Technologist", "\n".join(_ENG["backend"])).families)
        self.assertIn("ml", classify_by_description("Technologist", "\n".join(_ENG["ml"])).families)
        self.assertIn("mobile", classify_by_description("Technologist", "\n".join(_ENG["mobile"])).families)
        self.assertIn("embedded", classify_by_description("Technologist", "\n".join(_ENG["embedded"])).families)
        self.assertEqual(classify_by_description("Technologist", "\n".join(_ENG["generic"][:4])).families, ["generic"])

    def test_support_engineer_coding_vs_tickets(self):
        self.assertIsNotNone(classify_by_description("Support Engineer", CODING))
        self.assertIsNone(classify_by_description("Support Engineer", TICKETS))
        self.assertIsNone(classify_by_description("Customer Success Engineer", TICKETS + "Some SQL and Python helps."))

    def test_boilerplate_only_is_none(self):
        heavy = ABOUT + "We write code, review pull requests and run microservices on Kubernetes.\n" + BENEFITS
        self.assertIsNone(classify_by_description("Technologist", ABOUT + BENEFITS))
        self.assertIsNone(classify_by_description("Technologist", heavy))

    def test_inline_headings_are_split(self):
        text = ("About us: we write code, review pull requests and run microservices on Kubernetes with CI/CD. "
                "Benefits: health insurance.")
        self.assertIsNone(classify_by_description("Technologist", text))
        self.assertIsNotNone(classify_by_description("Technologist", text + " Responsibilities: " + CODING))

    def test_benefits_health_does_not_count(self):
        v = classify_by_description("Platform Specialist", CODING + BENEFITS)
        self.assertIsNotNone(v)
        self.assertEqual(v, classify_by_description("Platform Specialist", CODING))
        self.assertIsNone(classify_by_description("Platform Specialist", BENEFITS * 5))

    def test_long_description_is_truncated(self):
        filler = "We are a team that values kindness and clear communication. " * 2000
        self.assertGreater(len(filler), matching.DESC_SCAN_CHARS)
        self.assertIsNone(classify_by_description("Technologist", filler + CODING))
        self.assertIsNotNone(classify_by_description("Technologist", CODING + filler))

    def test_length_normalisation(self):
        short = classify_by_description("Technologist", CODING)
        padded = classify_by_description("Technologist", CODING + "Our team enjoys long walks and quiet focus time. " * 150)
        self.assertIsNotNone(short)
        self.assertTrue(padded is None or padded.strength < short.strength)

    def test_deterministic(self):
        for d in ENG_CORPUS[:10] + NON_ENG_CORPUS[:10]:
            self.assertEqual(classify_by_description("X", d), classify_by_description("X", d))

    def test_never_raises(self):
        for d in (None, "", "   ", b"\xff\xfe\x00binary\x00" * 1000, "\x00" * 50000, "日本語" * 10000, 12345,
                  "a" * 5_000_000, CODING.encode()):
            classify_by_description(None, d)
        self.assertIsNotNone(classify_by_description(None, CODING.encode()))

    def test_min_evidence_boundary(self):
        v = classify_by_description("Technologist", CODING)
        with mock.patch.object(matching, "MIN_EVIDENCE", v.strength + 0.01):
            self.assertIsNone(classify_by_description("Technologist", CODING))
        with mock.patch.object(matching, "MIN_EVIDENCE", v.strength - 0.01):
            self.assertIsNotNone(classify_by_description("Technologist", CODING))

    def test_min_distinct_terms_boundary(self):
        text = "Write code in our codebase and review pull requests."
        n = sum(1 for _, rx, _ in matching._ENG_RXS if rx.search(text))
        with mock.patch.object(matching, "MIN_DISTINCT_TERMS", n):
            self.assertIsNotNone(classify_by_description("Technologist", text))
        with mock.patch.object(matching, "MIN_DISTINCT_TERMS", n + 1):
            self.assertIsNone(classify_by_description("Technologist", text))
        self.assertIsNone(classify_by_description("Technologist", "Write code in our codebase."))

    def test_anti_signals_cancel(self):
        clean = classify_by_description("Technologist", CODING)
        mixed = classify_by_description("Technologist", CODING + "\n".join(_NON_ENG["sales"]))
        self.assertLess(mixed.strength, clean.strength)
        noisy = CODING + "\n".join(_NON_ENG["sales"] + _NON_ENG["marketing"] + _NON_ENG["support"])
        self.assertIsNone(classify_by_description("Technologist", noisy))


class TestScoreUnusual(unittest.TestCase):
    def test_unknown_without_description_asks_for_it(self):
        for t in ("Technologist", "Code Wrangler", "Platform Specialist", "Support Engineer"):
            f = score(job(t), prof())
            self.assertEqual((f.tier, f.score, f.reasons, f.needs_description),
                             ("other", 10, ["unusual title: description needed"], True), t)

    def test_excluded_titles_never_read_the_description(self):
        with mock.patch.object(matching, "classify_by_description", side_effect=AssertionError("no lookup")):
            for t in ("Account Executive", "Mechanical Engineer", "Recruiter"):
                for d in (None, CODING):
                    f = score(job(t, d), prof())
                    self.assertEqual((f.tier, f.score, f.needs_description), ("excluded", 0, False), t)

    def test_family_titles_never_read_the_description(self):
        with mock.patch.object(matching, "classify_by_description", side_effect=AssertionError("no lookup")):
            self.assertEqual(score(job("Backend Engineer", "3 years of experience"), prof()).tier, "strong")

    def test_unknown_with_engineering_description_is_scored(self):
        f = score(job("Platform Specialist", CODING + "3 years of experience."), prof())
        self.assertIn(f.tier, ("stretch", "other"))
        self.assertTrue(any(r.startswith("role inferred from the description: ") for r in f.reasons))
        self.assertTrue(f.families)
        self.assertFalse(f.needs_description)

    def test_unknown_with_non_engineering_description_is_excluded(self):
        f = score(job("Support Engineer", TICKETS), prof())
        self.assertEqual((f.tier, f.score), ("excluded", 0))
        self.assertNotEqual(score(job("Support Engineer", CODING + "3 years of experience."), prof()).tier, "excluded")
        self.assertEqual(score(job("Customer Success Engineer", TICKETS), prof()).tier, "excluded")
        self.assertEqual(score(job("Technologist", ""), prof()).tier, "excluded")

    def test_weak_verdict_caps_at_stretch_and_strong_needs_high_strength(self):
        p = prof(families=["generic"])
        j = job("Technologist", "\n".join(_ENG["backend"]) + "\n3 years of experience.")
        v = classify_by_description(j.title, j.description)
        with mock.patch.object(matching, "STRONG_VERDICT", v.strength + 0.01), \
                mock.patch.object(matching, "TIER_FLOORS", (("strong", 20), ("stretch", 10), ("other", 0))):
            capped = score(j, p)
        with mock.patch.object(matching, "STRONG_VERDICT", v.strength - 0.01), \
                mock.patch.object(matching, "TIER_FLOORS", (("strong", 20), ("stretch", 10), ("other", 0))):
            free = score(j, p)
        self.assertEqual((capped.tier, free.tier), ("stretch", "strong"))
        self.assertLessEqual(capped.score, 19)
        weak = job("Technologist", "Write code in our codebase and review pull requests. 3 years of experience.")
        self.assertLess(classify_by_description(weak.title, weak.description).strength, matching.STRONG_VERDICT)
        self.assertNotEqual(score(weak, p).tier, "strong")

    def test_score_band_follows_tier(self):
        f = score(job("Technologist", CODING + "3 years of experience."), prof(families=["generic"]))
        lo, span = matching._BANDS[f.tier]
        self.assertTrue(lo <= f.score <= lo + span)


class TestIngestHints(unittest.TestCase):
    INGEST = ["Technologist", "Code Wrangler", "Integration Specialist", "Systems Specialist",
              "Data Wizard", "Cloud Ninja", "Automation Specialist", "Technical Staff Member II", "Digital Builder"]
    DROP = ["Warehouse Associate", "Nurse", "Account Executive", "Recruiter", "Content Marketing Manager", "Office Manager",
            "Customer Support Agent", "Chef", "Delivery Driver", "Digital Marketing Specialist", "Technical Sales Lead",
            "Customer Success Manager"]

    def test_weak_hint_titles_are_ingested(self):
        for t in self.INGEST:
            self.assertTrue(weak_tech_hint(t), t)
            self.assertTrue(looks_engineering(t), t)
            self.assertTrue(is_unusual_title(t), t)

    def test_title_tables_cover_sixty_titles(self):
        t = TestTitleSignal
        self.assertGreaterEqual(len(set(t.FAMILY + t.EXCLUDED + t.UNKNOWN + self.INGEST + self.DROP)), 60)

    def test_non_technical_titles_stay_dropped(self):
        for t in self.DROP:
            self.assertFalse(looks_engineering(t), t)
            self.assertFalse(is_unusual_title(t), t)

    def test_usual_titles_are_not_unusual(self):
        for t in ("Senior Software Engineer", "Backend Developer", "DevOps Lead", "Machine Learning Scientist", "Platform Specialist",
                  "Analyst Programmer"):
            self.assertTrue(looks_engineering(t), t)
            self.assertFalse(is_unusual_title(t), t)
        for t in (None, "", "   "):
            self.assertFalse(weak_tech_hint(t))
            self.assertFalse(is_unusual_title(t))


if __name__ == "__main__":
    unittest.main()
