from __future__ import annotations

import time
import unittest

from jobwatch import dedupe
from jobwatch.dedupe import (RANK_ATS, RANK_FEED, RANK_LEAD, ats_triple, canonical_url, dedupe_jobs, identity, index_rows,
                             job_rank, norm_company, norm_location, norm_title, rank_source)
from jobwatch.models import Job

GH = "https://job-boards.greenhouse.io/acme/jobs/{}"
UUID = "0f9c1a2b-3c4d-4e5f-8a9b-0c1d2e3f4a5b"


def ats(i, title="Backend Engineer", location="Bengaluru, India", company="Acme Corp", **kw):
    kw.setdefault("url", GH.format(i))
    kw.setdefault("apply_url", kw["url"])
    return Job(source="greenhouse", company=company, token="acme", id=str(i), title=title, location=location, **kw)


def feed(i, title="Backend Engineer", location="Bengaluru, India", company="Acme", source="remoteok", **kw):
    kw.setdefault("url", f"https://{source}.example.com/jobs/{i}")
    kw.setdefault("apply_url", kw["url"])
    return Job(source=source, company=company, token=source, id=str(i), title=title, location=location, **kw)


def row(jid, job, posted_conf="", **kw):
    d = dict(id=jid, key=job.key, source=job.source, company=job.company, title=job.title, location=job.location, url=job.url,
             apply_url=job.apply_url, remote=job.remote, posted=job.posted, posted_conf=posted_conf)
    d.update(kw)
    return d


