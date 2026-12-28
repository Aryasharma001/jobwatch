"""Lever / Workable / Recruitee form readers against fixtures recorded from real public pages (neutral fake data)."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import forms
from jobwatch.models import Job
from tests.apply._common import FIXTURES, load_fixture

LEVER_HTML = (FIXTURES / "html" / "lever_form.html").read_text(encoding="utf-8")
CARD = "cards[11111111-0000-4000-8000-000000000001]"
CARD2 = "cards[11111111-0000-4000-8000-000000000002]"


class LeverParseTests(unittest.TestCase):
    def setUp(self):
        self.form = forms.parse_lever(LEVER_HTML)
        self.qs = {q.label: q for q in self.form}

    def test_standard_fields(self):
        self.assertEqual(self.qs["Full name"].name, "name")
        self.assertTrue(self.qs["Full name"].required)
        self.assertEqual(self.qs["Resume/CV"].kind, "file")
        self.assertEqual(self.qs["Resume/CV"].name, "resume")
        self.assertEqual(self.qs["Current company"].name, "org")
        self.assertEqual(self.qs["LinkedIn URL"].name, "urls[LinkedIn]")
        self.assertFalse(self.qs["LinkedIn URL"].required)
        loc = self.qs["Current location"]
        self.assertEqual((loc.kind, loc.widget, loc.required), ("text", "lever-location", True))

    def test_custom_cards(self):
        self.assertEqual(self.qs["Current CTC"].name, CARD + "[field0]")
        exp = self.qs["Expected CTC"]
        self.assertEqual((exp.kind, exp.widget), ("select", ""))
        self.assertEqual(exp.options[0], "< 10 LPA")                       # entity decoded, "Select..." placeholder dropped
        self.assertNotIn("Select...", exp.options)
        radio = self.qs["Are you able to work from our Bengaluru office 3 days a week?"]
        self.assertEqual((radio.kind, radio.widget, radio.options, radio.required), ("select", "radio", ["Yes", "No"], True))
        boxes = self.qs["Will you now or in the future require visa sponsorship?"]
        self.assertEqual((boxes.kind, boxes.widget), ("multiselect", "checkboxes"))
        self.assertTrue(boxes.required)                                     # only the label's ✱ says so (as on the real page)
        self.assertEqual(self.qs["Why do you want to work at Acme Corp?"].kind, "textarea")

    def test_optional_extras_left_out(self):
        labels = set(self.qs)
        self.assertNotIn("Pronouns", labels)
        self.assertNotIn("Gender", labels)                                  # optional EEO survey
        self.assertFalse(any(q.name.startswith("consent[") for q in self.form))   # marketing opt-in
        self.assertNotIn("LinkedIn profile", labels)                        # "Apply with LinkedIn" button, no control
        self.assertFalse(any(q.name in ("accountId", "h-captcha-response", "selectedLocation") for q in self.form))

    def test_captcha_meta(self):
        self.assertEqual(self.form.meta["captcha"], "hcaptcha-invisible")

    def test_page_without_form_raises(self):
        with self.assertRaises(RuntimeError):
            forms.parse_lever("<html><title>Not found – 404 error</title></html>")


class CaptchaKindTests(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(forms.captcha_from_html("<style>.g-recaptcha div{display:block}</style>"), "")    # CSS only
        self.assertEqual(forms.captcha_from_html('<div class="g-recaptcha" data-sitekey="x"></div>'), "recaptcha-checkbox")
        self.assertEqual(forms.captcha_from_html('<div class="g-recaptcha" data-size="invisible"></div>'), "recaptcha-invisible")
        self.assertEqual(forms.captcha_from_html('<div class="h-captcha"></div><script>hcaptcha.execute(id)</script>'),
                         "hcaptcha-invisible")
        self.assertEqual(forms.captcha_from_html('<div class="h-captcha"></div>'), "hcaptcha-checkbox")
        self.assertEqual(forms.captcha_from_html('<div class="cf-turnstile"></div>'), "turnstile-invisible")


class WorkableParseTests(unittest.TestCase):
    def setUp(self):
        self.form = forms.parse_workable(load_fixture("workable_form.json"))
        self.qs = {q.label: q for q in self.form}

    def test_fields(self):
        self.assertEqual(self.qs["First name"].name, "firstname")
        self.assertEqual(self.qs["Resume"].kind, "file")
        self.assertEqual(self.qs["Github profile"].kind, "textarea")
        self.assertEqual(self.qs["Are you eligible to work in the country you are applying?"].kind, "bool")
        notice = self.qs["Notice period / availability"]
        self.assertEqual((notice.kind, notice.options[1]), ("select", "2 weeks"))          # surrounding spaces stripped
        self.assertEqual(self.qs["Start date"].kind, "other")

    def test_groups_and_privacy_policy(self):
        self.assertNotIn("Education", self.qs)                               # optional profile group left out
        self.assertEqual(self.qs["Experience"].kind, "other")               # required group goes to the human
        pp = self.qs["I have read and agree to the privacy policy"]
        self.assertEqual((pp.kind, pp.name, pp.required), ("checkbox", "privacy_policy", True))

    def test_empty_form_raises(self):
        with self.assertRaises(RuntimeError):
            forms.parse_workable([])


class RecruiteeParseTests(unittest.TestCase):
    def setUp(self):
        self.d = load_fixture("recruitee_offers.json")

    def test_standard_fields_follow_the_option_switches(self):
        qs = {q.label: q for q in forms.parse_recruitee(self.d, "4000001")}
        self.assertEqual(qs["Full name"].name, "candidate.name")
        self.assertEqual(qs["Email address"].name, "candidate.email")
        self.assertTrue(qs["Phone number"].required)
        self.assertEqual((qs["CV or resume"].kind, qs["CV or resume"].required), ("file", True))
        self.assertFalse(qs["Cover letter"].required)
        self.assertNotIn("Photo", qs)

    def test_open_questions(self):
        form = forms.parse_recruitee(self.d, "4000001")
        qs = {q.label: q for q in form}
        auth = qs["Are you legally authorized to work in India?"]
        self.assertEqual((auth.kind, auth.widget, auth.name), ("bool", "group", ""))         # DOM ids differ from the API ids
        notice = qs["What is your notice period?"]
        self.assertEqual((notice.kind, notice.widget, notice.options), ("select", "group", ["Immediately", "Up to 30 days",
                                                                                            "More than 30 days"]))
        self.assertEqual(qs["Where do you live?"].kind, "text")
        self.assertFalse(any("eligibility" in q.label for q in form))       # infobox is not a question
        self.assertEqual([q.label for q in form][-1], "Are you willing and able to work from our Bengaluru office at least 2 days per week?")

    def test_unsupported_kinds_go_to_the_human(self):
        qs = {q.label: q for q in forms.parse_recruitee(self.d, "platform-engineer")}     # by slug works too
        self.assertEqual(qs["Introduce yourself in a short video (max. 3 mins)."].kind, "other")
        self.assertEqual(qs["Why are you interested in this role?"].kind, "textarea")
        self.assertEqual(qs["Which of these have you used?"].kind, "other")
        self.assertEqual((qs["Photo"].kind, qs["Photo"].required), ("other", True))
        self.assertEqual(qs["What is your preferred work location?"].kind, "other")
        self.assertNotIn("Phone number", qs)

    def test_unknown_offer_raises(self):
        with self.assertRaises(RuntimeError):
            forms.parse_recruitee(self.d, "999")


class ReadFormNewSourcesTests(unittest.TestCase):
    def test_lever_gets_the_apply_page_only(self):
        job = Job(source="lever", company="Acme Corp", token="acme", id="aaaa-1", title="x",
                  apply_url="https://jobs.eu.lever.co/acme/aaaa-1/apply")
        with mock.patch.object(forms.net, "http_get", return_value=LEVER_HTML) as g, \
                mock.patch.object(forms.net, "post_json", side_effect=AssertionError("never POST")):
            qs = forms.read_form(job)
        self.assertEqual(g.call_args[0][0], "https://jobs.eu.lever.co/acme/aaaa-1/apply")      # EU data centre kept
        self.assertIn("Full name", [q.label for q in qs])
        self.assertEqual(qs.meta["captcha"], "hcaptcha-invisible")

    def test_workable_gets_the_form_json(self):
        job = Job(source="workable", company="Acme Corp", token="acme", id="ABC123", title="x")
        with mock.patch.object(forms.net, "get_json", return_value=load_fixture("workable_form.json")) as g:
            qs = forms.read_form(job)
        self.assertEqual(g.call_args[0][0], "https://apply.workable.com/api/v1/jobs/ABC123/form")
        self.assertTrue(qs)

    def test_recruitee_gets_the_offers_list(self):
        row = {"source": "recruitee", "token": "acme", "id": 7, "job_id": "4000001"}
        with mock.patch.object(forms.net, "get_json", return_value=load_fixture("recruitee_offers.json")) as g:
            qs = forms.read_form(row)
        self.assertEqual(g.call_args[0][0], "https://acme.recruitee.com/api/offers/")
        self.assertEqual(qs[0].label, "Full name")

    def test_apply_urls(self):
        self.assertEqual(forms.apply_url(Job(source="lever", company="A", token="acme", id="u1", title="t",
                                             apply_url="https://jobs.lever.co/acme/u1/apply")), "https://jobs.lever.co/acme/u1/apply")
        self.assertEqual(forms.apply_url(Job(source="lever", company="A", token="acme", id="u1", title="t",
                                             url="https://example.com/careers/u1")), "https://jobs.lever.co/acme/u1/apply")
        self.assertEqual(forms.apply_url(Job(source="workable", company="A", token="acme", id="ABC", title="t")),
                         "https://apply.workable.com/acme/j/ABC/apply/")
        self.assertEqual(forms.apply_url({"source": "recruitee", "token": "acme", "job_id": "1",
                                          "url": "https://acme.recruitee.com/o/backend-engineer"}),
                         "https://acme.recruitee.com/o/backend-engineer/c/new")
        self.assertEqual(forms.apply_url({"source": "recruitee", "token": "acme", "job_id": "1",
                                          "apply_url": "https://jobs.acme.example/o/x/c/new"}), "https://jobs.acme.example/o/x/c/new")

    def test_apply_sources_list(self):
        from jobwatch import apply
        self.assertEqual(apply.APPLY_SOURCES, ("greenhouse", "ashby", "lever", "workable", "recruitee", "breezy", "teamtailor",
                                               "personio", "pinpoint", "keka", "freshteam", "jobvite", "jazzhr"))


class PostingGoneTests(unittest.TestCase):
    def job(self, source="greenhouse"):
        return Job(source=source, company="Acme Corp", token="acme", id="123", title="x")

    def read(self, source, patched, error, job=None):
        with mock.patch.object(forms.net, patched, side_effect=error):
            return forms.read_form(job if job is not None else self.job(source))

    def test_a_404_or_410_on_a_jobs_own_address_means_the_posting_is_gone(self):
        for source, patched in (("greenhouse", "get_json"), ("workable", "get_json"), ("lever", "http_get")):
            for status in (404, 410):
                with self.subTest(source=source, status=status), self.assertRaises(forms.PostingGone):
                    self.read(source, patched, forms.net.HttpError(status, "https://example.com/x"))

    def test_a_404_on_a_whole_board_or_a_fixed_endpoint_never_closes_a_job(self):
        for source, patched in (("recruitee", "get_json"), ("ashby", "post_json")):
            for status in (404, 410):
                with self.subTest(source=source, status=status), self.assertRaises(forms.net.HttpError) as cm:
                    self.read(source, patched, forms.net.HttpError(status, "https://example.com/x"))
                self.assertNotIsInstance(cm.exception, forms.PostingGone)

    def test_a_job_without_the_vendors_own_id_is_never_read_as_gone(self):
        row = {"source": "greenhouse", "token": "acme", "id": 7, "job_id": ""}
        with self.assertRaises(forms.net.HttpError) as cm:
            self.read("greenhouse", "get_json", forms.net.HttpError(404, "https://example.com/x"), job=row)
        self.assertNotIsInstance(cm.exception, forms.PostingGone)
        row["job_id"] = "4000001"
        with self.assertRaises(forms.PostingGone):
            self.read("greenhouse", "get_json", forms.net.HttpError(404, "https://example.com/x"), job=row)

    def test_other_failures_are_never_read_as_a_closed_posting(self):
        for status in (401, 403, 429, 500, 503):
            with self.subTest(status=status), self.assertRaises(forms.net.HttpError) as cm:
                self.read("greenhouse", "get_json", forms.net.HttpError(status, "https://example.com/x"))
            self.assertNotIsInstance(cm.exception, forms.PostingGone)
        with self.assertRaises(OSError):
            self.read("greenhouse", "get_json", OSError("timed out"))

    def test_an_ashby_reply_is_gone_only_when_it_says_the_posting_is_null(self):
        with self.assertRaises(forms.PostingGone):
            forms.parse_ashby({"data": {"jobPosting": None}})
        for broken in (None, {}, {"data": None}, {"data": {}}, {"errors": [{"message": "boom"}], "data": {"jobPosting": None}}):
            with self.subTest(reply=broken), self.assertRaises(RuntimeError) as cm:
                forms.parse_ashby(broken)
            self.assertNotIsInstance(cm.exception, forms.PostingGone)

    def test_a_recruitee_list_is_gone_only_when_it_has_offers_but_not_this_one(self):
        d = load_fixture("recruitee_offers.json")
        with self.assertRaises(forms.PostingGone):
            forms.parse_recruitee(d, "999")
        for broken in (None, {}, {"offers": None}, {"offers": []}):
            with self.subTest(reply=broken), self.assertRaises(RuntimeError) as cm:
                forms.parse_recruitee(broken, "4000001")
            self.assertNotIsInstance(cm.exception, forms.PostingGone)


if __name__ == "__main__":
    unittest.main()
