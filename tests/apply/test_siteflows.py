"""apply/siteflows.py, the site flows of the signed-in lane, on the siteflows_*.html fixtures (always run; the real-browser runs
are in test_siteflows_browser.py).

The *_job.html fixtures are the recon's signed-out job pages (second sanitising pass); the *_synthetic.html ones are hand-written
signed-in variants. SiteFake is GenericFake plus a Python stand-in for siteflows' two page scripts (_FACTS_JS, _DETAILS_JS) and
GET navigation between fixtures. Proven here: a similar-jobs Apply is never pressed; two candidates -> NEEDS_HUMAN; a link to
another site -> external; practice and review mode never press; the "submitting" record precedes any press that may apply;
one press only; a sign-in page -> signed out; a DNS failure on an iCIMS tenant -> the offline note."""
from __future__ import annotations

import html as _html
import re
import types
import unittest
from contextlib import contextmanager
from urllib.parse import urljoin

from jobwatch import engine, sessionlane, sessions
from jobwatch.apply import generic, runner, siteflows
from tests.apply.fakes import HTML_DIR, _norm_ws, parse_html, query
from tests.apply.test_generic_scan import JOB, FakeCase, GenericFake

BOARD = "https://jobs.example.com"
SIMILAR = BOARD + "/jobs/2001-platform-engineer"
WELLFOUND = "https://wellfound.com/jobs/1234567-software-engineer"
WD_JOB = "https://acme.wd5.myworkdayjobs.com/External/job/Bangalore/Full-Stack-Engineer_R100001"
WD_SITE = "host:acme.wd5.myworkdayjobs.com"
IC_JOB = "https://careers-acme.icims.com/jobs/17794/backend-engineer/job"
IC_SITE = "host:careers-acme.icims.com"
_LAND_ROLES = {"banner", "contentinfo", "navigation", "search"}
_SECT_TAGS, _SECT_ROLES = {"article", "aside", "main", "nav", "section"}, {"main", "article", "region"}
_CONTROL_ROLES = {"button", "link"}
_TAB_ROLES = {"tab", "tablist", "menu", "menubar", "menuitem"}