class TestNormalise(unittest.TestCase):
    def test_company(self):
        for raw in ("Acme Corp", "Acme Corp.", "ACME, Inc.", "Acme LLC", "Acme Ltd", "Acme GmbH", "Acme Pvt. Ltd.", "Acme Co",
                    "Acme PLC", "Acme S.A.", "Acme AG", "Acmé", "The Acme Corporation", "  acme  "):
            self.assertEqual(norm_company(raw), "acme", raw)
        self.assertEqual(norm_company("Acme & Sons"), "acme and sons")
        self.assertEqual(norm_company("Inc"), "inc")
        self.assertNotEqual(norm_company("Acme Labs"), norm_company("Acme"))
        self.assertEqual(norm_company(None), "")

    def test_title_equivalents(self):
        same = [("Sr. Backend Engineer", "Senior Backend Engineer"), ("Snr Backend Engineer", "Senior Backend Engineer"),
                ("Jr Developer", "Junior Developer"), ("Software Engineer II", "Software Engineer 2"), ("SDE-2", "SDE 2"),
                ("Backend Engineer (R12345)", "Backend Engineer"), ("Backend Engineer [JR-20391]", "Backend Engineer"),
                ("Backend Engineer #4521", "Backend Engineer"), ("Backend Engineer - Remote", "Backend Engineer"),
                ("Backend Engineer (Remote)", "Backend Engineer"), ("Backend Engineer, Remote", "Backend Engineer"),
                ("Backend Engineer (Bangalore)", "Backend Engineer"), ("Backend Engineer - Berlin", "Backend Engineer"),
                ("Backend Engineer (m/f/d)", "Backend Engineer"), ("BACKEND  ENGINEER", "backend engineer"),
                ("Back-end Engineer", "Back end Engineer"), ("Ingénieur Logiciel", "Ingenieur Logiciel")]
        for a, b in same:
            self.assertEqual(norm_title(a), norm_title(b), (a, b))

    def test_title_differences_are_kept(self):
        diff = [("Senior Backend Engineer", "Backend Engineer"), ("Staff Engineer", "Senior Engineer"),
                ("Software Engineer II", "Software Engineer III"), ("Software Engineer I", "Software Engineer II"),
                ("Software Engineer (Backend)", "Software Engineer (Frontend)"), ("Junior Developer", "Developer"),
                ("Backend Engineer", "Frontend Engineer"), ("Lead Developer", "Developer"), ("C++ Developer", "C# Developer"),
                ("Remote Sensing Engineer", "Sensing Engineer"), ("Software Engineer - Payments", "Software Engineer")]
        for a, b in diff:
            self.assertNotEqual(norm_title(a), norm_title(b), (a, b))

    def test_location(self):
        self.assertEqual(norm_location("Bengaluru, Karnataka, India"), norm_location("India, Karnataka, Bangalore"))
        self.assertEqual(norm_location("Remote"), "remote")
        self.assertEqual(norm_location("Remote - USA"), norm_location("Remote (US)"))
        self.assertEqual(norm_location("Remote - USA"), norm_location("remote, united states"))
        self.assertEqual(norm_location("Anywhere"), "remote")
        self.assertEqual(norm_location("Hybrid - Pune"), norm_location("Pune"))
        self.assertEqual(norm_location(""), "")
        self.assertEqual(norm_location(None), "")
        self.assertNotEqual(norm_location("Bangalore"), norm_location("Berlin"))

    def test_urls(self):
        self.assertEqual(canonical_url("https://www.Example.com/jobs/1/?utm_source=x&gh_src=y"), canonical_url("http://example.com/jobs/1"))
        self.assertNotEqual(canonical_url("https://example.com/jobs/1"), canonical_url("https://example.com/jobs/2"))
        self.assertEqual(canonical_url(""), "")
        self.assertEqual(canonical_url("https://acme.example:99999/jobs/1"), "")
        self.assertEqual(ats_triple("https://boards.greenhouse.io/Acme/jobs/12345?gh_src=x"), ("greenhouse", "acme", "12345"))
        self.assertEqual(ats_triple("https://job-boards.greenhouse.io/acme/jobs/12345"), ("greenhouse", "acme", "12345"))
        self.assertEqual(ats_triple(f"https://jobs.lever.co/acme/{UUID}/apply"), ("lever", "acme", UUID))
        self.assertIsNone(ats_triple("https://jobs.lever.co/acme"))
        self.assertIsNone(ats_triple("https://example.com/jobs/1"))
        self.assertIsNone(ats_triple(""))

    def test_identity_accepts_job_or_row(self):
        j = ats(1, title="Sr. Backend Engineer", company="Acme Corp.")
        self.assertEqual(identity(j), identity(row(9, j)))
        self.assertEqual(identity(j), ("acme", "senior backend engineer", norm_location("Bengaluru, India")))
        self.assertEqual(identity(feed(1, title="Backend Engineer (Berlin)", location="")),
                         identity(feed(2, title="Backend Engineer", location="Berlin")))
        self.assertEqual(identity(feed(1, location="", remote=True))[2], "remote")

    def test_rank(self):
        for s in ("greenhouse", "lever", "ashby", "workday", "amazon", "radancy"):
            self.assertEqual(rank_source(s), RANK_ATS, s)
        for s in ("remoteok", "remotive", "himalayas", "arbeitnow", "jobicy", "workingnomads", "weworkremotely", "wwr", "adzuna",
                  "hn_hiring"):
            self.assertEqual(rank_source(s), RANK_FEED, s)
        self.assertEqual(rank_source("search"), RANK_LEAD)
        self.assertGreater(RANK_ATS, RANK_LEAD)
        self.assertGreater(RANK_LEAD, RANK_FEED)
        self.assertEqual(job_rank(feed(1)), RANK_FEED)
        self.assertEqual(job_rank(feed(1, apply_url=GH.format(1))), RANK_LEAD)
        self.assertEqual(job_rank(ats(1)), RANK_ATS)


