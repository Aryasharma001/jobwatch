"""The generic applier's page scan (apply/generic.py): the extension's scanner run inside the page, then ext/plan.py's field
model. Pure tests always run; the real-browser tests (JOBWATCH_BROWSER=1) open the local generic_*.html fixtures on 127.0.0.1.

Also holds the scaffolding the other test_generic_* modules share: GenericFake (FakePage plus what the fixtures' scripts do and a
small stand-in for the in-page scanner) and Site (a local server that records beacons and form requests)."""
from __future__ import annotations

import functools
import http.server
import re
import threading
import types
import unittest
from unittest import mock

from jobwatch.apply import generic, runner
from tests.apply._common import HomeTestCase
from tests.apply.fakes import HTML_DIR, FakeClock, FakePage, _norm_ws
from tests.apply.test_browser import ENABLED

JOB = {"source": "host:careers.acme.example", "company": "Acme Corp", "title": "Software Engineer", "location": "Bengaluru, India",
       "url": "https://careers.acme.example/jobs/1", "apply_url": "https://careers.acme.example/jobs/1/apply"}
_CONCEALED = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?![.\d])|(?:left|top)\s*:\s*-\d{3,}px|"
                        r"(?:width|height)\s*:\s*[01]px", re.I)


def rec(ref, label, kind, *, typ="", required=False, options=(), name="", id_="", hint="", placeholder=""):
    """One record as the extension's scanner reports it (plus the generic scan's locator hint)."""
    return {"ref": ref, "label": label, "kind": kind, "type": typ or kind, "required": required,
            "options": [o if isinstance(o, dict) else {"value": o, "text": o} for o in options],
            "signals": {"label": label, "aria": "", "placeholder": placeholder, "name": name, "id": id_, "autocomplete": "",
                        "legend": "", "section": "", "automation": ""}, "hint": hint}


