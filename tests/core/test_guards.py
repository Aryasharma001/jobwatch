"""jobwatch.guards without a store or a network: classifying a posting's page, the per-address cache, the job's own state, and
net.probe against a local fixture server. Fictional companies only."""
from __future__ import annotations

import http.server
import threading
import unittest

from jobwatch import guards, net
from jobwatch.models import Profile

from tests import REAL_PROBE

URL = "https://example.com/acme/1/apply"
PAGE = "<html><head><title>Backend Engineer</title></head><body><h1>Backend Engineer</h1><form><input></form></body></html>"


def job(**over):
    row = {"id": 1, "company": "Acme Corp", "state": "new", "app_status": "QUEUED", "apply_url": URL, "url": "https://example.com/acme/1"}
    row.update(over)
    return row


class Fetch:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url):
        self.calls.append(url)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, BaseException):
            raise a
        return a


class Base(unittest.TestCase):
    def setUp(self):
        guards.clear_cache()
        self.addCleanup(guards.clear_cache)
        self._probe = net.probe

        def no_network(*a, **k):
            raise AssertionError("the real fetch was called")
        net.probe = no_network
        self.addCleanup(setattr, net, "probe", self._probe)


class Classify(Base):
    def test_404_and_410_are_closed(self):
        for status in (404, 410):
            self.assertEqual(guards.classify(URL, status, URL, ""), guards.CLOSED)

    def test_every_phrase_is_closed_in_the_visible_text(self):
        for phrase in guards.CLOSED_PHRASES:
            for text in (f"<html><body><p>Sorry, {phrase.upper()}.</p></body></html>", f"Sorry,   {phrase}\n here"):
                self.assertEqual(guards.classify(URL, 200, URL, text), guards.CLOSED, text)

    def test_the_four_named_phrases_are_in_the_list(self):
        for phrase in ("no longer accepting applications", "this job is no longer available", "position has been filled",
                       "job has expired"):
            self.assertIn(phrase, guards.CLOSED_PHRASES)

    def test_markup_inside_the_phrase(self):
        self.assertEqual(guards.classify(URL, 200, URL, "<p>This job is <b>no longer</b> available</p>"), guards.CLOSED)

    def test_a_phrase_only_in_a_script_or_style_does_not_close_it(self):
        text = "<script>var m = 'job has expired'</script><style>.x{content:'position has been filled'}</style><p>Apply now</p>"
        self.assertEqual(guards.classify(URL, 200, URL, text), guards.LIVE)

    def test_an_ordinary_page_is_live(self):
        self.assertEqual(guards.classify(URL, 200, URL, PAGE), guards.LIVE)
        self.assertEqual(guards.classify(URL, 200, "", PAGE), guards.LIVE)

    def test_other_statuses_are_unknown_never_closed(self):
        for status in (301, 302, 401, 403, 429, 500, 503):
            self.assertEqual(guards.classify(URL, status, URL, "this job is no longer available"), guards.UNKNOWN, status)

    def test_a_redirect_to_another_host_or_a_login_page_is_unknown(self):
        text = "this job is no longer available"
        for final in ("https://other.example.net/jobs", "https://example.com/users/sign_in", "https://example.com/login?next=/x",
                      "https://example.com/sso/start"):
            self.assertEqual(guards.classify(URL, 200, final, text), guards.UNKNOWN, final)

    def test_a_redirect_inside_the_same_host_is_read(self):
        self.assertEqual(guards.classify(URL, 200, "https://www.example.com/acme/1", "job has expired"), guards.CLOSED)


