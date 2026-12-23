"""Browser filling with Playwright, in the user's own Chrome (persistent profile), for Greenhouse, Ashby, Lever, Workable and
Recruitee applications.

Safety rules (enforced here, covered by tests):
* `preflight` runs before any browser opens: sites we cannot fill (DataDome, Workday, iCIMS, ... and every source we have no
  filler for) are "alert" (SKIPPED with the deep link); forms that need a human regardless are "assist" (never auto-submitted).
* Nothing is submitted while plan.missing is non-empty or any field failed to fill/verify, while (Lever/Workable/Recruitee) a
  required control on the page is still empty, while (every vendor, read right before the click) a required visible enabled
  control is empty, or when the "submitting" record could not be stored. The human is asked instead.
* CAPTCHA etiquette: a CAPTCHA that is merely present (invisible hCaptcha/Turnstile/reCAPTCHA) does not block anything; a challenge
  that actually shows (visible widget/iframe, "verify you are human") stops the run and waits for the human (up to 15 minutes).
  Nothing is ever solved or bypassed. Emailed security-code steps are handled the same way.
* auto_submit=False fills the form, alerts the human, and waits for them to click Submit (success is detected, not assumed).
* unattended=True (Auto mode's background workers, several at once) NEVER waits for a human and uses a throwaway browser profile
  per run (the shared persistent profile can only be open in one browser at a time; the temp directory is always deleted).
  Preflight "assist" after planning (visible CAPTCHA checkbox, Workable, ...) -> NEEDS_HUMAN without opening a browser; a CAPTCHA /
  human-verification page, an emailed security-code step (also after our own Submit click: we stop, never retry and never click
  again) or any field that could not be filled -> NEEDS_HUMAN at once. Submit is clicked only when the verdict is "auto",
  plan.missing is empty and nothing failed to fill. The NEEDS_HUMAN note is `missing: <what> [<category>]`.
* strict_captcha=True: a form that embeds ANY CAPTCHA (plan.captcha non-empty, also invisible/score-based ones) is never
  submitted by us; it is treated like "assist" (unattended: NEEDS_HUMAN, category captcha). With the default False an invisible
  CAPTCHA that never shows a challenge does not block; a visible challenge always does.
* No mode ever clicks, solves or otherwise touches a CAPTCHA widget.
* After our own Submit click, SUBMITTED is only returned when `verify_submitted` recognises a confirmation page; when the form went
  away without one the result is UNCONFIRMED (never claimed as success); when the form is still showing it is NEEDS_HUMAN.

on_event(level, message) levels: "info" (progress), "warn" (recoverable problem), "alert" (a human is needed right now: play a sound),
"error" (the run is aborting).
"""
from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from .. import paths, record
from . import answers as _answers
from . import labels, location
from .forms import APPLY_SOURCES, Question, apply_url, job_ref
from .resolver import Fill, Plan, build_plan, pick_option, resolve

HUMAN_WAIT_S = 15 * 60       # how long we wait for a human (CAPTCHA, security code, unfillable field, clicking Submit)
SUBMIT_WAIT_S = 90           # after our own Submit click, how long before we call the result "not confirmed"
SETTLE_MS = 2500             # let the single-page form hydrate after navigation
UPLOAD_SETTLE_MS = 2500      # after a file upload (Lever parses the resume and may pre-fill fields)
POLL_S = 2.0
PLACE_WAIT_MS = 6000         # how long location suggestions may take to arrive after typing
PLACE_POLL_MS = 300
ACTION_TIMEOUT_MS = 8000     # each locator action (fill, select, click, type, upload, read-back) fails after this
PLAYWRIGHT_HINT = ("Playwright is not installed. Run: pip install playwright   (jobwatch drives your own Chrome; "
                   "without Chrome, also run: python -m playwright install chromium)")

# Confirmation text. "Thank you for your interest" is NOT here: posting pages say it before anyone has applied.
SUCCESS_RE = re.compile(r"thank you for (applying|your application|submitting)|application (has been |was )?(submitted|received|sent)|"
                        r"thanks for (applying|your application)|we.ve received your application|we have received your application|"
                        r"successfully (submitted|applied)|application complete|your application is (in|complete|on its way)", re.I)
# Confirmation URLs per ATS (Lever: verified `/<site>/<id>/thanks` page; Greenhouse: `/confirmation`) and generic ones.
CONFIRM_URL_RE = {"lever": re.compile(r"lever\.co/[^?#]+/thanks/?(?:[?#]|$)", re.I),
                  "greenhouse": re.compile(r"/confirmation\b", re.I)}
GENERIC_CONFIRM_URL_RE = re.compile(r"/confirmation\b|/thank[-_]?you\b|/submitted/?(?:[?#]|$)|/thanks/?(?:[?#]|$)|/success/?(?:[?#]|$)", re.I)
CODE_RE = re.compile(r"security code|verification code|enter the code|code (we|was) (just )?sent", re.I)
CHALLENGE_RE = re.compile(r"verify you are human|select all images|complete the captcha|i.m not a robot|are you a robot|"
                          r"checking if the site connection is secure", re.I)
ALREADY_RE = re.compile(r"you.ve already (applied|submitted)|already applied (to|for) this", re.I)
SUBMIT_RE = re.compile(r"^\s*submit", re.I)
CLOSED_RE = re.compile(r"no longer (accepting|taking) applications|(job|position|posting|role|vacancy) (is|has been) (closed|filled|"
                       r"removed)|(job|position|posting) (is )?no longer (available|open|active)|this posting has expired|"
                       r"(job|page|posting) (was )?not found|applications? (are|is) (now )?closed", re.I)
LOGIN_RE = re.compile(r"(sign|log) ?in to (apply|continue)|create an account to (apply|continue)|you must (sign|log) ?in|"
                      r"please (sign|log) ?in", re.I)
APPLY_BUTTON_RE = re.compile(r"^\s*(apply|apply now|apply for this (job|position|role)|apply here|apply online|"
                             r"start (your )?application|i.?m interested)\s*[!.>\u203a\u2192]*\s*$", re.I)
FORM_ERROR_RE = re.compile(r"required fields? (are|is) missing|missing entry for required|please (complete|fill in|fix|correct|review) "
                           r"(all |the )?(required|highlighted|following|errors)|there (was|were|are) (a |an |some )?(problem|errors?)|"
                           r"(this|the) field is required|fix the errors|could not be submitted", re.I)
CLOSED_NOTE = "the posting is closed (it says it is no longer accepting applications)"
LOGIN_NOTE = "missing: the site asks you to sign in or create an account; jobwatch never logs in [login]"
SUBMIT_NOT_CLICKED_NOTE = ("missing: Submit could not be clicked: finish it yourself (something covered the button, so nothing "
                           "was sent) [needs review]")
SUBMIT_MAYBE_SENT_NOTE = ("Submit may have been sent: check before applying again (the click timed out or failed after the page "
                          "sent data, moved on, or took the form away)")
_QUIET_JS = ("(ms) => new Promise(done => { let t; const fin = () => { o.disconnect(); done(true); }; "
             "const o = new MutationObserver(() => { clearTimeout(t); t = setTimeout(fin, ms); }); "
             "o.observe(document.documentElement, {subtree: true, childList: true, attributes: true, characterData: true}); "
             "t = setTimeout(fin, ms); setTimeout(fin, 4000); })")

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
               "for (const t of document.querySelectorAll('[name=\"cf-turnstile-response\"],[name=\"h-captcha-response\"],[name=\"g-recaptcha-response\"]')) "
               "{ if (t.value) return false; } "
               "for (const f of document.querySelectorAll('iframe')) { if (!re.test(f.src || '')) continue; if (f.closest('.grecaptcha-badge')) continue; "
               "const r = f.getBoundingClientRect(), s = getComputedStyle(f); "
               "if (r.width >= 150 && r.height >= 50 && s.visibility !== 'hidden' && s.display !== 'none') return true; } return false; }")


class FillError(Exception):
    pass


STOPPED_NOTE = "stopped: the apply watchdog gave up on this job (the page did not respond in time)"


class _Stopped(Exception):
    pass