class TestBatch(unittest.TestCase):
    def keys(self, jobs):
        return [j.key for j in jobs]

    def test_exact_key(self):
        r = dedupe_jobs([ats(1), ats(1), ats(2, title="Frontend Engineer")])
        self.assertEqual(self.keys(r.kept), ["greenhouse:acme:1", "greenhouse:acme:2"])
        self.assertEqual([why for _, why, _ in r.dropped], ["key"])
        self.assertEqual(r.merged, [])

    def test_same_ats_posting_from_a_feed(self):
        f = feed(7, title="Platform Specialist", company="Acme Labs", location="", apply_url="https://boards.greenhouse.io/acme/jobs/1")
        r = dedupe_jobs([f, ats(1)])
        self.assertEqual(self.keys(r.kept), ["greenhouse:acme:1"])
        self.assertEqual(r.dropped, [(f, "ats", "greenhouse:acme:1")])

    def test_same_canonical_url(self):
        a = feed(1, source="remotive", url="https://example.com/careers/42?utm_source=remotive", title="Backend Engineer")
        b = feed(2, source="jobicy", url="https://www.example.com/careers/42/", title="Back-end developer", location="Pune")
        r = dedupe_jobs([a, b])
        self.assertEqual(self.keys(r.kept), [a.key])
        self.assertEqual([why for _, why, _ in r.dropped], ["url"])

    def test_same_identity_keeps_best_source_in_first_position(self):
        other = ats(5, title="Data Engineer")
        f = feed(1, description="short", salary="$100k", posted="2026-12-01")
        a = ats(1, description=None, posted="2026-12-01T10:00:00Z", posted_conf="exact")
        r = dedupe_jobs([f, other, a])
        self.assertEqual(self.keys(r.kept), [a.key, other.key])
        kept = r.kept[0]
        self.assertEqual((kept.description, kept.salary, kept.posted), ("short", "$100k", "2026-12-01T10:00:00Z"))
        self.assertIsNone(a.description)
        self.assertEqual(r.dropped, [(f, "identity", a.key)])

    def test_fold_takes_longest_description_and_best_time(self):
        a = ats(1, description="d" * 10, posted="2026-12-01")
        f1 = feed(1, description="d" * 50, posted="2026-12-01T09:30:00Z", posted_conf="exact")
        f2 = feed(2, source="remotive", description="d" * 30, location="")
        kept = dedupe_jobs([a, f1, f2]).kept
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0].key, len(kept[0].description), kept[0].posted, kept[0].posted_conf),
                         (a.key, 50, "2026-12-01T09:30:00Z", "exact"))

    def test_ties_keep_the_first(self):
        a, b = feed(1), feed(2, source="remotive", company="ACME", title="Backend  Engineer")
        self.assertEqual(self.keys(dedupe_jobs([a, b]).kept), [a.key])
        self.assertEqual(self.keys(dedupe_jobs([b, a]).kept), [b.key])

    def test_remote_tolerance(self):
        r = dedupe_jobs([feed(1, location="Remote"), feed(2, source="remotive", location="Remote - USA")])
        self.assertEqual(len(r.kept), 1)
        r = dedupe_jobs([feed(1, location="Bangalore"), feed(2, source="remotive", location="Bengaluru, Karnataka, India")])
        self.assertEqual(len(r.kept), 1)
        r = dedupe_jobs([feed(1, location=""), feed(2, source="remotive", location="Pune")])
        self.assertEqual(len(r.kept), 1)

    def test_negatives_distinct_locations(self):
        pairs = [("Bangalore", "Berlin"), ("Bengaluru, India", "Berlin, Germany"), ("Remote - USA", "Remote - Europe"),
                 ("Remote", "Bangalore"), ("Remote - India", "Bangalore, India"), ("Pune, India", "Hyderabad, India"),
                 ("London, UK", "London, Ontario, Canada"), ("New York", "San Francisco")]
        for a, b in pairs:
            r = dedupe_jobs([ats(1, location=a), ats(2, location=b)])
            self.assertEqual(len(r.kept), 2, (a, b))
            r = dedupe_jobs([feed(1, location=a), feed(2, source="remotive", location=b)])
            self.assertEqual(len(r.kept), 2, (a, b))

    def test_negatives_titles_and_companies(self):
        pairs = [("Senior Backend Engineer", "Backend Engineer"), ("Staff Backend Engineer", "Senior Backend Engineer"),
                 ("Backend Engineer II", "Backend Engineer III"), ("Junior Backend Engineer", "Backend Engineer"),
                 ("Backend Engineer (Payments)", "Backend Engineer (Search)"), ("Backend Engineer", "Backend Engineer Intern"),
                 ("Lead Backend Engineer", "Backend Engineer"), ("Principal Engineer", "Engineer")]
        for a, b in pairs:
            r = dedupe_jobs([feed(1, title=a), feed(2, source="remotive", title=b)])
            self.assertEqual(len(r.kept), 2, (a, b))
        r = dedupe_jobs([feed(1, company="Acme"), feed(2, source="remotive", company="Acme Labs")])
        self.assertEqual(len(r.kept), 2)
        r = dedupe_jobs([feed(1, company=""), feed(2, source="remotive", company="")])
        self.assertEqual(len(r.kept), 2)

    def test_no_chain_merges_through_plain_remote(self):
        jobs = [feed(1, location="Remote - USA"), feed(2, source="remotive", location="Remote"),
                feed(3, source="jobicy", location="Remote - Europe")]
        r = dedupe_jobs(jobs)
        self.assertEqual(self.keys(r.kept), [jobs[0].key, jobs[2].key])

    def test_links_across_layers_are_joined(self):
        gh = GH.format(77)
        a = feed(1, location="Remote")
        d = feed(4, source="himalayas", title="Platform Wrangler", location="Pune", apply_url=gh)
        b = feed(2, source="remotive", location="Remote - USA", apply_url=gh + "?gh_src=x")
        r = dedupe_jobs([d, a, b])
        self.assertEqual(self.keys(r.kept), [d.key])
        self.assertEqual(sorted(w for _, w, _ in r.dropped), ["ats", "ats"])

    def test_ambiguous_plain_remote_is_not_merged(self):
        jobs = [feed(1, location="Remote - USA"), feed(2, source="remotive", location="Remote - Europe"),
                feed(3, source="jobicy", location="Remote")]
        self.assertEqual(len(dedupe_jobs(jobs).kept), 3)
        jobs = [ats(1, location="Bangalore"), ats(2, location="Berlin"), feed(3, location="")]
        self.assertEqual(len(dedupe_jobs(jobs).kept), 3)

    def test_deterministic_and_empty(self):
        jobs = [feed(i % 7, source=("remoteok", "remotive")[i % 2], title=("Backend Engineer", "Data Engineer")[i % 3 % 2],
                     location=("Pune", "Berlin", "Remote")[i % 3]) for i in range(60)] + [ats(i) for i in range(5)]
        a, b = dedupe_jobs(list(jobs)), dedupe_jobs(list(jobs))
        self.assertEqual(self.keys(a.kept), self.keys(b.kept))
        self.assertEqual([(j.key, w) for j, w, _ in a.dropped], [(j.key, w) for j, w, _ in b.dropped])
        self.assertEqual(len(a.kept) + len(a.dropped), len(jobs))
        self.assertEqual(dedupe_jobs([]), dedupe.DedupeResult([], [], []))

    def test_twenty_thousand_jobs_fast(self):
        jobs = []
        for i in range(20000):
            jobs.append(Job(source=("greenhouse", "remoteok", "lever")[i % 3], company=f"Company {i % 900}", token=f"t{i % 900}",
                            id=str(i), title=f"Backend Engineer {i % 37}", location=("Pune", "Berlin", "Remote", "")[i % 4],
                            url=f"https://example.com/{i % 15000}", apply_url=f"https://boards.greenhouse.io/t{i % 900}/jobs/{i % 12000}"))
        t0 = time.perf_counter()
        r = dedupe_jobs(jobs)
        self.assertLess(time.perf_counter() - t0, 5.0)
        self.assertEqual(len(r.kept) + len(r.dropped), 20000)