class SiteFake(GenericFake):
    """GenericFake on one fixture at `url`; goto() opens routes[url] (a fixture name, or (name, the address it lands on));
    fail[url] is raised instead. A link click without a fixture behaviour opens its address."""

    def __init__(self, html, clock=None, url=BOARD + "/jobs/1", routes=None, fail=None):
        super().__init__(html, clock, None, url)
        self.name, self.routes, self.fail = html, dict(routes or {}), dict(fail or {})

    def _raw(self) -> str:
        return (HTML_DIR / self.name).read_text(encoding="utf-8")

    def title(self) -> str:
        m = re.search(r"<title>(.*?)</title>", self._raw(), re.S)
        return _norm_ws(_html.unescape(m.group(1))) if m else ""

    def goto(self, url, **kw):
        self.goto_calls.append(url)
        if url in self.fail:
            raise self.fail[url]
        if url not in self.routes:
            raise RuntimeError(f"net::ERR_FAILED (the test has no page for {url})")
        got = self.routes[url]
        name, landed = got if isinstance(got, tuple) else (got, url)
        self.root, self.name, self.url = parse_html(HTML_DIR / name), name, landed
        self.emit("framenavigated", types.SimpleNamespace(url=landed, parent_frame=None))

    def evaluate(self, expr, arg=None):
        if expr == siteflows._FACTS_JS:
            return self.facts(arg)
        if expr == siteflows._DETAILS_JS:
            heads = [{"text": _norm_ws(n.visible_text()), "chrome": self._top_bar(n) is not None}
                     for s in arg for n in query(self.root, s) if not n.hidden]
            ld = re.findall(r'<script type="application/ld\+json">(.*?)</script>', self._raw(), re.S)
            return {"ld": ld, "heads": [h for h in heads if h["text"]]}
        return super().evaluate(expr, arg)

    def _top_bar(self, n):
        """True (nav or a landmark role), the header or footer outside sectioning content holding `n`, or None."""
        up = [n, *n.ancestors()]
        if any(x.tag == "nav" or x.attrs.get("role") in _LAND_ROLES for x in up):
            return True
        for i, x in enumerate(up):
            if x.tag in ("header", "footer") and not any(y.tag in _SECT_TAGS - {"nav"} or y.attrs.get("role") in _SECT_ROLES
                                                         for y in up[i + 1:]):
                return x
        return None

    def _evaluate_on(self, n, expr):
        if expr == generic._PAGE_CHROME_JS:     # nav and landmark roles; a header or footer outside sectioning content
            bar = self._top_bar(n)
            if bar is None or bar is True:
                return bar is True
            return [_norm_ws(h.visible_text()) for h in bar.find(lambda h: h.tag == "h1")] or True
        return super()._evaluate_on(n, expr)

    def _click(self, n):
        a = n.attrs
        if n.tag == "a" and a.get("href") and not {"data-next", "data-opens", "data-one-click"} & set(a):
            self.clicks.append(a.get("id") or _norm_ws(n.text())[:30])
            return self.goto(urljoin(self.url, a["href"]))
        return super()._click(n)

    # the stand-in for siteflows._FACTS_JS
    def facts(self, cfg):
        ids = {}

        def nid(n):
            return ids.setdefault(id(n), len(ids))

        def chain(n):
            return [nid(x) for x in [n, *n.ancestors()] if x.tag != "#root"]

        for n in self.root.find(lambda x: "data-jw-apply" in x.attrs):
            n.attrs.pop("data-jw-apply")
        links = [{"href": urljoin(self.url, a.attrs["href"]), "chain": chain(a)}
                 for a in self.root.find(lambda x: x.tag == "a" and "href" in x.attrs)][:cfg["max_links"]]
        heads = [t for s in cfg["title_css"] for t in query(self.root, s)][:20]
        stops = [nid(x) for x in self.root.walk() if x.tag in ("html", "body", "main") or x.attrs.get("role") == "main"]
        mains = [x for x in self.root.walk() if x.tag == "main" or x.attrs.get("role") == "main"]
        own = _norm_ws(cfg.get("title", "")).lower()
        css = [n for s in cfg["css"] for n in query(self.root, s)]
        words = re.compile(cfg["words"], re.I)
        controls, seen = [], set()

        def chrome(n):
            up = [n, *n.ancestors()]
            if any(x.tag == "nav" or x.attrs.get("role") in _LAND_ROLES for x in up):
                return True
            for i, x in enumerate(up):
                if x.tag in ("header", "footer"):
                    scoped = any(y.tag in _SECT_TAGS or y.attrs.get("role") in _SECT_ROLES for y in up[i + 1:])
                    if not scoped and not any(x in [h, *h.ancestors()] and len(own) >= 3 and
                                              own in _norm_ws(h.visible_text()).lower() for h in heads):
                        return True
            return False

        def take(el, mine):
            if id(el) in seen or len(controls) >= cfg["max_controls"]:
                return
            seen.add(id(el))
            a = el.attrs
            text = _norm_ws(el.visible_text()) or a.get("value", "")
            if not mine and not words.search(" ".join([text, a.get("aria-label", ""), a.get("title", "")])):
                return
            n = len(controls)
            a["data-jw-apply"] = str(n)
            item = next((x for x in [el, *el.ancestors()] if x.tag in ("li", "article")
                         or x.attrs.get("role") in ("listitem", "article")), None)
            controls.append({"n": n, "chain": chain(el), "tag": el.tag, "text": text, "aria": a.get("aria-label", ""),
                             "title": a.get("title", ""), "css": mine,
                             "href": urljoin(self.url, a["href"]) if el.tag == "a" and "href" in a else "",
                             "raw_href": a.get("href", ""), "target": a.get("target", ""), "chrome": chrome(el),
                             "shown": not el.hidden and not self._concealed(el),
                             "disabled": "disabled" in a or a.get("aria-disabled") == "true",
                             "item": nid(item) if item is not None else -1,
                             "go": a.get("data-apply-target") or a.get("onclick") or "",
                             "main": any(m in el.ancestors() for m in mains),
                             "tab": any(x.attrs.get("role") in _TAB_ROLES for x in [el, *el.ancestors()])})

        for el in css:
            take(el, True)
        for el in self.root.walk():
            a = el.attrs
            if el.tag == "button" or (el.tag == "a" and "href" in a) or a.get("role") in _CONTROL_ROLES or \
                    (el.tag == "input" and a.get("type") in ("submit", "button")):
                take(el, False)
        return {"url": self.url, "links": links, "titles": [chain(h) for h in heads], "stops": stops, "controls": controls,
                "has_main": bool(mains)}


class Flows(FakeCase):
    def open(self, html, url, routes=None, fail=None):
        self.page = SiteFake(html, self.clock, url, routes, fail)
        return self.page

    def flow(self, site, *, auto=True, practice=False, job=None, on_record=None, should_stop=None, check_job=None,
             answers=None):
        return siteflows.run(self.page, job or dict(JOB, url=self.page.url, apply_url=""),
                             answers if answers is not None else self.answers(), site=site, auto_submit=auto,
                             practice=practice, on_event=self.on_event, on_record=on_record or self.on_record,
                             should_stop=should_stop, check_job=check_job)

    def kinds(self):
        return [k for k in super().kinds() if k != "opened"]

    def value(self, i):
        return self.page.by_id(i).value

    def pick(self, site):
        start = self.page.url
        return siteflows.pick(siteflows.facts(self.page, siteflows.flow_for(site), JOB["title"]), site=site, start=start,
                              own=siteflows.own_keys({"url": start}, start, site))


