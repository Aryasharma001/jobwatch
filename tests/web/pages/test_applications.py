"""Applications page (views/applications.py, routes/applications.py): the ledger on the preview scenarios, the status filter against the
store, counts, the summary line, UNCONFIRMED wording, CSV, pages of view.PER_PAGE rows, hostile data and the CSS coverage of every
class the page emits."""
from __future__ import annotations

import re
import time
import unittest

from jobwatch import engine
from jobwatch.models import APP_STATUSES, Profile
from jobwatch.web.ui.components import STATUS_LABELS
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import applications as view

from tests.web.helpers import HOSTILE, WebBase, mk_job
from tests.web.test_preview import Preview
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile
from tests.web.ui.test_css import bundle, strip_comments


def assert_classes_styled(test: unittest.TestCase, html: str) -> None:
    css = strip_comments(bundle())
    used = {c for m in re.findall(r'\sclass="([^"]*)"', html) for c in m.split()}
    missing = sorted(c for c in used if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))
    test.assertEqual(missing, [], "classes with no rule in the css bundle")


def table_job_ids(html: str) -> list:
    """Job ids linked from the ledger body, in order."""
    if 'class="ledger-wrap"' not in html:
        return []
    region = html.split('class="ledger-wrap"', 1)[1].split("</table>", 1)[0]
    return [int(i) for i in re.findall(r'<td><a href="/job/(\d+)"', region)]


class ApplicationsPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = Preview("full").__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.p.__exit__(None, None, None)

    def test_every_filter_page_is_clean_and_equals_the_legacy_result(self):
        for status in ("",) + tuple(APP_STATUSES):
            path = "/applications?status=" + status
            s, _h, body = self.p.get(path)
            self.assertEqual(s, 200, path)
            assert_clean_page(body)
            self.assertNotIn(" style=", body)
            expect = [r["job_id"] for r in self.p.store.list_applications(status=status or None)
                      if status or r["status"] != "NOT_INTERESTED"]
            self.assertEqual(table_job_ids(body), expect, path)

    def test_chip_counts_are_the_real_counts_and_one_chip_is_current(self):
        by = engine.queue_sets(self.p.store).chips
        body = self.p.get("/applications?status=SUBMITTED")[2]
        chips = re.findall(r'<a href="(/applications(?:\?status=[^"]*)?)" class="chip chip--link"( aria-current="true")?>'
                           r'<span>([^<]*)</span><span class="chip__count">(\d+)</span>', body)
        self.assertEqual(len(chips), len(STATUS_LABELS) + 1)
        self.assertEqual([c[0] for c in chips if c[1]], ["/applications?status=SUBMITTED"])
        self.assertEqual(int(chips[0][3]), sum(n for s, n in by.items() if s != "NOT_INTERESTED"))
        for href, _cur, _label, n in chips[1:]:
            self.assertEqual(int(n), by.get(href.split("=")[1], 0), href)

    def test_unconfirmed_is_never_called_submitted_and_carries_the_hint(self):
        body = self.p.get("/applications?status=UNCONFIRMED")[2]
        self.assertIn("Not confirmed", body)
        self.assertIn("Check the confirmation email or the employer", body)
        self.assertNotIn(">Submitted</span>", body.split('class="ledger-wrap"', 1)[1])

    def test_needs_you_rows_are_marked_as_attention(self):
        body = self.p.get("/applications?status=NEEDS_HUMAN")[2]
        self.assertIn('<tr class="is-attention">', body)

    def test_csv_button_and_endpoint(self):
        body = self.p.get("/applications?status=")[2]
        self.assertIn('href="/applications.csv"', body)
        self.assertIn("Download CSV", body)
        s, h, csv_body = self.p.get("/applications.csv")
        self.assertEqual(s, 200)
        self.assertIn("text/csv", h["content-type"])
        self.assertIn('filename="jobwatch-applications.csv"', h["content-disposition"])
        self.assertTrue(csv_body.lstrip("﻿").startswith("time,company,title"))

    def test_unknown_or_hostile_status_is_ignored(self):
        everything = table_job_ids(self.p.get("/applications?status=")[2])
        for q in ("bogus", "%3Cscript%3Ealert(1)%3C%2Fscript%3E"):
            s, _h, body = self.p.get("/applications?status=" + q)
            self.assertEqual(s, 200)
            self.assertEqual(table_job_ids(body), everything)
            self.assertNotIn("<script>alert(1)", body)

    def test_the_awkward_dummy_rows_stay_escaped(self):
        body = self.p.get("/applications?status=")[2]
        assert_no_injection(body, expect_amp=False)

    def test_lane_stamps_show_the_verdict_of_the_job(self):
        body = self.p.get("/applications?status=")[2]
        self.assertTrue(any(w in body for w in ("You click Submit", ">Auto<", "Apply yourself")))

    def test_every_class_used_is_styled(self):
        assert_classes_styled(self, self.p.get("/applications?status=")[2])


