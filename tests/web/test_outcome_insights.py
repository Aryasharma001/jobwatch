"""The "What gets replies" card on the Applications page (views/applications.py, routes/applications.py), built from stored rows: the
numbers per group, the empty states, the honesty text, hostile data and the CSS coverage."""
from __future__ import annotations

import html
import re
import sqlite3
from datetime import datetime, timedelta
from unittest import mock

from jobwatch import outcomes, record

from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_applications import assert_classes_styled, table_job_ids
from tests.web.ui.lint import assert_clean_page, assert_no_injection, hostile

CAVEAT = "Only outcomes you record are counted. Replies you did not record show as no reply."


def card(body: str) -> str:
    return body.split('id="apps-insights"', 1)[1].split("</section>", 1)[0]


def tables(region: str) -> dict:
    out = {}
    for t in re.findall(r"<table[^>]*>.*?</table>", region, re.S):
        caption = html.unescape(re.search(r"<caption>(.*?)</caption>", t, re.S).group(1))
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", t.split("<tbody>", 1)[1], re.S)
        out[caption] = [[html.unescape(re.sub(r"<[^>]+>", "", c)) for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)] for r in rows]
    return out


class InsightBase(WebBase):
    def setUp(self):
        super().setUp()
        self.base = datetime.now()
        self.n = 0

    def applied(self, title="Backend Engineer", source="greenhouse", company="Acme Corp", days=20, outcome="", score=None,
                status="SUBMITTED", variant="") -> int:
        self.n += 1
        jid = self.add_job(self.n, "%s %d" % (title, self.n), source=source, company=company)
        self.store.set_application(jid, status, "sent")
        when = (self.base - timedelta(days=days)).isoformat(timespec="seconds")
        self.store._conn.execute("UPDATE applications SET time=? WHERE job_id=?", (when, jid))
        if score is not None:
            self.store._conn.execute("UPDATE jobs SET score=? WHERE id=?", (score, jid))
        if outcome:
            self.store.set_outcome(jid, outcome)
        if variant:
            row = record.answer_row("Resume/CV", "/home/test/resume.pdf", "resume file (%s)" % variant, True, True, "file")
            self.store.add_application_event(jid, "server", "answer_summary", record.summary_text([row]), record.summary_data([row]))
        return jid

    def many(self, n: int, **kw) -> list:
        return [self.applied(**kw) for _ in range(n)]

    def seed(self) -> None:
        self.many(4, outcome="interview", score=95)
        self.many(2, outcome="offer", score=95)
        self.many(6, outcome="rejected", score=95)
        self.many(12, score=95)
        self.many(1, title="Platform Engineer", source="lever", outcome="rejected", score=75)
        self.many(11, title="Platform Engineer", source="lever", score=75)
        self.many(3, title="Senior Engineer", source="ashby", outcome="rejected", score=40)
        self.many(1, title="Senior Engineer", source="ashby", score=40)