class PostingState(Base):
    def test_404_410_and_http_errors_that_say_so_are_closed(self):
        for answer in ((404, URL, ""), (410, URL, ""), net.HttpError(404, URL), net.HttpError(410, URL)):
            guards.clear_cache()
            self.assertEqual(guards.posting_state(URL, 100.0, Fetch(answer)), guards.CLOSED, answer)

    def test_errors_and_odd_answers_are_unknown(self):
        for answer in (TimeoutError(), OSError("down"), net.HttpError(403, URL), net.HttpError(429, URL), net.HttpError(net.BLOCKED, URL),
                       (403, URL, ""), (429, URL, ""), (200, "https://elsewhere.example.org/", "job has expired")):
            guards.clear_cache()
            self.assertEqual(guards.posting_state(URL, 100.0, Fetch(answer)), guards.UNKNOWN, answer)

    def test_an_address_that_is_not_http_is_never_fetched(self):
        f = Fetch((200, URL, ""))
        for url in ("", "mailto:jobs@example.com", "javascript:alert(1)", "/relative"):
            self.assertEqual(guards.posting_state(url, 100.0, f), guards.UNKNOWN)
        self.assertEqual(f.calls, [])

    def test_the_answer_is_kept_ten_minutes_per_address(self):
        f = Fetch((200, URL, PAGE))
        self.assertEqual(guards.posting_state(URL, 1000.0, f), guards.LIVE)
        self.assertEqual(guards.posting_state(URL, 1000.0 + 599, f), guards.LIVE)
        self.assertEqual(len(f.calls), 1)
        self.assertEqual(guards.posting_state(URL, 1000.0 + 601, f), guards.LIVE)
        self.assertEqual(len(f.calls), 2)
        guards.posting_state(URL + "?x=1", 1000.0 + 601, f)
        self.assertEqual(len(f.calls), 3)

    def test_unknown_is_cached_too_so_a_flaky_page_is_not_asked_again_at_once(self):
        f = Fetch(TimeoutError())
        for t in (0.0, 1.0, 30.0, 599.0):
            self.assertEqual(guards.posting_state(URL, t, f), guards.UNKNOWN)
        self.assertEqual(len(f.calls), 1)

    def test_the_cache_does_not_grow_without_limit(self):
        f = Fetch((200, URL, PAGE))
        for i in range(guards.CACHE_MAX + 40):
            guards.posting_state(f"https://example.com/{i}", float(i), f)
        self.assertLessEqual(len(guards._live_cache), guards.CACHE_MAX)

    def test_the_default_fetcher_is_net_probe(self):
        calls = []
        net.probe = lambda url, timeout=10: calls.append(url) or (404, url, "")
        self.assertEqual(guards.posting_state(URL, 5.0), guards.CLOSED)
        self.assertEqual(calls, [URL])