# ------------------------------------------------------------------------------------------------------- the Apply control
class TheJobsOwnControl(Flows):
    def test_the_similar_jobs_apply_is_never_pressed(self):
        self.open("siteflows_similar_synthetic.html", SIMILAR)
        self.assertEqual(self.flow(""), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE, "", False, False))
        self.assertEqual(self.page.clicks, ["quick-apply"])
        self.assertEqual(self.kinds(), ["submitting", "confirmation"])
        self.assertEqual(self.records[0][2], [])                    # the marker came before the one press
        for other in ("similar-1", "similar-2", "similar-3"):
            self.assertEqual(self.page.by_id(other).text(), "Apply")

    def test_without_the_job_s_own_apply_nothing_on_other_cards_is_pressed(self):
        self.open("siteflows_similar_synthetic.html", SIMILAR)
        self.page.hide("quick-apply")
        self.assertEqual(self.flow(""), ("NEEDS_HUMAN", siteflows.NONE_NOTE, "", False, False))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_two_candidates_are_left_for_you(self):
        for site in ("naukri", ""):
            self.records.clear()
            self.open("siteflows_naukri_both_synthetic.html", "https://www.naukri.com/job-listings-backend-developer-initech-pune-"
                                                              "123456789012")
            self.assertEqual(self.flow(site), ("NEEDS_HUMAN", siteflows.MANY_NOTE.format(n=2), "", False, False))
            self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_a_link_to_another_site_is_handed_to_the_lane_unopened(self):
        self.open("siteflows_external_synthetic.html", BOARD + "/jobs/3003-data-engineer")
        got = self.flow("")
        self.assertEqual((got.status, got.external), ("SKIPPED", "https://careers.acme.example/jobs/3003/apply"))
        self.assertEqual((self.page.goto_calls, self.page.clicks, self.kinds()), ([], [], []))

    def test_a_same_site_company_site_link_is_followed_by_get_to_learn_where_it_leads(self):
        landed = "https://careers.acme.example/jobs/3003/apply"
        self.open("siteflows_external_synthetic.html", BOARD + "/jobs/3003-data-engineer",
                  routes={BOARD + "/out/3003": ("generic_one_page.html", landed)})
        self.page.hide("company-site")
        self.page.reveal("redirect")
        got = self.flow("")
        self.assertEqual((got.status, got.external), ("SKIPPED", landed))
        self.assertEqual((self.page.goto_calls, self.page.submits, self.kinds()), ([BOARD + "/out/3003"], 0, []))

    def test_an_employer_page_whose_apply_goes_to_a_form_service(self):
        self.open("siteflows_icims_job.html", "https://www.acme.example/company/careers/details/17794")
        got = self.flow("host:acme.example")
        self.assertEqual(got.status, "SKIPPED")
        self.assertTrue(got.external.startswith("https://forms.example.com/forms/d/e/FAKEFORMID/viewform"), got.external)

    def test_only_sign_in_to_apply_means_signed_out(self):
        self.open("siteflows_glassdoor_job.html", "https://www.glassdoor.co.in/job-listing/x-JV_IC1_KO0,1_KE2,3.htm?jl=1000000007919")
        self.assertEqual(self.flow("glassdoor"), ("NEEDS_HUMAN", sessions.signed_out_note("glassdoor"), "", False, True))
        self.assertEqual((self.page.clicks, self.kinds()), ([], []))

    def test_only_applied_is_skipped(self):
        self.open("siteflows_instahyre_applied_synthetic.html", "https://www.instahyre.com/job-100001-backend-developer/")
        self.page.by_id("job_details_top").children = ["Applied"]
        self.assertEqual(self.flow("instahyre"), ("SKIPPED", siteflows.APPLIED_NOTE.format(label="Instahyre"), "", False, False))
        self.assertEqual(self.page.clicks, [])

    def test_the_recon_pages_each_show_one_apply_control_for_the_job(self):
        for name, url, site, want in (
                ("siteflows_instahyre_job.html", "https://www.instahyre.com/job-100001-backend-developer/", "instahyre",
                 "Apply now"),
                ("siteflows_wellfound_job.html", WELLFOUND, "wellfound", "Apply Now"),
                ("siteflows_cutshort_job.html", "https://cutshort.io/job/Backend-Engineer-Acme-KKo2aaaa", "cutshort",
                 "Apply to this job"),
                ("siteflows_workday_job.html", WD_JOB, WD_SITE, "Apply"),
                ("siteflows_glassdoor_easyapply_synthetic.html", "https://www.glassdoor.co.in/job-listing/x.htm?jl=1",
                 "glassdoor", "Easy Apply")):
            self.open(name, url)
            got = self.pick(site)
            self.assertEqual((got.kind, (got.control or {}).get("text"), bool((got.control or {}).get("css"))),
                             ("one", want, True), name)

    def test_only_cutshort_s_recorded_copies_count_once(self):
        # Until 2026-12-29 any two buttons with the same words and action counted as one control, so another job's "Apply" in
        # a card without a link was pressed as this job's (safety review 3, P0-4). Now only provable copies merge: links to one
        # address, Wellfound's target, and Cutshort's own selector, whose recorded page shows these two buttons.
        self.open("siteflows_cutshort_job.html", "https://cutshort.io/job/Backend-Engineer-Acme-KKo2aaaa")
        f = siteflows.facts(self.page, siteflows.FLOWS["cutshort"])
        self.assertEqual([c["text"] for c in f["controls"] if c["text"] == "Apply to this job"], ["Apply to this job"] * 2)
        self.assertEqual(self.pick("cutshort").kind, "one")
        self.assertEqual(self.pick(""), siteflows.Choice("many", count=2))     # the generic rules: two buttons, two controls


