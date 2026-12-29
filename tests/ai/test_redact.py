"""ai/redact.py: contact details, addresses and ids are removed; everything else is kept."""
from __future__ import annotations

import unittest

from jobwatch.ai.redact import redact


class Redact(unittest.TestCase):
    def test_removed(self):
        rows = [
            ("Mail test@example.com today", "Mail today"),
            ("test [at] example.com", ""),
            ("Call +1 555 0100", "Call"),
            ("Phone: 555 0100", "Phone:"),
            ("Mobile no. 555-010-0199", "Mobile no."),
            ("(555) 010-0199 any time", "any time"),
            ("+91 98765 43210", ""),
            ("See https://example.com/test-user and www.example.com", "See and"),
            ("linkedin.com/in/testuser | github.com/testuser", ""),
            ("Portfolio: testuser.github.io", "Portfolio:"),
            ("12 Main Street, Springfield", ""),
            ("221B Baker St, London", ""),
            ("Springfield, IL 62704", ""),
            ("Address: somewhere", ""),
            ("Flat 302, Sunrise Apartments, HSR Layout", ""),
            ("#45, 2nd Cross, Indiranagar", ""),
            ("PIN 560102", "PIN"),
            ("Account 123456789012", "Account"),
            ("Tax id ABCDE1234F", "Tax id"),
        ]
        for text, want in rows:
            with self.subTest(text=text):
                self.assertEqual(redact(text), want)

    def test_kept(self):
        rows = [
            "Software Engineer, Acme Corp (2019 - 2023)",
            "Worked 2019-2021, then 2021 - present at Globex",
            "Built REST APIs with Node.js/Express and ASP.NET/C# for 3 years",
            "Led 3 Cross-functional teams across the Public Sector and the Supreme Court",
            "Volunteered 2 years at St. Mary's school",
            "Served 1,000,000 requests a day; p99 under 120 ms",
            "Python 3.11, Go 1.22, Kubernetes 1.29, versions 1.2.3",
            "Started 01/02/2020, AWS EC2, S3 and RDS",
            "Skills: Go, Kafka, PostgreSQL, gRPC",
        ]
        for text in rows:
            with self.subTest(text=text):
                self.assertEqual(redact(text), text)

    def test_a_resume_header(self):
        text = ("Test User\ntest@example.com | +1 555 0100 | linkedin.com/in/testuser\n12 Main Street, Springfield\n\n"
                "Experience\nSoftware Engineer, Acme Corp (2019 - 2023): 3 years of Go")
        out = redact(text, private=["Test User", "Test", "User"])
        self.assertEqual(out, "Experience\nSoftware Engineer, Acme Corp (2019 - 2023): 3 years of Go")
        for gone in ("Test", "User", "example.com", "555", "Main Street"):
            self.assertNotIn(gone, out)
        self.assertIn("Test User", redact(text), "a name is removed only when the caller names it")

    def test_private_values_are_whole_words(self):
        self.assertEqual(redact("Ann worked on the Annual report", private=["Ann"]), "worked on the Annual report")

    def test_never_raises(self):
        self.assertEqual(redact(None), "")
        self.assertEqual(redact(12345678), "")
        self.assertEqual(redact("ok", private=[None, "", "x"]), "ok")


if __name__ == "__main__":
    unittest.main()