class GenericFake(FakePage):
    """FakePage plus the fixtures' own scripts (wizard steps, a dialog an Apply button opens, a one-click Apply) and a stand-in
    for the in-page scanner: the visible controls of #application-form, labelled by label[for], a wrapping label, aria-label,
    aria-labelledby or the fieldset legend. The real scanner's exclusions are proven by the browser tests."""

    def __init__(self, html, clock=None, outcome=None, url="http://local/job"):
        super().__init__(html, clock, outcome, url)
        self.moves = {}             # control id -> address the page moves to once that control gets input
        self.unseen = set()         # control ids the stand-in scanner does not report
        self.extra = []             # records the stand-in scanner adds (a row of buttons, which it does not read)
        self.quiet_one_click = False

    def evaluate(self, expr, arg=None):
        if expr == generic._AREA_JS:
            return self.area()
        if expr == generic._DIALOGS_JS:
            return self.dialogs()
        if "data-jw-form" in expr:
            return self.scan_records()
        return super().evaluate(expr, arg)

    def dialogs(self):
        """The stand-in for generic._DIALOGS_JS: every dialog showing, with its name, headings, text, buttons and fields."""
        heading = ("h1", "h2", "h3", "h4", "h5", "h6", "legend")
        out = []
        for box in self.root.find(lambda x: x.tag == "dialog" or x.attrs.get("aria-modal") == "true"
                                  or x.attrs.get("role") in ("dialog", "alertdialog")):
            if self._concealed(box) or any(a.hidden for a in box.ancestors()):
                continue
            by = self.by_id(box.attrs.get("aria-labelledby", "\0"))
            heads = [box.attrs.get("aria-label", ""), _norm_ws(by.visible_text()) if by is not None else ""]
            heads += [_norm_ws(h.visible_text()) for h in box.find(lambda x: x.tag in heading)]
            fields = [{"type": (n.attrs.get("type") or ("text" if n.tag == "input" else n.tag)).lower(),
                       "name": n.attrs.get("name", "") or n.attrs.get("id", ""), "auto": n.attrs.get("autocomplete", ""),
                       "label": self._label_of(n) or n.attrs.get("placeholder", "")}
                      for n in box.find(lambda x: x.tag in ("input", "select", "textarea")) if not self._concealed(n)
                      and (n.attrs.get("type") or "").lower() not in ("hidden", "submit", "button", "image", "reset")]
            buttons = [_norm_ws(b.visible_text()) for b in box.find(lambda x: x.tag == "button") if not self._concealed(b)]
            out.append({"heads": [h for h in heads if h], "text": _norm_ws(box.visible_text()), "buttons": [b for b in buttons if b],
                        "fields": fields})
        return out

    def area(self):
        """The stand-in for generic._AREA_JS: the dialog holding the marked form (else the form and the headings right above it):
        its name, headings, text and buttons."""
        marked = self.root.find(lambda x: "data-jw-form" in x.attrs)
        if not marked:
            return None
        form = marked[0]
        box = next((a for a in [form, *form.ancestors()] if a.tag == "dialog" or a.attrs.get("aria-modal") == "true"
                    or a.attrs.get("role") in ("dialog", "alertdialog")), form)
        heading = ("h1", "h2", "h3", "h4", "h5", "h6", "legend")
        heads = [box.attrs.get("aria-label", "")] + [_norm_ws(h.visible_text()) for h in box.find(lambda x: x.tag in heading)]
        text = _norm_ws(box.visible_text())
        if box is form and form.parent is not None:
            sibs = [c for c in form.parent.children if not isinstance(c, str)]
            for prev in reversed(sibs[max(0, sibs.index(form) - 3):sibs.index(form)]):
                heads += [_norm_ws(h.visible_text()) for h in [prev, *prev.find(lambda x: x.tag in heading)] if h.tag in heading]
                text = _norm_ws(prev.visible_text()) + " " + text
        buttons = [_norm_ws(b.visible_text()) or b.attrs.get("value", "") for b in box.find(
            lambda x: x.tag == "button" or (x.tag == "input" and x.attrs.get("type") in ("submit", "button")))
            if not self._concealed(b)]
        return {"heads": [h for h in heads if h], "text": text, "buttons": [b for b in buttons if b]}

    def _concealed(self, n) -> bool:
        if n.hidden or any(a.attrs.get("aria-hidden") == "true" for a in [n, *n.ancestors()]):
            return True
        return n.attrs.get("type") != "file" and bool(_CONCEALED.search(n.attrs.get("style", "")))

    def _label_of(self, n) -> str:
        i = n.attrs.get("id")
        lab = self.root.find(lambda x: x.tag == "label" and i and x.attrs.get("for") == i)
        wrap = next((a for a in n.ancestors() if a.tag == "label"), None)
        by = self.by_id(n.attrs.get("aria-labelledby", "\0"))
        text = (lab[0].text() if lab else "") or (wrap.text() if wrap else "") or n.attrs.get("aria-label", "") or \
            (by.text() if by is not None else "")
        return _norm_ws(text)

    def scan_records(self):
        for n in self.root.find(lambda x: "data-jw-form" in x.attrs):
            n.attrs.pop("data-jw-form")
        password = any(n.tag == "input" and n.attrs.get("type") == "password" and not self._concealed(n) for n in self.root.walk())
        form = self._form()
        if form is None or form.hidden:
            return {"records": [], "password": password, "scope": False}
        out, seen = [], set()
        for n in form.walk():
            if n.tag not in ("input", "select", "textarea") or "disabled" in n.attrs or self._concealed(n) or \
                    n.attrs.get("id") in self.unseen:
                continue
            typ = (n.attrs.get("type") or "text").lower() if n.tag == "input" else n.tag
            if typ in ("hidden", "submit", "button", "password", "image", "reset"):
                continue
            name, i = n.attrs.get("name", ""), n.attrs.get("id", "")
            if typ in ("radio", "checkbox") and name:
                if name in seen:
                    continue
                seen.add(name)
                members = [m for m in form.walk() if m.tag == "input" and m.attrs.get("name") == name]
                fs = next((a for a in n.ancestors() if a.tag == "fieldset"), None)
                legend = next((c for c in (fs.children if fs else []) if not isinstance(c, str) and c.tag == "legend"), None)
                label = _norm_ws(legend.text()) if legend is not None else self._label_of(n)
                out.append(rec("name:" + name, label.rstrip(" *"), typ, required="required" in n.attrs or "*" in label,
                               options=[{"value": m.attrs.get("value", "on"), "text": self._label_of(m)} for m in members],
                               name=name, hint=name))
                continue
            kind = {"select": "select", "textarea": "textarea"}.get(n.tag) or ("file" if typ == "file" else
                                                                               "checkbox" if typ == "checkbox" else "text")
            options = [{"value": o.attrs.get("value", _norm_ws(o.text())), "text": _norm_ws(o.text())}
                       for o in n.find(lambda x: x.tag == "option") if o.attrs.get("value", o.text()) != ""]
            label = self._label_of(n)
            out.append(rec(("id:" + i) if i else ("name:" + name), label.rstrip(" *"), kind,
                           typ=typ if kind == "text" else "", required="required" in n.attrs or "*" in label, options=options,
                           name=name, id_=i, hint=i or name))
        out += [r for r in self.extra if self.by_id(r["hint"]) is not None and not self.by_id(r["hint"]).hidden]
        if out:
            form.attrs["data-jw-form"] = ""
        return {"records": out, "password": password, "scope": bool(out), "url": self.url}

    def _on_input(self, n):
        super()._on_input(n)
        there = self.moves.pop(n.attrs.get("id", ""), None)
        if there:
            self.url = there
            self.emit("framenavigated", types.SimpleNamespace(url=there, parent_frame=None))

    def _click(self, n):
        a = n.attrs
        if "data-next" in a or "data-opens" in a or "data-one-click" in a:
            self.clicks.append(a.get("id") or n.text()[:30])
            if "data-next" in a:
                for s in self.root.find(lambda x: "data-step" in x.attrs):
                    s.attrs["hidden"] = ""
                self.reveal(a["data-next"])
            elif "data-opens" in a:
                self.reveal(a["data-opens"])
            else:
                if not self.quiet_one_click:
                    self.emit("request", types.SimpleNamespace(method="POST", url=self.url, resource_type="fetch"))
                n.children = ["Applied"]
                self.reveal("toast")
            return
        return super()._click(n)