def _check_stop(should_stop: Optional[Callable[[], bool]]) -> None:
    if should_stop is not None and should_stop():
        raise _Stopped()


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
    d = ctrl.evaluate(_INFO_JS, timeout=ACTION_TIMEOUT_MS)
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
            loc.first.click(timeout=ACTION_TIMEOUT_MS)
            return
    loc = container.get_by_text(text, exact=True)
    if loc.count():
        loc.first.click(timeout=ACTION_TIMEOUT_MS)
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
    the typed city, e.g. "Bengaluru" -> "Bengaluru, Karnataka, India", and types each other spelling of the city in turn
    (_place_suggestion)."""
    def options_texts() -> List[str]:
        opts = page.get_by_role("option")
        return [opts.nth(i).inner_text(timeout=ACTION_TIMEOUT_MS).strip() for i in range(min(opts.count(), 120))]

    queries: List[Optional[str]] = [*(location.spellings(option) if loose else [option]), None]
    for i, typed in enumerate(queries):                      # each spelling typed as the filter, then the unfiltered list
        ctrl.click(timeout=ACTION_TIMEOUT_MS)
        if typed is not None:
            if i:
                ctrl.fill("", timeout=ACTION_TIMEOUT_MS)
            page.keyboard.type(typed[:25])
        texts: List[str] = []
        for _ in range(8 if loose else 3):                   # suggestions can arrive late
            page.wait_for_timeout(350)
            texts = options_texts()
            if texts:
                break
        choice = (_place_suggestion(option, texts) if loose else pick_option(option, texts)) if texts else None
        if choice is not None:
            page.get_by_role("option").nth(texts.index(choice)).click(timeout=ACTION_TIMEOUT_MS)
            return
        page.keyboard.press("Escape")
    raise FillError(f"option not found: {option[:50]}")


def _loose_suggestion(want: str, texts: List[str]) -> Optional[str]:
    """A suggestion that contains the typed city: the only one, or the only one whose first part IS the city
    ("Bengaluru" -> "Bengaluru, Karnataka, India", not "Bengaluru Rural, ..."). Anything else is ambiguous -> None."""
    hits = [t for t in texts if _norm(want) in _norm(t)]
    if len(hits) > 1:
        hits = [t for t in hits if _norm(t.split(",")[0]) == _norm(want.split(",")[0])]
    return hits[0] if len(hits) == 1 else None


def _place_suggestion(want: str, texts: List[str]) -> Optional[str]:
    """The suggestion that is the typed place. A city places.py lists under several names: the suggestion location.pick finds for
    that city ("Bangalore" -> "Bengaluru, Karnataka, India"), else what pick_option or _loose_suggestion find under each spelling
    of the city ("Bengaluru (Hybrid)", or "Bengaluru" next to "Bangalore": the typed spelling wins), kept only when it is that
    city (never "Bengaluru Rural, ..." or another city). Any other text: pick_option, else _loose_suggestion."""
    t = location.place_of(want)
    if t is None:
        return pick_option(want, texts) or _loose_suggestion(want, texts)
    picked = location.pick(texts, t)[0]
    if picked is not None:
        return picked
    for name in location.spellings(want):
        for found in (pick_option(name, texts), _loose_suggestion(name, texts)):
            if found is not None and location.names_place(found, t):
                return found
    return None


def _shows_place(want: str, got: str) -> bool:
    """The box shows the typed city in one of its spellings."""
    return any(_norm(s.split(",")[0]) in _norm(got) for s in location.spellings(want))


def _upload(page, f: Fill) -> str:
    el = None
    if f.name:
        for sel in (_attr_sel("id", f.name), 'input[type="file"]' + _attr_sel("name", f.name)):
            el = page.locator(sel)
            if el.count() and (el.first.get_attribute("type") or "") == "file":
                break
            el = None
    if el is not None:
        inp = el.first
    else:
        inputs = page.locator('input[type="file"]')
        n = inputs.count()
        if not n:
            raise FillError("no file input on the page")
        inp = inputs.nth(1 if ("cover" in f.label.lower() and n > 1) else 0)
    inp.set_input_files(str(f.value), timeout=ACTION_TIMEOUT_MS)
    name = re.split(r"[\\/]", str(f.value))[-1]
    got = inp.evaluate("e => (e.files && e.files.length) ? e.files[0].name : ''", timeout=ACTION_TIMEOUT_MS)
    if got:
        return ""
    if name and name in (page.inner_text("body", timeout=ACTION_TIMEOUT_MS) or ""):      # some forms clear the input and show the file name instead
        return ""
    raise FillError("upload did not register")


def _wanted(f: Fill) -> List[str]:
    if f.kind == "bool":
        return ["Yes" if f.value else "No"]
    if f.kind == "multiselect" and f.options:
        return list(f.options)
    return [f.option or str(f.value)]


def _check_verified(el, what: str) -> None:
    el.check(timeout=ACTION_TIMEOUT_MS)
    if not el.is_checked(timeout=ACTION_TIMEOUT_MS):
        raise FillError(f"'{what[:40]}' did not stay selected")


def _fill_by_value(page, f: Fill) -> str:
    """Lever cards: <input type=radio|checkbox name=NAME value=OPTION> (the value is the visible option text)."""
    typ = "radio" if f.widget == "radio" else "checkbox"
    for w in _wanted(f):
        loc = page.locator(f'input[type="{typ}"]' + _attr_sel("name", f.name) + _attr_sel("value", w))
        if loc.count() != 1:
            raise FillError(f"choice '{w[:40]}' not found")
        _check_verified(loc.first, w)
    return ""


def _label_core(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s*\*\s*$", "", label)).strip()[:80]


def _fill_group(page, f: Fill) -> str:
    """Recruitee: a <fieldset> whose <legend> is the question; options are radios/checkboxes named by their <label>."""
    grp = page.get_by_role("group", name=_label_core(f.label))
    n = grp.count()
    if n == 0:
        raise FillError("question not found on page")
    if n > 1:
        raise FillError("question label is not unique on the page")
    role = "checkbox" if f.kind == "multiselect" else "radio"
    for w in _wanted(f):
        opt = grp.first.get_by_role(role, name=w, exact=True)
        if opt.count() != 1:
            raise FillError(f"choice '{w[:40]}' not found")
        _check_verified(opt.first, w)
    return ""


def _fill_lever_location(page, f: Fill) -> str:
    """Lever's location box (public /js/retrieveLocations.js): typing (keydown) searches, a `.dropdown-location` must be
    clicked (mousedown sets #selected-location), and leaving the box without choosing clears it. Each spelling of the city
    (location.spellings) is typed in turn until one brings a suggestion that is the place (_place_suggestion)."""
    ctrl = find_control(page, f)
    want = str(f.value)
    opts = page.locator(".dropdown-location")
    for query in location.spellings(want):
        ctrl.click(timeout=ACTION_TIMEOUT_MS)
        ctrl.fill("", timeout=ACTION_TIMEOUT_MS)
        page.keyboard.type(query[:40])
        texts: List[str] = []
        for _ in range(12):                                  # 500 ms debounce + a network round trip
            page.wait_for_timeout(400)
            texts = [opts.nth(i).inner_text(timeout=ACTION_TIMEOUT_MS).strip() for i in range(min(opts.count(), 50))]
            if texts:
                break
        choice = _place_suggestion(want, texts) if texts else None
        if choice is None:
            continue
        opts.nth(texts.index(choice)).click(timeout=ACTION_TIMEOUT_MS)
        page.wait_for_timeout(200)
        sel = page.locator(_attr_sel("id", "selected-location"))
        if not _shows_place(want, ctrl.input_value(timeout=ACTION_TIMEOUT_MS)) or (sel.count() and not sel.first.input_value(timeout=ACTION_TIMEOUT_MS)):
            raise FillError("location suggestion was not accepted")
        return ""
    raise FillError(f"option not found: {want[:50]}")


def _type_keys(page, ctrl, text: str) -> None:
    """Type key by key (type-ahead widgets search on key events, not on a pasted value)."""
    typed = getattr(ctrl, "press_sequentially", None)
    if typed is not None:
        typed(text, delay=40, timeout=ACTION_TIMEOUT_MS)
    else:
        page.keyboard.type(text)


def _suggestions(page, lever: bool):
    loc = page.locator(".dropdown-location") if lever else page.get_by_role("option")
    return loc, [loc.nth(i).inner_text(timeout=ACTION_TIMEOUT_MS).strip() for i in range(min(loc.count(), 60))]


def _fill_place(page, ctrl, f: Fill, lever: bool = False) -> str:
    """A location type-ahead (apply/location.py): type each query, wait for the suggestions to settle (up to PLACE_WAIT_MS),
    click only the one suggestion that is the user's place (or the one remembered for this site and query), and check the box
    shows it. Several places left after every query -> FillError naming why; never the first suggestion, never Enter."""
    t = f.context
    remembered = t.get("remembered") or {}
    why = location.NO_MATCH
    for query in location.queries(t):
        ctrl.click(timeout=ACTION_TIMEOUT_MS)
        ctrl.fill("", timeout=ACTION_TIMEOUT_MS)
        _type_keys(page, ctrl, query[:60])
        texts: List[str] = []
        last: Optional[List[str]] = None
        loc = None
        for _ in range(max(1, PLACE_WAIT_MS // PLACE_POLL_MS)):
            page.wait_for_timeout(PLACE_POLL_MS)
            loc, texts = _suggestions(page, lever)
            if texts and texts == last:
                break
            last = texts
        if not texts:
            continue
        choice, why = location.pick(texts, t, remembered.get(query, ""))
        if choice is None:
            if not lever:
                page.keyboard.press("Escape")
            continue
        loc.nth(texts.index(choice)).click(timeout=ACTION_TIMEOUT_MS)
        page.wait_for_timeout(200)
        got = ctrl.input_value(timeout=ACTION_TIMEOUT_MS) or ("" if lever else str(ctrl.evaluate(_COMBO_TEXT_JS, timeout=ACTION_TIMEOUT_MS) or ""))
        if _norm(t["city"]) not in _norm(got) and _norm(choice.split(",")[0]) not in _norm(got):
            raise FillError("location suggestion was not accepted")
        if lever:
            sel = page.locator(_attr_sel("id", "selected-location"))
            if sel.count() and not sel.first.input_value(timeout=ACTION_TIMEOUT_MS):
                raise FillError("location suggestion was not accepted")
        if len(texts) > 1 and remembered.get(query) != choice:
            t.setdefault("chosen", {})[query] = choice
        return ""
    raise FillError(why)


def fill_one(page, f: Fill) -> str:
    """Fill one planned field and verify it. Returns "" or a short note ("unverified"); raises FillError on failure."""
    kind = f.kind
    if kind == "text" and (f.context or {}).get("city") and f.widget in ("", "lever-location"):
        ctrl = find_control(page, f)
        if f.widget == "lever-location" or _is_combo(_info(ctrl)):
            return _fill_place(page, ctrl, f, lever=f.widget == "lever-location")
    if kind == "file":
        return _upload(page, f)
    if f.widget in ("radio", "checkboxes"):
        return _fill_by_value(page, f)
    if f.widget == "group":
        return _fill_group(page, f)
    if f.widget == "lever-location":
        return _fill_lever_location(page, f)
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
            got = ctrl.input_value(timeout=ACTION_TIMEOUT_MS) or str(ctrl.evaluate(_COMBO_TEXT_JS, timeout=ACTION_TIMEOUT_MS) or "")
            if not got or not _shows_place(want, got):
                raise FillError("location suggestion was not accepted")
            return ""
        ctrl.fill(want, timeout=ACTION_TIMEOUT_MS)
        got = ctrl.input_value(timeout=ACTION_TIMEOUT_MS)
        if not _same_text(got, want):
            raise FillError("value did not stick")
        return ""
    if kind == "checkbox":
        ctrl.check(timeout=ACTION_TIMEOUT_MS) if f.value else ctrl.uncheck(timeout=ACTION_TIMEOUT_MS)
        if bool(ctrl.is_checked(timeout=ACTION_TIMEOUT_MS)) != bool(f.value):
            raise FillError("checkbox state did not stick")
        return ""
    if kind in ("select", "multiselect"):
        wanted = list(f.options) if kind == "multiselect" and f.options else [f.option or str(f.value)]
        if info.get("tag") == "select":
            ctrl.select_option(label=wanted[0], timeout=ACTION_TIMEOUT_MS) if kind == "select" else ctrl.select_option(label=wanted, timeout=ACTION_TIMEOUT_MS)
            got = ctrl.evaluate("e => Array.from(e.selectedOptions).map(o => o.label).join('|')", timeout=ACTION_TIMEOUT_MS)
            if not all(_shows(got, w) for w in wanted):
                raise FillError("selection did not stick")
            return ""
        if combo:
            for w in wanted:
                pick_in_combobox(page, ctrl, w)
            page.wait_for_timeout(150)
            got = ctrl.evaluate(_COMBO_TEXT_JS, timeout=ACTION_TIMEOUT_MS)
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


def verify_submitted(page_text: str, url: str, source: str = "") -> bool:
    """Pure check: does this page (visible text + URL) look like the ATS' confirmation page? Per-ATS URL patterns plus generic
    "thank you for applying / application received / submitted" wording. Never True for an ordinary posting or form page."""
    text, url = page_text or "", url or ""
    rx = CONFIRM_URL_RE.get(source)
    if rx is not None and rx.search(url):
        return True
    return bool(SUCCESS_RE.search(text)) or bool(GENERIC_CONFIRM_URL_RE.search(urlsplit_path(url)))


def urlsplit_path(url: str) -> str:
    """Path + query of a URL (so a host name such as thank-you.example never counts as a confirmation)."""
    m = re.match(r"^[a-z][a-z0-9+.-]*://[^/?#]*", url or "", re.I)
    return (url or "")[m.end():] if m else (url or "")


def _succeeded(page, text: str, start_url: str, source: str = "", start_text_hit: bool = False) -> bool:
    url = getattr(page, "url", "") or ""
    if url == start_url and (start_text_hit or not SUCCESS_RE.search(text)):
        return False                     # same page: only new confirmation wording counts
    # wording that was already on the page before submitting proves nothing: then only the URL counts
    return verify_submitted("" if start_text_hit else text, url if url != start_url else "", source)


def wait_for_outcome(page, seconds: float, on_event: Callable[[str, str], None], start_url: str = "", source: str = "",
                     start_text_hit: bool = False, stop_on_gate: bool = False,
                     should_stop: Optional[Callable[[], bool]] = None, start_text: str = "") -> str:
    """Poll until the application is confirmed ("success"), the window is closed ("closed") or time runs out ("timeout").
    A CAPTCHA/security-code step alerts the human once and extends the wait to the full human window; with stop_on_gate
    (unattended runs) it returns "challenge" / "code" at once instead, and "errors" when the page shows a form error that was not
    there before (start_text) on two polls in a row with the address unchanged."""
    end, warned, errors = time.monotonic() + seconds, False, 0
    while time.monotonic() < end:
        _check_stop(should_stop)
        text = _body(page)
        if text is None:
            return "closed"
        if _succeeded(page, text, start_url, source, start_text_hit):
            return "success"
        g = _gate(page, text)
        if g and stop_on_gate:
            return g
        if stop_on_gate:
            same = (getattr(page, "url", "") or "") == start_url
            errors = errors + 1 if same and FORM_ERROR_RE.search(text) and not FORM_ERROR_RE.search(start_text) else 0
            if errors >= 2:
                return "errors"
        if g and not warned:
            warned = True
            end = max(end, time.monotonic() + HUMAN_WAIT_S)
            on_event("alert", "NEEDS YOU NOW: " + ("security code step" if g == "code" else "CAPTCHA challenge") +
                     ". Complete it in the browser window, then click Submit if the form is still showing.")
        time.sleep(POLL_S)
    return "timeout"


def _wait_gate_clear(page, on_event: Callable[[str, str], None], should_stop: Optional[Callable[[], bool]] = None) -> bool:
    """Before filling: if a challenge blocks the page, alert and wait for the human. False = still blocked / window closed."""
    end, warned = time.monotonic() + HUMAN_WAIT_S, False
    while True:
        _check_stop(should_stop)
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


# ------------------------------------------------------------------------------------------------------- page understanding
def classify_page(text: str, files: int = 0, required: int = 0, password: int = 0, identity: int = 0) -> str:
    """What a page is, from its visible text and a few counts: "captcha" | "login" | "form" | "closed" | "none".
    A form is a page with a file input, two or more required fields, or a name / email / resume field; a password field
    without a file input, or "sign in to apply" wording, is an account wall."""
    if CHALLENGE_RE.search(text or ""):
        return "captcha"
    if not files and (password or LOGIN_RE.search(text or "")):
        return "login"
    if files or required >= 2 or identity:
        return "form"
    if CLOSED_RE.search(text or ""):
        return "closed"
    return "none"


def _count(page, selector: str) -> int:
    try:
        return int(page.locator(selector).count())
    except Exception:
        return 0


def _sense(page, text: str) -> str:
    try:
        identity = int(page.get_by_label(re.compile(r"\bname\b|e-?mail|resume|\bcv\b", re.I)).count())
    except Exception:
        identity = 0
    return classify_page(text, files=_count(page, 'input[type="file"]'), required=_count(page, _REQ_SEL),
                         password=_count(page, 'input[type="password"]'), identity=identity)


def _settle(page, quiet_ms: int = 400) -> None:
    """Wait until the page has stopped changing for quiet_ms (at most 4 s); a fixed wait when the page cannot tell."""
    try:
        page.evaluate(_QUIET_JS, quiet_ms)
    except Exception:
        page.wait_for_timeout(quiet_ms)


def _form_frame_url(page) -> str:
    """The address of an embedded frame holding the application form ("" when none): opened directly, so every field is
    reachable with the same page locators."""
    for fr in list(getattr(page, "frames", None) or [])[1:]:
        try:
            if fr.locator('input[type="file"], ' + _REQ_SEL).count():
                return str(fr.url or "")
        except Exception:
            continue
    return ""


# Shared hosting, where the whole host name is the site (names can sit several labels deep, as in a.s3.us-east-1.amazonaws.com).
HOSTING_SUFFIXES = frozenset((
    "github.io", "gitlab.io", "netlify.app", "vercel.app", "now.sh", "herokuapp.com", "pages.dev", "web.app",
    "firebaseapp.com", "azurewebsites.net", "azurestaticapps.net", "blogspot.com", "wixsite.com", "myshopify.com",
    "workers.dev", "onrender.com", "glitch.me", "fly.dev", "amazonaws.com", "cloudfront.net", "appspot.com", "notion.site",
    "webflow.io", "ghost.io", "carrd.co", "repl.co", "surge.sh", "railway.app", "myworkdayjobs.com", "sharepoint.com",
    "wordpress.com", "zohorecruit.com", "zohorecruit.in", "bamboohr.com", "breezy.hr", "personio.de", "personio.com",
    "teamtailor.com", "smartrecruiters.com", "jobvite.com", "icims.com", "taleo.net", "successfactors.com", "oraclecloud.com",
    "ultipro.com", "paylocity.com", "applytojob.com", "jazz.co"))
# Country second levels, under which every name belongs to a different owner.
SHARED_SUFFIXES = frozenset((
    "co.uk", "org.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk", "me.uk", "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.in", "firm.in", "org.in", "net.in", "gen.in", "ind.in", "ac.in", "edu.in", "gov.in", "res.in", "co.nz", "org.nz",
    "net.nz", "com.br", "net.br", "org.br", "com.mx", "co.jp", "ne.jp", "or.jp", "co.za", "com.sg", "com.cn", "co.kr", "com.tr",
    "com.ar", "com.hk", "com.tw", "co.il", "com.my", "com.ph", "co.id", "com.pk", "com.ng", "co.ke"))


def _registrable(host: str) -> str:
    if ":" in host or host.replace(".", "").isdigit():
        return host
    if any(host == s or host.endswith("." + s) for s in HOSTING_SUFFIXES):
        return host
    parts = host.split(".")
    n = 3 if len(parts) >= 3 and (".".join(parts[-2:]) in SHARED_SUFFIXES or (
        len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "edu"))) else 2
    return ".".join(parts[-n:])


def _origin(url: str) -> Tuple[str, str, Optional[int]]:
    try:
        u = urlsplit(str(url or ""))
        return u.scheme.lower(), _hostname(url), u.port
    except ValueError:
        return "", "", None


def _may_follow(here: str, there: str) -> bool:
    """May an Apply link on `here` be followed to `there`: the same page origin, or over https on the default port the same
    registrable domain (a name under a shared host such as github.io or co.uk is its own site) or a vendor whose forms jobwatch
    fills; never a site that is never automated (LinkedIn, Indeed, Naukri, ...). An address holding a backslash or a control
    character is refused before parsing, since parsers disagree on where its host ends."""
    from .. import sites
    from ..ext import queue as ext_queue
    if any(c == "\\" or ord(c) < 32 or ord(c) == 127 for c in str(here or "") + str(there or "")):
        return False
    h, t = _hostname(here), _hostname(there)
    if not t or ext_queue.off_limits_url(there):
        return False
    if _origin(here) == _origin(there):
        return True
    scheme, _host, port = _origin(there)
    if scheme != "https" or port not in (None, 443):
        return False
    if h and _registrable(h) == _registrable(t):
        return True
    return any(t == d or t.endswith("." + d) for ds in sites.EXTENSION_HOSTS.values() for d in ds)


def _open_application(page, ctx):
    """From a posting page: the embedded form's frame, else the one Apply button or link (never "apply with" another site).
    Returns the page now showing it (a new tab when the click opened one), None when there is nothing to follow, or the address
    it leads to when that is another site (_may_follow): then nothing is followed and the person opens it."""
    here = str(getattr(page, "url", "") or "")
    framed = _form_frame_url(page)
    if framed:
        if not _may_follow(here, framed):
            return framed
        page.goto(framed, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(SETTLE_MS)
        return page
    before = len(getattr(ctx, "pages", []) or [])
    for role in ("link", "button"):
        loc = page.get_by_role(role, name=APPLY_BUTTON_RE)
        if loc.count():
            href = loc.first.get_attribute("href", timeout=ACTION_TIMEOUT_MS) if role == "link" else None
            if href and not href.startswith("#"):
                href = urljoin(here, href)
                if not _may_follow(here, href):
                    return href
            loc.first.click(timeout=ACTION_TIMEOUT_MS)
            page.wait_for_timeout(SETTLE_MS)
            pages = list(getattr(ctx, "pages", []) or [])
            target = pages[-1] if len(pages) > before else page
            _settle(target)
            there = str(getattr(target, "url", "") or "")
            if not _may_follow(here, there):
                if target is not page:
                    try:
                        target.close()
                    except Exception:
                        pass
                return there or "a page that did not load"
            return target
    return None


# --------------------------------------------------------------------------------------------------------------- browser
def _load_playwright():
    """The sync_playwright factory, or None when the package is missing (kept separate so tests can swap it)."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return None
    return sync_playwright


def launch_browser(pw, headless: bool, profile_dir: Optional[str] = None):
    """Persistent profile in the jobwatch home (logins/cookies survive), or `profile_dir` (a throwaway directory for unattended
    runs: the shared profile can only be open in one browser at a time). Order: Chrome, then the bundled Chromium. Never Edge."""
    last: Optional[BaseException] = None
    user_dir = str(profile_dir) if profile_dir else str(paths.browser_profile_dir())
    for channel in ("chrome", None):
        kw: Dict[str, Any] = {"headless": headless, "viewport": None, "args": ["--start-maximized"]}
        if channel:
            kw["channel"] = channel
        try:
            return pw.chromium.launch_persistent_context(user_dir, **kw)
        except Exception as e:
            last = e
    raise RuntimeError(f"could not start Chrome/Chromium ({str(last)[:160]}). Close any other jobwatch browser window, install "
                       f"Chrome, or run: python -m playwright install chromium")


def _still_on_form(page) -> bool:
    """After a Submit click: is the application form (its Submit button) still showing?"""
    try:
        btn = _submit_button(page)
        return btn is not None and bool(btn.is_visible())
    except Exception:
        return False


def _listen(page, fn, on: bool) -> None:
    """Add (on) or remove the page's request watcher; a page without events only loses the "may have been sent" signal."""
    try:
        page.on("request", fn) if on else page.remove_listener("request", fn)
    except Exception:
        pass


# Background traffic a page sends on its own (analytics, error reports, CAPTCHA reloads, logging); never a form submission.
_TELEMETRY_RE = re.compile(r"(?<![a-z])(analytics|collect|beacon|sentry|segment|hotjar|recaptcha|gtag|stats|track|logging)", re.I)


def _form_post(request, page_url: str) -> bool:
    """Could this request be the form going out: POST / PUT / PATCH as a document, xhr or fetch, to the page's own site or a
    vendor whose forms jobwatch fills, and not to a telemetry address. Beacons, pings and other resource types never count."""
    from .. import sites
    url = str(getattr(request, "url", "") or "")
    if str(getattr(request, "method", "") or "").upper() not in ("POST", "PUT", "PATCH") \
            or str(getattr(request, "resource_type", "") or "") not in ("document", "xhr", "fetch") or _TELEMETRY_RE.search(url):
        return False
    h, t = _hostname(page_url), _hostname(url)
    return bool(t) and ((bool(h) and _registrable(h) == _registrable(t))
                        or any(t == d or t.endswith("." + d) for ds in sites.EXTENSION_HOSTS.values() for d in ds))


def _submit_button(page):
    btn = page.get_by_role("button", name=SUBMIT_RE)
    if btn.count():
        return btn.last
    btn = page.locator('button[type="submit"]')
    return btn.last if btn.count() else None


def _fill_all(page, fills: List[Fill], on_event, strict: bool = False, results: Optional[Dict[str, str]] = None) -> List[str]:
    """strict (the run may submit by itself): a value that could not be read back counts as a failed field. results (when given)
    receives each field's outcome by name: "ok", "unverified" or "failed"."""
    failed: List[str] = []
    results = results if results is not None else {}
    fills = sorted(fills, key=lambda x: 0 if x.kind == "file" else 1)   # the resume first: the site may re-fill fields from it
    for f in fills:
        err = note = ""
        for attempt in (1, 2):
            try:
                note = fill_one(page, f)
                if note:
                    on_event("info", f"filled '{f.label[:50]}' ({note})")
                if f.how.startswith("profile: your "):
                    on_event("info", f"answered '{f.label[:50]}' from {f.how[len('profile: '):]}")
                if f.kind == "file":
                    page.wait_for_timeout(UPLOAD_SETTLE_MS)
                    _settle(page)
                err = ""
                break
            except Exception as e:
                err = (str(e).splitlines() or [type(e).__name__])[0][:60] or type(e).__name__
                page.wait_for_timeout(400)
        results[f.name] = "failed" if err else ("unverified" if note == "unverified" else "ok")
        if err:
            failed.append(f"{f.label[:45]} ({err})")
        elif strict and note == "unverified":
            failed.append(f"{f.label[:45]} (could not confirm the value)")
    # A later field can reset an earlier one (location re-render); re-read every plain text field once more.
    _settle(page, 800)
    for f in fills:
        if f.kind in ("text", "textarea") and f.widget in ("", "lever-location") and not any(f.label[:45] in x for x in failed):
            try:
                ctrl = find_control(page, f)
                got = ctrl.input_value(timeout=ACTION_TIMEOUT_MS)
                if f.widget == "lever-location":
                    reset = _norm(str(f.value).split(",")[0]) not in _norm(got)
                else:
                    reset = not _is_combo(_info(ctrl)) and not _same_text(got, str(f.value))
                if reset:
                    failed.append(f"{f.label[:45]} (value was reset)")
                    results[f.name] = "failed"
            except Exception:
                pass
    try:
        if page.locator('[aria-invalid="true"]').count():
            failed.append("page still flags invalid fields")
    except Exception:
        pass
    return failed


# ------------------------------------------------------------------------------------- required controls the plan missed
REQUIRED_SCAN_SOURCES = ("lever", "workable", "recruitee")    # DOMs whose `required` attributes were checked on real pages
_REQ_SEL = "input[required], select[required], textarea[required]"
_ARIA_REQ_SEL = ('input[aria-required="true"], select[aria-required="true"], textarea[aria-required="true"], '
                 '[role="radiogroup"][aria-required="true"], [role="combobox"][aria-required="true"], '
                 '[role="textbox"][aria-required="true"], [role="checkbox"][aria-required="true"]')
_UNCHOSEN_RE = re.compile(r"^\s*(select|choose|pick|please select|please choose)\b", re.I)
_PLACEHOLDER_RE = re.compile(r"^\s*(search|type to search|start typing( to search)?|type here|begin typing)\s*(\.\.\.|\u2026)?\s*$", re.I)
# The chosen value of an ARIA combobox element: its chips or single-value text, else its own inputs' values, else its text, never
# its popup's options or a placeholder element.
_ARIA_COMBO_VALUE_JS = (
    "e => { const skip = (n) => { for (let x = n; x && x !== e; x = x.parentElement) "
    "if (x.matches('[role=\"listbox\"],[role=\"option\"],[class*=\"placeholder\"]')) return true; return false; }; "
    "const vals = Array.from(e.querySelectorAll('[class*=\"singleValue\"],[class*=\"single-value\"],[class*=\"multiValue\"],"
    "[class*=\"multi-value\"],[class*=\"chip\"],[class*=\"token\"]')).filter(n => !skip(n)).map(n => n.innerText.trim())"
    ".filter(Boolean); if (vals.length) return vals.join('|'); "
    "const ins = Array.from(e.querySelectorAll('input, textarea')).filter(n => !skip(n) && "
    "!['checkbox', 'radio', 'button', 'submit'].includes(n.type)).map(n => (n.value || '').trim()).filter(Boolean); "
    "if (ins.length) return ins.join('|'); let t = ''; const walk = (n) => { if (n.nodeType === 3) { t += n.textContent + ' '; "
    "return; } if (n.nodeType !== 1 || (n !== e && skip(n))) return; for (const c of n.childNodes) walk(c); }; walk(e); "
    "return t.replace(/\\s+/g, ' ').trim(); }")
# A nameless radio's group: its closest fieldset or radiogroup (key: its place among them) and whether a nameless radio there is on.
_RADIO_BOX_JS = ("e => { const box = e.closest('fieldset, [role=\"radiogroup\"]'); if (!box) return null; "
                 "const all = Array.from(document.querySelectorAll('fieldset, [role=\"radiogroup\"]')); "
                 "return {key: all.indexOf(box), checked: Array.from(box.querySelectorAll("
                 "'input[type=\"radio\"]:not([name]), input[type=\"radio\"][name=\"\"]')).some(r => r.checked)}; }")


def _attr(el, name: str) -> str:
    return el.get_attribute(name, timeout=ACTION_TIMEOUT_MS) or ""


def _control_label(page, el) -> str:
    for attr in ("aria-labelledby", "id"):
        v = _attr(el, attr)
        if not v:
            continue
        sel = _attr_sel("id", v.split()[0]) if attr == "aria-labelledby" else "label" + _attr_sel("for", v)
        loc = page.locator(sel)
        if loc.count():
            t = re.sub(r"\s+", " ", loc.first.inner_text(timeout=ACTION_TIMEOUT_MS)).strip()
            if t:
                return t
    placeholder = _attr(el, "placeholder")
    if placeholder and not labels.example_placeholder(placeholder):
        return placeholder
    name = _attr(el, "name")
    return _attr(el, "aria-label") or labels.from_name(name, set()) or name or "unnamed field"


def _emit(on_record, kind: str, data: Any) -> bool:
    """Hand the application log one record; False when it could not be stored."""
    if on_record is not None:
        try:
            on_record(kind, data)
        except Exception:
            return False
    return True


def _confirmed(page, on_record) -> None:
    """Hand the application log the confirmation wording and address the page shows now."""
    if on_record is None:
        return
    text = _body(page) or ""
    m = SUCCESS_RE.search(text)
    _emit(on_record, "confirmation", {"text": text[max(0, m.start() - 40):] if m else "", "url": getattr(page, "url", "") or ""})


def _planned(el, fills: List[Fill]) -> bool:
    names = {f.name for f in fills if f.name}
    return bool({_attr(el, "name") or "\0", _attr(el, "id") or "\0"} & names)


def _fill_required_checkboxes(page, fills: List[Fill], answers: Dict[str, Any], on_event) -> List[str]:
    """Required checkboxes the form JSON did not list (Recruitee legal agreements): resolved with the same rules as everything
    else (consent boxes only when answers["consent"] is on; marketing never). Returns failure notes."""
    failed: List[str] = []
    loc = page.locator('input[type="checkbox"][required]')
    for i in range(min(loc.count(), 20)):
        el = loc.nth(i)
        if _planned(el, fills) or el.is_checked(timeout=ACTION_TIMEOUT_MS):
            continue
        label = _control_label(page, el)
        f = resolve(Question(label=label[:500], required=True, kind="checkbox", name=_attr(el, "name")), answers)
        if f is None or f.skip or f.value is not True:
            failed.append(f"{label[:45]} (required box not answered)")
            continue
        try:
            _check_verified(el, label)
            on_event("info", f"ticked '{label[:50]}' ({f.how})")
        except Exception as e:
            failed.append(f"{label[:45]} ({(str(e).splitlines() or ['failed'])[0][:60]})")
    return failed


def _empty_required(page, fills: List[Fill], before_submit: bool = False) -> List[str]:
    """Required controls on the page that are still empty and that no planned fill covers (we never submit past them).
    before_submit: the last look before Submit. Every control marked `required` (input, select, textarea) and every control
    marked aria-required="true" (a native input, select or textarea, or an element with role radiogroup, combobox, textbox or
    checkbox) that is visible and enabled now, planned or not. Hidden, disabled and aria-disabled controls are not checked."""
    out: List[str] = []
    groups: set = set()
    sels = [(_REQ_SEL, False)] + ([(_ARIA_REQ_SEL, True)] if before_submit else [])
    for sel, aria in sels:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 200)):
            el = loc.nth(i)
            typ = _attr(el, "type").lower()
            group = _attr(el, "name") if typ == "radio" else ""
            box = _radio_box(el) if typ == "radio" and not group else None
            if box is not None:
                group = "\n%s" % box.get("key")
            if typ == "hidden" or (group and group in groups) or _planned(el, fills):
                continue
            if aria and el.get_attribute("required", timeout=ACTION_TIMEOUT_MS) is not None:
                continue
            if before_submit:
                try:
                    if not (el.is_visible(timeout=ACTION_TIMEOUT_MS) and el.is_enabled(timeout=ACTION_TIMEOUT_MS)) \
                            or _attr(el, "aria-disabled") == "true":
                        continue
                except Exception:
                    pass
            try:
                filled = bool(box.get("checked")) if box is not None else _required_filled(page, el, typ, group)
            except Exception:
                filled = False
            if group:
                groups.add(group)
            if not filled:
                msg = f"{_control_label(page, el)[:45]} (required, " + ("still empty before Submit)" if before_submit else
                                                                         "not in the plan)")
                if msg not in out:
                    out.append(msg)
    return out


