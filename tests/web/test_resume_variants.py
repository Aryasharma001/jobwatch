"""Resume variants end to end: the Profile route (CSRF, add, remove, limits), the file each apply lane hands the runner, the
answers log, the web preview, the extension and the Needs you lists. Fake apply API, fake LinkedIn runner, tiny fake files: no browser, no network."""
from __future__ import annotations

import base64
import html
import os
import re
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine
from jobwatch.apply import answers as answers_mod
from jobwatch.apply import linkedin as li
from jobwatch.apply import resolver
from jobwatch.apply.forms import Question
from jobwatch.ext import queue
from jobwatch.web.routes import needs as needs_routes

from tests.ext.base import ExtBase
from tests.ext.fields import fixture_fields
from tests.web.helpers import HOSTILE, WebBase
from tests.web.pages.test_welcome import assert_ledger_page
from tests.web.test_applyqueue import QueueBase
from tests.web.test_linkedin_lane import LaneBase

RESUME_Q = Question(label="Resume/CV", required=True, kind="file", name="resume")


def fake_file(folder, name):
    p = os.path.join(folder, name)
    with open(p, "wb") as f:
        f.write(b"%PDF-1.4 fake " + name.encode())
    return p


def variant(label, path, families=(), keywords=()):
    return {"label": label, "path": path, "families": list(families), "keywords": list(keywords)}


def rows_of(store, jid):
    events = [e for e in store.application_events(jid) if e["kind"] == "answer_summary"]
    return events[-1]["data"]["rows"] if events else []


class ProfileRoute(WebBase):
    def setUp(self):
        super().setUp()
        self.apply.answers = {"rules": [], "resume_path": fake_file(self.tmp, "resume.pdf"), "first_name": "Test"}
        self.ml = fake_file(self.tmp, "ml.pdf")

    def add(self, **over):
        data = {"action": "add", "variant_label": "ML", "variant_path": self.ml, "variant_families": ["ml"],
                "variant_keywords": "machine learning, Data"}
        data.update(over)
        return self.post("/profile/resume-variants", data)

    def flash(self):
        body = self.get("/profile")[2]
        m = re.search(r'<p class="flash__text">(.*?)</p>', body, re.S)
        return html.unescape(m.group(1)) if m else ""

    def test_a_post_without_the_csrf_token_is_refused_and_saves_nothing(self):
        for tok in (False, "wrong"):
            s, _h, _b = self.post("/profile/resume-variants", {"action": "add", "variant_label": "ML", "variant_path": self.ml,
                                                               "variant_families": "ml"}, token=tok)
            self.assertEqual(s, 403)
        self.assertNotIn("resume_variants", self.apply.answers)

    def test_add_saves_a_clean_variant_and_lists_it(self):
        s, h, _b = self.add()
        self.assertEqual((s, h["Location"]), (303, "/profile#resume-variants"))
        self.assertEqual(self.apply.answers["resume_variants"],
                         [variant("ML", self.ml, ["ml"], ["machine learning", "data"])])
        self.assertEqual(self.flash(), "Added ML.")
        body = self.get("/profile")[2]
        self.assertIn('id="resume-variants"', body)
        self.assertIn("Machine learning / AI", body)
        self.assertIn("&quot;machine learning&quot; in the title", body)
        self.assertIn('action="/profile/resume-variants"', body)

    def test_a_bad_variant_is_refused_with_a_plain_message(self):
        self.add(variant_path=os.path.join(self.tmp, "gone.pdf"))
        self.assertEqual(self.flash(), "Not added: the resume file does not exist.")
        self.add(variant_families=[], variant_keywords="")
        self.assertEqual(self.flash(), "Pick at least one kind of work or type a title word, otherwise this resume is never chosen.")
        self.assertNotIn("resume_variants", self.apply.answers)

    def test_six_at_most_then_the_add_form_goes(self):
        for i in range(5):
            self.add(variant_label="V%d" % i)
        self.assertIn('name="variant_label"', self.get("/profile")[2])
        self.add(variant_label="V5")
        self.add(variant_label="Seventh")
        self.assertEqual(self.flash(), "You can keep up to 6 resume variants. Remove one first.")
        self.assertEqual([v["label"] for v in self.apply.answers["resume_variants"]], ["V%d" % i for i in range(6)])
        body = self.get("/profile")[2]
        self.assertNotIn('name="variant_label"', body)
        self.assertIn("You have 6 resume variants", body)

    def test_remove_needs_the_label_seen_at_that_place_and_the_last_one_drops_the_key(self):
        self.add()
        self.post("/profile/resume-variants", {"action": "remove", "index": "0", "label": "Other"})
        self.assertEqual(self.flash(), "That resume was already removed or changed. Nothing was removed.")
        self.post("/profile/resume-variants", {"action": "remove", "index": "x", "label": "ML"})
        self.assertEqual(len(self.apply.answers["resume_variants"]), 1)
        self.post("/profile/resume-variants", {"action": "remove", "index": "0", "label": "ML"})
        self.assertEqual(self.flash(), "Removed ML.")
        self.assertNotIn("resume_variants", self.apply.answers)

    def test_the_page_lints_with_hostile_variant_text(self):
        self.apply.answers["resume_variants"] = [variant(HOSTILE, self.ml, ["ml", HOSTILE], [HOSTILE]),
                                                 variant("Gone", os.path.join(self.tmp, HOSTILE + ".pdf"), ["data"])]
        body = self.get("/profile")[2]
        assert_ledger_page(self, body)
        self.assertNotIn(HOSTILE, body)
        self.assertIn("file NOT found at that path", body)

    def test_an_unknown_action_is_not_found(self):
        self.assertEqual(self.post("/profile/resume-variants", {"action": "wipe"})[0], 404)

    def test_saving_the_profile_form_keeps_the_variants(self):
        self.add()
        self.post("/profile", {"yoe": "4", "families": "backend", "locations": "India", "ans_present": "1",
                               "ans_resume_path": self.apply.answers["resume_path"]})
        self.assertEqual([v["label"] for v in self.apply.answers["resume_variants"]], ["ML"])


