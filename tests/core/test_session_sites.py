"""sessions.site_key / site_for_job / address / pending give exactly what they gave before they were made cheaper (one pass per
job, the host part shared within one pending() call, a regex for the refused characters). The oracle below is the earlier code,
kept verbatim; the table covers look-alike hosts, IDN and punycode, ports, user names, IP literals, private names and odd
characters."""
from __future__ import annotations

import itertools
import unittest
from types import SimpleNamespace
from unittest import mock

from jobwatch import sessions
from jobwatch.apply import forms, runner
from jobwatch.ext import queue as ext_queue
from jobwatch.sources._common import off_limits_site


# ------------------------------------------------------------------------------------------- the earlier code (oracle)
def old_bad_chars(s):
    return any(c == "\\" or ord(c) < 32 or ord(c) == 127 for c in s)


def old_filled_vendor(host):
    return bool(host) and any(host == d or host.endswith("." + d) for ds in runner.VENDOR_DOMAINS.values() for d in ds)


def old_site_key(url):
    s = str(url or "").strip()
    if not s or old_bad_chars(s) or not ext_queue.site_url(s):
        return ""
    host = sessions._host(s)
    if not host or host.rsplit(".", 1)[-1] in sessions._PRIVATE_TLDS or old_filled_vendor(host) or sessions._feed_host(host):
        return ""
    brand = off_limits_site(host)
    if brand:
        site = sessions.SITES.get(sessions._BRANDS.get(brand, ""))
        return site.key if site is not None and any(host == h or host.endswith("." + h) for h in site.hosts) else ""
    return "host:" + runner._registrable(host)


def old_site_for_job(job):
    source = str(sessions._field(job, "source") or "")
    if source in forms.APPLY_SOURCES or source in sessions._feed_sources():
        return ""
    if source in sessions.APPLIES_ELSEWHERE:
        u = str(sessions._field(job, "apply_url") or "")
        host = sessions._host(u)
        ok = any(host == d or host.endswith("." + d) for d in sessions.APPLIES_ELSEWHERE[source])
        return old_site_key(u) if ok and not old_filled_vendor(host) else ""
    for u in (sessions._field(job, "apply_url"), sessions._field(job, "url")):
        if not u:
            continue
        if old_filled_vendor(sessions._host(u)):
            return ""
        key = old_site_key(u)
        if key:
            return key
    return ""


def old_address(job):
    key = old_site_for_job(job)
    for u in (sessions._field(job, "apply_url"), sessions._field(job, "url")):
        if key and u and old_site_key(u) == key:
            return str(u).strip()
    return ""


# ---------------------------------------------------------------------------------------------------------- the table
KNOWN = [   # (address, site) fixed by hand: these must never change
    ("https://www.linkedin.com/jobs/view/123", "linkedin"), ("https://WWW.LinkedIn.COM/jobs", "linkedin"),
    ("https://linkedin.com.evil.example/jobs", ""), ("https://www.linkedin.com.au/jobs", ""),
    ("https://www.l\u0456nkedin.com/jobs", ""), ("https://\uff4c\uff49\uff4e\uff4b\uff45\uff44\uff49\uff4e.com/", ""),
    ("https://www.linkedin\u3002com/jobs", ""), ("https://glassdoor.com.evil.example/", ""), ("https://naukri.example.com/", ""),
    ("https://angel.co/company/acme/jobs", "wellfound"), ("https://www.glassdoor.co.in/job/1", "glassdoor"),
    ("https://jobs.example.com/apply/1", "host:example.com"), ("https://xn--bcher-kva.example/", "host:xn--bcher-kva.example"),
    ("https://b\u00fccher.example/", ""),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/1", "host:acme.wd5.myworkdayjobs.com"),
    ("https://jobs.example.co.uk/x", "host:example.co.uk"), ("https://boards.greenhouse.io/acme/jobs/1", ""),
    ("https://jobs.example.com:8443/", ""), ("https://jobs.example.com:443/", ""), ("https://user@jobs.example.com/", ""),
    ("https://user:pass@jobs.example.com/", ""), ("http://jobs.example.com/", ""), ("https://192.168.1.1/", ""),
    ("https://[::1]/", ""),
    ("https://localhost/", ""), ("https://intranet.corp/", ""), ("https://example/", ""),
    ("https://jobs.example.com\\@evil.example/", ""),
    ("https://jobs.example.com/\x00", ""), ("https://jobs.example.com/\x7f", ""),
    ("https://jobs.example.com/\x1f", "host:example.com"),
    ("https://jobs.example.com/\x80", "host:example.com"), (" https://jobs.example.com/ ", "host:example.com"),
    ("https://jobs.example.com./", ""), ("https://*.example.com/", ""), ("https://jobs.example.com%2F@evil.example/", ""),
    ("", ""), (None, ""), (123, ""), (b"https://jobs.example.com/", ""),
]
MORE = [
    "https://linkedin.com/jobs", "https://linked-in.com/jobs", "https://www.linkedln.com/jobs",
    "https://xn--lnkedin-3xf.com/jobs",
    "https://www.xn--lnkedin-3xf.com/jobs", "https://in.indeed.com/viewjob?jk=1", "https://indeed.com.example.com/",
    "https://www.naukri.com/job-listings-1", "https://wellfound.com/jobs/1", "https://cutshort.io/job/1",
    "https://www.instahyre.com/job-1",
    "https://careers.acme.example.com/jobs/2", "https://careers-americas.icims.com/jobs/1/job",
    "https://a.s3.us-east-1.amazonaws.com/x",
    "https://jobs.github.io.example.com/", "https://acme.github.io/jobs", "https://job-boards.eu.greenhouse.io/acme/jobs/1",
    "https://jobs.lever.co/acme/1", "https://greenhouse.io.example.com/x", "https://acme.applytojob.com/apply/1",
    "https://app.jazz.co/x",
    "https://acme.personio.de/job/1", "https://notgreenhouse.io/x", "https://jobs.example.com:abc/", "https://10.0.0.1:8080/",
    "https://jobs.localhost/", "https://wiki.internal/", "https://printer.local/", "https://jobs.example.co.in/x",
    "https://a.b.example.com.au/", "https://foo.bar.co.za/", "https://foo.bar.com.xx/", "https://foo.bar.org.zz/",
    "\thttps://jobs.example.com/x\n", "https://JOBS.EXAMPLE.COM/", "https://www.smartrecruiters.com/acme",
    "https://jobs.smartrecruiters.com/acme/1", "javascript:alert(1)", "https:///path", "https://-bad-.example.com/",
    "https://jobs.example.com#frag", "https://jobs.example.com?x=https://www.linkedin.com/", "HTTPS://jobs.example.com/",
    "https://jobs.example.com/\u2028", "https://jobs.icims.com/jobs/1", "https://icims.com/x",
    "https://acme.taleo.net/careersection/1",
    "https://acme.successfactors.eu/career", "   ",
] + ["https://%s/x" % h for h in sessions.FEED_HOSTS] + ["https://jobs.%s/x" % h for h in sessions.FEED_HOSTS]