def _radio_box(el) -> Optional[Dict[str, Any]]:
    try:
        box = el.evaluate(_RADIO_BOX_JS, timeout=ACTION_TIMEOUT_MS)
    except Exception:
        return None
    return box if isinstance(box, dict) else None


def _required_filled(page, el, typ: str, group: str) -> bool:
    """Is this required control answered: a radio by its named group, each checkbox by itself (HTML semantics), a combobox
    element by its chosen value (never a placeholder)."""
    t = ACTION_TIMEOUT_MS
    if typ in ("radio", "checkbox"):
        if not group:
            return bool(el.is_checked(timeout=t))
        grp = page.locator(f'input[type="{typ}"]' + _attr_sel("name", group))
        return any(grp.nth(j).is_checked(timeout=t) for j in range(min(grp.count(), 50)))
    if typ == "file":
        return bool(el.evaluate("e => (e.files && e.files.length) ? e.files[0].name : ''", timeout=t))
    info = _info(el)
    tag, role = info.get("tag", ""), info.get("role", "")
    if tag in ("input", "textarea", "select"):
        got = el.evaluate(_COMBO_TEXT_JS, timeout=t) if _is_combo(info) else el.input_value(timeout=t)
        return bool(str(got or "").strip())
    if role == "radiogroup":
        radios = el.locator('input[type="radio"]')
        return bool(el.locator('[aria-checked="true"]').count()) or any(
            radios.nth(j).is_checked(timeout=t) for j in range(min(radios.count(), 50)))
    if role == "checkbox":
        return _attr(el, "aria-checked") == "true"
    if role == "combobox":
        text = re.sub(r"\s+", " ", str(el.evaluate(_ARIA_COMBO_VALUE_JS, timeout=t) or "")).strip()
        return bool(text) and not (_UNCHOSEN_RE.match(text) or _PLACEHOLDER_RE.match(text))
    text = re.sub(r"\s+", " ", el.inner_text(timeout=t) or "").strip()
    return bool(text)


