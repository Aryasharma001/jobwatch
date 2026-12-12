"""Browser filling with Playwright, in the user's own Edge/Chrome (persistent profile), for Greenhouse and Ashby applications.

Safety rules (enforced here, covered by tests):
* Nothing is submitted while plan.missing is non-empty or any field failed to fill/verify. The human is asked instead.
* CAPTCHA challenges and emailed security-code steps are never bypassed: the human is alerted and the run waits (up to 15 minutes).
* auto_submit=False fills the form, alerts the human, and waits for them to click Submit (success is detected, not assumed).

on_event(level, message) levels: "info" (progress), "warn" (recoverable problem), "alert" (a human is needed right now: play a sound),
"error" (the run is aborting).
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import paths
from .forms import APPLY_SOURCES, apply_url, job_ref
from .resolver import Fill, Plan, build_plan, pick_option

HUMAN_WAIT_S = 15 * 60       # how long we wait for a human (CAPTCHA, security code, unfillable field, clicking Submit)
SUBMIT_WAIT_S = 90           # after our own Submit click, how long before we call the result "not confirmed"
SETTLE_MS = 2500             # let the single-page form hydrate after navigation
POLL_S = 2.0
PLAYWRIGHT_HINT = ("Playwright is not installed. Run: pip install playwright   (jobwatch drives your own Edge/Chrome; "
                   "if you have neither, also run: python -m playwright install chromium)")

SUCCESS_RE = re.compile(r"thank you for (applying|your application|your interest)|application (has been |was )?(submitted|received|sent)|"
                        r"thanks for applying|we.ve received your application|successfully submitted|application complete", re.I)
CODE_RE = re.compile(r"security code|verification code|enter the code|code (we|was) (just )?sent", re.I)
CHALLENGE_RE = re.compile(r"verify you are human|select all images|complete the captcha|i.m not a robot|are you a robot|"
                          r"checking if the site connection is secure", re.I)
ALREADY_RE = re.compile(r"you.ve already (applied|submitted)|already applied (to|for) this", re.I)
SUBMIT_RE = re.compile(r"^\s*submit", re.I)

# One round trip: describes what kind of control an element is.
_INFO_JS = ("e => ({tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(), role: e.getAttribute('role') || '', "
            "ac: e.getAttribute('aria-autocomplete') || '', popup: e.getAttribute('aria-haspopup') || ''})")
# Text currently shown as the chosen value of a react-select style combobox (falls back to the input's own value).
_COMBO_TEXT_JS = ("e => { let n = e.parentElement; for (let i = 0; i < 6 && n; i++, n = n.parentElement) { "
                  "if (n.querySelectorAll('[role=\"combobox\"]').length > 1) break; "
                  "const v = n.querySelectorAll('[class*=\"singleValue\"],[class*=\"single-value\"],[class*=\"multiValue\"],[class*=\"multi-value\"]'); "
                  "if (v.length) return Array.from(v).map(x => x.innerText).join('|'); } return e.value || ''; }")
# A challenge the human must solve: a visible, reasonably large captcha iframe that is not the invisible-reCAPTCHA badge.
_CAPTCHA_JS = ("() => { const re = /recaptcha.*bframe|hcaptcha|challenges\\.cloudflare|turnstile|recaptcha\\/api2\\/anchor/i; "
               "for (const f of document.querySelectorAll('iframe')) { if (!re.test(f.src || '')) continue; if (f.closest('.grecaptcha-badge')) continue; "
               "const r = f.getBoundingClientRect(), s = getComputedStyle(f); "
               "if (r.width >= 150 && r.height >= 50 && s.visibility !== 'hidden' && s.display !== 'none') return true; } return false; }")


class FillError(Exception):
    pass


# ------------------------------------------------------------------------------------------------------------ small helpers
def _attr_sel(attr: str, value: str) -> str:
    return '[%s="%s"]' % (attr, value.replace("\\", "\\\\").replace('"', '\\"'))


def screenshot_path(job: Any) -> str:
    r = job_ref(job)
    key = f"{r['source']}:{r['token']}:{r['id']}"
    return str(paths.screenshots_dir() / (hashlib.sha1(key.encode()).hexdigest()[:10] + ".png"))


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _same_text(got: str, want: str) -> bool:
    got, want = (got or "").strip(), (want or "").strip()
    if got == want or re.sub(r"\s+", " ", got) == re.sub(r"\s+", " ", want):
        return True
    if re.fullmatch(r"[+\d\s()\-.]+", want) and _digits(want):    # phone inputs reformat what you type
        g, w = _digits(got), _digits(want)
        return g.endswith(w) or (len(g) >= 7 and w.endswith(g))
    return False


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower())).strip()


def _shows(text: str, option: str) -> bool:
    a, b = _norm(text), _norm(option)
    return bool(b) and (b in a or (len(a) >= 4 and a in b) or b[:30] in a)


def _info(ctrl) -> Dict[str, str]:
    d = ctrl.evaluate(_INFO_JS)
    return d if isinstance(d, dict) else {}


def _is_combo(info: Dict[str, str]) -> bool:
    return info.get("role") == "combobox" or bool(info.get("ac"))


def find_control(page, f: Fill):
    """Locate a question's control: by DOM id, then name, then its visible label."""
    if f.name:
        for attr in ("id", "name"):
            for value in dict.fromkeys((f.name, f.name.replace("[]", ""))):
                loc = page.locator(_attr_sel(attr, value))
                if loc.count():
                    return loc.first
    lab = re.sub(r"\s*\*\s*$", "", f.label).strip()[:80]
    if lab:
        for exact in (True, False):
            loc = page.get_by_label(lab, exact=exact)
            if loc.count():
                return loc.first
    raise FillError("field not found on page")