class TestExisting(unittest.TestCase):
    def test_index_rows(self):
        a = ats(1, title="Sr. Backend Engineer")
        idx = index_rows([row(10, a, posted_conf="exact"), row(11, a, key="other:key")])
        self.assertEqual(idx[("key", a.key)], 10)
        self.assertEqual(idx[("ats", "greenhouse", "acme", "1")], 10)
        self.assertEqual(idx[canonical_url(a.url)], 10)
        self.assertEqual(idx[identity(a)], 10)
        self.assertEqual(idx[("meta", 10)], (RANK_ATS, "exact"))
        self.assertEqual(idx[("key", "other:key")], 11)

    def test_feed_copy_of_stored_ats_job_is_dropped(self):
        idx = index_rows([row(10, ats(1), posted_conf="exact")])
        f = feed(1, posted="2026-12-01T10:00:00Z", posted_conf="exact")
        r = dedupe_jobs([f], idx)
        self.assertEqual((r.kept, r.merged), ([], []))
        self.assertEqual(r.dropped, [(f, "stored:identity", 10)])

    def test_stored_row_itself_is_kept(self):
        a = ats(1)
        r = dedupe_jobs([a], index_rows([row(10, a, posted_conf="exact")]))
        self.assertEqual([j.key for j in r.kept], [a.key])
        self.assertEqual((r.dropped, r.merged), ([], []))

    def test_better_source_is_an_upgrade(self):
        f = feed(1, location="Remote", url="https://remoteok.example.com/jobs/1")
        idx = index_rows([row(10, f, posted_conf="unknown")])
        a = ats(1, location="Remote - USA", description="full text", posted="2026-12-01T10:00:00Z", posted_conf="exact")
        r = dedupe_jobs([a], idx)
        self.assertEqual((r.kept, r.dropped), ([], []))
        self.assertEqual(len(r.merged), 1)
        up = r.merged[0]
        self.assertEqual((up.job_id, up.job.key), (10, a.key))
        self.assertEqual(up.fields, {"url": a.url, "apply_url": a.apply_url, "source_rank": RANK_ATS, "posted": a.posted,
                                     "posted_conf": "exact", "description": "full text"})

    def test_better_posting_time_is_an_upgrade(self):
        a = ats(1)
        idx = index_rows([row(10, a, posted_conf="inferred")])
        f = feed(1, posted="2026-12-01T10:00:00Z", posted_conf="exact", apply_url=GH.format(2))
        r = dedupe_jobs([f], idx)
        self.assertEqual([u.job_id for u in r.merged], [10])
        self.assertEqual(r.merged[0].fields["posted_conf"], "exact")
        same = feed(1, posted="2026-12-01", posted_conf="date_only")
        self.assertEqual(dedupe_jobs([same], idx).merged, [])

    def test_stored_row_seen_again_with_a_better_copy(self):
        f = feed(1)
        idx = index_rows([row(10, f, posted_conf="unknown")])
        a = ats(1, posted="2026-12-01T10:00:00Z", posted_conf="exact")
        r = dedupe_jobs([f, a], idx)
        self.assertEqual([j.key for j in r.kept], [f.key])
        self.assertEqual([(u.job_id, u.job.key) for u in r.merged], [(10, a.key)])
        self.assertEqual(r.dropped, [])

    def test_distinct_location_is_new_even_with_existing(self):
        idx = index_rows([row(10, ats(1, location="Berlin"), posted_conf="exact")])
        r = dedupe_jobs([feed(1, location="Bangalore")], idx)
        self.assertEqual((len(r.kept), r.dropped, r.merged), (1, [], []))

    def test_layers_against_existing(self):
        idx = index_rows([row(10, ats(1), posted_conf="exact"),
                          row(11, ats(2, title="Data Engineer", url="https://acme.example.com/careers/2"), posted_conf="exact")])
        by_ats = feed(5, title="Something Else", apply_url="https://boards.greenhouse.io/acme/jobs/1?gh_src=x")
        by_url = Job("search", "Other Co", "web", "9", "Other Title", url="https://www.acme.example.com/careers/2/?utm_source=x")
        by_key = ats(1, title="Renamed", location="Berlin")
        r = dedupe_jobs([by_ats, by_url], idx)
        self.assertEqual([why for _, why, _ in r.dropped], ["stored:ats", "stored:url"])
        r = dedupe_jobs([by_ats, by_url, by_key], idx)
        self.assertEqual([why for _, why, _ in r.dropped], ["ats", "stored:url"])
        self.assertEqual(([j.key for j in r.kept], r.merged), ([by_key.key], []))


if __name__ == "__main__":
    unittest.main()