# ------------------------------------------------------------------------------------------------------------- preflight
# Hosts/sources whose apply flow cannot be automated politely: bot-protection walls, account walls, or no filler.
_ALERT_HOSTS = [
    (re.compile(r"(^|\.)smartrecruiters\.com$"), "SmartRecruiters' apply page sits behind DataDome bot protection"),
    (re.compile(r"(^|\.)(myworkdayjobs|myworkdaysite|workday)\.com$"), "Workday requires creating an account to apply"),
    (re.compile(r"(^|\.)icims\.com$"), "iCIMS requires an account / login to apply"),
    (re.compile(r"(^|\.)(taleo\.net|oraclecloud\.com)$"), "Taleo / Oracle requires an account to apply"),
    (re.compile(r"(^|\.)(successfactors\.(com|eu)|sapsf\.(com|eu))$"), "SuccessFactors requires an account to apply"),
    (re.compile(r"(^|\.)keka\.com$"), "Keka's apply flow is not automated"),
    (re.compile(r"(^|\.)darwinbox\.(in|com)$"), "Darwinbox's apply flow is not automated"),
    (re.compile(r"(^|\.)(applytojob\.com|jazzhr\.com|freshteam\.com)$"), "the form shows a visible reCAPTCHA checkbox"),
    (re.compile(r"(^|\.)(linkedin|indeed|naukri|glassdoor|instahyre|wellfound|cutshort)\.(com|co\.in|in)$"),
     "this site is never automated (login wall / terms)"),
]
_ALERT_SOURCES = {"smartrecruiters": "SmartRecruiters' apply page sits behind DataDome bot protection",
                  "workday": "Workday requires creating an account to apply", "icims": "iCIMS requires an account to apply",
                  "taleo": "Taleo requires an account to apply", "successfactors": "SuccessFactors requires an account to apply",
                  "keka": "Keka's apply flow is not automated", "darwinbox": "Darwinbox's apply flow is not automated"}
