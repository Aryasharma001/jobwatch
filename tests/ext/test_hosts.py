"""The extension holds install-time access to the sites of the vendors jobwatch applies to by itself, so a fresh install never
sets a job aside for a site access click on them. The manifest list is derived from sites.site_levels and must not drift."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from jobwatch import sites
from jobwatch.apply import forms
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
        self.assertEqual(sorted(sites.EXTENSION_HOSTS), doing)
        pages = [sample(s) for s in doing if s != "recruitee"]
        pages += [sample("recruitee", "https://acmecorp.recruitee.com/o/backend-engineer"),
                  sample("lever", "https://jobs.eu.lever.co/acmecorp/1001")]
        for job in pages:
            url = queue.offer_url(job)
            self.assertTrue(queue.site_url(url), url)
            self.assertTrue(any(covers(p, queue.host(url)) for p in self.patterns), url)

    def test_no_pattern_is_a_never_automated_site_or_wider_than_one_vendor(self):
        for p in self.patterns:
            self.assertRegex(p, r"^https://\*\.[a-z0-9-]+\.[a-z]{2,}/\*$")
            host = p[len("https://*."):-2]
            self.assertEqual(off_limits_site("https://" + host), "", p)
            self.assertEqual(queue.off_limits_url("https://jobs." + host + "/"), "", p)
        self.assertEqual(len(set(self.patterns)), len(self.patterns))
        self.assertEqual(sorted(sites.EXTENSION_HOSTS), sorted(forms.APPLY_SOURCES))


if __name__ == "__main__":
    unittest.main()