class NeverPressedOutsideAuto(Flows):
    def test_practice_and_review_never_press_a_control_that_may_apply(self):
        for name, url, site in (("siteflows_instahyre_applied_synthetic.html", "https://www.instahyre.com/job-100001-backend/",
                                 "instahyre"),
                                ("siteflows_cutshort_job.html", "https://cutshort.io/job/Backend-Engineer-Acme-KKo2aaaa",
                                 "cutshort"),
                                ("siteflows_glassdoor_easyapply_synthetic.html", "https://www.glassdoor.co.in/job-listing/x.htm",
                                 "glassdoor"),
                                ("siteflows_similar_synthetic.html", SIMILAR, "")):
            for kw, note in (({"practice": True}, f"{engine.PRACTICE_NOTE}; {generic.READY_NOTE}"),
                             ({"auto": False}, generic.READY_NOTE)):
                self.records.clear()
                self.open(name, url)
                self.assertEqual(self.flow(site, **kw), ("FILLED", note, "", False, False), (name, kw))
                self.assertEqual((self.page.clicks, self.kinds(), self.page.submits), ([], [], 0), (name, kw))

    def test_a_refused_marker_means_no_press(self):
        def refuse(kind, data):
            if kind == "submitting":
                raise sessionlane.SubmitRefused("Submit is not allowed for this run")
        self.open("siteflows_instahyre_applied_synthetic.html", "https://www.instahyre.com/job-100001-backend/")
        self.assertEqual(self.flow("instahyre", on_record=refuse), ("NEEDS_HUMAN", generic.MARKER_NOTE, "", False, False))
        self.assertEqual(self.page.clicks, [])


class OneClick(Flows):
    def test_auto_writes_the_marker_then_presses_once(self):
        self.open("siteflows_instahyre_applied_synthetic.html", "https://www.instahyre.com/job-100001-backend/")
        self.assertEqual(self.flow("instahyre"), ("SUBMITTED", generic.ONE_CLICK_SENT_NOTE, "", False, False))
        self.assertEqual(self.page.clicks, ["job_details_top"])
        self.assertEqual([(k, c) for k, _s, c in self.records], [("submitting", []), ("confirmation", ["job_details_top"])])

    def test_a_press_that_only_opens_a_sign_up_box_is_signed_out_and_nothing_is_typed(self):
        for stop in (None, lambda: generic.scan(self.page).meta["password"]):    # the lane's watch stops on a password field
            self.records.clear()
            self.open("siteflows_instahyre_signup_synthetic.html", "https://www.instahyre.com/job-100001-backend/")
            self.assertEqual(self.flow("instahyre", should_stop=stop),
                             ("NEEDS_HUMAN", sessions.signed_out_note("instahyre"), "", False, True))
            # no form request after the press: it sent nothing, so the park can resume (2026-12-29, D7)
            self.assertEqual((self.page.clicks, self.kinds()), (["job_details_top"], ["submitting", "nothing_sent"]))
            self.assertEqual((self.value("su-email"), self.value("su-password")), ("", ""))

    def test_a_same_site_apply_link_is_pressed_after_the_marker_and_its_form_filled(self):
        from tests.apply.fakes import Node
        self.open("siteflows_similar_synthetic.html", SIMILAR, {SIMILAR + "/apply": "generic_one_page.html"})
        old = self.page.by_id("quick-apply")
        link = Node("a", {"id": "quick-apply", "href": "/jobs/2001-platform-engineer/apply", "target": "_blank"}, old.parent)
        link.children = ["Apply"]
        old.parent.children[old.parent.children.index(old)] = link
        status, _note, *_ = self.flow("")
        self.assertEqual((status, self.page.goto_calls, self.page.submits), ("SUBMITTED", [SIMILAR + "/apply"], 1))
        self.assertEqual(self.kinds(), ["submitting", "answers", "submitting", "confirmation"])
        self.assertEqual(self.records[0][2], [])

    def test_generic_one_click_presses_easy_apply_in_the_job_s_own_header(self):
        # Glassdoor's Easy Apply sits in the pane's own <header>, which holds the job's h1 (recon). Until 2026-12-29
        # generic._PAGE_CHROME_JS counted every <header> as page chrome and one_click left it for you; now a header or footer is
        # chrome only outside sectioning content and without an h1 (nav and the landmark roles always are).
        self.open("siteflows_glassdoor_easyapply_synthetic.html", "https://www.glassdoor.co.in/job-listing/x.htm?jl=1")
        status, _note, *_ = self.flow("glassdoor")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual((self.page.clicks, self.page.submits), (["easy-apply-top", "submit-app"], 1))
        self.assertEqual([k for k in self.kinds() if k == "submitting"], ["submitting", "submitting"])
        self.assertEqual(self.records[0][2], [])                    # the marker came before the press

    def test_a_press_that_opens_a_form_asking_for_a_password_is_signed_out_and_nothing_is_typed(self):
        from tests.apply.fakes import Node
        self.open("siteflows_glassdoor_easyapply_synthetic.html", "https://www.glassdoor.co.in/job-listing/x.htm?jl=1")
        self.page.root.find(lambda n: n.tag == "header")[0].tag = "div"
        form = self.page.by_id("application-form")
        form.children.append(Node("input", {"type": "password", "id": "pw", "name": "pw"}, form))
        self.assertEqual(self.flow("glassdoor"), ("NEEDS_HUMAN", sessions.signed_out_note("glassdoor"), "", False, True))
        self.assertEqual((self.value("first_name"), self.value("pw"), self.page.submits), ("", "", 0))
        self.assertEqual(self.page.clicks, ["easy-apply-top"])

    def test_a_press_that_opens_a_form_fills_it_and_writes_the_marker_again_before_its_submit(self):
        self.open("siteflows_glassdoor_easyapply_synthetic.html", "https://www.glassdoor.co.in/job-listing/x.htm?jl=1")
        self.page.root.find(lambda n: n.tag == "header")[0].tag = "div"
        status, _note, *_ = self.flow("glassdoor")
        self.assertEqual(status, "SUBMITTED")
        self.assertEqual(self.page.clicks, ["easy-apply-top", "submit-app"])
        self.assertEqual(self.page.submits, 1)
        self.assertEqual([(k, s, c) for k, s, c in self.records if k == "submitting"],
                         [("submitting", 0, []), ("submitting", 0, ["easy-apply-top"])])
        self.assertEqual(self.value("first_name"), "Test")


