import re
import unittest
from pathlib import Path

from jobwatch.apply import runner

DENYLIST_JS = Path(__file__).resolve().parents[2] / "extension" / "src" / "shared" / "denylist.js"

HOSTED = ("amazonaws.com", "s3.amazonaws.com", "s3.us-east-1.amazonaws.com", "execute-api.eu-west-1.amazonaws.com",
          "notion.site", "webflow.io", "cloudfront.net", "appspot.com", "uc.r.appspot.com", "azurestaticapps.net",
          "2.azurestaticapps.net", "vercel.app", "now.sh", "ghost.io", "carrd.co", "glitch.me", "repl.co", "surge.sh",
          "fly.dev", "railway.app", "up.railway.app", "github.io", "netlify.app")
MULTI_TENANT = ("myworkdayjobs.com", "sharepoint.com", "wordpress.com", "zohorecruit.com", "zohorecruit.in", "bamboohr.com",
                "breezy.hr", "personio.de", "personio.com", "teamtailor.com", "smartrecruiters.com", "jobvite.com", "icims.com",
                "taleo.net", "successfactors.com", "oraclecloud.com", "ultipro.com", "paylocity.com", "applytojob.com", "jazz.co")


def _js_list(name):
    m = re.search(name + r" = new Set\(\((.*?)\)\.split", DENYLIST_JS.read_text(encoding="utf-8"), re.S)
    return frozenset("".join(re.findall(r'"([^"]*)"', m.group(1))).split())


class HostedSites(unittest.TestCase):
    def test_two_names_under_a_hosting_suffix_are_two_sites(self):
        for suffix in HOSTED:
            with self.subTest(suffix=suffix):
                self.assertFalse(runner._may_follow(f"https://acme.{suffix}/jobs", f"https://evil.{suffix}/apply"))

    def test_the_same_hosted_name_is_still_followed(self):
        for suffix in HOSTED:
            with self.subTest(suffix=suffix):
                self.assertTrue(runner._may_follow(f"https://acme.{suffix}/jobs", f"https://acme.{suffix}/jobs/apply"))

    def test_two_tenants_of_a_multi_tenant_job_or_site_host_are_two_sites(self):
        for suffix in MULTI_TENANT:
            with self.subTest(suffix=suffix):
                self.assertIn(suffix, runner.HOSTING_SUFFIXES)
                self.assertFalse(runner._may_follow(f"https://acme.{suffix}/jobs", f"https://evil.{suffix}/apply"))
                self.assertTrue(runner._may_follow(f"https://acme.{suffix}/jobs", f"https://acme.{suffix}/jobs/apply"))

    def test_the_supported_vendors_are_still_followed_from_any_careers_page(self):
        for there in ("https://boards.greenhouse.io/acme/jobs/1", "https://job-boards.greenhouse.io/acme/jobs/1",
                      "https://jobs.lever.co/acme/1", "https://jobs.ashbyhq.com/acme/1", "https://apply.workable.com/acme/j/1",
                      "https://acme.recruitee.com/o/x"):
            for here in ("https://acme.com/careers", "https://acme.myworkdayjobs.com/jobs", "https://acme.wordpress.com/jobs"):
                with self.subTest(here=here, there=there):
                    self.assertTrue(runner._may_follow(here, there))

    def test_country_second_levels_still_keep_one_owner_per_name(self):
        self.assertTrue(runner._may_follow("https://careers.acme.co.uk/1", "https://apply.acme.co.uk/2"))
        self.assertFalse(runner._may_follow("https://careers.acme.co.uk/1", "https://evil.co.uk/2"))


class OddCharacters(unittest.TestCase):
    def test_a_backslash_or_control_character_is_never_followed(self):
        here = "https://boards.greenhouse.io/acme/jobs/1"
        for there in ("https://evil.example\\@boards.greenhouse.io/", "https://boards.greenhouse.io\\evil",
                      "https://jobs.lever.co\n/acme/1", "https://jobs.lever.co/acme/1\t", "https://jobs.lever.co\r/acme",
                      "https://jobs.lever.co/\x00acme", "https://jobs.lever.co/acme\x7f", "https://jobs.lever.co\x1b/acme"):
            with self.subTest(there=there):
                self.assertFalse(runner._may_follow(here, there))

    def test_a_starting_address_with_one_is_not_trusted_either(self):
        self.assertFalse(runner._may_follow("https://acme.example\\@careers.acme.com/1", "https://apply.acme.com/1"))
        self.assertFalse(runner._may_follow("https://careers.acme.com/1\n", "https://careers.acme.com/2"))


class SameListsAsTheExtension(unittest.TestCase):
    def test_the_extension_carries_the_same_suffixes(self):
        self.assertEqual(_js_list("HOSTING_SUFFIXES"), runner.HOSTING_SUFFIXES)
        self.assertEqual(_js_list("SHARED_SUFFIXES"), runner.SHARED_SUFFIXES)
        self.assertFalse(runner.HOSTING_SUFFIXES & runner.SHARED_SUFFIXES)


if __name__ == "__main__":
    unittest.main()