class CardNumbers(InsightBase):
    def test_a_group_with_enough_applications_shows_its_rate_and_a_small_one_says_too_few(self):
        self.seed()
        s, h, body = self.get("/applications")
        self.assertEqual(s, 200)
        assert_clean_page(body)
        text = card(body)
        self.assertIn("What gets replies", body)
        self.assertIn("<strong class=\"fig\">16</strong> of <strong class=\"fig\">40</strong> applications have an outcome recorded.", text)
        self.assertIn(CAVEAT, text)
        t = tables(text)
        self.assertEqual(list(t), ["Fit (as scored now)", "Fit score (as scored now)", "Source", "Applications sent per week"])
        self.assertEqual(t["Fit (as scored now)"], [["Strong fit", "24", "12", "6", "50% (12 of 24)"], ["Stretch", "12", "1", "0", "8% (1 of 12)"],
                                    ["Other", "4", "3", "0", "too few to say"]])
        self.assertEqual(t["Fit score (as scored now)"], [["90+", "24", "12", "6", "50% (12 of 24)"], ["70-79", "12", "1", "0", "8% (1 of 12)"],
                                          ["Below 70", "4", "3", "0", "too few to say"]])
        self.assertEqual(t["Source"], [["greenhouse", "24", "12", "6", "50% (12 of 24)"], ["lever", "12", "1", "0", "8% (1 of 12)"],
                                       ["ashby", "4", "3", "0", "too few to say"]])
        self.assertEqual(t["Applications sent per week"][0], ["All applications", "40", "16", "6", "40% (16 of 40)"])
        self.assertEqual(t["Applications sent per week"][1:],
                         [["Weeks with 25 or more sent (1 week)", "40", "16", "6", "40% (16 of 40)"]])
        self.assertNotIn("Resume", t)

    def test_new_and_withdrawn_applications_are_not_in_the_rate(self):
        self.many(10, outcome="rejected")
        self.many(7, days=2)
        self.many(3, outcome="withdrawn")
        self.many(2, source="lever", days=1)
        t = tables(card(self.get("/applications")[2]))
        self.assertEqual(t["Fit (as scored now)"], [["Strong fit", "22", "10", "0", "100% (10 of 10)"]])
        self.assertEqual(t["Source"][0], ["greenhouse", "20", "10", "0", "100% (10 of 10)"])
        self.assertEqual(t["Source"][1], ["lever", "2", "0", "0", "too few to say"])

    def test_a_reply_on_a_new_application_does_not_raise_the_rate(self):
        self.many(10, days=30)
        self.many(5, days=2, outcome="rejected")
        self.many(15, days=2)
        text = card(self.get("/applications")[2])
        self.assertIn("<strong class=\"fig\">5</strong> of <strong class=\"fig\">30</strong> applications have an outcome recorded.", text)
        t = tables(text)
        self.assertEqual(t["Fit (as scored now)"], [["Strong fit", "30", "0", "0", "0% (0 of 10)"]])
        self.assertEqual(t["Applications sent per week"][0], ["All applications", "30", "0", "0", "0% (0 of 10)"])
        plain = re.sub(r"<[^>]+>", " ", text)
        self.assertIn("Applications sent less than 10 days ago are left out of the rates, whatever is recorded on them: 20 now, "
                      "5 of them with a reply recorded.", plain)
        self.assertIn("out of the applications sent at least 10 days ago that you did not withdraw", plain)

    def test_a_job_that_is_not_scored_or_not_engineering_is_in_its_own_tier_group_and_still_in_the_other_tables(self):
        self.many(20, outcome="rejected")
        self.many(2, title="Sales Manager", outcome="rejected")
        t = tables(card(self.get("/applications")[2]))
        self.assertEqual([r[0] for r in t["Fit (as scored now)"]], ["Strong fit", "Not scored"])
        self.assertEqual(t["Fit (as scored now)"][1], ["Not scored", "2", "2", "0", "too few to say"])
        self.assertEqual(t["Source"][0][:2], ["greenhouse", "22"])
        self.assertEqual(t["Applications sent per week"][0][:2], ["All applications", "22"])

    def test_an_application_marked_not_interested_with_nothing_recorded_is_left_out(self):
        self.seed()
        jid = self.applied()
        self.store.reject_job(jid)
        text = card(self.get("/applications")[2])
        self.assertIn("of <strong class=\"fig\">40</strong> applications", text)
        self.assertEqual(tables(text)["Fit (as scored now)"][0][1], "24")

    def test_unconfirmed_counts_as_applied_and_queued_or_needs_you_do_not(self):
        self.many(20, status="UNCONFIRMED", outcome="rejected")
        self.many(3, status="NEEDS_HUMAN")
        self.many(3, status="QUEUED")
        text = card(self.get("/applications")[2])
        self.assertIn("<strong class=\"fig\">20</strong> of <strong class=\"fig\">20</strong>", text)

    def test_the_resume_table_appears_only_when_a_variant_is_in_the_log(self):
        self.many(12, variant="Backend", outcome="rejected")
        self.many(6, variant="default resume")
        self.many(4)
        t = tables(card(self.get("/applications")[2]))
        self.assertEqual(list(t), ["Fit (as scored now)", "Fit score (as scored now)", "Source", "Resume", "Applications sent per week"])
        self.assertEqual(t["Resume"], [["Backend", "12", "12", "0", "100% (12 of 12)"], ["default resume", "6", "0", "0", "too few to say"],
                                       ["Not recorded", "4", "0", "0", "too few to say"]])

    def test_the_card_sits_below_the_list_and_every_filter_view_keeps_it(self):
        self.seed()
        for path in ("/applications", "/applications?status=SUBMITTED", "/applications?outcome=rejected"):
            body = self.get(path)[2]
            assert_clean_page(body)
            self.assertGreater(body.index('id="apps-insights"'), body.index('class="ledger-wrap"'), path)
            self.assertEqual(len(tables(card(body))), 4, path)
        self.assertEqual(len(table_job_ids(self.get("/applications")[2])), 40)

    def test_the_card_does_not_need_any_new_css(self):
        self.seed()
        self.many(3, variant="Backend")
        assert_classes_styled(self, self.get("/applications")[2])