# ----------------------------------------------------------------------------------------------------------- per site
class Wellfound(Flows):
    ROUTES = {WELLFOUND + "?autoOpenApplication=true": "siteflows_wellfound_application_synthetic.html"}

    def test_apply_opens_the_application_by_get_and_the_generic_applier_sends_it(self):
        self.open("siteflows_wellfound_job.html", WELLFOUND, self.ROUTES)
        self.assertEqual(self.flow("wellfound"), ("SUBMITTED", generic.SENT_NOTE, "", False, False))
        self.assertEqual(self.page.goto_calls, [WELLFOUND + "?autoOpenApplication=true"])
        self.assertEqual((self.page.clicks, self.page.submits), (["submit-app"], 1))
        self.assertEqual(self.kinds(), ["submitting", "confirmation"])
        self.assertEqual(self.records[0][0], "opened")

    def test_practice_opens_and_fills_but_never_sends(self):
        self.open("siteflows_wellfound_job.html", WELLFOUND, self.ROUTES)
        self.assertEqual(self.flow("wellfound", practice=True), ("FILLED", engine.PRACTICE_NOTE, "", False, False))
        self.assertEqual((self.page.submits, "submitting" in self.kinds()), (0, False))

    def test_the_target_comes_from_the_button_else_the_job_address(self):
        start = WELLFOUND + "?utm=1"
        self.assertEqual(siteflows._target({"go": "/jobs/1234567-software-engineer?autoOpenApplication=true"}, start),
                         WELLFOUND + "?autoOpenApplication=true")
        self.assertEqual(siteflows._target({"go": "window.location.href='/jobs/1234567-software-engineer?autoOpenApplication=true'"},
                                           start), WELLFOUND + "?autoOpenApplication=true")
        for go in ("", "https://elsewhere.example/x?autoOpenApplication=true", "/jobs/1234567-software-engineer"):
            self.assertEqual(siteflows._target({"go": go}, start), WELLFOUND + "?autoOpenApplication=true", go)


class Workday(Flows):
    ROUTES = {WD_JOB + "/apply": "siteflows_workday_choice_synthetic.html",
              WD_JOB + "/apply/applyManually": "siteflows_workday_wizard_synthetic.html"}

    def test_apply_then_apply_manually_then_the_wizard_with_workday_s_words(self):
        self.open("siteflows_workday_job.html", WD_JOB, self.ROUTES)
        self.assertEqual(self.flow(WD_SITE), ("SUBMITTED", generic.SENT_NOTE, "", False, False))
        self.assertEqual(self.page.goto_calls, [WD_JOB + "/apply", WD_JOB + "/apply/applyManually"])
        self.assertEqual(self.page.clicks, ["Apply Manually", "next-1", "next-2", "submit-app"])
        self.assertEqual(self.page.submits, 1)
        # the marker before each step's press too: "Save and Continue" may send (2026-12-29, D2)
        self.assertEqual(self.kinds(), ["submitting", "submitting", "answers", "submitting", "confirmation"])
        self.assertEqual((self.value("legalName--firstName"), self.value("email")), ("Test", "test@example.com"))

    def test_practice_presses_nothing_not_even_apply_manually(self):
        # Workday's "Save and Continue" saves a draft application in your account on the tenant (safety review 3, P2-7), and
        # since review 5 (F-11, 2026-12-29) practice and review press no control at all: they stop at the start page.
        self.open("siteflows_workday_job.html", WD_JOB, self.ROUTES)
        self.assertEqual(self.flow(WD_SITE, practice=True),
                         ("FILLED", f"{engine.PRACTICE_NOTE}; {siteflows.CHOICE_YOURS_NOTE}", "", False, False))
        self.assertEqual((self.page.clicks, self.page.submits, self.page.goto_calls), ([], 0, [WD_JOB + "/apply"]))

    def test_a_create_account_page_is_signed_out_and_nothing_is_typed(self):
        self.open("siteflows_workday_job.html", WD_JOB,
                  dict(self.ROUTES, **{WD_JOB + "/apply/applyManually": "siteflows_workday_signin_synthetic.html"}))
        got = self.flow(WD_SITE)
        self.assertEqual(got, ("NEEDS_HUMAN", siteflows.TENANT_SIGNIN_NOTE.format(host="acme.wd5.myworkdayjobs.com"), "", False,
                               True))
        self.assertIn("create your account", got.note)
        self.assertEqual((self.value("ca-email"), self.value("ca-password"), self.kinds()), ("", "", []))
        self.assertEqual(self.page.clicks, ["Apply Manually"])

    def test_the_words_of_the_wizard_are_generic_s_step_and_final_words(self):
        for t in ("Save and Continue", "Next", "Review"):
            self.assertTrue(generic._STEP_RE.search(t) and not generic._NEVER_RE.search(t), t)
        self.assertTrue(runner.SUBMIT_RE.search("Submit"))
        for t in ("Autofill with Resume", "Use My Last Application"):
            self.assertFalse(siteflows.MANUAL_RE.search(t) or siteflows.APPLY_RE.search(t), t)