def _click_choice(container, text: str) -> None:
    """Click the Yes/No button, radio or label named `text` inside a field container."""
    for role in ("button", "radio", "checkbox"):
        loc = container.get_by_role(role, name=text, exact=True)
        if loc.count():
            loc.first.click()
            return
    loc = container.get_by_text(text, exact=True)
    if loc.count():
        loc.first.click()
        return
    raise FillError(f"choice '{text[:40]}' not found")


def _state(btn) -> Optional[bool]:
    """Pressed/selected state of a toggle button, or None when the page gives no signal."""
    for a in ("aria-pressed", "aria-checked", "aria-selected"):
        v = btn.get_attribute(a)
        if v in ("true", "false"):
            return v == "true"
    cls = (btn.get_attribute("class") or "").lower()
    if re.search(r"active|selected|checked|pressed", cls):
        return True
    return None


def _bool_container(page, f: Fill):
    if f.name:
        box = page.locator(_attr_sel("id", f.name))
        if box.count():
            return box.first
    lab = page.get_by_text(f.label[:60], exact=False)
    if not lab.count():
        raise FillError("yes/no field not found on page")
    return lab.first.locator("xpath=ancestor::*[.//button][1]")


# ----------------------------------------------------------------------------------------------------------- fillers
def pick_in_combobox(page, ctrl, option: str, *, loose: bool = False) -> None:
    """Open a react-select style combobox and click the option whose text matches `option`. Never "the first suggestion":
    if nothing matches, raise. loose=True (the free-text Location autocomplete) also accepts a suggestion that merely contains
    the typed city, e.g. "Bengaluru" -> "Bengaluru, Karnataka, India"."""
    def options_texts() -> List[str]:
        opts = page.get_by_role("option")
        return [opts.nth(i).inner_text().strip() for i in range(min(opts.count(), 120))]

    for typed in (True, False):                              # first with the filter typed in, then the unfiltered list
        ctrl.click()
        if typed:
            page.keyboard.type(option[:25])
        texts: List[str] = []
        for _ in range(8 if loose else 3):                   # suggestions can arrive late
            page.wait_for_timeout(350)
            texts = options_texts()
            if texts:
                break
        choice = pick_option(option, texts) if texts else None
        if choice is None and texts and loose:
            hits = [t for t in texts if _norm(option) in _norm(t)]
            choice = hits[0] if len(hits) == 1 else None
        if choice is not None:
            page.get_by_role("option").nth(texts.index(choice)).click()
            return
        page.keyboard.press("Escape")
    raise FillError(f"option not found: {option[:50]}")


