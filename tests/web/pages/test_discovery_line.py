"""The Dream companies page's line about the daily search for new companies' boards: when it last ran, the boards it added today
and in total, and its switch (setting discovery/tenants.ENABLED_KEY)."""
from __future__ import annotations

import time

from jobwatch.discovery import tenants
from jobwatch.web.ui.context import Ctx
from jobwatch.web.views import companies as view

from tests.web.helpers import WebBase
from tests.web.pages.test_companies import assert_classes_styled
from tests.web.ui.lint import assert_clean_page


def line(body: str) -> str:
    return body.split('id="discovery"', 1)[1].split("</div>", 1)[0]


class DiscoveryLine(WebBase):
    def test_before_the_first_run_and_after_one(self):
        body = self.get("/companies")[2]
        self.assertIn("Last run: not yet", line(body))
        self.assertIn('<strong class="fig">0</strong> added today', line(body))
        assert_clean_page(body)
        assert_classes_styled(self, body)
        now = time.time()
        self.store.set_setting(tenants.STATE_KEY, {"last_run": now - 60, "day": time.strftime("%Y-%m-%d"), "today": 3,
                                                   "total": 40})
        text = line(self.get("/companies")[2])
        self.assertIn("Last run: today at %s" % time.strftime("%H:%M", time.localtime(now - 60)), text)
        self.assertIn('<strong class="fig">3</strong> added today, <strong class="fig">40</strong> in total', text)
        self.assertIn('<span class="stamp stamp--ok">ON</span>', text)

    def test_yesterdays_count_is_not_today(self):
        self.store.set_setting(tenants.STATE_KEY, {"last_run": time.time() - 86400, "day": "2000-01-01", "today": 9, "total": 9})
        text = line(self.get("/companies")[2])
        self.assertIn('<strong class="fig">0</strong> added today, <strong class="fig">9</strong> in total', text)

    def test_the_switch_round_trip(self):
        self.assertEqual(self.post("/companies/discovery", {"enabled": "0", "next": "/companies"})[0], 303)
        self.assertFalse(self.store.get_setting(tenants.ENABLED_KEY))
        self.assertIn("is OFF", self.app._flash[0])
        text = line(self.get("/companies")[2])
        self.assertIn('<span class="stamp stamp--muted">OFF</span>', text)
        self.assertIn("Turn the daily search on", text)
        self.post("/companies/discovery", {"enabled": "1"})
        self.assertTrue(self.store.get_setting(tenants.ENABLED_KEY))
        self.assertIn("Turn the daily search off", line(self.get("/companies")[2]))

    def test_dates_read_plainly(self):
        now = time.mktime((2026, 12, 31, 15, 0, 0, 0, 0, -1))
        self.assertEqual(view._when(None, now), "not yet")
        self.assertEqual(view._when(now - 3600, now), "today at 14:00")
        self.assertEqual(view._when(now - 86400, now), "yesterday at 15:00")
        self.assertEqual(view._when(now - 3 * 86400, now), "on 28 Dec at 15:00")
        html = str(view._discovery(Ctx(token="t", path="/companies"), view.CompaniesVM()))
        self.assertIn("Last run: not yet", html)
