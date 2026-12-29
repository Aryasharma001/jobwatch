"""A scripted stand-in for the few Playwright calls apply.linkedin makes, playing a LinkedIn-like job page and Easy Apply dialog.

NOT LinkedIn and NOT a browser: the page is a small state machine (job page, dialog steps, discard prompt, confirmation) whose
controls answer get_by_role / locator / evaluate the way the module asks for them. It is strict where it matters: an unknown
selector or script raises, a Next click with a required control empty keeps the step and shows an error, and the browser launch
records its arguments so tests can check the window is visible and uses jobwatch's own LinkedIn profile.
"""
from __future__ import annotations

import re
import types
from contextlib import contextmanager
from typing import List, Optional

from jobwatch.apply import linkedin, runner

ERROR_TEXT = "Please enter a valid answer"
DIALOG_CSS = {'[role="dialog"]', ".jobs-easy-apply-modal", ".artdeco-modal"}


class FakeEl:
    def __init__(self, site: "FakeLinkedIn", role: str = "", name: str = "", css=(), on_click=None, href: str = "",
                 control: Optional[dict] = None, option: Optional[int] = None, text: str = "", area: str = "page"):
        self.site, self.role, self.name, self.css, self.on_click = site, role, name, set(css), on_click
        self.href, self.control, self.option, self.text, self.area = href, control, option, text, area


class FakeLoc:
    def __init__(self, items: List[FakeEl], scope: str = "page", site: Optional["FakeLinkedIn"] = None):
        self.items, self.scope, self.site = list(items), scope, site

    def _one(self) -> FakeEl:
        if len(self.items) != 1:
            raise RuntimeError(f"strict mode violation: {len(self.items)} elements")
        return self.items[0]

    def count(self) -> int:
        return len(self.items)

    @property
    def first(self) -> "FakeLoc":
        return FakeLoc(self.items[:1], self.scope, self.site)

    @property
    def last(self) -> "FakeLoc":
        return FakeLoc(self.items[-1:], self.scope, self.site)

    def nth(self, i: int) -> "FakeLoc":
        return FakeLoc(self.items[i:i + 1], self.scope, self.site)

    def is_visible(self, timeout=None) -> bool:
        return bool(self.items)

    def click(self, timeout=None, no_wait_after=False) -> None:
        el = self._one()
        el.site.clicks.append(el.name or sorted(el.css)[0] if el.css else el.name)
        if el.on_click:
            el.on_click()

    def get_attribute(self, name: str, timeout=None):
        el = self._one()
        return el.href or None if name == "href" else None

    def inner_text(self, timeout=None) -> str:
        el = self._one()
        if not el.text and el.css & DIALOG_CSS:
            return self.site.dialog_text()
        return el.text

    # ---- controls
    def _ctrl(self):
        el = self._one()
        if el.control is None:
            raise RuntimeError("not a form control")
        return el

    def fill(self, value: str, timeout=None) -> None:
        el = self._ctrl()
        el.control["value"] = value
        el.site.filled.append((el.control["id"], value))

    def input_value(self, timeout=None) -> str:
        return str(self._ctrl().control.get("value") or "")

    def select_option(self, label=None, timeout=None) -> None:
        el = self._ctrl()
        if label not in el.control["options"]:
            raise RuntimeError("no such option")
        el.control["value"] = label
        el.site.filled.append((el.control["id"], label))

    def set_input_files(self, path: str, timeout=None) -> None:
        el = self._ctrl()
        el.control["value"] = str(path).replace("\\", "/").rsplit("/", 1)[-1]
        el.site.uploads.append(str(path))

    def _set_checked(self, on: bool) -> None:
        el = self._ctrl()
        c = el.control
        if c["kind"] == "radio":
            c["checked"] = [i == el.option for i in range(len(c["options"]))] if on else c["checked"]
        else:
            c["checked"][el.option or 0] = on
        el.site.filled.append((c["id"], c["options"][el.option or 0] if c["options"] else on))

    def check(self, timeout=None) -> None:
        self._set_checked(True)

    def uncheck(self, timeout=None) -> None:
        self._set_checked(False)

    def is_checked(self, timeout=None) -> bool:
        el = self._ctrl()
        return bool(el.control["checked"][el.option or 0])

    def evaluate(self, script: str, arg=None, timeout=None):
        if script == linkedin._QUESTIONS_JS:
            return self.site.entries()
        el = self._ctrl()
        if "files" in script:
            return el.control.get("value") or ""
        if "selectedIndex" in script:
            return el.control.get("value") or ""
        raise NotImplementedError(script[:60])

    # ---- scoping
    def get_by_role(self, role: str, name=None, exact: bool = False) -> "FakeLoc":
        return self.site.by_role(role, name, self.scope if self.scope in ("dialog", "top") else "page")

    def locator(self, sel: str) -> "FakeLoc":
        return self.site.by_css(sel, self.scope if self.scope in ("dialog", "top") else "page")


