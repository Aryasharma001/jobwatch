"""Only one plain https site is ever offered to the extension: it asks the user for a host permission from the job's URL."""
from __future__ import annotations

import unittest

from jobwatch.ext import queue

from tests.ext.test_next import NextBase

GOOD = ("https://jobs.example.com/apply", "HTTPS://Jobs.EXAMPLE.com/apply", "https://xn--bcher-kva.example/apply",
        "https://careers.acme.co.uk/jobs/1?src=x#form")
BAD = ("https://*/apply", "https://*.example.com/apply", "https://exa*mple.com/apply", "https://1.2.3.4/apply",
       "https://[::1]/apply", "https://0x7f.1/apply", "https://jobs.example.com:8443/apply", "https://jobs.example.com:/apply",
       "https://jobs.example.com:443/apply", "https://user@jobs.example.com/apply", "https://user:pw@jobs.example.com/apply",
       "https://evil.example\\@jobs.example.com/apply", "https://localhost/apply", "https://app.localhost/apply",
       "https://intranet/apply", "https://example.com./apply", "https://bücher.example/apply",
       "https://" + "a" * 64 + ".example.com/apply", "https://" + "abcdefghi." * 25 + "example.com/apply",
       "http://jobs.example.com/apply", "ftp://jobs.example.com/apply", "jobs.example.com/apply", "", None)


class SiteUrl(unittest.TestCase):
    def test_plain_https_sites_pass(self):
        for url in GOOD:
            with self.subTest(url=url):
                self.assertTrue(queue.site_url(url))

    def test_wildcards_ips_ports_userinfo_and_odd_hosts_fail(self):
        for url in BAD:
            with self.subTest(url=url):
                self.assertFalse(queue.site_url(url))


class OfferedJobs(NextBase):
    def test_queue_add_refuses_a_job_whose_page_is_not_one_plain_site(self):
        for i, url in enumerate(("https://*/apply", "https://*.example.com/apply", "https://1.2.3.4/apply",
                                 "https://jobs.example.com:8443/apply", "http://jobs.example.com/apply"), start=10):
            with self.subTest(url=url):
                self.assertFalse(queue.add(self.store, self.add_url_job(i, url)))
        self.assertEqual(queue.list(self.store), [])
        self.assertTrue(queue.add(self.store, self.add_url_job(30, "https://jobs.example.com/apply")))

    def test_next_never_hands_out_a_wildcard_host_even_if_it_is_already_queued(self):
        bad = [self.add_url_job(10, "https://*/apply"), self.add_url_job(11, "https://user@jobs.example.com/apply")]
        good = self.add_url_job(12, "https://jobs.example.com/apply")
        self.store.set_setting(queue.QUEUE_KEY, bad + [good])
        self.assertEqual(self.ext("GET", "/api/ext/next")[2]["job"]["id"], good)
        self.assertIsNone(self.ext("GET", "/api/ext/next")[2]["job"])


if __name__ == "__main__":
    unittest.main()