class ApplyLane(QueueBase):
    """The unattended lane and the assist lane hand the runner the variant chosen for the job and log which one was sent."""

    def setUp(self):
        super().setUp()
        self.ml = fake_file(self.tmp, "ml.pdf")
        self.backend = fake_file(self.tmp, "backend.pdf")
        self.seen, self.planned = [], []
        self.apply.build_plan = self.fake_plan
        self.apply.run_apply = self.fake_run

    def fake_plan(self, job, answers):
        self.planned.append(dict(answers))
        return resolver.build_plan(job, answers, questions=[RESUME_Q])

    def fake_run(self, job, answers, *, auto_submit, on_event=lambda l, m: None, headless=False, unattended=False,
                 strict_captcha=False):
        self.seen.append(dict(answers))
        return ("FILLED", "form filled")

    def go(self, title, origin="ui"):
        self.n = getattr(self, "n", 0) + 1
        jid = self.strong(self.n, "Acme Corp", title=title)
        engine.APPLY.submit(self.store, jid, auto_submit=origin == "auto", origin=origin)
        self.assertTrue(engine.APPLY.wait_idle(10))
        return jid

    def test_a_matching_variant_is_sent_and_named_in_the_log(self):
        self.apply.answers["resume_variants"] = [variant("ML", self.ml, ["ml"], ["machine learning"]),
                                                 variant("Backend", self.backend, ["backend"])]
        jid = self.go("Machine Learning Engineer")
        self.assertEqual([a["resume_path"] for a in self.seen + self.planned], [self.ml, self.ml])
        row = rows_of(self.store, jid)[0]
        self.assertEqual((row["basis"], row["answer"]), ("resume file (ML)", "ml.pdf"))

    def test_the_unattended_lane_picks_by_family(self):
        self.store.set_setting("apply_headless", 1)
        self.apply.answers["resume_variants"] = [variant("Backend", self.backend, ["backend"])]
        jid = self.go("Backend Engineer", origin="auto")
        self.assertTrue(self.seen, self.store.get_job(jid))
        self.assertEqual(self.seen[0]["resume_path"], self.backend)
        self.assertEqual(rows_of(self.store, jid)[0]["basis"], "resume file (Backend)")

    def test_no_fitting_variant_sends_the_default_and_says_so(self):
        default = self.apply.answers["resume_path"]
        self.apply.answers["resume_variants"] = [variant("ML", self.ml, ["ml"])]
        jid = self.go("Backend Engineer")
        self.assertEqual(self.seen[0]["resume_path"], default)
        self.assertEqual(rows_of(self.store, jid)[0]["basis"], "resume file (default resume)")

    def test_a_variant_whose_file_went_missing_sends_the_default(self):
        default = self.apply.answers["resume_path"]
        self.apply.answers["resume_variants"] = [variant("Backend", self.backend, ["backend"])]
        os.unlink(self.backend)
        jid = self.go("Backend Engineer")
        self.assertEqual(self.seen[0]["resume_path"], default)
        self.assertEqual(self.status_of(jid), "FILLED")

    def test_without_variants_the_runner_gets_exactly_the_saved_answers(self):
        jid = self.go("Backend Engineer")
        self.assertEqual(self.seen, [self.apply.load_answers()])
        self.assertEqual(self.planned, [self.apply.load_answers()])
        row = rows_of(self.store, jid)[0]
        self.assertEqual((row["basis"], row["answer"]), ("resume file", "resume.pdf"))

    def test_the_choice_never_changes_whether_the_job_is_applied(self):
        statuses = []
        for variants in ([], [variant("Backend", self.backend, ["backend"])], [variant("Gone", self.tmp + "/gone.pdf", ["backend"])]):
            self.apply.answers["resume_variants"] = variants
            statuses.append(self.status_of(self.go("Backend Engineer", origin="auto")))
        self.assertEqual(len(set(statuses)), 1, statuses)