class FakeKeyboard:
    def __init__(self, site):
        self.site = site

    def press(self, key: str) -> None:
        self.site.clicks.append("key:" + key)
        if key == "Escape" and self.site.dialog_open:
            self.site.dismiss()


class FakePage:
    def __init__(self, site: "FakeLinkedIn", url: str = "about:blank"):
        self.site, self.url, self.closed = site, url, False
        self.keyboard = FakeKeyboard(site)
        self.listeners: dict = {}

    def on(self, event, fn):
        self.listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event, fn):
        self.listeners[event] = [f for f in self.listeners.get(event, []) if f is not fn]

    def emit(self, event, payload) -> None:
        for fn in list(self.listeners.get(event, [])):
            fn(payload)

    def goto(self, url, wait_until=None, timeout=None):
        self.site.visits.append(url)
        if not re.match(r"https://www\.linkedin\.com/", url):
            raise AssertionError("the fake only opens LinkedIn-like addresses: " + url)
        self.url = self.site.landing(url)

    def wait_for_timeout(self, ms):
        self.site.tick()

    def inner_text(self, sel: str, timeout=None) -> str:
        if self.site.window_closed:
            raise RuntimeError("Target closed")
        return self.site.body()

    def evaluate(self, script: str, arg=None):
        if script == linkedin._JOB_JS:
            return dict(self.site.job, top=self.site.top_text())
        if script == runner._CAPTCHA_JS:
            return False
        raise NotImplementedError(script[:60])

    def title(self):
        if self.site.kind == "challenge":
            return "Security Verification | LinkedIn"
        return "%s | %s | LinkedIn" % (self.site.job["title"], self.site.job["company"])

    def get_by_role(self, role, name=None, exact=False):
        return self.site.by_role(role, name, "page")

    def locator(self, sel):
        return self.site.by_css(sel, "page")

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, site):
        self.site = site
        self.pages = [FakePage(site)]
        self.closed = False

    def new_page(self):
        p = FakePage(self.site)
        self.pages.append(p)
        return p

    def close(self):
        self.closed = True
        self.site.window_closed = True


