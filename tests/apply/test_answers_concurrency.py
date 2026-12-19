"""answers.json under concurrent writers: every write goes through its own temporary file, and every read-modify-write holds
answers.LOCK, so no saved rule or place is lost and the file is always valid JSON."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace
from unittest import mock

from jobwatch import engine, paths
from jobwatch.apply import answers
from tests.apply._common import HomeTestCase

N = 40


def held_elsewhere() -> bool:
    """answers.LOCK is held by the calling thread (another thread cannot take it)."""
    got = []

    def probe():
        got.append(answers.LOCK.acquire(blocking=False))
        if got[0]:
            answers.LOCK.release()
    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return not got[0]


class _Suggestions:
    def __init__(self):
        self.n = 0

    def facts_for_answers(self, a):
        return None

    def pending_suggestions(self, a):
        return [SimpleNamespace(key="city", value="Pune", confidence=0.9, evidence="", needs_confirmation=False)]

    def apply_suggestions(self, a, pending, take):
        self.n += 1
        time.sleep(0.002)
        return dict(a, city="Pune %d" % self.n)


class ConcurrentWriters(HomeTestCase):
    def run_all(self, *targets):
        errors = []

        def wrap(fn):
            def go():
                try:
                    fn()
                except Exception as e:
                    errors.append(e)
            return go
        threads = [threading.Thread(target=wrap(fn)) for fn in targets]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_no_rule_or_place_is_lost_and_the_file_stays_valid(self):
        answers.save_answers(answers.default_answers())
        sugg = _Suggestions()

        def rules(prefix):
            return lambda: [answers.add_rule("%s %d" % (prefix, i), "Yes") for i in range(N)]

        def places():
            for i in range(N):
                answers.remember_place("jobs.example.com", "Springfield %d" % i, "Springfield %d, Illinois" % i)

        def add_and_delete():
            for i in range(N):
                answers.add_rule("gone %d" % i, "No")
                while True:
                    a = answers.load_answers()
                    idx = next(k for k, r in enumerate(a["rules"]) if r.get("match") == "gone %d" % i)
                    if answers.delete_rule(idx, "gone %d" % i):
                        break

        def resume_picks():
            for _i in range(N):
                engine.accept_resume_suggestions(mock.Mock(), ["city"])
        with mock.patch.object(engine, "_resume_infer", return_value=sugg):
            self.run_all(rules("acme"), rules("globex"), places, add_and_delete, resume_picks)
        saved = json.loads(paths.answers_path().read_text(encoding="utf-8"))
        matches = [r["match"] for r in saved["rules"]]
        self.assertEqual(sorted(matches), sorted(["acme %d" % i for i in range(N)] + ["globex %d" % i for i in range(N)]))
        self.assertEqual(len(saved["place_choices"]), N)
        self.assertEqual(saved["city"], "Pune %d" % N)
        self.assertEqual(list(paths.answers_path().parent.glob("*.tmp")), [])

    def test_saves_without_the_lock_never_share_a_temporary_file(self):
        answers.save_answers(answers.default_answers())

        def writer(k):
            return lambda: [answers.save_answers(dict(answers.default_answers(), city="Town %d %d" % (k, i))) for i in range(N)]
        self.run_all(*(writer(k) for k in range(6)))
        self.assertTrue(json.loads(paths.answers_path().read_text(encoding="utf-8"))["city"].startswith("Town "))
        self.assertEqual(list(paths.answers_path().parent.glob("*.tmp")), [])

    def test_accepting_resume_suggestions_holds_the_lock_from_read_to_write(self):
        seen = []
        api = SimpleNamespace(load_answers=lambda: (seen.append(("load", held_elsewhere())), {})[1],
                              save_answers=lambda a: seen.append(("save", held_elsewhere())))
        with mock.patch.object(engine, "_resume_infer", return_value=_Suggestions()), \
                mock.patch.object(engine, "apply_api", return_value=api):
            engine.accept_resume_suggestions(mock.Mock(), ["city"])
        self.assertEqual(seen, [("load", True), ("save", True)])