class CardWording(InsightBase):
    def test_the_numbers_come_with_the_caveat_the_rule_and_no_advice(self):
        self.seed()
        text = card(self.get("/applications")[2])
        plain = re.sub(r"<[^>]+>", " ", text)
        self.assertIn(CAVEAT, plain)
        self.assertIn("Reply rate counts Interview, Offer and Rejected as replies, out of the applications sent at least 10 days ago "
                      "that you did not withdraw.", plain)
        self.assertIn("A group with fewer than %d of them shows too few to say." % outcomes.MIN_GROUP, plain)
        self.assertIn("Fewer than 10 applications sent at least 10 days ago and not withdrawn", text)
        self.assertIn("they do not say why one group differs from another", plain)
        for word in ("best", "worst", "should", "recommend", "better", "improve", "try ", "winner", "top "):
            self.assertNotIn(word, plain.lower(), word)

    def test_the_fit_tables_and_the_resume_table_carry_their_caveats(self):
        self.seed()
        text = card(self.get("/applications")[2])
        self.assertIn("Fit and fit score are as jobs are scored now. Changing your profile re-scores every stored job, so they can "
                      "differ from the score when you applied.", text)
        self.assertEqual(text.count("as jobs are scored now"), 1)
        self.assertLess(text.index("<caption>Fit score (as scored now)</caption>"), text.index("as jobs are scored now"))
        self.assertLess(text.index("as jobs are scored now"), text.index("<caption>Source</caption>"))
        self.assertNotIn("keeps only the newest entries", text)
        self.many(3, variant="Backend")
        text = card(self.get("/applications")[2])
        self.assertIn("The resume is read from each application&#x27;s log, which keeps only the newest entries, so Not recorded "
                      "leans toward older applications.", text)
        self.assertLess(text.index("<caption>Resume</caption>"), text.index("keeps only the newest entries"))
        self.assertLess(text.index("keeps only the newest entries"), text.index("<caption>Applications sent per week</caption>"))

    def test_follow_up_off_still_shows_the_card_and_names_the_days_it_used(self):
        self.seed()
        self.store.set_setting("followup_days", "0")
        body = self.get("/applications")[2]
        self.assertNotIn("No reply yet", body.split('class="apps__outcomes"', 1)[1].split("</p>", 1)[0])
        self.assertIn("sent at least 10 days ago", card(body))

    def test_the_waiting_days_follow_the_follow_up_setting(self):
        self.seed()
        self.store.set_setting("followup_days", "21")
        text = card(self.get("/applications")[2])
        self.assertIn("sent at least 21 days ago", text)
        self.assertEqual(tables(text)["Fit (as scored now)"][0], ["Strong fit", "24", "0", "0", "too few to say"])
        self.assertIn("Applications sent less than 21 days ago are left out of the rates, whatever is recorded on them: 40 now, "
                      "16 of them with a reply recorded.", re.sub(r"<[^>]+>", " ", text))

    def test_nothing_applied_shows_no_card(self):
        for page in ("/applications", "/applications?status=SUBMITTED"):
            self.assertNotIn("What gets replies", self.get(page)[2])
        self.many(3, status="QUEUED")
        self.many(2, status="NEEDS_HUMAN")
        body = self.get("/applications")[2]
        self.assertNotIn("What gets replies", body)
        self.assertNotIn("apps-insights", body)

    def test_fewer_than_twenty_applications_show_a_sentence_and_no_table(self):
        self.many(19, outcome="rejected")
        body = self.get("/applications")[2]
        assert_clean_page(body)
        text = card(body)
        self.assertIn("<strong class=\"fig\">19</strong> of <strong class=\"fig\">19</strong> applications have an outcome recorded.", text)
        self.assertIn(CAVEAT, text)
        self.assertIn("Too few applications to compare yet.", text)
        self.assertIn("This view starts at 20 applications.", text)
        self.assertIn("Interview, Offer, Rejected or Withdrawn on the job&#x27;s page, under After applying.", text)
        self.assertNotIn("<table", text)
        self.many(1, outcome="rejected")
        self.assertIn("<table", card(self.get("/applications")[2]))

    def test_one_application_reads_as_one(self):
        self.applied()
        text = card(self.get("/applications")[2])
        self.assertIn("<strong class=\"fig\">0</strong> of <strong class=\"fig\">1</strong> application has an outcome recorded.", text)

    def test_twenty_applications_with_no_outcome_show_how_to_record_one(self):
        self.many(25)
        body = self.get("/applications")[2]
        assert_clean_page(body)
        text = card(body)
        self.assertIn("<strong class=\"fig\">0</strong> of <strong class=\"fig\">25</strong> applications have an outcome recorded.", text)
        self.assertIn(CAVEAT, text)
        self.assertIn("No outcome is recorded yet.", text)
        self.assertIn("under After applying", text)
        self.assertNotIn("<table", text)
        assert_classes_styled(self, body)

    def test_only_withdrawn_outcomes_still_count_as_recorded(self):
        self.many(25, outcome="withdrawn")
        text = card(self.get("/applications")[2])
        self.assertIn("<strong class=\"fig\">25</strong> of <strong class=\"fig\">25</strong>", text)
        self.assertEqual(tables(text)["Fit (as scored now)"], [["Strong fit", "25", "0", "0", "too few to say"]])


