"""Signed-in sites in the UI (docs/SESSIONS.md): the Settings section (#sessions) for every state, the notification card on
Dashboard and Needs you, the POST /sessions/<key>/... routes against the real core with a fake lane manager (no browser, no
window, no network), the job page line, the wire marks and the sign-in hint of Add leads."""
from __future__ import annotations

import re
import time
import unittest
from unittest import mock

from jobwatch import engine, sessionlane, sessions, sites
from jobwatch.apply import linkedin as li
from jobwatch.models import Profile
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import _sessions as view
from jobwatch.web.views import _linkedin as linkedin_view
from jobwatch.web.views import jobs as jobs_view
from jobwatch.web.views import settings as settings_view

from tests.web.helpers import WebBase, mk_job
from tests.web.pages.test_applications import assert_classes_styled
from tests.web.pages.test_search import assert_post_forms_carry_csrf
from tests.web.ui.lint import assert_clean_fragment, assert_clean_page, assert_no_injection, hostile

CTX = Ctx(token="tok")
HOST = "host:acme.wd5.myworkdayjobs.com"
ACTIONS = ("accept", "dismiss", "off", "signin", "signed-in", "search", "cap")


class FakeLanes(sessionlane.Lanes):
    """The real lane manager with no lanes, whose sign-in, I'm signed in and skip calls are recorded: no window opens."""

    def __init__(self):
        super().__init__()
        self.calls, self.answer = [], ""

    def sign_in(self, store, site, url=""):
        self.calls.append(("sign_in", site))
        return self.answer

    def signed_in(self, store, site, url=""):
        self.calls.append(("signed_in", site))
        return self.answer

    def skip_waiting(self, site):
        self.calls.append(("skip", site))
        return super().skip_waiting(site)

    def start_search(self, store, key, *, manual=False):
        self.calls.append(("search", key, manual))
        return self.answer


def state(**kw) -> view.SiteState:
    base = dict(key="naukri", label="Naukri", terms_note=sessions.terms_note("naukri"), cap=20)
    base.update(kw)
    return view.SiteState(**base)


def row_html(r: view.SiteState) -> str:
    return str(view.settings_section(CTX, view.SessionsVM((r,))))


def actions_of(html: str) -> list:
    return re.findall(r'action="/sessions/[^/"]+/([a-z-]+)"', html)


