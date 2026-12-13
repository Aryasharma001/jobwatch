from __future__ import annotations

import unittest
from urllib.parse import parse_qs, urlparse

from jobwatch.discovery.links import ENGINES, coarsen, engine_url, link_outs
from jobwatch.discovery.query import WINDOWS

HOSTS = {"google": "www.google.com", "duckduckgo": "duckduckgo.com", "bing": "www.bing.com", "brave": "search.brave.com"}
Q = '("Backend Engineer" OR "C++ Developer") site:jobs.lever.co "São Paulo" & more'

EXPECTED = {
    "google": {"1h": ("tbs", "qdr:h1"), "4h": ("tbs", "qdr:h4"), "8h": ("tbs", "qdr:h8"), "12h": ("tbs", "qdr:h12"),
               "24h": ("tbs", "qdr:d"), "48h": ("tbs", "qdr:h48"), "72h": ("tbs", "qdr:h72"), "week": ("tbs", "qdr:w"),
               "month": ("tbs", "qdr:m"), "year": ("tbs", "qdr:y")},
    "duckduckgo": {w: ("df", v) for w, v in {"1h": "d", "4h": "d", "8h": "d", "12h": "d", "24h": "d", "48h": "w", "72h": "w",
                                             "week": "w", "month": "m", "year": "y"}.items()},
    "bing": {w: ("filters", f'ex1:"{v}"') for w, v in {"1h": "ez1", "4h": "ez1", "8h": "ez1", "12h": "ez1", "24h": "ez1",
                                                       "48h": "ez2", "72h": "ez2", "week": "ez2", "month": "ez3"}.items()},
    "brave": {w: ("tf", v) for w, v in {"1h": "pd", "4h": "pd", "8h": "pd", "12h": "pd", "24h": "pd", "48h": "pw", "72h": "pw",
                                        "week": "pw", "month": "pm", "year": "py"}.items()},
}


class EngineUrls(unittest.TestCase):
    def test_every_engine_and_window(self):
        for engine in ENGINES:
            for window in WINDOWS:
                url = engine_url(engine, Q, window)
                exp = EXPECTED[engine].get(window)
                if exp is None:
                    self.assertIsNone(url, (engine, window))
                    continue
                p = urlparse(url)
                self.assertEqual(p.scheme, "https")
                self.assertEqual(p.netloc, HOSTS[engine])
                qs = parse_qs(p.query)
                self.assertEqual(qs["q"], [Q], (engine, window))
                self.assertEqual(qs[exp[0]], [exp[1]], (engine, window))

    def test_brave_link_names_the_web_tab_and_paths(self):
        self.assertTrue(engine_url("brave", "x", "24h").startswith("https://search.brave.com/search?q=x&source=web&tf=pd"))
        self.assertTrue(engine_url("google", "x", "1h").startswith("https://www.google.com/search?q=x&"))
        self.assertTrue(engine_url("duckduckgo", "x", "week").startswith("https://duckduckgo.com/?q=x&"))
        self.assertTrue(engine_url("bing", "x", "month").startswith("https://www.bing.com/search?q=x&"))

    def test_encoding(self):
        url = engine_url("google", Q, "24h")
        raw = url.split("?", 1)[1]
        for bad in (" ", '"', "&more", "ã"):
            self.assertNotIn(bad, raw.split("&tbs=")[0])
        self.assertIn("C%2B%2B", raw)
        self.assertIn("%26+more", raw)
        self.assertIn("S%C3%A3o", raw)
        self.assertIn("ex1%3A%22ez1%22", engine_url("bing", "x", "24h"))

    def test_coarsen(self):
        self.assertEqual(coarsen("google", "4h"), "4h")
        self.assertEqual(coarsen("bing", "1h"), "24h")
        self.assertEqual(coarsen("bing", "48h"), "week")
        self.assertIsNone(coarsen("bing", "year"))
        self.assertEqual(coarsen("duckduckgo", "72h"), "week")
        self.assertEqual(coarsen("brave", "month"), "month")
        with self.assertRaises(ValueError):
            coarsen("yahoo", "24h")
        with self.assertRaises(ValueError):
            coarsen("google", "2h")

    def test_off_limits_or_empty_query_has_no_link(self):
        self.assertIsNone(engine_url("google", '"Engineer" site:linkedin.com', "24h"))
        self.assertIsNone(engine_url("google", "  ", "24h"))


class LinkOuts(unittest.TestCase):
    def test_query_major_engine_minor_with_effective_window(self):
        links = link_outs(["Backend Engineer"], ats=["lever", "ashby"], window="48h", engines=("google", "bing"))
        self.assertEqual([(l.ats_key, l.engine, l.window) for l in links],
                         [("lever", "google", "48h"), ("lever", "bing", "week"), ("ashby", "google", "48h"), ("ashby", "bing", "week")])
        self.assertEqual(links[0].label, "lever on Google, past 48h")
        self.assertEqual(links[1].label, "lever on Bing, past week (closest to 48h)")
        for l in links:
            self.assertEqual(urlparse(l.url).netloc, HOSTS[l.engine])

    def test_engine_without_bucket_is_skipped(self):
        links = link_outs(["Backend Engineer"], ats=["lever"], window="year")
        self.assertEqual([l.engine for l in links], ["google", "duckduckgo", "brave"])

    def test_unknown_engine(self):
        with self.assertRaises(ValueError):
            link_outs(["Backend Engineer"], engines=("google", "yahoo"))

    def test_off_limits_never_linked(self):
        links = link_outs(["Backend Engineer"], ats=["linkedin.com", "indeed.com", "lever"], extra=["site:wellfound.com"])
        self.assertEqual({l.ats_key for l in links}, {"lever"})
        for l in links:
            for name in ("linkedin", "indeed", "wellfound"):
                self.assertNotIn(name, l.url)


if __name__ == "__main__":
    unittest.main()