class FakeLinkedIn:
    """One LinkedIn-like job. steps: [{"questions": [control...], "button": "next" | "review" | "submit", "follow": bool}].
    A control: {"id", "label", "kind": text | textarea | select | radio | checkbox | file, "options", "required", "value",
    "checked"}. The job description is part of the page body (as on LinkedIn) but not of its headings, alerts or top card.
    other_dialog: "share" (a dialog without buttons) or "upsell" (a dialog with a Continue button). human_submit: the person
    goes through the steps and presses Submit while jobwatch waits (Review mode). on_tick(site): called on every page wait.
    posts_on_next: Next and Review send a form request (by default they send none). The job's own Easy Apply or Apply
    button sits in its top card (top_card=False: no top card); decoy=True adds an "Easy Apply" link to another job elsewhere on
    the page; navigates=True: pressing Easy Apply moves to another job's page and opens a dialog there. dialog_extra: text the
    open Easy Apply dialog also shows. upsell_text, upsell_at_step: the upsell's wording, and a step from which it covers the
    Easy Apply dialog."""

    def __init__(self, *, job=None, steps=None, easy=True, external: Optional[dict] = None, landing: str = "job",
                 closed=False, applied=False, after_submit="sent", submit_raises=False, other_dialog=False, no_buttons=False,
                 always_stuck=False, challenge_at_step: Optional[int] = None, crash_after_submit=False, human_submit=False,
                 on_tick=None, top_card=True, decoy=False, navigates=False, dialog_extra="", upsell_text="",
                 upsell_at_step: Optional[int] = None, posts_on_next=False):
        self.job = dict(job or {"title": "Software Engineer", "company": "Acme Corp", "location": "Bengaluru, India",
                                "description": "Build backend services in Python."})
        self.steps = [dict(s, questions=[_control(q) for q in s.get("questions", [])]) for s in (steps or [])]
        self.easy, self.external, self.kind = easy, external, landing
        self.closed_job, self.applied = closed, applied
        self.after_submit, self.submit_raises, self.other_dialog = after_submit, submit_raises, other_dialog
        self.no_buttons, self.always_stuck, self.challenge_at_step = no_buttons, always_stuck, challenge_at_step
        self.crash_after_submit, self.post_challenge = crash_after_submit, False
        self.human_submit, self.on_tick, self.upsell_clicked = human_submit, on_tick, False
        self.waits_on_submit = 0
        self.top_card, self.decoy, self.navigates, self.dialog_extra = top_card, decoy, navigates, dialog_extra
        self.upsell_text, self.upsell_at_step, self.decoy_clicked = upsell_text, upsell_at_step, False
        self.posts_on_next = posts_on_next
        self.other_dialog = "share" if other_dialog is True else other_dialog
        self.step, self.dialog_open, self.confirm_open, self.error = 0, False, False, ""
        self.submitted = self.discarded = self.window_closed = False
        self.sent_shown = False
        self.clicks: List[str] = []
        self.filled: List[tuple] = []
        self.uploads: List[str] = []
        self.visits: List[str] = []
        self.launches: List[dict] = []
        self.ctx: Optional[FakeContext] = None
        self.follow = {"id": "follow-company-checkbox", "kind": "checkbox", "checked": [True], "options": ["Follow"], "label": "",
                       "required": False}

    # ---- the browser
    def playwright(self):
        site = self

        @contextmanager
        def factory():
            class Chromium:
                def launch_persistent_context(self, user_dir, **kw):
                    site.launches.append(dict(kw, user_dir=user_dir))
                    site.ctx = FakeContext(site)
                    return site.ctx

            class PW:
                chromium = Chromium()
            yield PW()
        return factory

    def landing(self, url: str) -> str:
        if self.kind == "signed_out":
            return "https://www.linkedin.com/authwall?trk=fake"
        if self.kind == "challenge":
            return "https://www.linkedin.com/checkpoint/challenge/fake"
        return url

    def tick(self) -> None:
        if self.submitted and self.crash_after_submit:
            raise RuntimeError("Target page, context or browser has been closed")
        if self.on_tick is not None:
            self.on_tick(self)
        s = self.cur()
        if self.human_submit and s is not None and not self.submitted:
            self.waits_on_submit += 1
            if self.waits_on_submit >= 2:       # after jobwatch's own settle wait, while it waits for the person
                if s["button"] == "submit":
                    self.do_submit()
                else:                           # the person answers the step and goes on
                    self.step, self.waits_on_submit = self.step + 1, 0

    # ---- what shows
    def cur(self) -> Optional[dict]:
        return self.steps[self.step] if self.dialog_open and self.step < len(self.steps) else None

    def body(self) -> str:
        if self.kind == "signed_out":
            return "Sign in to view more jobs\nEmail or phone\nPassword"
        if self.kind == "challenge":
            return "Let's do a quick security check"
        parts = [self.top_text(), self.job.get("description") or ""]
        if self.challenge_at_step is not None and self.dialog_open and self.step >= self.challenge_at_step:
            parts.append("Let's do a quick security check")
        if self.post_challenge:
            parts.append("Let's do a quick security check")
        if self.sent_shown:
            parts.append("Your application was sent to %s" % self.job["company"])
        if self.dialog_open:
            parts.append(self.dialog_text())
        return "\n".join(parts)

    def top_text(self) -> str:
        parts = [self.job["title"], self.job["company"], self.job["location"]]
        if self.closed_job:
            parts.append("No longer accepting applications")
        if self.applied:
            parts.append("Applied 3 days ago")
        return "\n".join(parts)

    def challenged(self) -> bool:
        return self.post_challenge or (self.challenge_at_step is not None and self.dialog_open
                                       and self.step >= self.challenge_at_step)

    def other(self) -> str:
        if self.upsell_at_step is not None and self.dialog_open and self.step >= self.upsell_at_step:
            return "upsell"
        return self.other_dialog or ""

    def dialog_text(self) -> str:
        if self.other():
            return (self.upsell_text or "Try Premium free for a month") if self.other() == "upsell" else "Share this job"
        s = self.cur()
        return ("Apply to %s\nstep %d %s %s" % (self.job["company"], self.step, self.error, self.dialog_extra)).strip() if s else ""

    def entries(self) -> List[dict]:
        if self.other():
            return []
        s = self.cur()
        out = []
        for q in (s or {}).get("questions", []):
            k = q["kind"]
            if k in ("radio", "checkbox"):
                out.append({"key": q["id"], "by": "name", "tag": "input", "type": k, "label": q["label"],
                            "options": list(q["options"]), "ids": [f"{q['id']}-{i}" for i in range(len(q["options"]))],
                            "checked": list(q["checked"]), "required": q["required"], "value": ""})
            else:
                tag = {"select": "select", "textarea": "textarea"}.get(k, "input")
                out.append({"key": q["id"], "by": "id", "tag": tag, "type": "file" if k == "file" else (k if tag != "input" else "text"),
                            "label": q["label"], "required": q["required"], "options": list(q["options"]), "ids": [],
                            "checked": [], "value": q.get("value") or "", "combo": False})
        return out

    # ---- actions
    def open_dialog(self):
        self.dialog_open, self.step = True, 0
        if self.navigates:
            self.ctx.pages[0].url = "https://www.linkedin.com/jobs/view/9999999999/"

    def dismiss(self):
        self.upsell_at_step = None
        if self.dialog_open:
            self.confirm_open = True

    def click_decoy(self):
        self.decoy_clicked = True
        self.ctx.pages[0].url = "https://www.linkedin.com/jobs/view/8888888888/"
        self.open_dialog()

    def do_discard(self):
        self.confirm_open, self.dialog_open, self.discarded = False, False, True

    def _blank_required(self) -> bool:
        for q in self.cur()["questions"]:
            if q["required"] and not (any(q["checked"]) if q["kind"] in ("radio", "checkbox") else q.get("value")):
                return True
        return False

    def next_step(self):
        if self.always_stuck or self._blank_required():
            self.error = ERROR_TEXT
            return
        self.error = ""
        self.step += 1
        if self.posts_on_next:                  # the step's answers go out with a request
            self.ctx.pages[0].emit("request", types.SimpleNamespace(method="POST", resource_type="fetch",
                                                                    url="https://www.linkedin.com/jobs/easy-apply/step"))

    def do_submit(self):
        if self.submit_raises:
            self.submitted = True
            raise TimeoutError("Timeout 8000ms exceeded")
        self.submitted = True
        if self.after_submit == "sent":
            self.dialog_open, self.sent_shown = False, True
        elif self.after_submit == "challenge":
            self.post_challenge = True
        elif self.after_submit == "closed":
            self.dialog_open = False

    def open_external(self):
        p = FakePage(self, self.external["opens"])
        self.ctx.pages.append(p)

    def click_upsell(self):
        self.upsell_clicked = True

    # ---- lookups
    def elements(self, scope: str) -> List[FakeEl]:
        els: List[FakeEl] = []
        s = self.cur()
        if self.kind == "signed_out":
            els.append(FakeEl(self, css=("h1",), text="Sign in to view more jobs"))
            els.append(FakeEl(self, "link", "Sign in"))
        elif self.kind == "challenge":
            els.append(FakeEl(self, css=("h1",), text="Let's do a quick security check"))
        else:
            els.append(FakeEl(self, css=("h1",), text=self.job["title"]))
        if self.challenged():
            els.append(FakeEl(self, css=('[role="alert"]',), text="Let's do a quick security check"))
        if self.sent_shown:
            els.append(FakeEl(self, css=('[role="dialog"]', ".artdeco-modal"),
                              text="Application sent\nYour application was sent to %s" % self.job["company"]))
            els.append(FakeEl(self, "button", "Done"))
        if self.dialog_open and not self.confirm_open:
            if self.other():
                els.append(FakeEl(self, css=('[role="dialog"]', ".artdeco-modal"), text=self.dialog_text()))
                if self.other() == "upsell":
                    els.append(FakeEl(self, "button", "Continue", on_click=self.click_upsell))
            elif s is not None:
                els.append(FakeEl(self, css=('[role="dialog"]', ".jobs-easy-apply-modal", ".artdeco-modal")))
                if not self.no_buttons:
                    label = {"next": "Continue to next step", "review": "Review your application",
                             "submit": "Submit application"}[s["button"]]
                    els.append(FakeEl(self, "button", label, on_click={"next": self.next_step, "review": self.next_step,
                                                                         "submit": self.do_submit}[s["button"]]))
                els.append(FakeEl(self, "button", "Dismiss", css=("[data-test-modal-close-btn]",), on_click=self.dismiss))
                if self.error:
                    els.append(FakeEl(self, css=(".artdeco-inline-feedback__message",), text=self.error))
                for q in s["questions"]:
                    if q["kind"] in ("radio", "checkbox"):
                        for i, _o in enumerate(q["options"]):
                            els.append(FakeEl(self, q["kind"], q["options"][i], css=(f'[id="{q["id"]}-{i}"]',), control=q, option=i))
                    else:
                        els.append(FakeEl(self, "textbox", q["label"], css=(f'[id="{q["id"]}"]',), control=q))
                if s.get("follow"):
                    els.append(FakeEl(self, "checkbox", "Follow to stay up to date", css=('[id="follow-company-checkbox"]',),
                                      control=self.follow, option=0))
        if self.confirm_open:
            els.append(FakeEl(self, css=('[role="dialog"]',), text="Save this application?"))
            els.append(FakeEl(self, "button", "Discard", on_click=self.do_discard))
        if self.kind == "job" and self.top_card:
            els.append(FakeEl(self, css=(".job-details-jobs-unified-top-card",), text=self.top_text()))
        if self.kind == "job" and self.decoy and not self.dialog_open:
            els.append(FakeEl(self, "link", "Easy Apply: Platform Engineer at Initech", on_click=self.click_decoy))
        if not self.dialog_open and self.kind == "job" and self.top_card and not self.closed_job and not self.applied:
            if self.easy:
                els.append(FakeEl(self, "button", "Easy Apply to Software Engineer at Acme Corp", on_click=self.open_dialog,
                                  area="top"))
            elif self.external:
                if self.external.get("href"):
                    els.append(FakeEl(self, "link", "Apply on company website", href=self.external["href"], area="top"))
                else:
                    els.append(FakeEl(self, "button", "Apply on company website", on_click=self.open_external, area="top"))
        return els

    def by_role(self, role: str, name, scope: str) -> FakeLoc:
        def ok(el: FakeEl) -> bool:
            if el.role != role:
                return False
            if name is None:
                return True
            return bool(name.search(el.name)) if hasattr(name, "search") else name.lower() in el.name.lower()
        return FakeLoc([e for e in self.elements(scope) if ok(e) and (scope != "top" or e.area == "top")], scope, self)

    _ATTR = re.compile(r'^(\[(id|name)="[^"]+"\]|label\[for="[^"]+"\])$')

    @staticmethod
    def known() -> set:
        """Every CSS selector of apply.linkedin.LOCATORS: the fake refuses any other."""
        out = set()
        for key, v in linkedin.LOCATORS.items():
            if key == "job" or isinstance(v, str):
                continue
            out.update(x for x in v if isinstance(x, str))
        return out | set(linkedin.LOCATORS["job"]["top"])

    def by_css(self, sel: str, scope: str) -> FakeLoc:
        if sel not in self.known() and not self._ATTR.match(sel):
            raise NotImplementedError("fake does not support selector " + sel)
        if sel == 'input[type="password"]':
            return FakeLoc([FakeEl(self)] if self.kind == "signed_out" else [], scope, self)
        m = re.match(r'^\[name="([^"]+)"\]$', sel)
        if m:
            return FakeLoc([e for e in self.elements(scope) if e.control is not None and e.control["id"] == m.group(1)][:1],
                           scope, self)
        hits = [e for e in self.elements(scope) if sel in e.css]
        if sel in DIALOG_CSS:
            return FakeLoc(hits, "dialog", self)
        if sel in linkedin.LOCATORS["job"]["top"]:
            return FakeLoc(hits, "top", self)
        return FakeLoc(hits, scope, self)