def _upload(page, f: Fill) -> str:
    el = page.locator(_attr_sel("id", f.name)) if f.name else None
    if el is not None and el.count() and (el.first.get_attribute("type") or "") == "file":
        inp = el.first
    else:
        inputs = page.locator('input[type="file"]')
        n = inputs.count()
        if not n:
            raise FillError("no file input on the page")
        inp = inputs.nth(1 if ("cover" in f.label.lower() and n > 1) else 0)
    inp.set_input_files(str(f.value))
    name = re.split(r"[\\/]", str(f.value))[-1]
    got = inp.evaluate("e => (e.files && e.files.length) ? e.files[0].name : ''")
    if got:
        return ""
    if name and name in (page.inner_text("body") or ""):      # some forms clear the input and show the file name instead
        return ""
    raise FillError("upload did not register")


def fill_one(page, f: Fill) -> str:
    """Fill one planned field and verify it. Returns "" or a short note ("unverified"); raises FillError on failure."""
    kind = f.kind
    if kind == "file":
        return _upload(page, f)
    if kind == "bool":
        want = "Yes" if f.value else "No"
        other = "No" if f.value else "Yes"
        box = _bool_container(page, f)
        _click_choice(box, want)
        mine, theirs = box.get_by_role("button", name=want, exact=True), box.get_by_role("button", name=other, exact=True)
        s = _state(mine.first) if mine.count() else None
        if s is False:
            raise FillError(f"'{want}' did not stay selected")
        if s is None and theirs.count() and _state(theirs.first) is True:
            raise FillError(f"'{other}' is still selected")
        return "" if s else "unverified"
    ctrl = find_control(page, f)
    info = _info(ctrl)
    combo = _is_combo(info)
    if kind in ("text", "textarea"):
        want = str(f.value)
        if combo:                                   # e.g. Greenhouse/Ashby Location: type, then choose the suggestion
            pick_in_combobox(page, ctrl, want, loose=True)
            page.wait_for_timeout(200)
            got = ctrl.input_value()
            if not got or _norm(want.split(",")[0]) not in _norm(got):
                raise FillError("location suggestion was not accepted")
            return ""
        ctrl.fill(want)
        got = ctrl.input_value()
        if not _same_text(got, want):
            raise FillError("value did not stick")
        return ""
    if kind == "checkbox":
        ctrl.check() if f.value else ctrl.uncheck()
        if bool(ctrl.is_checked()) != bool(f.value):
            raise FillError("checkbox state did not stick")
        return ""
    if kind in ("select", "multiselect"):
        wanted = list(f.options) if kind == "multiselect" and f.options else [f.option or str(f.value)]
        if info.get("tag") == "select":
            ctrl.select_option(label=wanted[0]) if kind == "select" else ctrl.select_option(label=wanted)
            got = ctrl.evaluate("e => Array.from(e.selectedOptions).map(o => o.label).join('|')")
            if not all(_shows(got, w) for w in wanted):
                raise FillError("selection did not stick")
            return ""
        if combo:
            for w in wanted:
                pick_in_combobox(page, ctrl, w)
            page.wait_for_timeout(150)
            got = ctrl.evaluate(_COMBO_TEXT_JS)
            if not all(_shows(got, w) for w in wanted):
                raise FillError("selection not shown after choosing")
            return ""
        for w in wanted:                            # radio / checkbox / button groups inside a container
            _click_choice(ctrl, w)
        return "unverified"
    raise FillError("unsupported field type")


# ------------------------------------------------------------------------------------------------------ waiting for humans
def _body(page) -> Optional[str]:
    try:
        return page.inner_text("body", timeout=3000)
    except Exception:
        return None


def _gate(page, text: str) -> Optional[str]:
    """'challenge' | 'code' | None for what is blocking on the page right now."""
    if CHALLENGE_RE.search(text):
        return "challenge"
    try:
        if page.evaluate(_CAPTCHA_JS):
            return "challenge"
    except Exception:
        pass
    if CODE_RE.search(text):
        return "code"
    return None


def _succeeded(page, text: str, start_url: str) -> bool:
    if SUCCESS_RE.search(text):
        return True
    url = getattr(page, "url", "") or ""
    return url != start_url and bool(re.search(r"/confirmation|thank[-_]?you|/submitted", url, re.I))