class ApplicationsOtherScenariosTest(unittest.TestCase):
    def test_empty_scenario_shows_the_empty_state_and_empty_filters_offer_all(self):
        with Preview("empty") as p:
            body = p.get("/applications?status=")[2]
            assert_clean_page(body)
            self.assertIn("No applications yet.", body)
            self.assertIn("Download CSV", body)
            self.assertNotIn("<table", body)
            assert_classes_styled(self, body)
            filtered = p.get("/applications?status=SUBMITTED")[2]
            assert_clean_page(filtered)
            self.assertIn("No applications with the status Submitted.", filtered)
            self.assertIn('href="/applications?status="', filtered)

    def test_fresh_scenario_renders(self):
        with Preview("fresh") as p:
            s, _h, body = p.get("/applications?status=")
            self.assertEqual(s, 200)
            assert_clean_page(body)


class ApplicationsViewTest(unittest.TestCase):
    ctx = Ctx(token="tok", path="/applications")

    def test_columns_stamps_and_numbers(self):
        # "auto-submitted": a submit by jobwatch (a SUBMITTED row with any other note now reads Marked applied by you)
        rows = (view.AppRow(5, "Backend Engineer", "Acme Corp", "Remote", "SUBMITTED", "auto-submitted", "2026-12-13 09:00",
                            "https://example.com/x", "auto", "Standard form", "strong", 87.0),
                view.AppRow(6, "Role", "Acme Corp", status="NEEDS_HUMAN"),
                view.AppRow(7, "Old", "Acme Corp", status="SKIPPED", tier="excluded", score=0))
        vm = view.ApplicationsVM(rows, "", {"SUBMITTED": 1, "NEEDS_HUMAN": 1, "SKIPPED": 1},
                                 today=view.Today("since 22:00", 1, 10, {"sent_confirmed": 1}), submitted_week=3)
        out = str(view.render(self.ctx, vm))
        assert_clean_page(out)
        for head in ("Company", "Role", "Status", "Lane", "Fit", "When", "Actions"):
            self.assertIn(">%s</th>" % head, out)
        for gone in ("Note", "Posting", "Outcome"):     # Note and Posting are folded into Role and Company: no sideways scroll
            self.assertNotIn(">%s</th>" % gone, out)
        self.assertRegex(out, r'<td><a href="/job/5">Backend Engineer</a><span class="apps__loc">Remote</span>'
                              r'<span class="apps__note">auto-submitted</span></td>')
        self.assertRegex(out, r'<td><span class="apps__company">Acme Corp</span><span class="apps__posting"><a [^>]*'
                              r'href="https://example.com/x"')
        self.assertIn('<th scope="col" class="num">Fit</th>', out)
        self.assertIn('<td class="num"><span title="Strong fit">87</span></td>', out)
        self.assertIn('<span class="stamp stamp--ok" title="jobwatch can fill this form: Standard form">Auto</span>', out)
        self.assertIn('<tr class="is-attention">', out)
        self.assertIn('<tr class="is-muted">', out)
        # "today" is the cap day, named by its start (was: "1 submitted today", a calendar day the daily limit does not use)
        self.assertIn('Since 22:00: <strong class="fig">1</strong> applied, as the daily limit of 10 counts them '
                      '(<strong class="fig">1</strong> sent and confirmed by the site', out)
        self.assertIn('<strong class="fig">3</strong> submitted in the last 7 days', out)

    def test_missing_job_id_renders_the_title_without_a_link(self):
        out = str(view.render(self.ctx, view.ApplicationsVM((view.AppRow(0, "No link"),))))
        self.assertIn("<span>No link</span>", out)
        self.assertNotIn('href="/job/0"', out)

    def test_unsafe_posting_url_is_dropped(self):
        out = str(view.render(self.ctx, view.ApplicationsVM((view.AppRow(1, "T", url="javascript:alert(1)"),))))
        self.assertNotIn("javascript:", out)
        self.assertNotIn("data-open", out)