# ------------------------------------------------------------------------------------------------------- the view alone
class SectionView(unittest.TestCase):
    CASES = (
        (state(state="off"), "Off", ["cap", "accept", "dismiss"]),
        (state(state="asked"), "Asked you", ["cap", "accept", "dismiss"]),
        (state(state="dismissed"), "Dismissed", ["cap", "accept", "off"]),
        (state(state="on", signed_in=True), "On: signed in", ["cap", "signin", "off"]),
        (state(state="on", signed_in=False), "On: signed out, sign in again", ["cap", "signin", "off"]),
        (state(state="on"), "On: not checked yet", ["cap", "signin", "off"]),
        (state(state="on", signed_in=True, paused_until="14:05"), "Paused until 14:05", ["cap", "signin", "off"]),
        (state(state="on", signing_in=True), "On: not checked yet", ["cap", "signed-in", "off"]),
    )

    def test_every_state_has_its_words_and_its_actions(self):
        for r, word, acts in self.CASES:
            with self.subTest(word=word, signing_in=r.signing_in):
                out = row_html(r)
                assert_clean_fragment(out)
                self.assertRegex(out, r'<span class="stamp[^"]*">%s</span>' % re.escape(word))
                self.assertEqual(actions_of(out), acts)
                self.assertIn('id="sessions"', out)
                self.assertIn('id="signed-in-sites"', out)
                self.assertIn(">0 of 20 filled or sent today<", out)     # the site's cap counts forms filled or sent
                self.assertEqual(out.count('name="next" value="/settings#sessions"'), len(acts))
                self.assertEqual(out.count('name="csrf" value="tok"'), len(acts))

    def test_labels_of_the_buttons(self):
        self.assertIn(">Turn on<", row_html(state(state="off")))
        self.assertIn(">Not this site<", row_html(state(state="asked")))
        self.assertIn(">Ask me again<", row_html(state(state="dismissed")))
        self.assertIn(">I'm signed in<", row_html(state(state="on", signing_in=True)).replace("&#x27;", "'"))
        on = row_html(state(state="on", signed_in=True))
        self.assertIn(">Sign in<", on)
        self.assertIn(">Turn off<", on)

    def test_attention_and_muted_rows(self):
        self.assertIn('class="is-attention"', row_html(state(state="asked")))
        self.assertIn('class="is-attention"', row_html(state(state="on", signed_in=False)))
        self.assertNotIn("is-attention", row_html(state(state="on", signed_in=True)))
        self.assertIn('class="is-muted"', row_html(state(state="dismissed")))

    def test_the_cap_field_is_bounded_by_the_core(self):
        out = row_html(state(state="on", signed_in=True, cap=7))
        box = re.search(r'<input type="number" name="cap"[^>]*>', out).group(0)
        lo, hi = sessions.CAP_LIMITS
        self.assertIn('value="7"', box)
        self.assertIn('min="%d"' % lo, box)
        self.assertIn('max="%d"' % hi, box)
        self.assertIn("Most Naukri applications per day", out)

    def test_last_search_and_the_lane(self):
        self.assertIn("jobwatch does not search this site", row_html(state()))
        self.assertIn("Last search: not yet", row_html(state(search=True)))
        self.assertIn("Last search 2026-12-28 09:30", row_html(state(search=True, last_search="2026-12-28 09:30")))
        busy = row_html(state(state="on", signed_in=True, running=1, queued=2, hold=""))
        self.assertIn("Applying to a job on Naukri now; 2 more waiting.", busy)
        held = row_html(state(state="on", signed_in=True, queued=3, hold="the daily limit is reached"))
        self.assertIn("3 jobs waiting. The daily limit is reached.", held)
        self.assertNotIn("is not signed in", row_html(state(state="on", signed_in=False, hold="the window is not signed in")))

    def test_search_now_only_where_a_search_can_run(self):
        on = dict(state="on", signed_in=True, search=True)
        self.assertEqual(actions_of(row_html(state(**on))), ["cap", "signin", "search", "off"])
        self.assertIn(">Search now<", row_html(state(**on)))
        for extra in (dict(signed_in=False), dict(signing_in=True), dict(paused_until="14:05"), dict(search=False)):
            with self.subTest(**extra):
                self.assertNotIn("search", actions_of(row_html(state(**dict(on, **extra)))))
        for st in ("off", "asked", "dismissed"):
            self.assertNotIn("search", actions_of(row_html(state(state=st, search=True))))

    def test_a_paused_row_says_why_also_when_nothing_waits(self):
        out = row_html(state(state="on", signed_in=True, paused_until="05:05")).replace("&#x27;", "'")
        self.assertIn("Paused until 05:05", out)
        self.assertIn("Naukri showed a security check, so jobwatch does not search or apply on Naukri until 05:05. Open "
                      "Naukri yourself to clear it.", out)
        held = row_html(state(state="on", signed_in=True, paused_until="05:05", queued=2,
                              hold=sessionlane.PAUSED_REASON.format(label="Naukri", at="05:05")))
        detail = re.search(r'<p class="sessions__detail">(.*?)</p>', held).group(1)
        self.assertEqual(detail.count("security check"), 1, "said once when the lane already says it")

    def test_hostile_labels_hosts_and_lane_text_come_out_escaped(self):
        r = state(key="host:x.example.com", label=hostile("label"), terms_note=hostile("terms"), hold=hostile("hold"),
                  state="on", signed_in=True, queued=1, last_search=hostile("when"))
        out = row_html(r)
        assert_clean_fragment(out)
        assert_no_injection(out)
        card = str(view.card(CTX, [view.Pending("host:x.example.com", hostile("card"), 3, hostile("terms"))], "/"))
        assert_clean_fragment(card)
        assert_no_injection(card)

    def test_the_section_waits_for_you(self):
        self.assertTrue(view.waiting(view.SessionsVM((state(state="asked"),))))
        self.assertTrue(view.waiting(view.SessionsVM((state(state="on", signed_in=False),))))
        self.assertTrue(view.waiting(view.SessionsVM((state(state="on", signing_in=True),))))
        self.assertFalse(view.waiting(view.SessionsVM((state(state="off"), state(state="on", signed_in=True)))))
        vm = settings_view.settings_vm(Profile(), [], False, True, None, {}, "", sessions=view.SessionsVM((state(state="asked"),)))
        self.assertIn("sessions", settings_view.needs_action(vm))


