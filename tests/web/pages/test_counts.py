"""The dashboard's two count panels ("Where your jobs went", "Where your applications stand") say one number under each label they
share (counts.shared_counts), even when engine.coverage and engine.apply_stats count those labels differently."""
from __future__ import annotations

import re
import unittest

from jobwatch import counts, engine
from jobwatch.web.routes import dashboard as dr
from jobwatch.web.views import dashboard as dv

from tests.web.helpers import WebBase


def labelled(section_html: str, label: str) -> int:
    m = re.search(r"<strong>(\d+)</strong> %s</" % re.escape(label), section_html)
    if m is None:
        raise AssertionError("no row %r in the panel" % label)
    return int(m.group(1))


def panel(body: str, sid: str) -> str:
    return body.split('id="%s"' % sid, 1)[1].split("</section>", 1)[0]


# the coverage panel names a row that is a counts bucket in counts.LABELS words (routes/dashboard.COVERAGE_BUCKETS), the
# other rows in engine.COVERAGE_ROWS words
COVERAGE_LABELS = {k: counts.LABELS[dr.COVERAGE_BUCKETS[k]] if k in dr.COVERAGE_BUCKETS else label
                   for k, label, _h in engine.COVERAGE_ROWS}
STATS_LABELS = {k: label for k, label, _n, _h in dv.DID_ROWS}


class SharedCountsUnit(unittest.TestCase):
    def test_shared_rows_take_the_apply_stats_number_and_drop_a_stale_site_split(self):
        cov = [{"key": "by_you", "label": "submitted by you", "count": 6, "href": "", "extra": ()},
               {"key": "unfillable", "label": "on sites jobwatch cannot fill", "count": 67, "href": "", "extra": (("example.com", 67),)},
               {"key": "ready", "label": "ready now", "count": 45, "href": "", "extra": ()}]
        stats = {"by_you": 12, "alert_only": 32, "auto_submitted": 0}
        out = {r["key"]: r for r in counts.shared_counts(stats, cov)}
        self.assertEqual((out["by_you"]["count"], out["unfillable"]["count"], out["ready"]["count"]), (12, 32, 45))
        self.assertEqual(out["unfillable"]["extra"], ())
        self.assertEqual(cov[0]["count"], 6, "the engine's rows are not changed in place")

    def test_missing_sides(self):
        self.assertIsNone(counts.shared_counts({"by_you": 1}, None))
        rows = [{"key": "by_you", "count": 4}]
        self.assertEqual(counts.shared_counts(None, rows), rows)

    def test_every_shared_pair_is_a_real_row_and_a_real_stat(self):
        for cov_key, stat_key in counts.SHARED:
            self.assertIn(cov_key, COVERAGE_LABELS)
            self.assertIn(stat_key, STATS_LABELS)


class DashboardPanelsAgree(WebBase):
    def test_both_panels_show_one_number_per_shared_label(self):
        by_hand = self.add_job(1, "Backend Engineer", token="t1", company="Globex")
        self.store.set_job_state(by_hand, "applied_manually")
        self.store.set_application(by_hand, "SUBMITTED", "marked as applied by you", via="you")
        alert = self.add_job(2, "Backend Developer", token="t2", company="Initech")
        self.store.set_verdict(alert, "alert", "apply yourself (the site needs an account)")
        self.add_job(3, "Senior Engineer", token="t3", company="Firm 1")
        self.store.set_verdict(self.store.list_jobs(q="Senior", limit=1)[0]["id"], "alert", "apply yourself")
        cov = {r["key"]: r["count"] for r in engine.coverage(self.store)}
        stats = engine.apply_stats(self.store)
        self.assertNotEqual(cov["by_you"], stats["by_you"], "precondition: the engine counts these two differently")
        _, _, body = self.get("/")
        jobs_went, stand = panel(body, "dash-coverage"), panel(body, "stats-card")
        for cov_key, stat_key in counts.SHARED:
            a, b = labelled(jobs_went, COVERAGE_LABELS[cov_key]), labelled(stand, STATS_LABELS[stat_key])
            self.assertEqual(a, b, "%s / %s" % (cov_key, stat_key))
            self.assertEqual(b, int(stats[stat_key]), stat_key)
        self.assertEqual(labelled(stand, STATS_LABELS["by_you"]), 1)


if __name__ == "__main__":
    unittest.main()