class LinkedInLane(LaneBase):
    def test_the_linkedin_lane_hands_its_runner_the_variant(self):
        self.on()
        backend = fake_file(self.tmp, "backend.pdf")
        self.apply.answers.update(resume_path=fake_file(self.tmp, "resume.pdf"),
                                  resume_variants=[variant("Backend", backend, ["backend"])])
        seen = []
        self.lane.runner = lambda job, answers, **kw: seen.append(dict(answers)) or li.Result("NEEDS_HUMAN", "fake")
        jid = self.linkedin_job(7)
        self.assertTrue(self.lane.submit(self.store, jid, origin="ui"))
        self.wait()
        self.assertEqual([(a["resume_path"], a[answers_mod.VARIANT_KEY]) for a in seen], [(backend, "Backend")])

    def test_without_variants_the_linkedin_runner_gets_the_saved_answers(self):
        self.on()
        seen = []
        self.lane.runner = lambda job, answers, **kw: seen.append(dict(answers)) or li.Result("NEEDS_HUMAN", "fake")
        self.lane.submit(self.store, self.linkedin_job(8), origin="ui")
        self.wait()
        self.assertEqual(seen, [self.apply.load_answers()])


class Preview(WebBase):
    def test_the_web_preview_plans_with_the_variant(self):
        backend = fake_file(self.tmp, "backend.pdf")
        self.apply.answers = {"rules": [], "resume_path": fake_file(self.tmp, "resume.pdf"),
                              "resume_variants": [variant("Backend", backend, ["backend"])]}
        got = []
        self.apply.build_plan = lambda job, answers: got.append(answers) or SimpleNamespace(missing=[])
        jid = self.add_job(1, "Backend Engineer")
        self.app._plan_for(self.store.get_job(jid), self.app._answers())
        self.assertEqual(got[0]["resume_path"], backend)
        self.app.plan_cache.clear()
        self.app._plan_for(self.store.get_job(jid), None)
        self.assertIsNone(got[1])