class Icims(Flows):
    def test_a_dns_failure_on_the_tenant_is_the_offline_note_and_nothing_is_pressed(self):
        apply = IC_JOB + "?mode=apply"
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB,
                  fail={apply: RuntimeError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {apply}")})
        self.assertEqual(self.flow(IC_SITE),
                         ("ERROR", siteflows.OFFLINE_NOTE.format(host="careers-acme.icims.com"), "", False, False))
        self.assertEqual((self.page.goto_calls, self.page.clicks, self.kinds()), ([apply], [], []))

    def test_another_failure_or_another_host_is_a_plain_error(self):
        apply = IC_JOB + "?mode=apply"
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB, fail={apply: RuntimeError("Timeout 60000ms exceeded")})
        self.assertEqual(self.flow(IC_SITE).status, "ERROR")
        self.assertNotIn("offline", self.flow(IC_SITE).note)
        self.assertFalse(siteflows.offline("net::ERR_NAME_NOT_RESOLVED", "https://careers.acme.example/jobs/1"))
        self.assertTrue(siteflows.offline("net::ERR_CONNECTION_REFUSED at x", "https://icims.com/x"))

    def test_a_login_page_without_a_password_field_is_still_signed_out(self):
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB, {IC_JOB + "?mode=apply": "siteflows_icims_login_synthetic.html"})
        self.assertEqual(self.flow(IC_SITE), ("NEEDS_HUMAN", siteflows.TENANT_SIGNIN_NOTE.format(host="careers-acme.icims.com"),
                                              "", False, True))
        self.assertEqual((self.value("email"), self.page.clicks, self.page.submits), ("", [], 0))

    def test_the_apply_link_opens_the_form_and_the_generic_applier_fills_it(self):
        self.open("siteflows_icims_tenant_synthetic.html", IC_JOB, {IC_JOB + "?mode=apply": "generic_one_page.html"})
        status, _note, *_ = self.flow(IC_SITE)
        self.assertEqual((status, self.page.submits), ("SUBMITTED", 1))
        self.assertEqual(self.page.goto_calls, [IC_JOB + "?mode=apply"])


