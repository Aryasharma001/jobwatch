"""Scripted stand-ins for the page calls sessionlane makes, and a scripted site flow. NOT a browser and NOT any real site.

FakeSitePage plays one job page of a signed-in site: its title, headings and alert regions, a password field, "Sign in"
controls, a CAPTCHA frame. Every fill, type, press and click on a control is recorded in `calls`; one on a password field is
recorded in `password_typed` and raises. FakeOpener records the browser profile each window was opened on. FakeFlow is the
site flow: it records how it was called, may read the page details (check_job), announces the final press through
runner._emit(on_record, "submitting") and presses only when that answered True, exactly as the contract asks of a flow.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Optional

from jobwatch import sessionlane
from jobwatch.apply import runner

PASSWORD = sessionlane.PASSWORD_CSS        # the fakes' password fields are all visible ones


class FakeControl:
    def __init__(self, page: "FakeSitePage", kind: str, name: str = "", text: str = ""):
        self.page, self.kind, self.name, self.text = page, kind, name, text


class FakeLoc:
    def __init__(self, page: "FakeSitePage", items: List[FakeControl]):
        self.page, self.items = page, list(items)

    def count(self) -> int:
        return len(self.items)

    @property
    def first(self) -> "FakeLoc":
        return FakeLoc(self.page, self.items[:1])

    def nth(self, i: int) -> "FakeLoc":
        return FakeLoc(self.page, self.items[i:i + 1])

    def _one(self) -> FakeControl:
        if len(self.items) != 1:
            raise RuntimeError(f"strict mode violation: {len(self.items)} elements")
        return self.items[0]

    def inner_text(self, timeout=None) -> str:
        return self._one().text

    def is_visible(self, timeout=None) -> bool:
        return bool(self.items)

    def _act(self, what: str, value: Any = None) -> None:
        el = self._one()
        self.page.calls.append((what, el.kind, el.name, value))
        if el.kind == "password":
            self.page.password_typed.append((what, value))
            raise AssertionError("a password field was typed into")

    def fill(self, value: str, timeout=None) -> None:
        self._act("fill", value)

    def type(self, value: str, timeout=None, delay=None) -> None:
        self._act("type", value)

    def press_sequentially(self, value: str, timeout=None, delay=None) -> None:
        self._act("press_sequentially", value)

    def press(self, key: str, timeout=None) -> None:
        self._act("press", key)

    def click(self, timeout=None, no_wait_after=False) -> None:
        self._act("click")


class FakeSitePage:
    def __init__(self, *, title: str = "Backend Engineer at Acme Corp", headings=("Backend Engineer",), alerts=(),
                 password: int = 0, sign_in: int = 0, captcha: bool = False, land_on: str = "",
                 markers: Optional[Dict[str, int]] = None):
        self.page_title, self.headings, self.alerts = title, list(headings), list(alerts)
        self.password, self.sign_in, self.captcha, self.land_on = password, sign_in, captcha, land_on
        self.markers = dict(markers or {})
        self.url = "about:blank"
        self.visits: List[str] = []
        self.calls: List[tuple] = []
        self.password_typed: List[tuple] = []
        self.closed = False

    # ---- what sessionlane and linkedin._notice_text ask
    def goto(self, url: str, wait_until=None, timeout=None) -> None:
        self.visits.append(url)
        self.url = self.land_on or url

    def wait_for_timeout(self, ms) -> None:
        pass

    def title(self) -> str:
        return self.page_title

    def locator(self, selector: str) -> FakeLoc:
        if selector == PASSWORD:
            return FakeLoc(self, [FakeControl(self, "password", "password") for _ in range(self.password)])
        if selector in ("h1", '[role="alert"]'):
            texts = self.headings if selector == "h1" else self.alerts
            return FakeLoc(self, [FakeControl(self, "text", text=t) for t in texts])
        if selector in self.markers:
            return FakeLoc(self, [FakeControl(self, "marker", selector) for _ in range(self.markers[selector])])
        return FakeLoc(self, [])

    def get_by_role(self, role: str, name=None, exact: bool = False) -> FakeLoc:
        if role in ("link", "button") and name is not None and name.search("Sign in"):
            return FakeLoc(self, [FakeControl(self, "button", "Sign in") for _ in range(self.sign_in if role == "button" else 0)])
        return FakeLoc(self, [])

    def evaluate(self, script: str, arg=None):
        if script == runner._CAPTCHA_JS:
            return self.captcha
        raise NotImplementedError(script[:60])

    def is_closed(self) -> bool:
        return self.closed

    # ---- what a flow does with a form (the fakes' own helpers)
    def text_field(self, name: str) -> FakeLoc:
        return FakeLoc(self, [FakeControl(self, "text", name)])

    def password_field(self) -> FakeLoc:
        return FakeLoc(self, [FakeControl(self, "password", "password")])


class FakeContext:
    def __init__(self, page: FakeSitePage):
        self.pages = [page]
        self.closed = False

    def new_page(self) -> FakeSitePage:
        return self.pages[0]

    def close(self) -> None:
        self.closed = True
        for p in self.pages:
            p.closed = True


class FakeOpener:
    """opener(profile_dir): each window gets the next page from `pages` (the last one repeats); `error` raises instead."""

    def __init__(self, *pages: FakeSitePage, error: Optional[BaseException] = None):
        self.pages = list(pages) or [FakeSitePage()]
        self.error = error
        self.dirs: List[str] = []
        self.opened: List[FakeSitePage] = []
        self._lock = threading.Lock()

    @contextmanager
    def __call__(self, profile_dir: str):
        with self._lock:
            self.dirs.append(str(profile_dir))
            if self.error is not None:
                raise self.error
            page = self.pages[min(len(self.opened), len(self.pages) - 1)]
            self.opened.append(page)
        ctx = FakeContext(page)
        try:
            yield ctx
        finally:
            ctx.close()


class FakeFlow:
    """flow(page, job, answers, **kw). `result` is returned (or called with (page, kw) when callable); `submit` makes it announce
    and, when allowed, press the final control; `details` are handed to check_job first; `before` runs first (page, kw)."""

    def __init__(self, result: Any = ("FILLED", "filled on the site"), *, submit: bool = False,
                 details: Optional[Dict[str, str]] = None, before: Optional[Callable[[Any, dict], Any]] = None,
                 on_press: Optional[Callable[[Any, dict], None]] = None):
        self.result, self.submit, self.details, self.before, self.on_press = result, submit, details, before, on_press
        self.calls: List[dict] = []
        self.pressed: List[str] = []
        self.refused = 0

    def __call__(self, page, job, answers, **kw):
        self.calls.append(dict(kw, job_id=job.get("id"), url=page.url))
        if self.before is not None:
            got = self.before(page, kw)
            if got is not None:
                return got
        if self.details is not None and kw.get("check_job") is not None:
            held = kw["check_job"](self.details, "")
            if held:
                return held
        if self.submit:
            if runner._emit(kw.get("on_record"), "submitting", {"url": page.url}):
                if self.on_press is not None:
                    self.on_press(page, kw)
                self.pressed.append(page.url)
            else:
                self.refused += 1
                return "FILLED", "filled on the site; Submit was not allowed"
        return self.result(page, kw) if callable(self.result) else self.result


def install(lanes: "sessionlane.Lanes", opener: FakeOpener, flow: Callable) -> None:
    """Point a fresh Lanes at the fakes, with waits that never sleep."""
    lanes.opener, lanes.flow = opener, flow
    lanes.idle_exit_s, lanes.poll_s, lanes.grace_s = 0.05, 0.02, 0.3


__all__ = ["FakeContext", "FakeFlow", "FakeLoc", "FakeOpener", "FakeSitePage", "install"]
