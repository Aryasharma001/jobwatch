"""Helpers other test areas still import (tests/web/test_no_runner.py, test_wire_routing.py). The extension's heartbeat and health
tests live in test_heartbeat.py."""
from __future__ import annotations

from unittest import mock

from jobwatch import engine
from jobwatch.ext import health, pairing

from tests.web.test_applyqueue import QueueBase


def pair_store(store, seen_ago=None):
    store.set_setting(pairing.TOKEN_KEY, "hash")
    store.set_setting(pairing.ORIGIN_KEY, "chrome-extension://" + "a" * 32)
    if seen_ago is not None:
        store.set_setting(health.SEEN_KEY, engine.clock() - seen_ago)


class RoutingBase(QueueBase):
    def setUp(self):
        super().setUp()
        self.profile = self.auto_profile(cap=5)
        engine.save_profile(self.profile)
        p = mock.patch.object(engine, "browser_missing", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        # the extension lane: these jobs are on a site jobwatch's own browser cannot fill (engine.pool_can_apply), so in Auto mode a
        # paired extension takes them; with a browser, a job the pool can fill goes to the pool (tests/web/test_wire_routing.py)
        q = mock.patch.object(engine, "pool_can_apply", return_value=False)
        q.start()
        self.addCleanup(q.stop)

    def kick(self):
        r = engine.kick_auto_apply(self.store, self.profile, wait=None)
        engine.APPLY.wait_idle(10)
        return r

    def note_of(self, jid):
        return self.store.get_job(jid)["app_note"]