# ----------------------------------------------------------------------------------------------------- the run itself
class TheRun(Flows):
    def test_check_job_reads_the_posting_first_and_its_answer_ends_the_run(self):
        seen = []

        def held(details, text):
            seen.append(dict(details))
            return "SKIPPED", "outside your filters"
        self.open("siteflows_similar_synthetic.html", SIMILAR)
        self.assertEqual(self.flow("", check_job=held), ("SKIPPED", "outside your filters", "", False, False))
        self.assertEqual((seen[0]["title"], seen[0]["company"], seen[0]["location"]),
                         ("Platform Engineer", "Globex", "Hyderabad, Telangana, India"))
        self.assertEqual(seen[0]["description"], "Run the platform & its tools.")
        self.assertEqual(self.page.clicks, [])

    def test_check_job_is_not_called_when_no_title_can_be_read(self):
        calls = []
        self.open("siteflows_naukri_both_synthetic.html", BOARD + "/jobs/9")
        self.page.root.find(lambda n: n.tag == "h1")[0].children = []
        self.flow("", check_job=lambda d, t: calls.append(d))
        self.assertEqual(calls, [])

    def test_a_stop_before_anything_and_a_captcha_on_the_page(self):
        self.open("siteflows_similar_synthetic.html", SIMILAR)
        self.assertEqual(self.flow("", should_stop=lambda: True), ("ERROR", runner.STOPPED_NOTE, "", False, False))
        self.open("generic_captcha.html", BOARD + "/jobs/5")
        self.assertEqual(self.flow(""), ("NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE, "", True, False))
        self.assertEqual(self.page.clicks, [])

    def test_the_lane_runs_the_flow_through_default_flow(self):
        page = SiteFake("siteflows_similar_synthetic.html", self.clock, "about:blank", {SIMILAR: "siteflows_similar_synthetic.html"})
        self.page = page

        @contextmanager
        def opener(profile_dir):
            yield types.SimpleNamespace(pages=[page], new_page=lambda: page)
        got = sessionlane.run(dict(JOB, url=SIMILAR, apply_url=""), self.answers(), site="host:jobs.example.com", address=SIMILAR,
                              auto_submit=True, practice=False, profile_dir=str(self.home), opener=opener,
                              flow=sessionlane.default_flow, on_record=self.on_record)
        self.assertEqual(got, sessionlane.Result("SUBMITTED", generic.ONE_CLICK_SENT_NOTE))
        self.assertEqual(page.clicks, ["quick-apply"])
        self.assertEqual(self.kinds(), ["submitting", "confirmation"])


# --------------------------------------------------------------------------------------------------------- pure rules
class Words(unittest.TestCase):
    def test_classify(self):
        c = siteflows.classify
        for t in ("Apply", "Apply now", "Apply Now", "Easy Apply", "Apply to this job", "Apply for this job online", "I'm interested",
                  "Apply \u2192"):
            self.assertEqual(c({"text": t}), "apply", t)
        for t in ("Apply on company site", "Apply on the company's website", "Apply externally"):
            self.assertEqual(c({"text": t}), "external", t)
        for t in ("Sign in to apply", "Login to apply", "Register to apply"):
            self.assertEqual(c({"text": t}), "signin", t)
        for t in ("Applied", "Application sent", "Already applied"):
            self.assertEqual(c({"text": t}), "applied", t)
        for t in ("Apply to similar jobs", "Apply to all", "Bulk apply", "Save", "Share", "Refer a friend", "Create job alert",
                  "Follow", "Subscribe", "Sign in", "Log in", "Register", "Apply with LinkedIn", "Apply Manually", "Apply later"):
            self.assertEqual(c({"text": t}), "", t)
        self.assertEqual(c({"text": "", "aria": "Apply to similar jobs", "css": True}), "")
        self.assertEqual(c({"text": "", "aria": "Apply", "css": True}), "apply")
        self.assertEqual(c({"text": "Go", "css": True}), "apply")
        self.assertEqual(c({"text": "Apply", "disabled": True}), "")

    def test_flows_and_the_unverified_boards(self):
        self.assertEqual(siteflows.UNVERIFIED, frozenset(("linkedin", "naukri", "indeed")))
        for key in siteflows.UNVERIFIED:
            f = siteflows.flow_for(key)
            self.assertEqual((f.apply_css, f.get_re, f.target), ((), None, False), key)
        self.assertEqual(siteflows.flow_for("host:acme.wd5.myworkdayjobs.com").key, "workday")
        self.assertEqual(siteflows.flow_for("host:careers-acme.icims.com").key, "icims")
        self.assertIs(siteflows.flow_for("host:careers.acme.example"), siteflows.GENERIC)
        self.assertIs(siteflows.flow_for("host:myworkdayjobs.com.evil.example"), siteflows.GENERIC)
        self.assertEqual(siteflows.signed_out_note("instahyre"), sessions.signed_out_note("instahyre"))
        self.assertEqual(siteflows.signed_out_note(WD_SITE), siteflows.TENANT_SIGNIN_NOTE.format(host="acme.wd5.myworkdayjobs.com"))

    def test_details_of(self):
        d = siteflows.details_of({"ld": ['{"@graph": [{"@type": ["JobPosting"], "title": "SRE", "hiringOrganization": "Initech",'
                                        ' "description": "&lt;p&gt;Keep it up&lt;/p&gt;"}]}', "not json"], "heads": ["SRE"]})
        self.assertEqual(d, {"title": "SRE", "company": "Initech", "location": "", "description": "Keep it up"})
        self.assertEqual(siteflows.details_of({"heads": ["Backend Engineer", "Backend Engineer"]})["title"], "Backend Engineer")
        self.assertEqual(siteflows.details_of({"heads": ["Backend Engineer", "Similar job"]})["title"], "")
        self.assertEqual(siteflows.details_of(None)["title"], "")


def _facts(controls, links=(), titles=(), stops=(0,)):
    return {"controls": list(controls), "links": [{"href": h, "chain": ch} for h, ch in links], "titles": list(titles),
            "stops": list(stops)}


def _btn(n, chain, text="Apply", **kw):
    return dict({"n": n, "chain": chain, "tag": "button", "text": text, "shown": True, "item": -1}, **kw)


class Pick(unittest.TestCase):
    """Element ids: 0 body, 1 main, 2 the job's top card, 3 its heading, 4 a sidebar, 5..: cards."""
    START = BOARD + "/jobs/1-platform-engineer"

    def pick(self, facts, site=""):
        return siteflows.pick(facts, site=site, start=self.START, own=siteflows.own_keys({}, self.START, site))

    def test_another_job_s_card_reaches_up_to_but_not_past_the_job_s_heading_or_main(self):
        mine = _btn(0, [20, 2, 1, 0])
        other = _btn(1, [21, 5, 4, 1, 0])
        links = [(BOARD + "/jobs/2-data-engineer", [22, 5, 4, 1, 0])]
        got = self.pick(_facts([mine, other], links, titles=[[3, 2, 1, 0]], stops=[0, 1]))
        self.assertEqual((got.kind, got.control["n"]), ("one", 0))
        got = self.pick(_facts([other], links, titles=[[3, 2, 1, 0]], stops=[0, 1]))
        self.assertEqual(got.kind, "none")
        lone = _btn(1, [21, 5, 4, 0])                       # no main element: the card still stops below the heading's box
        got = self.pick(_facts([_btn(0, [20, 2, 0]), lone], [(BOARD + "/jobs/2-x", [22, 5, 4, 0])], titles=[[3, 2, 0]]))
        self.assertEqual((got.kind, got.control["n"]), ("one", 0))

    def test_a_link_to_this_job_never_makes_a_card(self):
        mine = _btn(0, [20, 2, 1, 0])
        links = [(self.START, [23, 2, 1, 0]), (self.START + "/apply", [24, 2, 1, 0])]
        self.assertEqual(self.pick(_facts([mine], links, stops=[0])).kind, "one")

    def test_a_list_item_that_links_elsewhere_on_the_site_is_another_card(self):
        other = _btn(1, [21, 6, 4, 1, 0], item=6)
        mine = _btn(0, [20, 7, 2, 1, 0], item=7)            # a list of the job's own actions holds no link
        got = self.pick(_facts([mine, other], [(BOARD + "/company/initech", [25, 6, 4, 1, 0])], stops=[0, 1]))
        self.assertEqual((got.kind, got.control["n"]), ("one", 0))

    def test_chrome_hidden_and_nested_controls_do_not_count(self):
        got = self.pick(_facts([_btn(0, [20, 2, 1, 0]), _btn(1, [21, 9, 0], chrome=True), _btn(2, [26, 2, 1, 0], shown=False),
                                _btn(3, [27, 20, 2, 1, 0], tag="span")]))
        self.assertEqual((got.kind, got.control["n"]), ("one", 0))

    def test_copies_count_once_different_actions_twice(self):
        a = _btn(0, [20, 2, 1, 0], tag="a", href=BOARD + "/x/apply#top", raw_href="/x/apply#top", text="Apply")
        b = _btn(1, [21, 2, 1, 0], tag="a", href=BOARD + "/x/apply", raw_href="/x/apply", text="Apply now")
        self.assertEqual(self.pick(_facts([a, b])).kind, "one")
        c = _btn(2, [22, 2, 1, 0], text="Apply on company site")
        self.assertEqual(self.pick(_facts([a, b, c])), siteflows.Choice("many", count=2))
        s = _btn(3, [23, 2, 1, 0], text="Sign in to apply")
        self.assertEqual(self.pick(_facts([a, s])), siteflows.Choice("many", count=2))
        self.assertEqual(self.pick(_facts([s])).kind, "signed_out")

    def test_a_site_selector_match_rules_out_word_matches(self):
        sel = _btn(0, [20, 2, 1, 0], text="Apply now", css=True)
        words = _btn(1, [21, 2, 1, 0], text="Apply on company site")
        got = self.pick(_facts([sel, words]))
        self.assertEqual((got.kind, got.control["n"]), ("one", 0))
        self.assertEqual(self.pick(_facts([dict(sel, css=False), words])).kind, "many")

    def test_job_keys(self):
        k = siteflows._job_key
        self.assertEqual(k("https://wellfound.com/jobs/1234567-software-engineer", WELLFOUND, "wellfound"), "id:1234567")
        self.assertEqual(k(WD_JOB.replace("/External", "/en-US/External"), WD_JOB, WD_SITE),
                         "path:/external/job/bangalore/full-stack-engineer_r100001")
        self.assertEqual(k("https://elsewhere.example/jobs/1", WD_JOB, WD_SITE), "")
        self.assertEqual(k(BOARD + "/about", BOARD + "/jobs/1", ""), "")
        own = siteflows.own_keys({}, WD_JOB, WD_SITE)
        self.assertEqual(siteflows._canon(k(WD_JOB + "/apply", WD_JOB, WD_SITE), own), "self")
        self.assertNotEqual(siteflows._canon(k(WD_JOB[:-1] + "2", WD_JOB, WD_SITE), own), "self")
        own = siteflows.own_keys({}, BOARD + "/jobs/30031-data-engineer", "")
        self.assertEqual(siteflows._canon(k(BOARD + "/jobs/30031/apply", BOARD + "/jobs/30031-data-engineer", ""), own), "self")
        self.assertNotEqual(siteflows._canon(k(BOARD + "/jobs/2026-data", BOARD + "/jobs/2026-backend", ""),
                                             siteflows.own_keys({}, BOARD + "/jobs/2026-backend", "")), "self")


if __name__ == "__main__":
    unittest.main()