def wait_for_outcome(page, seconds: float, on_event: Callable[[str, str], None], start_url: str = "") -> str:
    """Poll until the application is confirmed ("success"), the window is closed ("closed") or time runs out ("timeout").
    A CAPTCHA/security-code step alerts the human once and extends the wait to the full human window."""
    end, warned = time.monotonic() + seconds, False
    while time.monotonic() < end:
        text = _body(page)
        if text is None:
            return "closed"
        if _succeeded(page, text, start_url):
            return "success"
        g = _gate(page, text)
        if g and not warned:
            warned = True
            end = max(end, time.monotonic() + HUMAN_WAIT_S)
            on_event("alert", "NEEDS YOU NOW: " + ("security code step" if g == "code" else "CAPTCHA challenge") +
                     ". Complete it in the browser window, then click Submit if the form is still showing.")
        time.sleep(POLL_S)
    return "timeout"


def _wait_gate_clear(page, on_event: Callable[[str, str], None]) -> bool:
    """Before filling: if a challenge blocks the page, alert and wait for the human. False = still blocked / window closed."""
    end, warned = time.monotonic() + HUMAN_WAIT_S, False
    while True:
        text = _body(page)
        if text is None:
            return False
        if _gate(page, text) != "challenge":
            return True
        if not warned:
            warned = True
            on_event("alert", "NEEDS YOU NOW: a CAPTCHA / human-verification page is showing. Solve it in the browser window.")
        if time.monotonic() >= end:
            return False
        time.sleep(POLL_S)