# Sources whose form can be filled but whose page DOM was not verified: fill and let the human check and submit.
ASSIST_ONLY_SOURCES = {"workable": "Workable's page layout is not verified yet: jobwatch fills what it can, you check and submit"}


def _deep_link(r: Dict[str, str]) -> str:
    return r["apply_url"] or r["url"]


def _hostname(url: str) -> str:
    """The real host of a URL: user:password@ is not part of it. "" when the URL has none or cannot be parsed."""
    try:
        return (urlsplit(str(url or "")).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def preflight(job: Any, plan_or_none: Optional[Plan] = None) -> Tuple[str, str]:
    """Before any browser opens: "auto" (may finish unattended) | "assist" (a human is needed regardless) | "alert" (we cannot fill
    this site: send the user the link). Pure apart from reading `job`/`plan`; never touches the network."""
    r = job_ref(job)
    src, link = r["source"], _deep_link(r)
    where = f": {link}" if link else ""
    for host in (r["apply_url"], r["url"]):
        h = re.sub(r"^www\.", "", _hostname(host))
        for rx, why in _ALERT_HOSTS:
            if h and rx.search(h):
                return "alert", f"apply yourself ({why}){where}"
    if src in _ALERT_SOURCES:
        return "alert", f"apply yourself ({_ALERT_SOURCES[src]}){where}"
    if src not in APPLY_SOURCES:
        return "alert", f"auto-apply supports {', '.join(APPLY_SOURCES)}; open the posting yourself{where}"
    if plan_or_none is None:
        return ("assist", ASSIST_ONLY_SOURCES[src]) if src in ASSIST_ONLY_SOURCES else ("auto", "")
    plan = plan_or_none
    box = (f"the form has a visible CAPTCHA checkbox ({plan.captcha.split('-')[0]}): you tick it and click Submit"
           if (plan.captcha or "").endswith("-checkbox") else "")
    if plan.missing:
        cats = plan.categories() if hasattr(plan, "categories") else {}
        parts = [f"{c}: " + "; ".join(x[:50] for x in labels) for c, labels in cats.items()] or \
            ["; ".join(q.label[:50] for q in plan.missing)]
        asked = f"{len(plan.missing)} required question(s) need you ({' | '.join(parts)})"
        return "assist", f"{box}; {asked}" if box else asked
    if box:
        return "assist", box
    if src in ASSIST_ONLY_SOURCES:
        return "assist", ASSIST_ONLY_SOURCES[src]
    return "auto", ""


def run_apply(job: Any, answers: Dict[str, Any], *, auto_submit: bool = False,
              on_event: Callable[[str, str], None] = lambda level, msg: None, headless: bool = False,
              unattended: bool = False, strict_captcha: bool = False,
              should_stop: Optional[Callable[[], bool]] = None,
              on_record: Optional[Callable[[str, Any], None]] = None,
              pre_submit: Optional[Callable[[str], Optional[Tuple[str, str]]]] = None) -> Tuple[str, str]:
    """Plan the application, fill it in the user's browser, and (only when everything is answered) optionally submit.
    unattended: nobody is watching (Auto mode's background workers): never wait for a human, throwaway browser profile.
    strict_captcha: never submit a form that embeds any CAPTCHA, even an invisible one. should_stop: checked between steps and in
    every wait; once True the browser is closed and ("ERROR", STOPPED_NOTE) returned (UNCONFIRMED after our Submit click).
    on_record(kind, data): the application log's feed, kind "opened" (the address), "answers" (record.answer_row lines, one per
    planned field and unanswered question) or "confirmation" ({text, url} of the confirmation page).
    pre_submit(page text): asked once more right before the Submit click; a (status, note) answer is returned instead of clicking.
    Returns (APP_STATUS, note). Never raises."""
    verdict, why = preflight(job)
    if verdict == "alert":
        on_event("info", why)
        return "SKIPPED", why
    try:
        plan = build_plan(job, answers)
    except Exception as e:
        on_event("error", f"could not read the application form: {e}")
        return "ERROR", f"could not read the application form: {type(e).__name__}: {e}"
    if plan.missing:
        labels = "; ".join(q.label[:50] for q in plan.missing)
        cats = ", ".join(sorted({plan.why.get(q.label, "unknown question") for q in plan.missing}))
        on_event("alert", f"{len(plan.missing)} required question(s) need your answer: {labels}")
        return "NEEDS_HUMAN", f"missing: {labels} [{cats}]"
    verdict, why = preflight(job, plan)
    captcha = str(getattr(plan, "captcha", "") or "")
    if strict_captcha and captcha and verdict == "auto":
        verdict, why = "assist", f"the form embeds a CAPTCHA ({captcha}) and the strict CAPTCHA setting is on: you check and submit"
    if unattended and verdict == "assist":         # a person is needed anyway: do not open a browser nobody is watching
        cat = "captcha" if captcha.endswith("-checkbox") or "captcha" in why.lower() else "needs review"
        on_event("warn", f"left for you: {why}")
        return "NEEDS_HUMAN", f"missing: {why} [{cat}]"
    if verdict == "assist" and auto_submit:
        on_event("info", f"will fill but not submit: {why}")
    if should_stop is not None and should_stop():
        return "ERROR", STOPPED_NOTE
    sync_playwright = _load_playwright()
    if sync_playwright is None:
        on_event("warn", PLAYWRIGHT_HINT)
        return "NO_BROWSER", PLAYWRIGHT_HINT
    try:
        return _run_in_browser(job, plan, sync_playwright, auto_submit and verdict == "auto", on_event, headless,
                               answers=answers, assist_reason=why if verdict == "assist" else "", unattended=unattended,
                               should_stop=should_stop, on_record=on_record, pre_submit=pre_submit)
    except Exception as e:
        on_event("error", f"{type(e).__name__}: {e}")
        return "ERROR", f"{type(e).__name__}: {str(e)[:200]}"


CAPTCHA_PAGE_NOTE = "missing: a CAPTCHA / human verification page is showing (only a person may solve it) [captcha]"


def _run_in_browser(job, plan: Plan, sync_playwright, auto_submit: bool, on_event, headless: bool,
                    answers: Optional[Dict[str, Any]] = None, assist_reason: str = "",
                    unattended: bool = False, should_stop: Optional[Callable[[], bool]] = None,
                    on_record: Optional[Callable[[str, Any], None]] = None, pre_submit=None) -> Tuple[str, str]:
    """One browser session. unattended: a fresh throwaway profile directory (always removed) and no waiting for a human."""
    profile_dir = tempfile.mkdtemp(prefix="jobwatch-run-") if unattended else None
    try:
        return _browse(job, plan, sync_playwright, auto_submit, on_event, headless, answers, assist_reason, unattended,
                       profile_dir, should_stop, on_record, pre_submit)
    finally:
        if profile_dir:
            shutil.rmtree(profile_dir, ignore_errors=True)


def _browse(job, plan: Plan, sync_playwright, auto_submit: bool, on_event, headless: bool, answers, assist_reason: str,
            unattended: bool, profile_dir: Optional[str], should_stop: Optional[Callable[[], bool]] = None,
            on_record: Optional[Callable[[str, Any], None]] = None, pre_submit=None) -> Tuple[str, str]:
    shot = screenshot_path(job)
    url = apply_url(job)
    source = job_ref(job)["source"]
    why = f" ({assist_reason})" if assist_reason else ""
    no_wait = headless or unattended          # nobody can act in this window: never wait for a human
    with sync_playwright() as pw:
        try:
            ctx = launch_browser(pw, headless, profile_dir)
        except RuntimeError as e:
            on_event("warn", str(e))
            return "NO_BROWSER", str(e)
        try:
            _check_stop(should_stop)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            on_event("info", f"opening {url}")
            _emit(on_record, "opened", {"url": url})
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector("form, input", timeout=30000)
            except Exception:
                pass
            page.wait_for_timeout(SETTLE_MS)
            _check_stop(should_stop)
            start_url = getattr(page, "url", "") or url
            text = _body(page) or ""
            start_text_hit = bool(SUCCESS_RE.search(text))
            if ALREADY_RE.search(text):
                return "SKIPPED", "the form says you already applied"
            if _gate(page, text) == "challenge":
                if unattended:
                    on_event("warn", "a CAPTCHA / human-verification page is showing: left for you, nothing was filled")
                    return "NEEDS_HUMAN", CAPTCHA_PAGE_NOTE
                if headless:
                    return "NEEDS_HUMAN", "a CAPTCHA page is showing and the browser is headless; run again with a visible window"
                if not _wait_gate_clear(page, on_event, should_stop):
                    return "NEEDS_HUMAN", "a CAPTCHA / human-verification page was not completed"
                text = _body(page) or ""
            kind = _sense(page, text)
            if kind == "none":
                opened = _open_application(page, ctx)
                if isinstance(opened, str):
                    on_event("warn", f"the Apply button leads to another site ({opened}): left for you, nothing was filled")
                    return "NEEDS_HUMAN", (f"missing: the Apply button leads to {opened}, a site jobwatch does not follow; open it "
                                           "and apply there yourself [needs review]")
                if opened is not None:
                    page = opened
                    _check_stop(should_stop)
                    start_url = getattr(page, "url", "") or url
                    text = _body(page) or ""
                    start_text_hit = bool(SUCCESS_RE.search(text))
                    kind = _sense(page, text)
                    on_event("info", f"opened the application form at {start_url}")
            if kind == "captcha":
                return "NEEDS_HUMAN", CAPTCHA_PAGE_NOTE
            if kind == "closed":
                on_event("info", CLOSED_NOTE)
                return "SKIPPED", CLOSED_NOTE
            if kind == "login":
                on_event("warn", "the site shows a sign-in or account wall: left for you, nothing was filled")
                return "NEEDS_HUMAN", LOGIN_NOTE
            if not page.locator("form, input").count():
                page.screenshot(path=shot, full_page=True)
                return "ERROR", f"the application form did not load (posting closed or page changed); screenshot: {shot}"

            _check_stop(should_stop)
            host = _hostname(getattr(page, "url", "") or url)
            places_to_pick = [f for f in plan.fills if (f.context or {}).get("city")]
            for f in places_to_pick:
                f.context["remembered"] = {q: _answers.remembered_place(answers or {}, host, q) for q in location.queries(f.context)}
            results: Dict[str, str] = {}
            failed = _fill_all(page, plan.fills, on_event, strict=auto_submit, results=results)
            for f in places_to_pick:
                for q, option in (f.context.get("chosen") or {}).items():
                    try:
                        _answers.remember_place(host, q, option)
                    except Exception:
                        pass
            _check_stop(should_stop)
            if source in REQUIRED_SCAN_SOURCES:
                failed += _fill_required_checkboxes(page, plan.fills, answers or {}, on_event)
                failed += _empty_required(page, plan.fills)
                _check_stop(should_stop)
            page.screenshot(path=shot, full_page=True)
            on_event("info", f"filled {len(plan.fills) - len(failed)}/{len(plan.fills)} fields; screenshot: {shot}")
            _emit(on_record, "answers", record.fill_rows(plan.fills, results)
                  + [record.missing_row(q.label, plan.why.get(q.label, "")) for q in plan.missing])

            if failed:
                msg = "unfilled: " + "; ".join(failed)
                if unattended:
                    on_event("warn", f"{len(failed)} field(s) could not be filled: left for you, not submitted ({msg})")
                    return "NEEDS_HUMAN", f"missing: {'; '.join(failed)} [unfilled field]"
                on_event("alert", f"{len(failed)} field(s) need you. Fix them in the browser window and click Submit. ({msg})")
                if headless:
                    return "NEEDS_HUMAN", f"{msg}; screenshot: {shot}"
                outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url, source, start_text_hit,
                                           should_stop=should_stop)
                if outcome == "success":
                    _confirmed(page, on_record)
                return ("SUBMITTED", "finished by hand") if outcome == "success" else ("NEEDS_HUMAN", f"{msg}; screenshot: {shot}")

            if auto_submit and not plan.missing and not failed:
                if unattended and _gate(page, _body(page) or "") == "challenge":    # appeared while filling
                    on_event("warn", "a CAPTCHA challenge showed on the form: left for you, not submitted")
                    return "NEEDS_HUMAN", CAPTCHA_PAGE_NOTE
                btn = _submit_button(page)
                if btn is None:
                    return "NEEDS_HUMAN", f"no Submit button found; screenshot: {shot}"
                _check_stop(should_stop)
                held = pre_submit(_body(page) or "") if pre_submit is not None else None
                if held:
                    return held
                blank = _empty_required(page, [], before_submit=True)
                if blank:
                    on_event("warn", f"{len(blank)} required field(s) are empty right before Submit: left for you, not submitted")
                    return "NEEDS_HUMAN", f"missing: {'; '.join(blank)} [unfilled field]"
                on_event("info", "every required field is answered and filled; clicking Submit")
                sent: List[str] = []
                armed = [False]

                def watch(request) -> None:
                    if armed[0] and _form_post(request, url_before):
                        sent.append(str(request.method))
                url_before = getattr(page, "url", "") or ""
                _listen(page, watch, True)
                try:
                    before = _body(page) or ""
                    _check_stop(should_stop)
                    if not _emit(on_record, "submitting", {"url": getattr(page, "url", "") or ""}):
                        on_event("warn", "the application log could not be written before Submit: left for you, not submitted")
                        return "NEEDS_HUMAN", ("missing: the application log could not be written before Submit, so Submit was "
                                               "not clicked; check the form and submit it yourself [needs review]")
                    armed[0] = True
                    btn.click(timeout=ACTION_TIMEOUT_MS, no_wait_after=True)
                    armed[0] = False
                except Exception as e:
                    if not armed[0]:
                        raise
                    armed[0] = False            # any error once the click went out: judged like a timeout, never retried
                    try:
                        moved = (getattr(page, "url", "") or "") != url_before
                    except Exception:
                        moved = True
                    what = "timed out" if "timeout" in type(e).__name__.lower() else "failed (%s)" % type(e).__name__
                    if sent or moved or not _still_on_form(page):
                        on_event("warn", f"the Submit click {what} after the form may have been sent: check before applying again")
                        return "UNCONFIRMED", SUBMIT_MAYBE_SENT_NOTE
                    on_event("warn", f"the Submit click {what} and nothing was sent; the form is still showing: left for you, "
                                     "not submitted")
                    return "NEEDS_HUMAN", SUBMIT_NOT_CLICKED_NOTE
                finally:
                    _listen(page, watch, False)
                try:
                    outcome = wait_for_outcome(page, SUBMIT_WAIT_S, on_event, start_url, source, start_text_hit,
                                               stop_on_gate=unattended, should_stop=should_stop, start_text=before)
                except _Stopped:        # Submit was clicked: an ERROR here would be retried and could apply twice
                    on_event("warn", "stopped by the apply watchdog after clicking Submit, before a confirmation showed")
                    return "UNCONFIRMED", ("submitted, then stopped by the apply watchdog before a confirmation page showed; "
                                           "check your email")
                if outcome == "success":
                    _confirmed(page, on_record)
                    return "SUBMITTED", "auto-submitted"
                try:
                    page.screenshot(path=shot, full_page=True)
                except Exception:
                    pass
                if outcome == "challenge":           # unattended: stop, never retry, never touch the widget
                    on_event("warn", "a CAPTCHA challenge showed after Submit: left for you")
                    return "NEEDS_HUMAN", ("missing: a CAPTCHA challenge showed after Submit; open the posting and finish the "
                                           "application yourself [captcha]")
                if outcome == "errors":
                    m = FORM_ERROR_RE.search(_body(page) or "")
                    shown = m.group(0) if m else "a form error"
                    on_event("warn", f"the form shows an error after Submit ({shown}): left for you, not clicked again")
                    return "NEEDS_HUMAN", (f"submit not confirmed: the form shows an error after Submit ({shown}); check the "
                                           f"browser/screenshot: {shot}")
                if outcome == "code":
                    on_event("warn", "an emailed security code step showed after Submit: left for you")
                    return "NEEDS_HUMAN", ("missing: an emailed security code step showed after Submit; open the posting and "
                                           "finish the application yourself [code]")
                if outcome != "closed" and (_still_on_form(page) or _gate(page, _body(page) or "")):
                    return "NEEDS_HUMAN", f"submit not confirmed: the form (or a code / CAPTCHA step) is still showing; check the browser/screenshot: {shot}"
                on_event("alert", "Submitted, but no confirmation page was detected. Check your email and the screenshot.")
                return "UNCONFIRMED", f"submitted but no confirmation page was detected; screenshot: {shot}"

            if unattended:
                on_event("info", f"the form is filled but not submitted{why}")
            else:
                on_event("alert", f"READY: the form is filled. Review it in the browser window and click Submit.{why}")
            if no_wait:
                return "FILLED", f"filled, not submitted{why}; screenshot: {shot}"
            outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url, source, start_text_hit,
                                       should_stop=should_stop)
            if outcome == "success":
                _confirmed(page, on_record)
                return "SUBMITTED", "submitted by you"
            return "FILLED", f"filled, not submitted{why}; screenshot: {shot}"
        except _Stopped:
            on_event("warn", STOPPED_NOTE)
            return "ERROR", STOPPED_NOTE
        finally:
            try:
                ctx.close()
            except Exception:
                pass
