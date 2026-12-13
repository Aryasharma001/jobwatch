from __future__ import annotations

import unittest

from jobwatch.discovery.query import ATS_DOMAINS, DEFAULT_ATS, WINDOWS, Query, build_queries
from jobwatch.sources._common import OFF_LIMITS, off_limits_site

OFF_DOMAINS = ["linkedin.com", "indeed.com", "naukri.com", "glassdoor.com", "instahyre.com", "wellfound.com", "cutshort.io",
               "angel.co"]


class Windows(unittest.TestCase):
    def test_buckets_are_ordered_and_sized(self):
        self.assertEqual(list(WINDOWS), ["1h", "4h", "8h", "12h", "24h", "48h", "72h", "week", "month", "year"])
        self.assertEqual(WINDOWS["1h"], 3600)
        self.assertEqual(WINDOWS["24h"], 86400)
        self.assertEqual(WINDOWS["week"], 7 * 86400)
        self.assertEqual(sorted(WINDOWS.values()), list(WINDOWS.values()))

    def test_unknown_window_or_remote_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_queries(["Backend Engineer"], window="2h")
        with self.assertRaises(ValueError):
            build_queries(["Backend Engineer"], remote="maybe")

    def test_window_is_carried_on_each_query(self):
        qs = build_queries(["Backend Engineer"], ats=["lever"], window="week")
        self.assertEqual(qs, [Query('"Backend Engineer" site:jobs.lever.co', "lever", "week")])


class Combining(unittest.TestCase):
    def test_titles_are_quoted_or_combined_and_deduped(self):
        qs = build_queries(["Backend Engineer", " platform  engineer ", "backend engineer", ""], ats=["greenhouse"])
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0].text, '("Backend Engineer" OR "platform engineer") '
                                     '(site:boards.greenhouse.io OR site:job-boards.greenhouse.io)')
        self.assertEqual(qs[0].ats_key, "greenhouse")

    def test_one_query_per_ats_key_in_given_order(self):
        qs = build_queries(["SRE"], ats=["ashby", "lever", "ashby"])
        self.assertEqual([q.ats_key for q in qs], ["ashby", "lever"])

    def test_default_set_and_determinism(self):
        a = build_queries(["Backend Engineer"])
        self.assertEqual([q.ats_key for q in a], list(DEFAULT_ATS))
        self.assertEqual(a, build_queries(["Backend Engineer"]))

    def test_location_extra_and_remote_modes(self):
        base = dict(ats=["lever"], location="San Francisco", extra=("python", "-intern"))
        inc = build_queries(["Backend Engineer"], remote="include", **base)[0].text
        self.assertEqual(inc, '"Backend Engineer" site:jobs.lever.co "San Francisco" python -intern')
        self.assertTrue(build_queries(["Backend Engineer"], remote="only", **base)[0].text.endswith(" remote"))
        exc = build_queries(["Backend Engineer"], remote="exclude", **base)[0].text
        self.assertTrue(exc.endswith(" -remote"))
        self.assertNotIn(" remote", exc)

    def test_wildcard_groups_exclude_aggregators_only_when_asked(self):
        on = build_queries(["Backend Engineer"], ats=["careers"])[0].text
        off = build_queries(["Backend Engineer"], ats=["careers"], exclude_boards=False)[0].text
        self.assertIn("(site:careers.* OR site:*/careers/* OR site:*/career/*)", on)
        self.assertIn("-site:builtin.com", on)
        self.assertNotIn("-site:", off)
        self.assertNotIn("-site:", build_queries(["Backend Engineer"], ats=["lever"])[0].text)

    def test_raw_domain_key_and_unknown_key(self):
        qs = build_queries(["Backend Engineer"], ats=["careers.acme.example", "nosuchats"])
        self.assertEqual([q.ats_key for q in qs], ["careers.acme.example"])
        self.assertIn("site:careers.acme.example", qs[0].text)

    def test_no_titles_no_queries(self):
        self.assertEqual(build_queries([]), [])
        self.assertEqual(build_queries(["  ", '""']), [])


class Chunking(unittest.TestCase):
    def test_long_title_lists_are_split_under_max_len(self):
        titles = [f"Backend Engineer Level {i}" for i in range(40)]
        qs = build_queries(titles, ats=["greenhouse", "careers"], max_len=300)
        self.assertGreater(len(qs), 2)
        for q in qs:
            self.assertLessEqual(len(q.text), 300, q.text)
        for key in ("greenhouse", "careers"):
            covered = " ".join(q.text for q in qs if q.ats_key == key)
            for t in titles:
                self.assertIn(f'"{t}"', covered)

    def test_long_site_groups_are_split_too(self):
        qs = build_queries(["Backend Engineer"], ats=["other_ats"], max_len=160)
        self.assertGreater(len(qs), 1)
        for q in qs:
            self.assertLessEqual(len(q.text), 160)
        joined = " ".join(q.text for q in qs)
        for d in ATS_DOMAINS["other_ats"]:
            self.assertIn(f"site:{d}", joined)


class OffLimits(unittest.TestCase):
    def test_registry_has_no_off_limits_domain(self):
        for key, domains in ATS_DOMAINS.items():
            for d in domains:
                self.assertEqual(off_limits_site(d), "", (key, d))
                self.assertFalse(any(lab in OFF_LIMITS for lab in d.lower().split(".")), d)

    def test_off_limits_never_emitted_even_if_requested(self):
        qs = build_queries(["Backend Engineer", "Engineer linkedin.com/jobs"], ats=list(ATS_DOMAINS) + OFF_DOMAINS +
                           ["linkedin", "indeed", "wellfound"], location="www.naukri.com", extra=["site:glassdoor.com", "python"],
                           window="1h")
        self.assertTrue(qs)
        for q in qs:
            self.assertEqual(off_limits_site(q.text), "", q.text)
            for name in ("linkedin", "indeed", "naukri", "glassdoor", "instahyre", "wellfound", "cutshort", "angel.co"):
                self.assertNotIn(name, q.text.lower())
        self.assertNotIn("linkedin.com", [q.ats_key for q in qs])


if __name__ == "__main__":
    unittest.main()
