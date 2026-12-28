"""The extension holds install-time access to the sites of the vendors jobwatch applies to by itself, so a fresh install never
sets a job aside for a site access click on them. The manifest list is derived from sites.site_levels and must not drift."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from jobwatch import sites
from jobwatch.apply import forms, runner
from jobwatch.ext import queue
from jobwatch.sources._common import off_limits_site

MANIFEST = Path(__file__).resolve().parents[2] / "extension" / "manifest.json"
LOCAL = "http://127.0.0.1:8765/*"


def covers(pattern: str, host: str) -> bool:
    m = re.fullmatch(r"https://(\*\.)?([a-z0-9.-]+)/\*", pattern)
    if not m:
        return False
    base = m.group(2)
    return host == base or (bool(m.group(1)) and host.endswith("." + base))


def sample(source: str, url: str = "") -> dict:
    return {"source": source, "token": "acmecorp", "job_id": "1001", "url": url, "apply_url": url}


class InstallTimeHosts(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.patterns = sites.extension_host_patterns()

    def test_the_manifest_lists_exactly_the_derived_patterns(self):
        self.assertEqual(self.manifest["host_permissions"], [LOCAL] + self.patterns)
        self.assertEqual(self.manifest["optional_host_permissions"], ["https://*/*"])

    def test_every_vendor_that_applies_or_fills_by_itself_is_covered(self):
        doing = sorted(k for r in sites.site_levels() if r.level in (sites.APPLIES, sites.FILLS) for k in r.sources)
        self.assertEqual(sorted(set(sites.EXTENSION_HOSTS) | set(sites.TENANT_HOSTS)), doing)
        self.assertFalse(set(sites.EXTENSION_HOSTS) & set(sites.TENANT_HOSTS))
        pages = [sample(s) for s in sites.EXTENSION_HOSTS if s != "recruitee"]
        pages += [sample("recruitee", "https://acmecorp.recruitee.com/o/backend-engineer"),
                  sample("lever", "https://jobs.eu.lever.co/acmecorp/1001")]
        for job in pages:
            url = queue.offer_url(job)
            self.assertTrue(queue.site_url(url), url)
            self.assertTrue(any(covers(p, queue.host(url)) for p in self.patterns), url)

    def test_a_vendor_on_one_subdomain_per_company_gets_no_install_time_access(self):
        links = {"breezy": "https://acmecorp.breezy.hr/p/1001-backend-engineer",
                 "teamtailor": "https://acmecorp.teamtailor.com/jobs/1001-backend-engineer",
                 "personio": "https://acmecorp.jobs.personio.de/job/1001",
                 "pinpoint": "https://acmecorp.pinpointhq.com/en/postings/00000000-0000-4000-8000-000000001001",
                 "keka": "https://acmecorp.keka.com/careers/jobdetails/1001",
                 "freshteam": "https://acmecorp.freshteam.com/jobs/1001/backend-engineer",
                 "jobvite": "https://jobs.jobvite.com/acmecorp/job/1001",
                 "jazzhr": "https://acmecorp.applytojob.com/apply/1001ABCD/Backend-Engineer"}
        self.assertEqual(set(links), set(sites.TENANT_HOSTS))
        for source, domain in sites.TENANT_HOSTS.items():
            self.assertIn(domain, runner.HOSTING_SUFFIXES, source)
            url = queue.offer_url(sample(source, links[source]))
            self.assertTrue(queue.site_url(url), url)
            self.assertTrue(queue.host(url).endswith("." + domain), url)
            self.assertFalse(any(covers(p, queue.host(url)) for p in self.patterns), url)
            self.assertFalse(runner._may_follow("https://acmecorp.%s/jobs" % domain, "https://other.%s/apply" % domain))

    def test_no_pattern_is_a_never_automated_site_or_wider_than_one_vendor(self):
        for p in self.patterns:
            self.assertRegex(p, r"^https://\*\.[a-z0-9-]+\.[a-z]{2,}/\*$")
            host = p[len("https://*."):-2]
            self.assertEqual(off_limits_site("https://" + host), "", p)
            self.assertEqual(queue.off_limits_url("https://jobs." + host + "/"), "", p)
        self.assertEqual(len(set(self.patterns)), len(self.patterns))
        self.assertEqual(sorted(set(sites.EXTENSION_HOSTS) | set(sites.TENANT_HOSTS)), sorted(forms.APPLY_SOURCES))


if __name__ == "__main__":
    unittest.main()