def _control(q: dict) -> dict:
    q = dict(q)
    q.setdefault("options", [])
    q.setdefault("required", True)
    q.setdefault("value", "")
    q.setdefault("checked", [False] * max(1, len(q["options"])) if q.get("kind") in ("radio", "checkbox") else [])
    return q


CONTACT = {"questions": [{"id": "first", "label": "First name", "kind": "text"},
                         {"id": "last", "label": "Last name", "kind": "text"},
                         {"id": "email", "label": "Email address", "kind": "select", "options": ["test@example.com"]},
                         {"id": "phone", "label": "Mobile phone number", "kind": "text"}], "button": "next"}
RESUME = {"questions": [{"id": "resume", "label": "Upload resume", "kind": "file", "required": False}], "button": "next"}
QUESTIONS = {"questions": [{"id": "yoe", "label": "How many years of total work experience do you have?", "kind": "text"},
                           {"id": "auth", "label": "Are you legally authorized to work in India?", "kind": "radio",
                            "options": ["Yes", "No"]}], "button": "review"}
REVIEW = {"questions": [], "button": "submit", "follow": True}
SKILL = {"questions": [{"id": "skill", "label": "How many years of work experience do you have with Kubernetes?", "kind": "text"},
                       {"id": "salary", "label": "What is your expected salary in USD?", "kind": "select",
                        "options": ["Under 50000", "50000 or more"]}], "button": "next"}


__all__ = ["CONTACT", "ERROR_TEXT", "FakeLinkedIn", "SKILL", "QUESTIONS", "RESUME", "REVIEW"]