class Extension(ExtBase):
    """The extension asks for the resume of one job (GET /api/ext/resume?job_id=N): the same file its plan was built with."""

    def setUp(self):
        super().setUp()
        self.pair()
        self.set_mode("auto")
        self.default = fake_file(self.tmp, "resume.pdf")
        self.backend = fake_file(self.tmp, "backend.pdf")
        self.apply.answers.update(resume_path=self.default, resume_variants=[variant("Backend", self.backend, ["backend"])])
        self.jid = self.add_job(1, "Backend Engineer", source="greenhouse")
        self.other = self.add_job(2, "Sales Platform Engineer", source="greenhouse")

    def download(self, query=""):
        s, _h, b = self.ext("GET", "/api/ext/resume" + query)
        self.assertEqual(s, 200, b)
        return b

    def plan(self, jid, fields):
        s, _h, b = self.ext("POST", "/api/ext/plan", {"job_id": jid, "url": "https://example.com/acme/greenhouse/apply",
                                                      "captcha": False, "code_gate": False, "fields": fields})
        self.assertEqual(s, 200, b)
        return b

    def test_a_download_for_a_job_gets_that_jobs_variant(self):
        got = self.download("?job_id=%d" % self.jid)
        self.assertEqual((got["name"], base64.b64decode(got["data_b64"])), ("backend.pdf", b"%PDF-1.4 fake backend.pdf"))

    def test_without_a_known_job_the_default_resume_is_served(self):
        for q in ("", "?job_id=", "?job_id=99999", "?job_id=abc", "?job_id=-3", "?job_id=1e3", "?job_id=" + "9" * 40):
            self.assertEqual(self.download(q)["name"], "resume.pdf", q)
        self.assertEqual(self.download("?job_id=%d" % self.other)["name"], "resume.pdf")

    def test_the_plan_promises_the_file_that_is_served_and_the_log_names_it(self):
        queue.add(self.store, self.jid)
        fields = [{"ref": "cv", "kind": "file", "label": "Resume/CV", "required": True, "signals": {}, "options": []}]
        plan = self.plan(self.jid, fields)
        self.assertEqual([(f["action"], f["value"]) for f in plan["fills"]], [("upload", "resume")])
        self.assertEqual(self.download("?job_id=%d" % self.jid)["name"], "backend.pdf")
        self.ext("POST", "/api/ext/result", {"job_id": self.jid, "stage": "needs_human", "note": "Needs your answer: Phone.",
                                             "confirmation": False, "detail": {"filled": 1, "unconfirmed": 0}})
        row = rows_of(self.store, self.jid)[0]
        self.assertEqual((row["label"], row["basis"]), ("Resume/CV", "resume file (Backend)"))

    def test_the_offer_says_resume_for_a_job_whose_variant_exists_without_a_default(self):
        self.apply.answers["resume_path"] = ""
        queue.add(self.store, self.jid)
        s, _h, b = self.ext("GET", "/api/ext/next?wait=0")
        self.assertEqual((s, b["job"]["id"], b["job"]["resume"]), (200, self.jid, True))
        plan = self.plan(self.jid, fixture_fields("greenhouse"))
        self.assertIn("resume", [f["value"] for f in plan["fills"] if f["action"] == "upload"])
        self.assertEqual(self.ext("GET", "/api/ext/resume?job_id=%d" % self.other)[0], 400)

    def test_without_variants_every_download_is_the_same_bytes_as_before(self):
        del self.apply.answers["resume_variants"]
        plain = self.download()
        self.assertEqual(self.download("?job_id=%d" % self.jid), plain)
        self.assertEqual(plain["name"], "resume.pdf")
        queue.add(self.store, self.jid)
        fields = [{"ref": "cv", "kind": "file", "label": "Resume/CV", "required": True, "signals": {}, "options": []}]
        self.plan(self.jid, fields)
        self.ext("POST", "/api/ext/result", {"job_id": self.jid, "stage": "needs_human", "note": "Needs your answer: Phone.",
                                             "confirmation": False, "detail": {"filled": 1, "unconfirmed": 0}})
        row = rows_of(self.store, self.jid)[0]
        self.assertEqual((row["source"], row["basis"], row["answer"]), ("resume", "", "resume file"))


class NeedsYouLists(WebBase):
    def test_extension_questions_are_checked_against_the_jobs_resume(self):
        backend = fake_file(self.tmp, "backend.pdf")
        self.apply.answers = {"rules": [], "resume_path": fake_file(self.tmp, "resume.pdf"),
                              "resume_variants": [variant("Backend", backend, ["backend"])]}
        seen = []
        with mock.patch.object(needs_routes.asked_mod, "open_questions", lambda store, job, answers: seen.append(answers) or []):
            needs_routes._ext_questions(self.app, self.store.get_job(self.add_job(1, "Backend Engineer")), self.app._answers())
            needs_routes._ext_questions(self.app, self.store.get_job(self.add_job(2, "Sales Platform Engineer")), self.app._answers())
        self.assertEqual([a["resume_path"] for a in seen], [backend, self.apply.answers["resume_path"]])