def jobs():
    elsewhere = next(iter(sessions.APPLIES_ELSEWHERE))
    applies = ("https://jobs.example.com/apply/1", "https://www.linkedin.com/jobs/view/9", "https://boards.greenhouse.io/acme/1",
               "http://jobs.example.com/", "", None, "https://careers-americas.icims.com/jobs/1/job",
               " https://jobs.example.com/x ")
    urls = ("https://careers.globex.example.com/jobs/1", "https://in.indeed.com/viewjob?jk=2", "https://jobs.lever.co/x/1", "",
            None, "https://jobs.example.com:8443/", "https://acme.wd5.myworkdayjobs.com/x/job/1")
    sources = ("site", "linkedin", "indeed", "workday", "greenhouse", "", elsewhere,
               "hn" if "hn" in sessions._feed_sources() else "x")
    out = [{"source": s, "apply_url": a, "url": u} for a, u, s in itertools.product(applies, urls, sources)]
    out += [SimpleNamespace(source="site", apply_url="https://jobs.example.com/a", url=""), {"url": "https://jobs.example.com/b"},
            {}]
    return out


class SiteKeys(unittest.TestCase):
    def test_known_addresses(self):
        for url, want in KNOWN:
            with self.subTest(url=url):
                self.assertEqual(sessions.site_key(url), want)
                self.assertEqual(old_site_key(url), want, "the table itself matches the earlier code")

    def test_every_address_gives_what_it_gave_before(self):
        for url in [u for u, _ in KNOWN] + MORE:
            with self.subTest(url=url):
                self.assertEqual(sessions.site_key(url), old_site_key(url))

    def test_refused_characters(self):
        for c in [chr(i) for i in range(0, 33)] + ["\x7f", "\\", "\x80", "\u00a0", "\u2028", "\ufeff", "a", "/"]:
            self.assertEqual(sessions._bad_chars("x" + c + "y"), old_bad_chars("x" + c + "y"), repr(c))

    def test_every_job_gives_the_same_site_and_address(self):
        table = jobs()
        self.assertGreater(sum(1 for j in table if old_site_for_job(j)), 50, "the table reaches real sites")
        hosts = {}
        for job in table:
            with self.subTest(job=job):
                want = (old_site_for_job(job), old_address(job))
                self.assertEqual((sessions.site_for_job(job), sessions.address(job)), want)
                self.assertEqual(sessions._site_of(job, hosts), want, "with the host part shared across the loop")

    def test_nothing_is_kept_between_calls(self):
        url = "https://careers.globex.example.com/jobs/1"
        self.assertEqual(sessions.site_key(url), "host:example.com")
        with mock.patch.dict(runner.VENDOR_DOMAINS, {"globex": ("globex.example.com",)}):
            self.assertEqual(sessions.site_key(url), "")
            self.assertEqual(sessions.site_for_job({"source": "site", "url": url}), "")
        with mock.patch.object(runner, "HOSTING_SUFFIXES", runner.HOSTING_SUFFIXES | {"example.com"}):
            self.assertEqual(sessions.site_key(url), "host:careers.globex.example.com")
        self.assertEqual(sessions.site_key(url), "host:example.com")


if __name__ == "__main__":
    unittest.main()