class ApplicationsRoutesTest(WebBase):
    def test_summary_counts_only_submitted_today_and_this_week(self):
        a, b, c, d = (self.add_job(i, "Backend Engineer %d" % i) for i in range(1, 5))
        for jid, status in ((a, "SUBMITTED"), (b, "SUBMITTED"), (c, "UNCONFIRMED"), (d, "SUBMITTED")):
            self.store.set_application(jid, status, "n")
        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 20 * 86400))
        with self.store._tx() as db:
            db.execute("UPDATE applications SET time=? WHERE job_id=?", (old, d))
        body = self.get("/applications?status=")[2]
        # counts.today_counts: the cap day (today here, all-day hours); SUBMITTED and UNCONFIRMED both count as applied
        self.assertIn('Today: <strong class="fig">3</strong> applied', body)
        self.assertIn('<strong class="fig">0</strong> sent and confirmed by the site, <strong class="fig">2</strong> marked as '
                      'applied by you, <strong class="fig">1</strong> sent but not confirmed', body)
        self.assertIn('<strong class="fig">2</strong> submitted in the last 7 days', body)
        self.assertIn("Not confirmed", body)

    def test_filter_keeps_the_summary_over_all_applications(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "SUBMITTED", "n")
        other = self.add_job(2, "Platform Engineer")
        self.store.set_application(other, "NEEDS_HUMAN", "x")
        body = self.get("/applications?status=NEEDS_HUMAN")[2]
        self.assertIn('Today: <strong class="fig">1</strong> applied', body)
        self.assertEqual(table_job_ids(body), [other])

    def test_verdict_comes_from_the_job(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_verdict(jid, "alert", "cannot fill this site")
        self.store.set_application(jid, "ERROR", "boom")
        body = self.get("/applications?status=")[2]
        self.assertIn('<span class="stamp stamp--signal" title="cannot fill this site">Apply yourself</span>', body)

    def test_hostile_strings_in_every_field_stay_escaped(self):
        jid = self.add_job(1, hostile("title"), company=hostile("co"), location=hostile("loc"))
        self.store.set_application(jid, "UNCONFIRMED", hostile("note"))
        body = self.get("/applications?status=")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        assert_no_injection(self.get("/applications?status=UNCONFIRMED")[2])

    def test_csv_matches_the_store_export_and_stays_get_only(self):
        jid = self.add_job(1, "Backend Engineer")
        self.store.set_application(jid, "SUBMITTED", "done")
        s, h, body = self.get("/applications.csv")
        self.assertEqual(s, 200)
        self.assertIn("Backend Engineer", body)
        self.assertIn("attachment", h["Content-Disposition"])
        self.assertEqual(self.post("/applications")[0], 404)


CHIP = re.compile(r'href="/applications\?status=(\w*)" class="chip chip--link"(?: aria-current="true")?><span>[^<]+</span>'
                  r'<span class="chip__count">(\d+)</span>')


def pager_of(html: str) -> str:
    return html.split('<nav class="pager"', 1)[1].split("</nav>", 1)[0] if '<nav class="pager"' in html else ""


class ApplicationsPagesTest(WebBase):
    """view.PER_PAGE rows to a page, newest activity first; the chips count every row; the pager keeps the status filter."""

    def many(self, n: int, status: str = "SUBMITTED", start: int = 1) -> list:
        jobs = [mk_job(i, "Backend Engineer %d" % i) for i in range(start, start + n)]
        ids = self.store.upsert_jobs(jobs, [self.match.score(j, Profile()) for j in jobs])
        for jid in ids:
            self.store.set_application(jid, status, "n")
        return ids

    def test_a_hundred_to_a_page_newest_first_and_the_chips_count_every_row(self):
        self.assertEqual(view.PER_PAGE, 100)
        newest = list(reversed(self.many(180) + self.many(50, "NEEDS_HUMAN", start=181)))
        first = self.get("/applications?status=")[2]
        assert_clean_page(first)
        assert_classes_styled(self, first)
        self.assertEqual(table_job_ids(first), newest[:100])
        chips = {k or "": int(n) for k, n in CHIP.findall(first)}
        self.assertEqual((chips[""], chips["SUBMITTED"], chips["NEEDS_HUMAN"]), (230, 180, 50))
        nav = pager_of(first)
        self.assertIn("page 1 of 3", nav)
        self.assertIn('href="/applications?status=&amp;page=2"', nav)
        self.assertNotIn("Previous page", nav)
        second = self.get("/applications?status=&page=2")[2]
        self.assertEqual(table_job_ids(second), newest[100:200])
        self.assertEqual({k or "": int(n) for k, n in CHIP.findall(second)}, chips)
        nav = pager_of(second)
        self.assertIn('href="/applications?status="', nav)
        self.assertIn('href="/applications?status=&amp;page=3"', nav)
        last = self.get("/applications?status=&page=3")[2]
        self.assertEqual(table_job_ids(last), newest[200:])
        self.assertNotIn("Next page", pager_of(last))
        for past in ("4", "99", "100000000000"):
            status, _, body = self.get("/applications?status=&page=" + past)
            self.assertEqual(status, 200, past)
            self.assertEqual(table_job_ids(body), newest[200:], past)
            self.assertIn("page 3 of 3", pager_of(body), past)
        for odd in ("abc", "0", "-2", "", "1.5"):
            self.assertEqual(table_job_ids(self.get("/applications?status=&page=" + odd)[2]), newest[:100], odd)

    def test_the_status_filter_is_kept_with_the_page_and_the_row_actions_return_to_it(self):
        newest = list(reversed(self.many(150, "NEEDS_HUMAN")))
        self.many(5, start=151)
        first = self.get("/applications?status=NEEDS_HUMAN")[2]
        self.assertEqual(table_job_ids(first), newest[:100])
        self.assertIn('href="/applications?status=NEEDS_HUMAN&amp;page=2"', pager_of(first))
        second = self.get("/applications?status=NEEDS_HUMAN&page=2")[2]
        self.assertEqual(table_job_ids(second), newest[100:])
        nav = pager_of(second)
        self.assertIn('href="/applications?status=NEEDS_HUMAN"', nav)
        self.assertNotIn("Next page", nav)
        self.assertIn('name="next" value="/applications?status=NEEDS_HUMAN&amp;page=2"', second)
        self.assertNotIn('name="next" value="/applications?status=NEEDS_HUMAN"', second)
        self.assertIn('name="next" value="/applications?status=NEEDS_HUMAN"', first)

    def test_one_page_has_no_pager_and_a_page_number_on_an_empty_list_is_no_error(self):
        status, _, body = self.get("/applications?status=&page=4")
        self.assertEqual(status, 200)
        self.assertIn("No applications yet.", body)
        self.assertEqual(pager_of(body), "")
        self.many(100)
        self.assertEqual(pager_of(self.get("/applications?status=")[2]), "")
        self.many(1, start=101)
        self.assertIn("page 1 of 2", pager_of(self.get("/applications?status=")[2]))

    def test_the_csv_stays_complete(self):
        self.many(130)
        rows = self.get("/applications.csv")[2].strip().splitlines()
        self.assertEqual(len(rows), 1 + 130)


if __name__ == "__main__":
    unittest.main()