class CardEscaping(InsightBase):
    def test_hostile_source_company_and_resume_label_stay_text(self):
        evil = hostile("src")
        self.many(12, source=evil, company=hostile("co"), variant=hostile("res"), outcome="rejected")
        self.many(10, source="lever", variant="Backend")
        body = self.get("/applications")[2]
        assert_clean_page(body)
        assert_no_injection(body)
        self.assertNotIn(HOSTILE, body)
        t = tables(card(body))
        self.assertEqual(t["Source"][0][0], evil)
        self.assertEqual(t["Resume"][0][0], hostile("res"))
        self.assertIn("src &lt;script&gt;alert(1)&lt;/script&gt;", card(body))
        assert_classes_styled(self, body)

    def test_nothing_in_the_card_is_a_link_or_a_form(self):
        self.seed()
        text = card(self.get("/applications")[2])
        self.assertNotIn("<a ", text)
        self.assertNotIn("<form", text)
        self.assertNotIn("href=", text)


class CardFailure(InsightBase):
    def page_without_card(self):
        s, _h, body = self.get("/applications")
        self.assertEqual(s, 200)
        assert_clean_page(body)
        self.assertNotIn("What gets replies", body)
        self.assertNotIn("apps-insights", body)
        self.assertEqual(len(table_job_ids(body)), 22)

    def test_a_failing_query_leaves_the_card_out_and_the_page_stays(self):
        self.many(22, outcome="rejected")
        self.assertIn("What gets replies", self.get("/applications")[2])
        with mock.patch.object(self.store, "applied_for_insights", side_effect=sqlite3.OperationalError("database is locked")):
            self.page_without_card()

    def test_a_failing_calculation_leaves_the_card_out_and_the_page_stays(self):
        self.many(22, outcome="rejected")
        with mock.patch.object(outcomes, "insights", side_effect=ValueError("bad row")):
            self.page_without_card()