class CardView(unittest.TestCase):
    def items(self, n):
        return [view.Pending("host:s%d.example.com" % i, "s%d.example.com" % i, i + 1) for i in range(n)]

    def test_nothing_waits_no_card(self):
        self.assertIsNone(view.card(CTX, [], "/"))

    def test_one_line_per_site_with_two_actions(self):
        out = str(view.card(CTX, [view.Pending("naukri", "Naukri", 2, sessions.terms_note("naukri")),
                                  view.Pending(HOST, sessions.label_of(HOST), 1)], "/needs-you"))
        assert_clean_fragment(out)
        self.assertIn("2 jobs wait on Naukri. Sign in there once and jobwatch applies to them.", out)
        self.assertIn("1 job waits on acme.wd5.myworkdayjobs.com. Sign in there once and jobwatch applies to it.", out)
        self.assertIn(sessions.terms_note("naukri").replace("'", "&#x27;"), out)
        self.assertEqual(re.findall(r'action="(/sessions/[^"]+)"', out),
                         ["/sessions/naukri/accept", "/sessions/naukri/dismiss", "/sessions/%s/accept" % HOST,
                          "/sessions/%s/dismiss" % HOST])
        self.assertEqual(out.count(">Sign in and let jobwatch apply<"), 2)
        self.assertEqual(out.count(">Not this site<"), 2)
        self.assertEqual(out.count('name="next" value="/needs-you"'), 4)
        self.assertNotIn("sessions-card__more", out)

    def test_a_site_you_turned_on_and_signed_out_asks_you_to_sign_in_again(self):
        out = str(view.card(CTX, [view.Pending("wellfound", "Wellfound", 3, sessions.terms_note("wellfound"), on=True)],
                            "/")).replace("&#x27;", "'")
        assert_clean_fragment(out)
        self.assertIn("jobwatch's Wellfound window is signed out. 3 jobs wait on Wellfound. Sign in there again and jobwatch "
                      "applies to them.", out)
        self.assertEqual(re.findall(r'action="(/sessions/[^"]+)"', out), ["/sessions/wellfound/signin"])
        self.assertIn(">Sign in again<", out)
        self.assertNotIn("Not this site", out)
        self.assertNotIn("Sign in there once", out)
        self.assertNotIn(sessions.terms_note("wellfound"), out)

    def test_at_most_three_sites_then_and_n_more(self):
        out = str(view.card(CTX, self.items(5), "/"))
        self.assertEqual(out.count('class="sessions-card__site"'), 3)
        self.assertIn('<a href="/settings#sessions">and 2 more sites</a>', out)
        self.assertIn(">and 1 more site<", str(view.card(CTX, self.items(4), "/")))
        self.assertNotIn("more site", str(view.card(CTX, self.items(3), "/")))


# --------------------------------------------------------------------------------------------------- against the app
class SessionsBase(WebBase):
    def setUp(self):
        super().setUp()
        self.lanes = FakeLanes()
        p = mock.patch.object(sessionlane, "LANES", self.lanes)
        p.start()
        self.addCleanup(p.stop)
        self.mode("review")

    def mode(self, mode):
        p = Profile(current_title="Engineer")
        engine.set_auto_mode(p, mode)
        engine.save_profile(p)

    def job(self, i, site="naukri", title="Software Engineer", company="Acme Corp"):
        if site.startswith("host:"):
            j = mk_job(i, title, source="workday", token="acme/x", company=company)
            j.url = j.apply_url = "https://%s/x/job/%d" % (site[5:], i)
        else:
            j = mk_job(i, title, source=site, token=site, company=company)
            j.url, j.apply_url = "https://www.%s.com/job-listings-%d" % (site, i), ""
        return self.store.upsert_jobs([j], [self.match.score(j, Profile())])[0]

    def st(self, key="naukri"):
        return sessions.get(self.store, key)["state"]

    def section(self, body):
        m = re.search(r'<section class="section" id="sessions".*?</section>', body, re.S)
        self.assertIsNotNone(m, "no #sessions section")
        return m.group(0)

    def flash(self):
        return self.page_flash().replace("&#x27;", "'")


class SettingsPage(SessionsBase):
    def test_one_row_per_site_with_linkedin_and_the_index_link(self):
        body = self.get("/settings")[2]
        assert_clean_page(body)
        assert_post_forms_carry_csrf(self, body)
        assert_classes_styled(self, body)
        sec = self.section(body)
        for site in sessions.SITES.values():
            self.assertIn("<strong>%s</strong>" % site.label, sec)
        self.assertEqual(sec.count('action="/sessions/'), 3 * len(sessions.SITES))
        self.assertIn('href="#sessions"', body)
        self.assertIn(view.LINKEDIN_NOTE.replace("'", "&#x27;"), sec)
        self.assertIn("never types or stores your password", sec)

    def test_linkedin_follows_linkedin_apply(self):
        li.save_settings(self.store, linkedin_apply="1")
        sec = self.section(self.get("/settings")[2])
        row = re.search(r"<tr[^>]*><td><strong>LinkedIn</strong>.*?</tr>", sec, re.S).group(0)
        self.assertIn("On: not checked yet", row)
        self.assertIn('action="/sessions/linkedin/off"', row)
        self.post("/sessions/linkedin/off", {"next": "/settings#sessions"})
        self.assertFalse(li.enabled(self.store))
        self.assertIn('action="/settings/linkedin"', self.get("/settings")[2])     # the LinkedIn section is still there

    def test_a_host_site_that_has_settings_is_listed(self):
        sessions.accept(self.store, HOST)
        sessions.mark_signed_out(self.store, HOST)
        body = self.get("/settings")[2]
        sec = self.section(body)
        self.assertIn("<strong>acme.<wbr>wd5.<wbr>myworkdayjobs.<wbr>com</strong>", sec)
        self.assertIn("On: signed out, sign in again", sec)
        self.assertIn('action="/sessions/%s/signin"' % HOST, sec)
        self.assertIn('<div class="settings__waiting">', body)
        self.assertLess(body.index('id="sessions"'), body.index('id="group-applying"'), "shown open under Limits")

    def test_paused_shows_when_it_ends(self):
        sessions.accept(self.store, "naukri")
        sessions.mark_signed_in(self.store, "naukri")
        until = sessions.pause(self.store, "naukri", time.time())
        sec = self.section(self.get("/settings")[2])
        self.assertIn(">Paused until %s<" % time.strftime("%H:%M", time.localtime(until)), sec)

    def test_rendering_the_page_changes_nothing(self):
        self.job(1)
        before = sessions.states(self.store)
        for path in ("/settings", "/", "/needs-you", "/settings#sessions"):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(sessions.states(self.store), before)
        self.assertEqual(self.lanes.calls, [])


