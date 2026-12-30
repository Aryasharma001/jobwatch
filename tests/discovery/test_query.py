from __future__ import annotations

import unittest

from jobwatch.discovery.boards import GOOGLE_MAX_WORDS, google_words
from jobwatch.discovery.query import ATS_DOMAINS, DEFAULT_ATS, WINDOWS, Query, build_queries, careers_queries
from jobwatch.sources._common import OFF_LIMITS, off_limits_site

OFF_DOMAINS = ["linkedin.com", "indeed.com", "naukri.com", "glassdoor.com", "instahyre.com", "wellfound.com", "cutshort.io",
               "angel.co"]
INDIAN = ["keka.com", "zohorecruit.in", "zohorecruit.com", "kula.ai", "darwinbox.in", "turbohire.co", "freshteam.com",
          "apply.workable.com"]


class Windows(unittest.TestCase):
    def test_buckets_are_ordered_and_sized(self):
        self.assertEqual(list(WINDOWS), ["1h", "3h", "6h", "12h", "24h", "72h", "week", "month"])
        self.assertEqual(WINDOWS["1h"], 3600)
        self.assertEqual((WINDOWS["3h"], WINDOWS["6h"], WINDOWS["12h"]), (3 * 3600, 6 * 3600, 12 * 3600))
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


class CareersSearches(unittest.TestCase):
    def test_three_searches_global_indian_and_company_pages_each_under_googles_word_limit(self):
        got = careers_queries("backend engineer", "Pune")
        self.assertEqual([label for label, _q in got], ["Job systems", "Indian job systems", "Company careers pages"])
        for _label, q in got:
            self.assertLessEqual(google_words(q), GOOGLE_MAX_WORDS, q)
            self.assertTrue(q.startswith('"backend engineer" Pune ('), q)
        world, india, pages = (q for _l, q in got)
        for d in ("boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com", "myworkdayjobs.com"):
            self.assertIn("site:" + d, world)
        for d in INDIAN:
            self.assertIn("site:" + d, india)
        self.assertIn("(site:careers.* OR site:*/careers/*", pages)
        self.assertIn("-site:builtin.com", pages)
        self.assertNotIn("-site:", world + india)

    def test_long_words_split_a_group_and_every_site_stays_covered(self):
        words, place = " ".join("w%d" % i for i in range(30)), "New Delhi National Capital Region India"
        got = careers_queries(words, place)
        self.assertEqual([label for label, _q in got],
                         ["Job systems 1", "Job systems 2", "Indian job systems", "Company careers pages"])
        for label, q in got:
            self.assertLessEqual(google_words(q), GOOGLE_MAX_WORDS, (label, q))
            self.assertIn('"w0 w1 w2 w3 w4 w5 w6 w7 w8 w9" "New Delhi National Capital"', q, "words are cut to fit")
        world = " ".join(q for label, q in got if label.startswith("Job systems"))
        for key in ("greenhouse", "lever", "ashby", "smartrecruiters", "workday", "rippling", "gem", "recruitee", "teamtailor",
                    "bamboohr"):
            for d in ATS_DOMAINS[key]:
                self.assertIn("site:" + d, world)

    def test_phrases_and_own_quotes(self):
        self.assertTrue(careers_queries("SRE", "")[0][1].startswith("SRE ("))
        self.assertTrue(careers_queries('"data engineer" OR analyst', "San Francisco")[0][1]
                        .startswith('"data engineer" OR analyst "San Francisco" ('))

    def test_no_words_or_an_off_limits_site_gives_none(self):
        self.assertEqual(careers_queries("", "Pune"), [])
        self.assertEqual(careers_queries("  ", "Pune"), [])
        self.assertEqual(careers_queries("www.linkedin.com", "Pune"), [])
        for _l, q in careers_queries("backend engineer", "naukri.com"):
            self.assertEqual(off_limits_site(q), "", q)

    def test_word_count_is_what_google_counts(self):
        self.assertEqual(google_words('"backend engineer" Pune (site:a.com OR site:b.com) -site:c.com'), 7)
        self.assertEqual(google_words(""), 0)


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
