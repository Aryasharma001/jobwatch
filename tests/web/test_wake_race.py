"""A wake-up that arrives while a worker reads the applying window (the queue lock is released then) is not lost."""
from __future__ import annotations

from unittest import mock

from jobwatch import engine
from tests.web.test_applyqueue import wait_for
from tests.web.test_apply_window import NIGHT_TEXT, ClosedBase


class WakeDuringWindowRead(ClosedBase):
    def test_a_poke_while_the_window_is_read_makes_the_worker_look_again_at_once(self):
        ids = self.jobs(1)
        self.auto(ids[0])
        self.assertTrue(wait_for(lambda: self.hold() == NIGHT_TEXT))
        real = engine.apply_window_text
        calls = []

        def read(store):
            calls.append(1)
            if len(calls) == 1:
                engine.APPLY.poke()            # arrives while the worker holds no lock: nobody is waiting yet
            return real(store)

        with mock.patch.object(engine, "apply_window_text", side_effect=read):
            engine.APPLY.poke()
            self.assertTrue(wait_for(lambda: len(calls) >= 2, timeout=2.0),
                            "the second wake-up was lost: the worker slept its whole 60 s poll")