class Routes(SessionsBase):
    def test_every_post_needs_the_csrf_token(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                status, _h, _b = self.post("/sessions/naukri/%s" % action, {"cap": "5"}, token=False)
                self.assertEqual(status, 403)
                status, _h, _b = self.post("/sessions/naukri/%s" % action, {"cap": "5"}, token="wrong")
                self.assertEqual(status, 403)
        self.assertEqual(self.st(), "off")
        self.assertEqual(sessions.cap(self.store, "naukri"), sessions.SITES["naukri"].cap_default)
        self.assertEqual(self.lanes.calls, [])

    def test_unknown_keys_and_actions_are_404(self):
        for path in ("/sessions/nope/accept", "/sessions/host:bad_host/accept", "/sessions/host:localhost/dismiss",
                     "/sessions/host%3A/off", "/sessions/naukri/explode", "/sessions//accept", "/sessions/naukri/accept/x"):
            with self.subTest(path=path):
                self.assertEqual(self.post(path)[0], 404)
        self.assertEqual(self.lanes.calls, [])

    def test_no_get_changes_state(self):
        for action in ACTIONS:
            self.assertEqual(self.get("/sessions/naukri/%s?cap=3" % action)[0], 404, action)
        self.assertEqual((self.st(), self.lanes.calls), ("off", []))

    def test_accept_turns_on_and_opens_the_sign_in_window(self):
        status, h, _b = self.post("/sessions/naukri/accept", {"next": "/needs-you"})
        self.assertEqual((status, h["Location"]), (303, "/needs-you"))
        self.assertEqual(self.st(), "on")
        self.assertEqual(self.lanes.calls, [("sign_in", "naukri")])
        self.assertIn("Applying on Naukri is on. jobwatch's Naukri window is opening", self.flash())

    def test_a_host_key_written_with_a_percent_escape_works(self):
        self.assertEqual(self.post("/sessions/host%3Aacme.wd5.myworkdayjobs.com/accept")[0], 303)
        self.assertEqual(self.st(HOST), "on")
        self.assertEqual(self.lanes.calls, [("sign_in", HOST)])

    def test_the_cores_error_sentence_is_flashed(self):
        self.lanes.answer = sessionlane.NO_BROWSER
        self.post("/sessions/naukri/accept")
        self.assertEqual(self.st(), "on")
        self.assertIn(sessionlane.NO_BROWSER, self.flash())
        self.post("/sessions/naukri/signin")
        self.assertEqual(self.flash(), sessionlane.NO_BROWSER)
        self.post("/sessions/naukri/signed-in")
        self.assertEqual(self.flash(), sessionlane.NO_BROWSER)

    def test_sign_in_and_signed_in_need_the_site_on(self):
        for action in ("signin", "signed-in"):
            self.post("/sessions/naukri/%s" % action)
            self.assertIn("Applying on Naukri is off. Press Turn on first.", self.flash())
        self.assertEqual(self.lanes.calls, [])
        sessions.accept(self.store, "naukri")
        self.post("/sessions/naukri/signin")
        self.assertIn("jobwatch's Naukri window is opening", self.flash())
        self.post("/sessions/naukri/signed-in")
        self.assertIn("jobwatch checks its Naukri window now", self.flash())
        self.assertEqual(self.lanes.calls, [("sign_in", "naukri"), ("signed_in", "naukri")])

    def test_dismiss_off_and_ask_again(self):
        self.post("/sessions/naukri/dismiss")
        self.assertEqual(self.st(), "dismissed")
        self.assertEqual(self.lanes.calls, [("skip", "naukri")])
        self.assertIn("Not this site: jobwatch does not ask about Naukri again", self.flash())
        self.post("/sessions/naukri/off")
        self.assertEqual(self.st(), "off")
        self.assertIn("jobwatch may ask you about Naukri again, no sooner than a day from now.", self.flash())
        sessions.accept(self.store, "naukri")
        self.post("/sessions/naukri/off")
        self.assertEqual(self.st(), "off")
        self.assertIn("Applying on Naukri is off", self.flash())

    def test_the_cap_is_saved_within_the_cores_limits(self):
        self.post("/sessions/naukri/cap", {"cap": "7"})
        self.assertEqual(sessions.cap(self.store, "naukri"), 7)
        self.assertIn("at most 7 Naukri jobs a day", self.flash())
        for bad in ("99", "-1", "2.5", "lots", ""):
            with self.subTest(cap=bad):
                self.post("/sessions/naukri/cap", {"cap": bad})
                self.assertTrue(self.flash().startswith("Not saved: Naukri applications per day must be"), bad)
                self.assertEqual(sessions.cap(self.store, "naukri"), 7)
        self.post("/sessions/linkedin/cap", {"cap": "3"})
        self.assertEqual(li.max_per_day(self.store), 3)

    def test_search_now_starts_one_search_and_flashes_the_cores_reason(self):
        self.post("/sessions/naukri/search")
        self.assertIn("Applying on Naukri is off. Press Turn on first.", self.flash())
        self.assertEqual(self.lanes.calls, [])
        sessions.accept(self.store, "naukri")
        status, h, _b = self.post("/sessions/naukri/search", {"next": "/settings#sessions"})
        self.assertEqual((status, h["Location"]), (303, "/settings#sessions"))
        self.assertEqual(self.lanes.calls, [("search", "naukri", True)])
        self.assertIn("jobwatch is searching Naukri now in its own Naukri window, for at most %d minutes."
                      % (sessionlane.SEARCH_MAX_S // 60), self.flash())
        self.lanes.answer = sessionlane.SEARCH_AUTO_ONLY.format(label="Naukri")
        self.post("/sessions/naukri/search")
        self.assertEqual(self.flash(), self.lanes.answer)

    def test_search_now_uses_the_real_rules_when_the_lane_is_real(self):
        sessions.accept(self.store, "naukri")
        with mock.patch.object(sessionlane, "LANES", sessionlane.Lanes()):
            self.post("/sessions/naukri/search")
        self.assertEqual(self.flash(), sessionlane.SEARCH_AUTO_ONLY.format(label="Naukri"), "Review mode never searches")

    def test_next_must_be_local(self):
        for nxt in ("https://example.com/", "//example.com", "/\\example.com"):
            _s, h, _b = self.post("/sessions/naukri/dismiss", {"next": nxt})
            self.assertEqual(h["Location"], "/", nxt)
        self.assertEqual(self.post("/sessions/naukri/dismiss")[1]["Location"], "/settings#sessions")


class NotificationCard(SessionsBase):
    def card(self, body):
        m = re.search(r'<div class="notice sessions-card notice--info">.*?</ul>(<p class="sessions-card__more">.*?</p>)?</div>',
                      body, re.S)
        return m.group(0) if m else ""

    def test_the_card_counts_waiting_jobs_on_dashboard_and_needs_you(self):
        self.job(1)
        self.job(2, company="Globex")
        for i in (3, 4, 5):         # a host site asks once sessions.HOST_ASK_MIN jobs wait there
            self.job(i, site=HOST, company="Firm %d" % i)
        for path in ("/", "/needs-you"):
            with self.subTest(path=path):
                body = self.get(path)[2]
                assert_clean_page(body)
                assert_post_forms_carry_csrf(self, body)
                assert_classes_styled(self, body)
                card = self.card(body)
                self.assertIn("2 jobs wait on Naukri. Sign in there once and jobwatch applies to them.", card)
                self.assertIn("3 jobs wait on acme.wd5.myworkdayjobs.com.", card)
                self.assertEqual(body.count('class="notice sessions-card'), 1)
        self.post("/sessions/naukri/dismiss")
        card = self.card(self.get("/")[2])
        self.assertNotIn("Naukri", card)
        self.assertIn("acme.wd5.myworkdayjobs.com", card)

    def test_needs_you_with_jobs_waiting_for_you_still_has_the_card(self):
        self.job(1)
        jid = self.add_job(50, "Backend Engineer")
        self.store.set_application(jid, "NEEDS_HUMAN", "missing: Notice period [unknown question]")
        body = self.get("/needs-you")[2]
        self.assertIn("Notice period", body)
        self.assertNotIn("Nothing needs you.", body)
        self.assertIn("1 job waits on Naukri.", self.card(body))
        self.assertLess(body.index("sessions-card"), body.index('id="needs-queues"'))

    def test_no_card_while_applying_is_off_or_nothing_waits(self):
        self.assertEqual(self.card(self.get("/")[2]), "")
        self.job(1)
        self.mode("off")
        self.assertEqual(self.card(self.get("/needs-you")[2]), "")

    def test_a_site_on_and_signed_out_asks_to_sign_in_again_without_not_this_site(self):
        sessions.accept(self.store, "naukri")
        jid = self.job(1)
        self.store.set_application(jid, "NEEDS_HUMAN", sessions.signed_out_note("naukri"))
        sessions.mark_signed_out(self.store, "naukri")
        card = self.card(self.get("/")[2]).replace("&#x27;", "'")
        self.assertIn("jobwatch's Naukri window is signed out. 1 job waits on Naukri. Sign in there again", card)
        self.assertIn('action="/sessions/naukri/signin"', card)
        self.assertNotIn('action="/sessions/naukri/dismiss"', card)
        self.post("/sessions/naukri/signin", {"next": "/"})
        self.assertEqual(self.lanes.calls, [("sign_in", "naukri")])
        self.assertEqual(self.st(), "on")

    def test_more_than_three_sites_link_to_settings(self):
        items = [{"key": "host:s%d.example.com" % i, "label": "s%d.example.com" % i, "jobs": 5 - i, "sign_in_url": "",
                  "terms_note": ""} for i in range(5)] + [{"key": "bad key", "label": "x", "jobs": 1}]
        with mock.patch.object(sessions, "pending", return_value=items):
            card = self.card(self.get("/")[2])
        self.assertEqual(card.count('class="sessions-card__site"'), 3)
        self.assertIn('<a href="/settings#sessions">and 2 more sites</a>', card)

    def test_accepting_from_the_card_goes_back_and_the_card_leaves(self):
        self.job(1)
        status, h, _b = self.post("/sessions/naukri/accept", {"next": "/"})
        self.assertEqual((status, h["Location"]), (303, "/"))
        self.assertEqual(self.lanes.calls, [("sign_in", "naukri")])
        self.assertNotIn("wait on Naukri", self.get("/")[2])


class JobPageAndMarks(SessionsBase):
    def site_block(self, jid):
        body = self.get("/job/%d" % jid)[2]
        assert_clean_page(body)
        assert_post_forms_carry_csrf(self, body)
        assert_classes_styled(self, body)
        m = re.search(r'<div class="sessions-job">.*?(?=<section|<div class="job-detail__ext")', body, re.S)
        return body, (m.group(0) if m else "")

    def test_a_job_on_a_site_that_asks_offers_sign_in(self):
        jid = self.job(1)
        body, block = self.site_block(jid)
        self.assertIn("How jobwatch handles this site: ", body)
        self.assertIn(settings_view.level_stamp(sites.ASKS), body)
        self.assertIn("once you sign in there; until then it only alerts you", block)
        self.assertIn('action="/sessions/naukri/accept"', block)
        self.assertIn('name="next" value="/job/%d"' % jid, block)
        self.assertIn('href="/settings#sessions"', block)
        self.post("/sessions/naukri/accept", {"next": "/job/%d" % jid})
        sessions.mark_signed_out(self.store, "naukri")
        body, block = self.site_block(jid)
        self.assertIn(settings_view.level_stamp(sites.SIGNED_IN), body)
        self.assertIn('action="/sessions/naukri/signin"', block)
        sessions.mark_signed_in(self.store, "naukri")
        body, block = self.site_block(jid)
        self.assertIn("jobwatch applies to this job in its own Naukri window", block)
        self.assertNotIn("<form", block)

    def test_the_line_follows_what_happened_to_the_job(self):
        sessions.accept(self.store, "naukri")
        sessions.mark_signed_in(self.store, "naukri")
        from jobwatch import engine
        sent = next(n for n in engine.JOBWATCH_SUBMIT_NOTES)
        cases = (("SUBMITTED", sent, "jobwatch applied to this job in its own Naukri window, where you signed in, and the "
                                     "site confirmed it."),
                 ("SUBMITTED", "marked applied by you", "This job is marked as applied."),
                 ("UNCONFIRMED", "submitted but no confirmation page was detected", "jobwatch pressed Submit for this job"),
                 ("NEEDS_HUMAN", "missing: Notice period [notice period]", "jobwatch stopped on this job in its own Naukri "
                                                                             "window: it needs you"),
                 ("SKIPPED", "the posting is closed", "jobwatch skipped this job on Naukri"),
                 ("QUEUED", "", "This job waits for jobwatch's Naukri window"),
                 ("FILLED", engine.PRACTICE_NOTE, "for practice in its own Naukri window; nothing was sent."))
        jids = []
        for i, (status, note, words) in enumerate(cases, start=1):
            with self.subTest(status=status, note=note):
                jid = self.job(i)
                jids.append(jid)
                self.store.set_application(jid, status, note)
                _body, block = self.site_block(jid)
                block = block.replace("&#x27;", "'")
                self.assertIn(words, block)
                self.assertNotIn("jobwatch applies to this job", block)
                self.assertNotIn("<form", block)
        sessions.mark_signed_out(self.store, "naukri")
        _body, block = self.site_block(jids[0])
        self.assertIn("jobwatch applied to this job", block.replace("&#x27;", "'"), "a sent job says so, signed out or not")
        _body, block = self.site_block(jids[3])
        self.assertIn('action="/sessions/naukri/signin"', block, "a job that needs you offers the sign-in")

    def test_an_alert_verdict_is_not_shown_once_the_site_applies(self):
        jid = self.job(1)
        self.store.set_verdict(jid, "alert", "this site is never automated")
        self.assertIn(">Apply yourself<", self.get("/job/%d" % jid)[2])
        sessions.accept(self.store, "naukri")
        self.assertNotIn(">Apply yourself<", self.get("/job/%d" % jid)[2])

    def test_a_dismissed_site_is_never_touched_and_offers_nothing(self):
        jid = self.job(1)
        sessions.dismiss(self.store, "naukri")
        body, block = self.site_block(jid)
        self.assertIn(settings_view.level_stamp(sites.NEVER), body)
        self.assertEqual(block, "")

    def test_marks_for_the_two_new_levels(self):
        self.assertEqual(jobs_view.SITE_MARKS[sites.SIGNED_IN], "Signed-in site")
        self.assertEqual(jobs_view.SITE_MARKS[sites.ASKS], "Sign in to apply")
        self.assertEqual(settings_view.LEVEL_STAMP[sites.SIGNED_IN], "ok")
        jid = self.job(1)
        self.store.set_verdict(jid, "alert", "this site is never automated")
        top = self.get("/")[2].split('id="dash-top"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">Sign in to apply</span>", top)
        sessions.accept(self.store, "naukri")
        top = self.get("/")[2].split('id="dash-top"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">Signed-in site</span>", top)
        self.assertNotIn(">apply yourself<", top)

    def test_settings_and_needs_you_pass_the_owners_choices_to_the_site_table(self):
        sessions.accept(self.store, "naukri")
        sec = self.get("/settings")[2].split('id="sites"', 1)[1].split("</section>", 1)[0]
        self.assertIn(">%s</span>" % sites.SIGNED_IN, sec)
        with mock.patch.object(sites, "site_levels", wraps=sites.site_levels) as levels:
            self.get("/needs-you")
        self.assertIn(sessions.states(self.store), [c.kwargs.get("sessions") for c in levels.call_args_list])


class LeadsHint(SessionsBase):
    def test_an_off_board_link_waits_there_and_a_dismissed_one_says_how_to_sign_in(self):
        body = self.post("/leads/add", {"leads": "https://www.naukri.com/job-listings-acme-123456789012"})[2]
        assert_clean_page(body)
        self.assertIn("Added the Naukri job. jobwatch never fetches Naukri pages itself", body)
        self.assertEqual(self.store._conn.execute("SELECT COUNT(*) FROM jobs WHERE source='naukri'").fetchone()[0], 1)
        sessions.dismiss(self.store, "naukri")
        body = self.post("/leads/add", {"leads": "https://www.naukri.com/job-listings-acme-123456789013"})[2]
        hint = sessions.SIGN_IN_HINT.format(label="Naukri")
        self.assertEqual(body.count(hint), 1, "said once")
        self.assertIn('<p class="note">%s <a href="/settings#sessions">Signed-in sites</a></p>' % hint, body)
        self.assertIn("Naukri pages are never fetched by jobwatch.", body)

    def test_a_result_without_the_hint_has_no_link(self):
        fake = [{"lead": "x", "status": "off_limits", "site": "Example", "message": "Example pages are never fetched.", "jobs": []}]
        with mock.patch.object(engine, "add_leads", return_value=fake):
            body = self.post("/leads/add", {"leads": "x"})[2]
        self.assertNotIn("/settings#sessions", body)


class CopyOfTheSignedInSites(SessionsBase):
    """Pages that described LinkedIn and the boards before the signed-in sites existed (docs/SESSIONS.md) say what is true now."""

    def test_no_page_says_linkedin_search_results_are_never_read(self):
        for path in ("/settings", "/jobs", "/"):
            body = self.get(path)[2]
            for stale in ("never reads LinkedIn search results", "does not read search results", "opens only the LinkedIn"):
                self.assertNotIn(stale, body, path)
        self.assertIn("your own LinkedIn job searches", linkedin_view.HOW)

    def test_the_stats_card_points_to_signed_in_sites(self):
        from jobwatch.web.views import dashboard, start
        for out in (str(start.stats_card({"auto_submitted": 1})), str(dashboard._did((("auto_submitted", 1),)))):
            self.assertIn("stay with you until you turn them on under", out)
            self.assertIn('<a href="/settings#sessions">Settings, Signed-in sites</a>', out)
            self.assertNotIn("and so does LinkedIn unless", out)

    def test_limits_name_each_signed_in_site_and_its_daily_limit(self):
        limits = re.search(r'<section class="section" id="limits".*?</section>', self.get("/settings")[2], re.S).group(0)
        self.assertIn("No signed-in site is on, so jobwatch applies on none of them.", limits)
        sessions.accept(self.store, "naukri")
        sessions.set_cap(self.store, "naukri", 7)
        sessions.accept(self.store, HOST)
        limits = re.search(r'<section class="section" id="limits".*?</section>', self.get("/settings")[2], re.S).group(0)
        self.assertIn("at most this many a day each: Naukri 7, acme.wd5.myworkdayjobs.com %d. They count in your daily limit "
                      "too. Each site applies to one job at a time, and at most %d sites (LinkedIn apart) at the same time."
                      % (sessions.HOST_CAP, sessionlane.SITES_AT_ONCE), limits)
        self.assertIn('href="#sessions"', limits)

    def test_needs_you_counts_the_signed_in_sites(self):
        sessions.accept(self.store, "naukri")
        sessions.accept(self.store, HOST)
        body = self.get("/needs-you")[2]
        line = re.search(r'<p class="note needs__sites">(.*?)<a ', body, re.S).group(1)
        self.assertIn("2 apply in your signed-in session", line)
        self.assertIn("ask you to sign in", line)


class LastNightOfTheSignedInSites(SessionsBase):
    def test_the_sites_events_show_under_what_happened_overnight(self):
        from jobwatch.web.views import last_night as night_view
        self.store.log_event("warn", sessionlane.SEARCH_CHALLENGE_NOTE.format(label="Glassdoor"))
        self.store.log_event("warn", sessionlane.SEARCH_SIGNED_OUT_NOTE.format(label="Wellfound"))
        self.store.log_event("info", sessionlane._search_text("instahyre", "Instahyre", 14, 6, ""))
        body = self.get("/last-night")[2].replace("&#x27;", "'")
        assert_clean_page(body)
        events = re.search(r'<section class="section" id="night-events".*?</section>', body, re.S).group(0)
        for kind in ("site_check", "signed_out", "search"):
            self.assertIn(">%s<" % night_view.KIND_LABELS[kind], events)
        self.assertIn("Searched Instahyre: 14 new jobs, 6 passed your filters", events)
        self.assertNotIn("was recorded in this period", events)
        self.assertIn("Paused after a security check: Glassdoor (1 time)", body)

    def test_a_run_stopped_before_submit_reads_as_not_sent(self):
        from jobwatch import linkedinlane, report
        from jobwatch.web.views import last_night as night_view
        jid = self.job(1)
        self.store.set_application(jid, "ERROR", linkedinlane.UNSENT_NOTE.format(why=linkedinlane.UNSENT_WHY["hours"]))
        vm = night_view.night_vm(report.last_night(self.store, "2000-01-01T00:00:00"))
        error = next(c for c in vm.rows if c.key == "error")
        self.assertEqual(error.detail, "1 job was stopped before Submit and not sent (the applying hours ended): no attempt was "
                                       "spent.")
        self.assertIn("Naukri: 1 stopped before Submit.", vm.vendors)

    def test_an_offline_site_reads_as_not_sent_on_the_page(self):
        from jobwatch.apply import siteflows
        from jobwatch.db import STALE_QUEUED_NOTE
        from jobwatch.web.views import last_night as night_view
        host = "careers-initech.icims.com"
        jid = self.job(1, site="host:" + host)
        self.store.set_application(jid, "ERROR", STALE_QUEUED_NOTE)
        self.store.log_event("warn", f"{host} job {jid}: " + siteflows.OFFLINE_NOTE.format(host=host))
        body = self.get("/last-night")[2]
        assert_clean_page(body)
        counts = re.search(r'<section class="section" id="night-counts".*?</section>', body, re.S).group(0)
        self.assertIn("1 job was not sent because the site was offline (%s): nothing was sent and no attempt was spent." % host,
                      counts)
        self.assertNotIn("Why:", counts)
        self.assertIn(": 1 not sent: the site was offline.", body)
        self.assertNotIn("application failed", body)
        self.assertIn(">%s<" % night_view.KIND_LABELS["offline"], body)


if __name__ == "__main__":
    unittest.main()
