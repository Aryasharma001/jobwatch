"""Review fixes: a job that again finds no room is not written again, the unpark memory holds every job a pass can see, and the
question caches never fail when another thread clears them."""
import unittest

from jobwatch import engine
from jobwatch.db import Store
from jobwatch.ext import questions as q
from jobwatch.models import Fit, Job

from tests.apply._common import HomeTestCase


class WaitingForRoom(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.store = Store()
        job = Job("greenhouse", "Acme Corp", "acme", "1", "Backend Engineer")
        [self.jid] = self.store.upsert_jobs([job], [Fit("strong", 80)])

    def tearDown(self):
        self.store.close()
        super().tearDown()

    def rows(self):
        return [(r["status"], r["note"]) for r in self.store.application_history(self.jid)]

    def test_a_second_pass_without_room_writes_nothing(self):
        self.store.set_application(self.jid, "NEEDS_HUMAN", "missing: Notice period [question]")
        engine._mark_answered_waiting(self.store, self.jid)
        engine._mark_answered_waiting(self.store, self.jid)
        engine._mark_answered_waiting(self.store, self.jid)
        self.assertEqual([r for r in self.rows() if r[1] == engine.ANSWERED_NOTE], [("NEEDS_HUMAN", engine.ANSWERED_NOTE)])
        self.assertEqual(self.store.get_job(self.jid)["app_note"], engine.ANSWERED_NOTE)

    def test_it_is_written_again_after_anything_else(self):
        engine._mark_answered_waiting(self.store, self.jid)
        self.store.set_application(self.jid, "ERROR", "the page did not load")
        self.store.set_application(self.jid, "NEEDS_HUMAN", "missing: Notice period [question]")
        engine._mark_answered_waiting(self.store, self.jid)
        self.assertEqual(sum(1 for r in self.rows() if r[1] == engine.ANSWERED_NOTE), 2)


class Sizes(unittest.TestCase):
    def test_the_unpark_memory_holds_every_job_a_pass_can_see(self):
        self.assertGreaterEqual(engine.UNPARK_SEEN_MAX, 2 * q.MAX_JOBS)

    def test_the_answerable_memo_holds_a_full_pass(self):
        self.assertGreaterEqual(q._SEEN_MAX, q.MAX_JOBS * q.MAX_PER_JOB)


class ClearedMeanwhile(dict):
    """A memo another thread clears right after every write."""

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.clear()


class CachesSurviveAClear(unittest.TestCase):
    def test_answerable(self):
        saved = q._SEEN
        q._SEEN = ClearedMeanwhile()
        try:
            self.assertIsInstance(q.answerable({"label": "Notice period", "kind": "text"}, {}, "Acme Corp"), bool)
        finally:
            q._SEEN = saved

    def test_signature(self):
        saved = q._SIGNATURES
        q._SIGNATURES = ClearedMeanwhile()
        try:
            question = {"label": "Years of experience with Kafka", "kind": "text"}
            self.assertEqual(q.signature(question, "Globex"), q._signature(question, "Globex"))
        finally:
            q._SIGNATURES = saved

    def test_a_missing_label_and_the_word_none_are_different_questions(self):
        q._SIGNATURES.clear()
        word = {"label": "None", "kind": "text"}
        self.assertIsNone(q.signature({"label": None, "kind": "text"}, "Initech"))
        self.assertEqual(q.signature(word, "Initech"), q._signature(word, "Initech"))


if __name__ == "__main__":
    unittest.main()