# --------------------------------------------------------------------------------------------------------------- browser
def _load_playwright():
    """The sync_playwright factory, or None when the package is missing (kept separate so tests can swap it)."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return None
    return sync_playwright


def launch_browser(pw, headless: bool):
    """Persistent profile in the jobwatch home (logins/cookies survive). Order: Edge, Chrome, bundled Chromium."""
    last: Optional[BaseException] = None
    for channel in ("msedge", "chrome", None):
        kw: Dict[str, Any] = {"headless": headless, "viewport": None, "args": ["--start-maximized"]}
        if channel:
            kw["channel"] = channel
        try:
            return pw.chromium.launch_persistent_context(str(paths.browser_profile_dir()), **kw)
        except Exception as e:
            last = e
    raise RuntimeError(f"could not start Edge/Chrome/Chromium ({str(last)[:160]}). Close any other jobwatch browser window, install "
                       f"Chrome or Edge, or run: python -m playwright install chromium")


def _submit_button(page):
    btn = page.get_by_role("button", name=SUBMIT_RE)
    if btn.count():
        return btn.last
    btn = page.locator('button[type="submit"]')
    return btn.last if btn.count() else None


def _fill_all(page, fills: List[Fill], on_event) -> List[str]:
    failed: List[str] = []
    for f in fills:
        err = ""
        for attempt in (1, 2):
            try:
                note = fill_one(page, f)
                if note:
                    on_event("info", f"filled '{f.label[:50]}' ({note})")
                err = ""
                break
            except Exception as e:
                err = (str(e).splitlines() or [type(e).__name__])[0][:60] or type(e).__name__
                page.wait_for_timeout(400)
        if err:
            failed.append(f"{f.label[:45]} ({err})")
    # A later field can reset an earlier one (location re-render); re-read every plain text field once more.
    for f in fills:
        if f.kind in ("text", "textarea") and not any(f.label[:45] in x for x in failed):
            try:
                ctrl = find_control(page, f)
                if not _is_combo(_info(ctrl)) and not _same_text(ctrl.input_value(), str(f.value)):
                    failed.append(f"{f.label[:45]} (value was reset)")
            except Exception:
                pass
    try:
        if page.locator('[aria-invalid="true"]').count():
            failed.append("page still flags invalid fields")
    except Exception:
        pass
    return failed


def run_apply(job: Any, answers: Dict[str, Any], *, auto_submit: bool = False,
              on_event: Callable[[str, str], None] = lambda level, msg: None, headless: bool = False) -> Tuple[str, str]:
    """Plan the application, fill it in the user's browser, and (only when everything is answered) optionally submit.
    Returns (APP_STATUS, note). Never raises."""
    r = job_ref(job)
    if r["source"] not in APPLY_SOURCES:
        return "SKIPPED", f"auto-apply supports {', '.join(APPLY_SOURCES)}; open the posting yourself: {r['url'] or r['apply_url']}"
    try:
        plan = build_plan(job, answers)
    except Exception as e:
        on_event("error", f"could not read the application form: {e}")
        return "ERROR", f"could not read the application form: {type(e).__name__}: {e}"
    if plan.missing:
        labels = "; ".join(q.label[:50] for q in plan.missing)
        on_event("alert", f"{len(plan.missing)} required question(s) need your answer: {labels}")
        return "NEEDS_HUMAN", "missing: " + labels
    sync_playwright = _load_playwright()
    if sync_playwright is None:
        on_event("warn", PLAYWRIGHT_HINT)
        return "NO_BROWSER", PLAYWRIGHT_HINT
    try:
        return _run_in_browser(job, plan, sync_playwright, auto_submit, on_event, headless)
    except Exception as e:
        on_event("error", f"{type(e).__name__}: {e}")
        return "ERROR", f"{type(e).__name__}: {str(e)[:200]}"


def _run_in_browser(job, plan: Plan, sync_playwright, auto_submit: bool, on_event, headless: bool) -> Tuple[str, str]:
    shot = screenshot_path(job)
    url = apply_url(job)
    with sync_playwright() as pw:
        try:
            ctx = launch_browser(pw, headless)
        except RuntimeError as e:
            on_event("warn", str(e))
            return "NO_BROWSER", str(e)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            on_event("info", f"opening {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector("form, input", timeout=30000)
            except Exception:
                pass
            page.wait_for_timeout(SETTLE_MS)
            start_url = getattr(page, "url", "") or url
            text = _body(page) or ""
            if ALREADY_RE.search(text):
                return "SKIPPED", "the form says you already applied"
            if _gate(page, text) == "challenge":
                if headless:
                    return "NEEDS_HUMAN", "a CAPTCHA page is showing and the browser is headless; run again with a visible window"
                if not _wait_gate_clear(page, on_event):
                    return "NEEDS_HUMAN", "a CAPTCHA / human-verification page was not completed"
            if not page.locator("form, input").count():
                page.screenshot(path=shot, full_page=True)
                return "ERROR", f"the application form did not load (posting closed or page changed); screenshot: {shot}"

            failed = _fill_all(page, plan.fills, on_event)
            page.screenshot(path=shot, full_page=True)
            on_event("info", f"filled {len(plan.fills) - len(failed)}/{len(plan.fills)} fields; screenshot: {shot}")

            if failed:
                msg = "unfilled: " + "; ".join(failed)
                on_event("alert", f"{len(failed)} field(s) need you. Fix them in the browser window and click Submit. ({msg})")
                if headless:
                    return "NEEDS_HUMAN", f"{msg}; screenshot: {shot}"
                outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url)
                return ("SUBMITTED", "finished by hand") if outcome == "success" else ("NEEDS_HUMAN", f"{msg}; screenshot: {shot}")

            if auto_submit and not plan.missing and not failed:
                btn = _submit_button(page)
                if btn is None:
                    return "NEEDS_HUMAN", f"no Submit button found; screenshot: {shot}"
                on_event("info", "every required field is answered and filled; clicking Submit")
                btn.click()
                outcome = wait_for_outcome(page, SUBMIT_WAIT_S, on_event, start_url)
                if outcome == "success":
                    return "SUBMITTED", "auto-submitted"
                try:
                    page.screenshot(path=shot, full_page=True)
                except Exception:
                    pass
                return "NEEDS_HUMAN", f"submit not confirmed; check the browser/screenshot: {shot}"

            on_event("alert", "READY: the form is filled. Review it in the browser window and click Submit.")
            if headless:
                return "FILLED", f"filled, not submitted; screenshot: {shot}"
            outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url)
            if outcome == "success":
                return "SUBMITTED", "submitted by you"
            return "FILLED", f"filled, not submitted; screenshot: {shot}"
        finally:
            try:
                ctx.close()
            except Exception:
                pass