class Recheck(Base):
    profile = Profile()

    def check(self, row, fetch=None, **kw):
        return guards.recheck(row, self.profile, {}, 100.0, fetch or Fetch((200, URL, PAGE)), **kw)

    def test_ok_path(self):
        self.assertEqual(self.check(job()), guards.OK)

    def test_dismissed_and_applied_by_hand_stop_without_asking_the_page(self):
        f = Fetch((200, URL, PAGE))
        v = self.check(job(state="dismissed"), f)
        self.assertEqual((v.ok, v.code, v.reason), (False, "not_interested", "you marked this job not interested"))
        v = self.check(job(state="applied_manually"), f)
        self.assertEqual((v.ok, v.code, v.reason), (False, "applied_by_hand", "you already applied to this job yourself"))
        self.assertEqual(f.calls, [])

    def test_latest_row_submitted_unconfirmed_not_interested(self):
        for status, code in (("SUBMITTED", "already_applied"), ("UNCONFIRMED", "already_applied"), ("NOT_INTERESTED", "not_interested")):
            v = self.check(job(app_status=status))
            self.assertEqual((v.ok, v.code), (False, code), status)
            self.assertTrue(v.reason)

    def test_other_rows_do_not_block(self):
        for status in ("", "QUEUED", "NEEDS_HUMAN", "FILLED", "ERROR", "SKIPPED"):
            self.assertTrue(self.check(job(app_status=status)).ok, status)

    def test_closed_from_a_404_names_the_reason(self):
        v = self.check(job(), Fetch((404, URL, "")))
        self.assertEqual((v.ok, v.code, v.reason), (False, "posting_closed", "posting is closed"))
        self.assertEqual(guards.status_for(v.code), "SKIPPED")

    def test_unknown_never_blocks(self):
        for answer in (TimeoutError(), (403, URL, ""), (429, URL, ""), (500, URL, "")):
            guards.clear_cache()
            self.assertTrue(self.check(job(), Fetch(answer)).ok)

    def test_the_live_page_is_asked_once_for_the_jobs_own_apply_address(self):
        f = Fetch((200, URL, PAGE))
        self.check(job(), f)
        self.check(job(), f)
        self.assertEqual(f.calls, [URL])

    def test_the_listing_address_is_used_when_there_is_no_apply_address(self):
        f = Fetch((200, URL, PAGE))
        self.check(job(apply_url=""), f)
        self.assertEqual(f.calls, ["https://example.com/acme/1"])

    def test_the_extension_path_does_not_fetch(self):
        f = Fetch((404, URL, ""))
        self.assertTrue(self.check(job(), f, live=False).ok)
        self.assertEqual(f.calls, [])

    def test_page_text_from_the_browser_is_read_instead_of_fetching(self):
        f = Fetch((200, URL, PAGE))
        v = self.check(job(), f, page_text="Thanks for your interest. This job is no longer available.")
        self.assertEqual((v.ok, v.code), (False, "posting_closed"))
        self.assertTrue(self.check(job(), f, page_text="Backend Engineer. Name. Email. Submit").ok)
        self.assertEqual(f.calls, [])

    def test_a_job_you_sent_yourself_skips_the_profile_rules_and_a_missing_store_skips_them_too(self):
        self.assertTrue(self.check(job(), auto=False).ok)
        self.assertTrue(self.check(job(), auto=True, store=None).ok)

    def test_never_raises(self):
        self.assertTrue(guards.recheck(None, self.profile, {}, 1.0).ok)
        self.assertTrue(guards.recheck({"state": object()}, self.profile, {}, 1.0, Fetch(OSError())).ok)

    def test_codes_and_the_status_each_is_recorded_as(self):
        for code in ("location_mismatch", "excluded_word", "seniority_mismatch", "role_mismatch", "tier_dropped", "score_below_min",
                     "company_suppressed", "posting_closed"):
            self.assertEqual(guards.status_for(code), "SKIPPED", code)
        self.assertEqual(guards.status_for("company_cooldown"), "NEEDS_HUMAN")
        for code in ("not_interested", "applied_by_hand", "already_applied", "", "nope"):
            self.assertEqual(guards.status_for(code), "", code)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/open":
            body, code, extra = PAGE.encode(), 200, {}
        elif self.path == "/gone":
            body, code, extra = b"<p>nothing here</p>", 404, {}
        elif self.path == "/moved":
            body, code, extra = b"", 302, {"Location": "/open"}
        elif self.path == "/big":
            body, code, extra = b"x" * (net.PROBE_MAX_BYTES + 5000), 200, {}
        else:
            body, code, extra = b"", 500, {}
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class Probe(unittest.TestCase):
    """net.probe against a loopback server: any status is answered, a redirect is reported and never followed."""

    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        with net.allow_private():
            return REAL_PROBE(self.base + path, 5)

    def test_statuses(self):
        self.assertEqual(self.get("/open")[0], 200)
        self.assertIn("Backend Engineer", self.get("/open")[2])
        status, _final, body = self.get("/gone")
        self.assertEqual((status, body), (404, "<p>nothing here</p>"))
        self.assertEqual(self.get("/boom")[0], 500)

    def test_a_redirect_is_reported_not_followed(self):
        status, final, _body = self.get("/moved")
        self.assertEqual((status, final), (302, self.base + "/open"))

    def test_the_body_is_capped(self):
        self.assertEqual(len(self.get("/big")[2]), net.PROBE_MAX_BYTES)

    def test_a_private_address_is_refused_before_any_request(self):
        with self.assertRaises(net.HttpError) as c:
            REAL_PROBE(self.base + "/open", 5)
        self.assertEqual(c.exception.status, net.BLOCKED)

    def test_an_off_limits_site_is_refused(self):
        with self.assertRaises(net.HttpError) as c:
            REAL_PROBE("https://www.linkedin.com/jobs/view/1", 5)
        self.assertEqual(c.exception.status, net.BLOCKED)

    def test_the_guard_reads_a_closed_page_end_to_end(self):
        guards.clear_cache()
        self.addCleanup(guards.clear_cache)
        old = net.probe
        net.probe = lambda url, timeout=10: REAL_PROBE(url, timeout)
        self.addCleanup(setattr, net, "probe", old)
        with net.allow_private():
            self.assertEqual(guards.posting_state(self.base + "/gone", 1.0), guards.CLOSED)
            self.assertEqual(guards.posting_state(self.base + "/open", 1.0), guards.LIVE)
            self.assertEqual(guards.posting_state(self.base + "/moved", 1.0), guards.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