class FakeCase(HomeTestCase):
    """A GenericFake on a fixture, virtual time for the runner's and the applier's waits, quick settle times."""

    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.events, self.records = [], []
        for p in (mock.patch.object(runner, "time", self.clock), mock.patch.object(generic, "time", self.clock)):
            p.start()
            self.addCleanup(p.stop)

    def fake(self, html, outcome=None):
        self.page = GenericFake(html, self.clock, outcome)
        return self.page

    def on_event(self, level, msg):
        self.events.append((level, msg))

    def on_record(self, kind, data):
        self.records.append((kind, self.page.submits, list(self.page.clicks)))

    def kinds(self):
        return [k for k, _s, _c in self.records]


class _Site(http.server.SimpleHTTPRequestHandler):
    hits: list = []
    posts: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/__"):
            type(self).hits.append(self.path)
            self.send_response(204)
            self.end_headers()
            return
        return super().do_GET()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).posts.append((self.path, body))
        if self.path == "/__apply":
            out, ctype = (b"<!doctype html><title>Done</title><h1>Thank you for applying</h1>"
                          b"<p>We have received your application.</p>"), "text/html"
        else:
            out, ctype = b'{"ok": true}', "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class Site(HomeTestCase):
    """Serves fixtures/html on 127.0.0.1 (localhost is another host); `hits` are the fixtures' beacons, `posts` the requests a
    form sent (path, body)."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Site, directory=str(HTML_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _Site.hits.clear()
        _Site.posts.clear()
        self.events, self.records = [], []
        for p in (mock.patch.object(runner, "SUBMIT_WAIT_S", 5), mock.patch.object(runner, "POLL_S", 0.3),
                  mock.patch.object(runner, "UPLOAD_SETTLE_MS", 100), mock.patch.object(runner, "ACTION_TIMEOUT_MS", 3000),
                  mock.patch.object(generic, "SETTLE_MS", 300)):
            p.start()
            self.addCleanup(p.stop)

    def url(self, name):
        return f"http://127.0.0.1:{self.server.server_address[1]}/{name}"

    def open(self, name):
        from playwright.sync_api import sync_playwright
        if getattr(self, "pw", None) is None:
            self.pw = sync_playwright().start()
            self.addCleanup(self.pw.stop)
            self.addCleanup(setattr, self, "pw", None)
        pw = self.pw
        self.opened = getattr(self, "opened", 0) + 1
        ctx = runner.launch_browser(pw, headless=True, profile_dir=str(self.home / f"profile{self.opened}"))
        self.addCleanup(ctx.close)
        self.page = ctx.new_page()
        self.page.goto(self.url(name))
        self.page.wait_for_timeout(200)
        return self.page

    def on_event(self, level, msg):
        self.events.append((level, msg))

    def on_record(self, kind, data):
        self.records.append((kind, len([p for p in _Site.posts if p[0] != "/__signin"])))

    def kinds(self):
        return [k for k, _n in self.records]

    def settle_hits(self):
        self.page.wait_for_timeout(300)
        return list(_Site.hits)

    def posted(self, path):
        return [b for p, b in _Site.posts if p == path]


# ------------------------------------------------------------------------------------------------------------ pure tests
class QuestionsOf(unittest.TestCase):
    def test_records_become_questions_with_the_runner_s_locators(self):
        form = generic.questions_of({"records": [
            rec("id:first", "First name", "text", required=True, id_="first", hint="first"),
            rec("name:auth", "Are you authorized to work here?", "radio", required=True, name="auth", hint="auth",
                options=[{"value": "1", "text": "Yes"}, {"value": "0", "text": "No"}]),
            rec("name:langs", "Languages", "checkbox", name="langs", hint="langs",
                options=[{"value": "en", "text": "English"}, {"value": "hi", "text": "Hindi"}]),
            rec("id:grp", "Willing to relocate?", "radio", typ="buttons", options=["Yes", "No"], id_="grp", hint="grp"),
            rec("path:0.1", "Pick a team", "radio", typ="buttons", options=["Platform", "Data"], hint=""),
            rec("path:0.2", "Current city", "text", hint="jw-3"),
            rec("id:cv", "Resume", "file", required=True, id_="cv", hint="cv"),
        ], "password": False, "scope": True})
        by = {q.label: q for q in form}
        self.assertEqual((by["First name"].kind, by["First name"].name, by["First name"].required), ("text", "first", True))
        self.assertEqual((by["Are you authorized to work here?"].kind, by["Are you authorized to work here?"].widget,
                          by["Are you authorized to work here?"].name), ("select", "radio", "auth"))
        self.assertEqual((by["Languages"].kind, by["Languages"].widget), ("multiselect", "checkboxes"))
        self.assertEqual((by["Willing to relocate?"].kind, by["Willing to relocate?"].name), ("bool", "grp"))
        self.assertEqual((by["Pick a team"].kind, by["Pick a team"].options), ("select", ["Platform", "Data"]))
        self.assertEqual(by["Current city"].name, "jw-3")
        self.assertEqual(form.meta["values"], {"auth": {"Yes": "1", "No": "0"}, "langs": {"English": "en", "Hindi": "hi"}})
        self.assertTrue(form.meta["application"])
        self.assertFalse(form.meta["password"])

    def test_the_password_marker_and_a_page_without_application_fields(self):
        form = generic.questions_of({"records": [rec("id:q", "Keyword", "text", id_="q", hint="q")], "password": True})
        self.assertTrue(form.meta["password"])
        self.assertFalse(form.meta["application"])
        self.assertEqual(len(generic.questions_of(None)), 0)
        self.assertEqual(len(generic.questions_of({"records": ["junk", {"no": "ref"}]})), 0)

    def test_a_row_of_back_and_next_buttons_is_no_question(self):
        form = generic.questions_of({"records": [rec("path:1", "", "radio", typ="buttons", options=["Back", "Next"]),
                                                 rec("path:2", "", "radio", typ="buttons", options=["Cancel", "Continue"])]})
        self.assertEqual(list(form), [])

    def test_an_unlabelled_field_is_named_from_its_name(self):
        form = generic.questions_of({"records": [rec("name:candidateEmail", "", "text", name="candidateEmail",
                                                     hint="candidateEmail")]})
        self.assertEqual(form[0].label, "candidate email")

    def test_group_options_are_chosen_by_their_input_value(self):
        from jobwatch.apply.resolver import Fill
        fills = [Fill("Auth", "select", "auth", "Yes", option="Yes", widget="radio"),
                 Fill("Langs", "multiselect", "langs", ["English"], option="English", options=["English"], widget="checkboxes"),
                 Fill("First", "text", "first", "Test")]
        out = generic._on_page(fills, {"auth": {"Yes": "1"}, "langs": {"English": "en"}})
        self.assertEqual((out[0].option, out[1].options, out[2].value), ("1", ["en"], "Test"))
        self.assertEqual(fills[0].option, "Yes")          # the plan (and the log) keep the visible text


class Buttons(unittest.TestCase):
    def test_final_step_and_never_words(self):
        for t in ("Apply", "Apply now", "Submit application", "Send application", "Submit", "Send my application"):
            self.assertTrue(generic._FINAL_RE.search(t) or runner.SUBMIT_RE.search(t), t)
        for t in ("Apply to similar jobs", "Apply with another site", "Applying tips", "Save"):
            self.assertFalse(generic._FINAL_RE.search(t), t)
        for t in ("Next", "Continue", "Review", "Save and continue", "Next step", "Review your application"):
            self.assertTrue(generic._STEP_RE.search(t), t)
        for t in ("Back", "Cancel", "Close", "Withdraw application", "Save draft", "Sign out", "Apply to similar jobs",
                  "Apply to all", "Submit and apply to similar jobs", "Continue with another account", "Previous"):
            self.assertTrue(generic._NEVER_RE.search(t), t)
        for t in ("Next", "Continue", "Submit application", "Apply", "Review"):
            self.assertFalse(generic._NEVER_RE.search(t), t)

    def test_applied_wording(self):
        for t in ("Applied", "Application sent", "Your application was submitted", "Application received"):
            self.assertTrue(generic._APPLIED_RE.search(t), t)
        for t in ("Apply", "Not applied yet", "You have never applied here", "Application form"):
            self.assertFalse(generic._APPLIED_RE.search(t), t)


class SameSite(unittest.TestCase):
    def test_the_site_the_page_started_on(self):
        s = generic.same_site
        self.assertTrue(s("https://careers.acme.example/jobs/1/apply?step=2", "https://careers.acme.example/jobs/1"))
        self.assertTrue(s("https://apply.acme.example/form", "https://careers.acme.example/jobs/1"))
        self.assertTrue(s("http://127.0.0.1:8000/b.html", "http://127.0.0.1:8000/a.html"))
        self.assertTrue(s("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/2", "https://acme.wd5.myworkdayjobs.com/x"))
        self.assertTrue(s("https://www.acme.co.uk/apply", "https://jobs.acme.co.uk/1"))

    def test_another_site_is_never_the_start(self):
        s = generic.same_site
        self.assertFalse(s("http://localhost:8000/b.html", "http://127.0.0.1:8000/a.html"))
        self.assertFalse(s("https://globex.wd5.myworkdayjobs.com/x", "https://acme.wd5.myworkdayjobs.com/x"))
        self.assertFalse(s("https://jobs.example.org/1", "https://careers.acme.example/1"))
        self.assertFalse(s("http://apply.acme.example/form", "https://careers.acme.example/1"))
        self.assertFalse(s("https://apply.acme.example:8443/form", "https://careers.acme.example/1"))
        self.assertFalse(s("https://apply.acme.example\\@evil.example/", "https://careers.acme.example/1"))
        self.assertFalse(s("https://globex.co.uk/apply", "https://acme.co.uk/1"))
        self.assertFalse(s("", "https://careers.acme.example/1"))


class FakeScan(unittest.TestCase):
    def test_the_stand_in_reads_the_one_page_fixture_like_the_browser_does(self):
        form = generic.scan(GenericFake("generic_one_page.html"))
        self.assertEqual([q.label for q in form], ["First name", "Last name", "Email address", "Phone number", "Resume / CV",
                                                   "Total years of experience", "Are you legally authorized to work in India?",
                                                   "Anything else you want us to know?"])


# ----------------------------------------------------------------------------------------------------- real browser
@unittest.skipUnless(ENABLED, "set JOBWATCH_BROWSER=1 and install playwright to run real-browser tests")
class BrowserScan(Site):
    def test_the_one_page_form_without_the_header_search_or_the_footer_newsletter(self):
        page = self.open("generic_one_page.html")
        form = generic.scan(page)
        self.assertEqual([(q.label, q.kind, q.name, q.required) for q in form], [
            ("First name", "text", "first_name", True), ("Last name", "text", "last_name", True),
            ("Email address", "text", "contact_email", True), ("Phone number", "text", "phone", True),
            ("Resume / CV", "file", "resume", True), ("Total years of experience", "select", "exp", False),
            ("Are you legally authorized to work in India?", "select", "auth", True),
            ("Anything else you want us to know?", "textarea", "notes", False)])
        self.assertEqual(form.meta["values"], {"auth": {"Yes": "1", "No": "0"}})
        self.assertEqual(page.evaluate("document.querySelector('[data-jw-form]').id"), "application-form")
        self.assertEqual(page.evaluate("Object.keys(window).filter((k) => /jobwatch/i.test(k))"), [])
        self.assertEqual(self.settle_hits(), [])

    def test_fields_outside_any_form_still_leave_the_header_search_and_footer_out(self):
        page = self.open("generic_one_page.html")
        page.evaluate("""() => {
          for (const f of Array.from(document.querySelectorAll('form'))) {
            const d = document.createElement('div');
            d.id = f.id;
            while (f.firstChild) d.appendChild(f.firstChild);
            f.replaceWith(d);
          }
        }""")
        form = generic.scan(page)
        self.assertEqual([q.name for q in form], ["first_name", "last_name", "contact_email", "phone", "resume", "exp", "auth",
                                                  "notes"])
        self.assertEqual(page.evaluate("document.querySelector('[data-jw-form]').id"), "application-form")

    def test_honeypots_hidden_and_off_screen_controls_are_never_questions(self):
        form = generic.scan(self.open("generic_honeypot.html"))
        self.assertEqual([q.name for q in form], ["first_name", "last_name", "email"])
        self.assertFalse(form.meta["password"])

    def test_a_password_field_is_the_sign_in_marker(self):
        form = generic.scan(self.open("generic_password.html"))
        self.assertTrue(form.meta["password"])
        self.assertNotIn("password", [q.name for q in form])
        self.assertNotIn("website", [q.name for q in form])

    def test_a_file_input_behind_its_upload_button_and_a_field_with_no_id_or_name(self):
        page = self.open("generic_upload_button.html")
        form = generic.scan(page)
        by = {q.label: q for q in form}
        self.assertEqual((by["Resume"].kind, by["Resume"].name, by["Resume"].required), ("file", "resume-input", True))
        self.assertEqual(by["Current city"].name, "jw-1")
        self.assertEqual(page.evaluate("document.querySelector('[data-field-path=\"jw-1\"] input').placeholder"), "Start typing")
        self.assertEqual(generic.scan(page)[-1].name, "jw-1")          # a second scan keeps the same wrapper mark
        self.assertEqual(page.evaluate("document.querySelectorAll('[data-field-path]').length"), 1)

    def test_only_the_visible_wizard_step(self):
        form = generic.scan(self.open("generic_wizard.html"))
        self.assertEqual([q.name for q in form], ["first_name", "last_name", "email", "phone"])

    def test_aria_comboboxes_and_listboxes_that_are_not_inputs(self):
        page = self.open("generic_one_page.html")
        page.evaluate("""() => {
          const f = document.getElementById('application-form');
          f.insertAdjacentHTML('beforeend', '<span id="team-l">Preferred team *</span><div role="combobox" id="team" tabindex="0" ' +
            'aria-labelledby="team-l" aria-controls="team-list" aria-required="true">Select...</div>' +
            '<ul role="listbox" id="team-list" hidden><li role="option">Platform</li><li role="option">Data</li></ul>' +
            '<ul role="listbox" id="shift" aria-label="Preferred shift"><li role="option">Day</li><li role="option">Night</li></ul>');
        }""")
        by = {q.label: q for q in generic.scan(page)}
        self.assertEqual((by["Preferred team"].kind, by["Preferred team"].name, by["Preferred team"].required,
                          by["Preferred team"].options), ("select", "team", True, ["Platform", "Data"]))
        self.assertEqual((by["Preferred shift"].kind, by["Preferred shift"].options), ("select", ["Day", "Night"]))


if __name__ == "__main__":
    unittest.main()
