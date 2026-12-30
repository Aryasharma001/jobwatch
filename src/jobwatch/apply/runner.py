"""Browser filling with Playwright, in the user's own Chrome (persistent profile), for Greenhouse, Ashby, Lever, Workable,
Recruitee, Breezy, Teamtailor, Personio, Pinpoint, Keka, Freshteam, Jobvite and JazzHR applications.

Safety rules (enforced here, covered by tests):
* `preflight` runs before any browser opens: sites we cannot fill (DataDome, Workday, iCIMS, ... and every source we have no
  filler for) are "alert" (SKIPPED with the deep link); forms that need a human regardless are "assist" (never auto-submitted).
* Nothing is submitted while plan.missing is non-empty or any field failed to fill/verify, while (Lever/Workable/Recruitee) a
  required control on the page is still empty, while (every vendor, read right before the click) a required visible enabled
  control is empty, or when the "submitting" record could not be stored. The human is asked instead.
* The page must still be the vendor's (vendor_page_ok) after the first load, a CAPTCHA wait and an Apply button: a posting
  that moved to the company's own site is NEEDS_HUMAN (MOVED_NOTE) before any field is touched or any file chosen.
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
* Learned confirmations (apply/learned.py): an application the person completed in the window is recorded with the form's address,
  whether the form went away and any check that showed; a vendor's learned address shape is then also a confirmation (only with
  the form gone), and with the owner's trust setting a vendor of learned.PROMOTABLE leaves ASSIST_ONLY_SOURCES (preflight "auto").

on_event(level, message) levels: "info" (progress), "warn" (recoverable problem), "alert" (a human is needed right now: play a sound),
"error" (the run is aborting).
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
import weakref
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from .. import paths, record
from . import answers as _answers
from . import labels, learned, location
from .forms import APPLY_SOURCES, Question, apply_url, job_ref
from .resolver import Fill, Plan, build_plan, pick_option, resolve

HUMAN_WAIT_S = 15 * 60       # how long we wait for a human (CAPTCHA, security code, unfillable field, clicking Submit)
SUBMIT_WAIT_S = 90           # after our own Submit click, how long before we call the result "not confirmed"
SETTLE_MS = 2500             # let the single-page form hydrate after navigation
# What "the form has loaded" means: a form or control a person can see (a hidden checkbox in a closed dialog is not one).
FORM_SHOWN_SELECTOR = "form:visible, input:visible, textarea:visible, select:visible"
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
# A "code" that is no one-time code (postal, dialling, promotion and similar codes, a code of conduct): taken out of a page's text
# before the code words are read (also generic._BENIGN_CODE_RE).
BENIGN_CODE_RE = re.compile(r"\b(?:zip|postal|post|pin|area|country|dial(?:ling)?|calling|promo(?:tion(?:al)?)?|referral|coupon|"
                            r"discount|voucher|invite|invitation|access|source|tracking|reference|employee|tax|currency|"
                            r"language|dress)[\s-]*codes?\b|\bpincodes?\b|\bcodes? of conduct\b", re.I)
_CODE_KIND = (r"(?:(?:\d+[- ]?(?:digit|character)|six[- ]digit|one[- ]time|security|verification|confirmation|sms|otp|new)"
              r"\s+){0,3}")
# A code step's own words, read where a site shows a check (_check_text) once BENIGN_CODE_RE is out ("Enter the code", "Enter
# the 6-digit verification code", "the code we sent", "a code was sent to your email", "we emailed you a security code").
CODE_RE = re.compile(
    r"\benter\s+(?:the|your|a|this)\s+" + _CODE_KIND + r"code\b(?!\s+(?:review|reviews|freeze|base|quality))|"
    r"\bcode\s+(?:(?:we|that we|was|has been|that was|is being)\s+)?(?:just\s+)?(?:sent|e-?mailed|texted)\s+"
    r"(?:you\b|to\s+you\b|to\s+(?:your|the)\s+(?:e-?mail|phone|mobile|number|inbox|device|address)\b|"
    r"to\s+(?:\+?\d[\d\s().*-]{5,}\d|[\w.*+-]+@[\w.*-]+))|"
    r"\bcode\s+(?:we|that we)\s+(?:just\s+)?(?:sent|e-?mailed|texted)\b|"
    r"\bcode\s+(?:was|has been)\s+(?:just\s+)?(?:sent|e-?mailed|texted)(?=\s*(?:[.!,;:]|$))|"
    r"\b(?:sent|e-?mailed|texted)\s+(?:you\s+|to\s+you\s+)?(?:a|an|the|your)\s+" + _CODE_KIND + r"code\b"
    r"(?!\s+(?:review|reviews|freeze|base|quality|to\s+production))", re.I)
# The bare name of a code step ("Security code", "Verification code"): read only where a site shows a check (_check_text), never
# from a posting's description ("security code reviews", "OTP and verification code delivery").
CODE_NAME_RE = re.compile(r"\b(?:security|verification) code\b(?!\s+(?:review|scan|analy|audit|quality|deliver|generat|practice|"
                          r"standard|path|base|signing|smell))", re.I)
# A page at most this long that does not show the job's title is only a check: all of its text counts (_check_text). With the
# job's title known, any page that does not show it counts whole.
CHECK_PAGE_MAX = 1500
_CHECK_PART_MAX = 300
_CHECK_ALERT_MAX = 1000             # an alert, status or live region: a notice, read up to this long
CHALLENGE_RE = re.compile(r"verify you are human|select all images|complete the (?:re-?)?captcha|i.m not a robot|are you a robot|"
                          r"checking if the site connection is secure", re.I)
# Greenhouse's answer to a Submit its invisible reCAPTCHA scored low (its own job-board front end, 2026-12): the code step it
# renders inside #application-form (fieldset#email-verification, inputs #security-input-0..7) with this legend, or, with no
# address to send a code to, this rejection. Neither accepted anything: the application goes only with a second POST.
GH_STEP_RE = re.compile(
    r"a verification code was sent to .{0,200}?enter the 8-character code to confirm you.re a human",
    re.I | re.S)
GH_RECAPTCHA_RE = re.compile(r"please complete the re-?captcha and (?:re-?submit|submit\b.{0,30}\bagain)", re.I)
GH_CODE_NOTE = ("missing: Greenhouse emailed you a security code to confirm you're a human, so nothing was sent yet. Clear "
                "checks opens it again with every answer filled [code]")
GH_CAPTCHA_NOTE = ("missing: Greenhouse answered 'Please complete the reCAPTCHA and resubmit your application', so nothing was "
                   "sent. Clear checks opens it again with every answer filled [captcha]")
GH_HOLD_S = 15 * 60          # how long a Greenhouse code step stays open for the person (code_wait)
_GH_HOLD = threading.Lock()  # an unattended run holds its code-step window only while no other one does
ALREADY_RE = re.compile(r"you.ve already (applied|submitted)|already applied (to|for) this", re.I)
SUBMIT_RE = re.compile(r"^\s*submit", re.I)
SUBMIT_WORD_RE = re.compile(r"(send|submit|apply)( (now|application|my application))?", re.I)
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
_CAPTCHA_JS = ("() => { const re = /recaptcha.*bframe|hcaptcha|challenges\\.cloudflare|turnstile|recaptcha\\/(api2|enterprise)\\/anchor/i; "
               "for (const t of document.querySelectorAll('[name=\"cf-turnstile-response\"],[name=\"h-captcha-response\"],[name=\"g-recaptcha-response\"]')) "
               "{ if (t.value) return false; } "
               "for (const f of document.querySelectorAll('iframe')) { if (!re.test(f.src || '')) continue; if (f.closest('.grecaptcha-badge')) continue; "
               "const r = f.getBoundingClientRect(), s = getComputedStyle(f); "
               "if (r.width >= 150 && r.height >= 50 && s.visibility !== 'hidden' && s.display !== 'none') return true; } return false; }")
# Turnstile draws its frame in a closed shadow root, out of reach of _CAPTCHA_JS: the box around its unanswered answer field is
# what shows (a passive Turnstile's box is empty, so it is no challenge).
_TURNSTILE_JS = ("() => { for (const t of document.querySelectorAll('[name=\"cf-turnstile-response\"]')) { if (t.value) continue; "
                 "const box = t.parentElement; if (!box) continue; "
                 "const r = box.getBoundingClientRect(), s = getComputedStyle(box); "
                 "if (r.width >= 150 && r.height >= 50 && s.visibility !== 'hidden' && s.display !== 'none') return true; } "
                 "return false; }")


class FillError(Exception):
    pass


STOPPED_NOTE = "stopped: the apply watchdog gave up on this job (the page did not respond in time)"
BY_YOU_SENT_NOTE = ("the form was sent from the window but no confirmation page was seen before it closed or stopped: check "
                    "your email before applying again")


class _Stopped(Exception):
    pass


def _check_stop(should_stop: Optional[Callable[[], bool]]) -> None:
    if should_stop is not None and should_stop():
        raise _Stopped()


class _Moved(Exception):
    """The page left the vendor: nothing more may be typed, chosen or clicked. args[0] is the address it went to."""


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


def _typable(info: Dict[str, str]) -> Dict[str, str]:
    """Right before typing: a control that is (or turned into) a password or hidden field is never typed into."""
    if str(info.get("type") or "").lower() in ("password", "hidden"):
        raise FillError(f"it is a {str(info.get('type')).lower()} field now, so nothing was typed")
    return info


def _is_combo(info: Dict[str, str]) -> bool:
    return info.get("role") == "combobox" or bool(info.get("ac"))


_ENTRY_CONTROLS = ('[role="combobox"]:visible, textarea:visible, select:visible, '
                   'input:not([type="hidden"]):not([type="file"]):not([type="radio"]):not([type="checkbox"]):visible')


def find_control(page, f: Fill):
    """Locate a question's control: by DOM id, then name, then the one visible control inside the field's [data-field-path=<name>]
    entry, then its visible label. A name that only matches an aria-hidden value holder (Workable's custom select keeps its value
    in a hidden input next to the visible combobox) resolves to the combobox inside the field's [data-ui=<name>] wrapper."""
    if f.name:
        for attr in ("id", "name"):
            for value in dict.fromkeys((f.name, f.name.replace("[]", ""))):
                loc = page.locator(_attr_sel(attr, value))
                if loc.count():
                    if attr == "name" and loc.first.get_attribute("aria-hidden", timeout=ACTION_TIMEOUT_MS) == "true":
                        combo = page.locator(_attr_sel("data-ui", value)).locator('[role="combobox"]')
                        if combo.count() == 1:
                            return combo.first
                    return loc.first
        entry = page.locator(_attr_sel("data-field-path", f.name))      # Ashby: the Location combobox has no id or name
        if entry.count() == 1:
            ctrl = entry.locator(_ENTRY_CONTROLS)
            if ctrl.count() == 1:
                return ctrl.first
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
        for sel in (_attr_sel("id", f.name), '[role="radiogroup"]' + _attr_sel("data-ui", f.name)):
            box = page.locator(sel)
            if box.count():
                return box.first
    lab = page.get_by_text(f.label[:60], exact=False)
    if not lab.count():
        raise FillError("yes/no field not found on page")
    return lab.first.locator("xpath=ancestor::*[.//button][1]")


def _pick_bool_radio(box, value: bool) -> str:
    """Workable YES/NO: a role=radiogroup of div[role=radio] wrappers around aria-hidden radios valued true / false. The
    wrapper (the element a person clicks) is clicked, then the radio or the wrapper's aria-checked must say it is chosen."""
    word = "Yes" if value else "No"
    inp = box.locator('input[type="radio"]' + _attr_sel("value", "true" if value else "false"))
    if inp.count() != 1:
        raise FillError(f"choice '{word}' not found")
    wrap = inp.first.locator('xpath=ancestor::*[@role="radio"][1]')
    target = wrap.first if wrap.count() else inp.first
    target.click(timeout=ACTION_TIMEOUT_MS)
    if not (inp.first.is_checked(timeout=ACTION_TIMEOUT_MS) or (wrap.count() and _state(wrap.first) is True)):
        raise FillError(f"'{word}' did not stay selected")
    return ""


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


_PHOTO_RE = re.compile(r"photo|avatar|picture|headshot|portrait|image", re.I)


def _photo_input(el) -> bool:
    """A file input meant for a picture (by its name, id, data-ui or label, or because it accepts images only)."""
    names = " ".join(el.get_attribute(a, timeout=ACTION_TIMEOUT_MS) or "" for a in ("name", "id", "data-ui", "aria-label"))
    accept = [a.strip().lower() for a in (el.get_attribute("accept", timeout=ACTION_TIMEOUT_MS) or "").split(",") if a.strip()]
    images = bool(accept) and all(a.startswith("image/") or a in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic") for a in accept)
    return bool(_PHOTO_RE.search(names)) or images


_COVER_RE = re.compile(r"cover", re.I)
_RESUME_FILE_RE = re.compile(r"resume|résumé|curriculum|(?<![a-z])cv(?![a-z])", re.I)
_OTHER_FILE_RE = re.compile(r"transcript|portfolio|certificat|diploma|degree|reference|recommendation|letter|sample|writing|"
                            r"licen[cs]e|passport|visa|identity|grade|marksheet|publication|thesis|additional|other|supporting", re.I)
_UPLOAD_FAILED_RE = re.compile(
    r"fail(ed|s)? to upload|upload(ing)? (has |was )?(failed|unsuccessful)|(could ?n.t|could not|cannot|can.t|unable to) (be )?"
    r"upload|upload error|error (while |when )?uploading|too (large|big)|exceeds? (the )?(maximum |max |allowed )?(file )?"
    r"(size|limit|\d+ ?[mk]b)|(unsupported|invalid|not (an? )?(allowed|supported|accepted|valid)) (file|document)|"
    r"file (type |format |extension |size )?(is )?(not (allowed|supported|accepted)|unsupported|invalid|too)", re.I)
# Words that, next to the chosen file's own name, say that file was refused.
_FILE_REFUSED_RE = re.compile(r"\b(error|fail\w*|invalid|unsupported|not supported|not allowed|too (large|big)|exceed\w*|"
                              r"unsuccessful|rejected|could ?n.t|could not|unable|cannot)\b", re.I)
UPLOAD_SHOWN_WAIT_MS = 10000     # a widget that takes the file out of its <input> must show the file name within this time
# The file control's own containers, nearest first, up to (not including) the form or one holding another file control.
_NEAR_JS = ("e => { const out = []; for (let n = e.parentElement, i = 0; n && i < 6; n = n.parentElement, i++) { "
            "if (n.matches('form, body, html') || n.querySelectorAll('input[type=\"file\"]').length > 1) break; out.push(n); } "
            "return out; }")
_NEAR_TEXT_JS = "arr => arr.filter(n => n.isConnected).map(n => n.innerText || '')"


def _file_role(page, el) -> str:
    """What a file control is for, by its own name, id, data attributes, aria-label and label: "photo" | "cover" | "resume" |
    "other" (a transcript, portfolio, certificate, ...) | "" (nothing says)."""
    t = ACTION_TIMEOUT_MS
    words = [el.get_attribute(a, timeout=t) or "" for a in ("name", "id", "data-ui", "aria-label", "data-field-identifier",
                                                             "data-qa", "data-cy")]
    for sel in (["label" + _attr_sel("for", words[1])] if words[1] else []) + \
            [_attr_sel("id", v) for v in (el.get_attribute("aria-labelledby", timeout=t) or "").split()[:3]]:
        try:
            loc = page.locator(sel)
            if loc.count():
                words.append(loc.first.inner_text(timeout=t) or "")
        except Exception:
            continue
    text = " ".join(words)
    if _photo_input(el):
        return "photo"
    if _COVER_RE.search(text):
        return "cover"
    if _RESUME_FILE_RE.search(text):
        return "resume"
    return "other" if _OTHER_FILE_RE.search(text) else ""


def _near(inp):
    """A handle on the file control's own containers (see _NEAR_JS), or None where the page cannot give one."""
    try:
        return inp.evaluate_handle(_NEAR_JS)
    except Exception:
        return None


def _near_shows(near, name: str) -> bool:
    """The file control's own containers that are still on the page show the file's name and nothing that refuses it."""
    if near is None or not name:
        return False
    try:
        texts = [str(x) for x in near.evaluate(_NEAR_TEXT_JS) or []]
    except Exception:
        return False
    hits = [x for x in texts if name in x]
    return bool(hits) and not any(_UPLOAD_FAILED_RE.search(x) or _FILE_REFUSED_RE.search(x) for x in hits)


def _upload(page, f: Fill, guard: Optional[Callable[[], None]] = None, memo: Optional[Dict[str, Any]] = None) -> str:
    """The file input named by the plan (id, name, or Workable's data-ui), else the one input whose own name or label says it is
    for this file (_file_role: a resume never goes into a photo, cover-letter, transcript or other input, a cover letter only into
    a cover-letter input); an input that says nothing is used for a resume only when it is the page's only file input.
    The file counts as attached only on positive evidence: its input holds it, or the control's own containers (_near) show its
    name with no refusal next to it (Greenhouse removes the <input> the moment a file is chosen and shows a progress bar until the
    upload finishes). `memo` keeps those containers between two attempts at the same field; `guard` runs right before the file is
    chosen."""
    name = re.split(r"[\\/]", str(f.value))[-1]
    memo = memo if memo is not None else {}
    el = None
    if f.name:
        for sel in (_attr_sel("id", f.name), 'input[type="file"]' + _attr_sel("name", f.name),
                    'input[type="file"]' + _attr_sel("data-ui", f.name)):
            el = page.locator(sel)
            if el.count() and (el.first.get_attribute("type") or "") == "file":
                break
            el = None
    if el is not None:
        inp = el.first
    elif f.name and _near_shows(memo.get("near"), name):
        return ""                    # an earlier attempt attached it and the page took the named input away
    else:
        inputs = page.locator('input[type="file"]')
        files = [inputs.nth(i) for i in range(min(inputs.count(), 20))]
        if not files:
            raise FillError("no file input on the page")
        roles = [_file_role(page, x) for x in files]
        want = "photo" if _PHOTO_RE.search(f.label) else "cover" if _COVER_RE.search(f.label) else "resume"
        mine = [x for x, r in zip(files, roles) if r == want]
        if not mine and want == "resume" and len(files) == 1 and roles[0] == "":
            mine = files
        if not mine:
            if want == "resume" and all(r == "photo" for r in roles):
                raise FillError("the page's only file inputs are for a photo")
            raise FillError("upload did not register" if f.name else "no file input on the page for this file")
        inp = mine[0]
    count = page.locator('input[type="file"]').count()
    memo["near"] = _near(inp)
    if guard is not None:
        guard()
    inp.set_input_files(str(f.value), timeout=ACTION_TIMEOUT_MS)
    if page.locator('input[type="file"]').count() >= count and (el is None or el.count()):
        got = inp.evaluate("e => (e.files && e.files.length) ? e.files[0].name : ''", timeout=ACTION_TIMEOUT_MS)
        if got:
            return ""
    for _ in range(max(1, UPLOAD_SHOWN_WAIT_MS // PLACE_POLL_MS)):
        if _near_shows(memo["near"], name):
            return ""
        page.wait_for_timeout(PLACE_POLL_MS)
    raise FillError("upload did not register")


# Where vendors show a failed upload while the input keeps the file (Ashby: a toast "resume.pdf failed to upload").
_UPLOAD_NOTICE_SELECTORS = ('[role="alert"]', '[role="status"]', '[aria-live]', '[class*="toast" i]', '[class*="error" i]',
                            '[class*="alert" i]', '[class*="notification" i]', '[class*="snackbar" i]')


def _upload_failed_shown(page, name: str = "") -> bool:
    """A visible toast, alert, status or error box says an upload failed, or names the chosen file (`name`) next to a refusal
    ("There was an error uploading resume.pdf", "resume.pdf: the file is too large")."""
    for sel in _UPLOAD_NOTICE_SELECTORS:
        try:
            loc = page.locator(sel)
            for i in range(min(loc.count(), 10)):
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                text = el.inner_text(timeout=1000) or ""
                if _UPLOAD_FAILED_RE.search(text) or (name and name in text and _FILE_REFUSED_RE.search(text)):
                    return True
        except Exception:
            continue
    return False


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


def fill_one(page, f: Fill, guard: Optional[Callable[[], None]] = None, memo: Optional[Dict[str, Any]] = None) -> str:
    """Fill one planned field and verify it. Returns "" or a short note ("unverified"); raises FillError on failure. `guard`
    (when given) runs before anything is typed or chosen and raises to stop; `memo` is kept between two attempts at one field."""
    if guard is not None:
        guard()
    kind = f.kind
    if kind == "text" and (f.context or {}).get("city") and f.widget in ("", "lever-location"):
        ctrl = find_control(page, f)
        info = _typable(_info(ctrl))
        if f.widget == "lever-location" or _is_combo(info):
            return _fill_place(page, ctrl, f, lever=f.widget == "lever-location")
    if kind == "file":
        return _upload(page, f, guard, memo)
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
        if box.locator('input[type="radio"][value="true"], input[type="radio"][value="false"]').count() == 2:
            return _pick_bool_radio(box, bool(f.value))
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
        _typable(info)
        want = str(f.value)
        if combo:                                   # e.g. Greenhouse/Ashby Location: type, then choose the suggestion
            pick_in_combobox(page, ctrl, want, loose=True)
            page.wait_for_timeout(200)
            got = ctrl.input_value(timeout=ACTION_TIMEOUT_MS) or str(ctrl.evaluate(_COMBO_TEXT_JS, timeout=ACTION_TIMEOUT_MS) or "")
            if not got or not _shows_place(want, got):
                raise FillError("location suggestion was not accepted")
            return ""
        ctrl.fill(want, timeout=ACTION_TIMEOUT_MS)
        try:
            _typable(_info(ctrl))
        except FillError:
            try:
                ctrl.fill("", timeout=ACTION_TIMEOUT_MS)   # the page turned it into a password field while it was typed into
            except Exception:
                pass
            raise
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


_CHECK_TEXT_JS = """() => {
  const out = [];
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  const add = (t, kind) => { t = String(t || "").replace(/\\s+/g, " ").trim(); if (t) out.push([kind, t]); };
  add(document.title, "part");
  for (const el of document.querySelectorAll('[role="alert"], [role="alertdialog"]')) if (shown(el)) add(el.innerText, "alert");
  const sel = 'h1, h2, [role="status"], [aria-live="polite"], [aria-live="assertive"], [role="dialog"], dialog[open], ' +
              '[aria-modal="true"], [role="dialog"] h3, dialog[open] h3';
  for (const el of document.querySelectorAll(sel)) if (shown(el)) add(el.innerText, "part");
  for (const el of document.querySelectorAll("input, textarea, select")) {
    if (el.type === "hidden" || !shown(el)) continue;
    add(el.getAttribute("aria-label"), "part"); add(el.getAttribute("placeholder"), "part");
    for (const l of el.labels || []) add(l.innerText, "part");
  }
  return out.slice(0, 300);
}"""


def _titles_of(job: Any) -> Tuple[str, ...]:
    t = str((job.get("title") if isinstance(job, dict) else getattr(job, "title", "")) or "").strip()
    return (t,) if t else ()


def _title_forms(titles: Tuple[str, ...]) -> List[str]:
    """The job's titles as _norm text, each also without a part in brackets or after " - ", " | " or a comma ("Backend
    Engineer (Remote)" -> "backend engineer"), when that core keeps two words."""
    out: List[str] = []
    for t in titles:
        n = _norm(t)
        if len(n) >= 3:
            out.append(n)
        core = _norm(re.split(r"\s[-–|]\s|,", re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(t or "")))[0])
        if len(core.split()) >= 2 and core not in out:
            out.append(core)
    return out


def _check_text(page, text: str, titles: Tuple[str, ...] = (), whole: bool = True) -> str:
    """Where a site shows a security or code check: the page title, its h1 and h2 headings, status and live regions, dialogs
    and the labels of the fields showing (parts up to _CHECK_PART_MAX), alert regions (up to _CHECK_ALERT_MAX), none holding
    the job's title (_title_forms); and, with `whole` (before any press), all of `text` when the page does not show the job's
    title (with no `titles`: when it is at most CHECK_PAGE_MAX long): a page that is only the check, whatever chrome is around
    it. After a press the lines it brought are read instead (_gate). Never a posting's description."""
    own = _title_forms(titles)
    parts: List[str] = []
    shows_title = any(n in _norm(text) for n in own)
    if whole and ((own and not shows_title) or (not own and len(text or "") <= CHECK_PAGE_MAX)):
        parts.append(text or "")
    try:
        got = page.evaluate(_CHECK_TEXT_JS)
    except Exception:
        got = None
    for item in got if isinstance(got, list) else []:
        kind, p = (item[0], item[1]) if isinstance(item, (list, tuple)) and len(item) == 2 else ("part", item)
        p = re.sub(r"\s+", " ", p if isinstance(p, str) else "").strip()
        limit = _CHECK_ALERT_MAX if kind == "alert" else _CHECK_PART_MAX
        if p and len(p) <= limit and not any(n in _norm(p) for n in own):
            parts.append(p)
    return "\n".join(parts)


def _new_lines(text: str, before: str) -> str:
    """The lines of `text` that were not in `before` (what a press brought to the page)."""
    old = {line.strip() for line in (before or "").splitlines() if line.strip()}
    return "\n".join(line for line in (text or "").splitlines() if line.strip() and line.strip() not in old)


def _gate(page, text: str, titles: Tuple[str, ...] = (), before: str = "") -> Optional[str]:
    """'challenge' | 'code' | None for what is blocking on the page right now. CAPTCHA wording and frames count anywhere on the
    page; a code step's words (CODE_RE, CODE_NAME_RE, ordinary codes taken out) where a site shows a check (_check_text,
    `titles` the job's: before any press the whole page when it does not show the job, else its headings, alerts, dialogs and
    field labels) and, after a press (`before`: the page's text before it), in the lines that press brought and those notices
    only, never the site's chrome or a posting's description that was there before."""
    if CHALLENGE_RE.search(text):
        return "challenge"
    for js in (_CAPTCHA_JS, _TURNSTILE_JS):
        try:
            if page.evaluate(js):
                return "challenge"
        except Exception:
            pass
    plain = BENIGN_CODE_RE.sub(" ", text or "")
    if CODE_RE.search(plain) or CODE_NAME_RE.search(plain):
        new = BENIGN_CODE_RE.sub(" ", _new_lines(text, before)) if before else ""
        if CODE_RE.search(new) or CODE_NAME_RE.search(new):
            return "code"
        where = BENIGN_CODE_RE.sub(" ", _check_text(page, text, titles, whole=not before))
        if CODE_RE.search(where) or CODE_NAME_RE.search(where):
            return "code"
    return None


def verify_submitted(page_text: str, url: str, source: str = "", form_gone: bool = False, start_url: str = "") -> bool:
    """Pure check: does this page (visible text + URL) look like the ATS' confirmation page? Per-ATS URL patterns plus generic
    "thank you for applying / application received / submitted" wording, and (only with `form_gone`) the confirmation address
    shape learned from an application the person completed on this vendor (learned.shape_hit: a new address of that shape, the
    form's `start_url` not of it). Never True for an ordinary posting or form page, nor for a page that says you already applied
    (ALREADY_RE is judged first)."""
    text, url = page_text or "", url or ""
    if ALREADY_RE.search(text):
        return False
    rx = CONFIRM_URL_RE.get(source)
    if rx is not None and rx.search(url):
        return True
    if SUCCESS_RE.search(text) or GENERIC_CONFIRM_URL_RE.search(urlsplit_path(url)):
        return True
    return form_gone and learned.shape_hit(source, url, start_url) is not None


def urlsplit_path(url: str) -> str:
    """Path + query of a URL (so a host name such as thank-you.example never counts as a confirmation)."""
    m = re.match(r"^[a-z][a-z0-9+.-]*://[^/?#]*", url or "", re.I)
    return (url or "")[m.end():] if m else (url or "")


def _success_note(page, text: str, start_url: str, source: str = "", start_text_hit: bool = False) -> Optional[str]:
    """None when the page is not a confirmation; "" when the ATS patterns recognise it; the plain note when only the confirmation
    address learned for this vendor does (the page moved to an address of that shape and the form is gone: an address of that
    shape with the form still showing is never a confirmation)."""
    url = getattr(page, "url", "") or ""
    if ALREADY_RE.search(text):
        return None                      # "you've already applied" is never this application's confirmation
    if url == start_url and (start_text_hit or not SUCCESS_RE.search(text)):
        return None                      # same page: only new confirmation wording counts
    # wording that was already on the page before submitting proves nothing: then only the URL counts
    if verify_submitted("" if start_text_hit else text, url if url != start_url else "", source):
        return ""
    sig = learned.shape_hit(source, url, start_url)
    if sig is None or _still_on_form(page):
        return None
    return learned.recognised_note(sig)


def _succeeded(page, text: str, start_url: str, source: str = "", start_text_hit: bool = False) -> bool:
    return _success_note(page, text, start_url, source, start_text_hit) is not None


def wait_for_outcome(page, seconds: float, on_event: Callable[[str, str], None], start_url: str = "", source: str = "",
                     start_text_hit: bool = False, stop_on_gate: bool = False,
                     should_stop: Optional[Callable[[], bool]] = None, start_text: str = "",
                     seen: Optional[Dict[str, Any]] = None, watch: Optional[_Watch] = None,
                     titles: Tuple[str, ...] = ()) -> str:
    """Poll until the application is confirmed ("success"), the window is closed ("closed") or time runs out ("timeout").
    A CAPTCHA/security-code step alerts the human once and extends the wait to the full human window; with stop_on_gate
    (unattended runs) it returns "challenge" / "code" at once instead, and "errors" when the page shows a form error that was not
    there before (start_text) on two polls in a row with the address unchanged. `seen` (when given) gets "check": "challenge" or
    "code" once such a step showed. A confirmation recognised only by the learned address shape is said in an info event.
    `watch` (an armed _Watch: a person completes the form): a confirmation counts only when it came after a form request the
    watch saw (_Watch.after_request); a confirmation-looking page with nothing sent is not one."""
    end, warned, errors = time.monotonic() + seconds, False, 0
    first_seen: Dict[int, float] = {}
    while time.monotonic() < end:
        _check_stop(should_stop)
        text = _body(page)
        if text is None:
            return "closed"
        note = _success_note(page, text, start_url, source, start_text_hit)
        if note is not None and watch is not None and not watch.after_request(first_seen):
            note = None
        if note is not None:
            if note:
                on_event("info", f"the application went through: {note}")
            return "success"
        g = _gate(page, text, titles, start_text)
        if g and seen is not None:
            seen["check"] = seen.get("check") or g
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
    "ultipro.com", "paylocity.com", "applytojob.com", "jazz.co", "pinpointhq.com", "keka.com", "freshteam.com"))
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


# The registrable domains each vendor serves its application pages from (the hosts forms.apply_url builds addresses on).
VENDOR_DOMAINS = {"greenhouse": ("greenhouse.io",), "lever": ("lever.co",), "ashby": ("ashbyhq.com",),
                  "workable": ("workable.com",), "recruitee": ("recruitee.com",), "breezy": ("breezy.hr",),
                  "teamtailor": ("teamtailor.com",), "personio": ("personio.de", "personio.com"),
                  "pinpoint": ("pinpointhq.com",), "keka": ("keka.com",), "freshteam": ("freshteam.com",),
                  "jobvite": ("jobvite.com",), "jazzhr": ("applytojob.com", "jazz.co")}
MOVED_NOTE = "missing: the posting moved to the company's own site ({host}); open it yourself, nothing was filled [needs review]"


def _tenant(host: str, domains: Tuple[str, ...]) -> Optional[Tuple[str, bool]]:
    """(the labels in front of the vendor domain, whether that domain gives each company its own host), or None off the vendor."""
    for d in domains:
        if host == d or host.endswith("." + d):
            return host[:-len(d)].rstrip("."), d in HOSTING_SUFFIXES
    return None


def vendor_page_ok(source: str, url: str, expected_url: str) -> bool:
    """May the page at `url`, reached by opening `expected_url` (the address forms.apply_url built for a `source` job), be
    filled: the same origin (or the same host, now over https), else an https page on the default port of that vendor's own
    domain (VENDOR_DOMAINS), for a vendor that gives every company its own host (HOSTING_SUFFIXES) the same company's host.
    A company's own careers domain, or a page of it embedding the vendor's job (?gh_jid=), is never the vendor."""
    if any(c == "\\" or ord(c) < 32 or ord(c) == 127 for c in str(url or "")):
        return False
    here, there = _origin(url), _origin(expected_url)
    if not here[1]:
        return False
    if here == there or (here[1] == there[1] and here[0] == "https" and here[2] in (None, 443)):
        return True
    if here[0] != "https" or here[2] not in (None, 443):
        return False
    domains = VENDOR_DOMAINS.get(source, ())
    got = _tenant(here[1], domains)
    if got is None:
        return False
    return not got[1] or got[0] == (_tenant(there[1], domains) or ("", True))[0]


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
    runs: the shared profile can only be open in one browser at a time). Order: the executable named by JOBWATCH_CHROMIUM (when set
    and present), Chrome, then the bundled Chromium. Never Edge."""
    last: Optional[BaseException] = None
    user_dir = str(profile_dir) if profile_dir else str(paths.browser_profile_dir())
    own = os.environ.get("JOBWATCH_CHROMIUM", "").strip()
    for channel in (("own",) if own and os.path.isfile(own) else ()) + ("chrome", None):
        kw: Dict[str, Any] = {"headless": headless, "viewport": None, "args": ["--start-maximized"]}
        if channel == "own":
            kw["executable_path"] = own
        elif channel:
            kw["channel"] = channel
        try:
            ctx = pw.chromium.launch_persistent_context(user_dir, **kw)
        except Exception as e:
            last = e
            continue
        _offline_guard(ctx)
        return ctx
    raise RuntimeError(f"could not start Chrome/Chromium ({str(last)[:160]}). Close any other jobwatch browser window, install "
                       f"Chrome, or run: python -m playwright install chromium")


OFFLINE_ENV = "JOBWATCH_OFFLINE"      # "1" (the test suite sets it): every browser jobwatch opens reaches 127.0.0.1/localhost only
_LOOPBACK = ("127.0.0.1", "localhost", "::1", "[::1]")


def _offline_route(route) -> None:
    url = str(route.request.url or "")
    host = (urlsplit(url).hostname or "").lower() if url.startswith(("http:", "https:", "ws:", "wss:")) else ""
    if not host or host in _LOOPBACK or host.startswith("127."):
        route.continue_()
    else:
        route.abort("namenotresolved")


def _offline_guard(ctx) -> None:
    """With JOBWATCH_OFFLINE=1, abort every request of the context to a host other than the loopback addresses, as an unknown
    name: a test can never reach a real site, even through a code path nobody faked."""
    if os.environ.get(OFFLINE_ENV) == "1" and hasattr(ctx, "route"):
        ctx.route("**/*", _offline_route)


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
# Read from the host (a label or a part after a hyphen that starts with one of the words: api.segment.io,
# www.google-analytics.com, also collective.example) and from the path as a whole word (/g/collect, /v1/track, /tracking,
# /trackEvent); never from the query or fragment, so ?src=tracking on a form's own address does not hide it. Such a request to
# the site itself still means a press may have sent something (_Watch.maybe, _Watch.sent()).
_TELEMETRY_WORDS = r"analytics|collect|beacon|sentry|segment|hotjar|recaptcha|gtag|stats|track|logging"
_TELEMETRY_RE = re.compile(r"(?<![a-z])(%s)" % _TELEMETRY_WORDS, re.I)
_TELEMETRY_PATH_RE = re.compile(r"(?:^|[/._-])(?:%s)(?:s|er|ers|ing|ings|ed|or|ors)?(?=$|[/._-]|(?-i:[A-Z0-9]))"
                                % _TELEMETRY_WORDS, re.I)


# A telemetry-looking address whose path names the application itself (/applicant-tracking/application, /trackApplication,
# /candidate/track): it may be a form step, not analytics (_Watch.maybe). /g/collect or /api/analytics/collect are not.
_APPLICATION_PATH_RE = re.compile(r"appl(?:y|ies|ied|ication|icant)|candidate|submi(?:t|ssion)|resume|(?<![a-z])jobs?(?![a-z])",
                                  re.I)
# What a page asks while the person types (location or school type-ahead, suggestions): never the form going out.
_HELPER_PATH_RE = re.compile(r"type-?ahead|auto-?complete|suggest|geocod", re.I)


def _path_of(url: str) -> str:
    try:
        return urlsplit(url).path or ""
    except ValueError:
        return ""


# The usual analytics collectors, by their own hosts and by the path shapes they keep behind a site's own (first-party) host:
# Snowplow (Greenhouse's c.spl.greenhouse.io, one POST per tracked event), Segment, Mixpanel, Amplitude, Heap, Hotjar,
# FullStory, Sentry, Datadog RUM, Google Analytics, DoubleClick, Bing UET and the Facebook pixel. Exact shapes only, so a job
# board named after one of these companies (boards.greenhouse.io/amplitude/jobs/1) is still a form.
_COLLECTOR_HOST_RE = re.compile(r"(?:^|\.)(?:spl\.greenhouse\.io|[\w-]*snowplow[\w-]*\.[\w.-]+|api\.segment\.io|"
                                r"api(?:-js)?\.mixpanel\.com|api2?\.amplitude\.com|heapanalytics\.com|[\w-]+\.hotjar\.(?:com|io)|"
                                r"rs\.fullstory\.com|[\w-]+\.ingest\.(?:\w+\.)?sentry\.io|"
                                r"browser-intake-[\w.-]*datadoghq\.(?:com|eu)|"
                                r"(?:[\w-]+\.)?google-analytics\.com|(?:[\w-]+\.)*doubleclick\.net|bat\.bing\.com|"
                                r"www\.facebook\.com)$", re.I)
_COLLECTOR_PATH_RE = re.compile(r"/com\.snowplowanalytics\.snowplow/|^/(?:i|tp2)$|^/v1/(?:t|p|i|b|batch|track|page|identify)/?$|"
                                r"^/(?:track|engage|decide)/?$|^/2/httpapi/?$|^/batch/?$|^/h$|^/rec/(?:bundle|page)\b|"
                                r"^/api/\d+/(?:envelope|store)/?$|^/api/v2/(?:rum|logs)/?$|^/(?:[gj]/)?collect/?$|"
                                r"^/action/0/?$|^/tr/?$", re.I)


def _telemetry(url: str) -> bool:
    """Is `url` background traffic (_TELEMETRY_WORDS in its host, or as a whole word of its path, or a known collector's own
    host or path shape)?"""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    host, path = parts.hostname or "", parts.path or ""
    return bool(_TELEMETRY_RE.search(host) or _TELEMETRY_PATH_RE.search(path) or _COLLECTOR_HOST_RE.search(host)
                or _COLLECTOR_PATH_RE.search(path))


def _form_post(request, page_url: str, telemetry: bool = False) -> bool:
    """Could this request be the form going out: POST / PUT / PATCH as a document, xhr or fetch, to the page's own site or a
    vendor whose forms jobwatch fills, and not to a telemetry address (with `telemetry`, one counts too). Beacons, pings and
    other resource types never count."""
    from .. import sites
    url = str(getattr(request, "url", "") or "")
    if str(getattr(request, "method", "") or "").upper() not in ("POST", "PUT", "PATCH") \
            or str(getattr(request, "resource_type", "") or "") not in ("document", "xhr", "fetch") \
            or (not telemetry and _telemetry(url)):
        return False
    h, t = _hostname(page_url), _hostname(url)
    return bool(t) and ((bool(h) and _registrable(h) == _registrable(t))
                        or any(t == d or t.endswith("." + d) for ds in sites.EXTENSION_HOSTS.values() for d in ds))


def _greenhouse(job: Any, page) -> bool:
    """The page is Greenhouse's own (a greenhouse.io host): its code step and answers are known; a "greenhouse" job shown on
    another host is not judged by them."""
    host = _hostname(getattr(page, "url", "") or "")
    return host == "greenhouse.io" or host.endswith(".greenhouse.io")


_GH_STEP_SELECTORS = ("fieldset#email-verification", "#security-input-0")


def gh_step(page, job: Any, start_text_hit: bool = False) -> str:
    """After jobwatch's Submit on a Greenhouse job, with no confirmation (its /confirmation address or confirmation wording):
    "code" when Greenhouse's emailed code step shows (its fieldset or first code box, or its legend), "captcha" for its
    reCAPTCHA rejection, else "" (anything less certain is judged as before). Never raises."""
    try:
        if not _greenhouse(job, page):
            return ""
        text = _body(page) or ""
        if verify_submitted("" if start_text_hit else text, getattr(page, "url", "") or "", "greenhouse"):
            return ""                       # confirmation wording the posting showed before anything was sent proves nothing
        if GH_STEP_RE.search(text):
            return "code"
        for sel in _GH_STEP_SELECTORS:
            try:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    return "code"
            except Exception:
                pass
        return "captcha" if GH_RECAPTCHA_RE.search(text) else ""
    except Exception:
        return ""


def gh_wait(page, job: Any, watch: "_Watch", on_event, on_record, start_url: str, source: str,
            should_stop: Optional[Callable[[], bool]] = None, seconds: float = 0.0, start_text_hit: bool = False
            ) -> Tuple[str, str]:
    """Greenhouse's code step is showing after jobwatch's Submit: keep the window open up to `seconds` (GH_HOLD_S) for the
    person to type the emailed code and press Submit application. jobwatch types and presses nothing meanwhile. A confirmation
    after their form request: SUBMITTED; their form request with no confirmation: UNCONFIRMED (never retried); no request when
    the time is up, the window is closed or the run is stopped: GH_CODE_NOTE (nothing was sent)."""
    seconds = seconds or GH_HOLD_S
    if not _emit(on_record, "waiting", {"seconds": seconds, "check": "code"}):
        return "NEEDS_HUMAN", GH_CODE_NOTE
    title = str((job.get("title") if isinstance(job, dict) else getattr(job, "title", "")) or "this job")
    company = str((job.get("company") if isinstance(job, dict) else getattr(job, "company", "")) or "")
    on_event("alert", "Greenhouse emailed you a code for %s%s: type it in the open window and press Submit application."
             % (title, " at " + company if company else ""))
    watch.arm(getattr(page, "url", "") or start_url)
    base = min(watch.total(), 1)             # jobwatch's own press, when the watch saw it: anything beyond is the person's
    try:
        outcome = wait_for_outcome(page, seconds, on_event, start_url, source, start_text_hit, should_stop=should_stop,
                                   watch=watch, start_text=_body(page) or "", titles=_titles_of(job))
    except _Stopped:
        outcome = "stopped"
    if outcome == "success" and watch.total() > base:
        _confirmed(page, on_record, start_url, by_you=True, posted=True)
        return "SUBMITTED", "submitted by you"
    if watch.total() > base:
        return _unconfirmed(page, on_record, BY_YOU_SENT_NOTE)
    return "NEEDS_HUMAN", GH_CODE_NOTE


def _left_to_person(page, job: Any, watch: "_Watch", on_event, on_record, start_url: str, source: str, start_text_hit: bool,
                    should_stop: Optional[Callable[[], bool]], seen: Dict[str, Any], unsent: Tuple[str, str],
                    pressed: bool) -> Tuple[str, str]:
    """A Clear checks run (code_wait, a person at the window) where jobwatch did not press, or pressed and a CAPTCHA or a form
    error showed: the window stays open up to HUMAN_WAIT_S for the person; nothing is pressed for them. Their request then a
    confirmation: SUBMITTED; their request with none: UNCONFIRMED; nothing from them: `unsent`. `pressed`: jobwatch's own
    press is the first request the armed watch saw, never counted as theirs."""
    watch.arm(getattr(page, "url", "") or start_url)
    base = min(watch.total(), 1) if pressed else watch.total()
    outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url, source, start_text_hit, should_stop=should_stop,
                               seen=seen, watch=watch, start_text=_body(page) or "", titles=_titles_of(job))
    if outcome == "success" and watch.total() > base:
        _confirmed(page, on_record, start_url, by_you=True, seen=seen, posted=True)
        return "SUBMITTED", "submitted by you"
    if watch.total() > base:
        return _unconfirmed(page, on_record, BY_YOU_SENT_NOTE)
    return unsent


def _submission(request, form_url: str, source: str, telemetry: bool = False) -> bool:
    """_form_post to the form's site, or a request of the same kind to the job's own vendor (VENDOR_DOMAINS)."""
    if _form_post(request, form_url, telemetry):
        return True
    there = str(getattr(request, "url", "") or "")
    return _tenant(_hostname(there), VENDOR_DOMAINS.get(source, ())) is not None and _form_post(request, there, telemetry)


class _Watch:
    """One run's watch on the page it fills (attach: the page it switched to). A main-frame navigation to an address `ok` refuses
    sets `left` at once; once armed (a person completes the form), every request that may be the form going out (_submission)
    is kept with the navigation count and the time it was seen, so a confirmation can be told to have come after it. A request
    of that kind to a telemetry-looking address of the same site whose path names the application (_APPLICATION_PATH_RE) is
    kept apart (`maybe`): it never confirms anything, but with it the press may have sent something (sent())."""

    def __init__(self, ok: Callable[[str], bool], source: str):
        self.ok, self.source = ok, source
        self.left = ""
        self.navs = 0
        self.posts: List[Tuple[int, float]] = []
        self.sends = 0                      # posts not to a type-ahead or suggestion address (sent_form)
        self.maybe_sends = 0                # the same for `maybe`
        self.maybe: List[Tuple[int, float]] = []
        self.form_url = ""
        self.current = None

    def attach(self, page) -> None:
        self.current = page
        try:
            page.on("framenavigated", lambda frame: self._nav(page, frame))
        except Exception:
            pass

    def _nav(self, page, frame) -> None:
        try:
            if page is not self.current or getattr(frame, "parent_frame", None) is not None:
                return
            addr = str(getattr(frame, "url", "") or "")
        except Exception:
            return
        self.navs += 1
        if addr != "about:blank" and not self.left and not self.ok(addr):
            self.left = addr or "a page that did not load"

    def _request(self, request) -> None:
        try:
            if self.form_url and _submission(request, self.form_url, self.source):
                self.posts.append((self.navs, time.monotonic()))
                if not _HELPER_PATH_RE.search(_path_of(str(getattr(request, "url", "") or ""))):
                    self.sends += 1
            elif self.form_url and _APPLICATION_PATH_RE.search(_path_of(str(getattr(request, "url", "") or ""))) and \
                    _submission(request, self.form_url, self.source, telemetry=True):
                self.maybe.append((self.navs, time.monotonic()))
                if not _HELPER_PATH_RE.search(_path_of(str(getattr(request, "url", "") or ""))):
                    self.maybe_sends += 1
        except Exception:
            pass

    def sent_form(self) -> bool:
        """sent(), except a request to a type-ahead or suggestion address (_HELPER_PATH_RE): what a stopped, closed or timed-out
        attended window decides by, so the person's typing in a location box does not count as the form going out."""
        return bool(self.sends or self.maybe_sends)

    def sent(self) -> bool:
        """May a press have sent something: a form request, or one of that kind to a telemetry-looking address of the site."""
        return bool(self.posts or self.maybe)

    def arm(self, form_url: str) -> None:
        if self.form_url:
            return                          # armed already (before jobwatch's own press): listening once
        self.form_url = str(form_url or "") or "about:blank"
        _listen(self.current, self._request, True)

    def total(self) -> int:
        """The requests sent_form counts so far."""
        return self.sends + self.maybe_sends

    def after_request(self, first_seen: Dict[int, float]) -> bool:
        """A confirmation showing now came after a form request: one seen on an earlier page, or on this page before the
        confirmation first showed on it (`first_seen`: navigation count -> when it first showed)."""
        nav = self.navs
        at = first_seen.setdefault(nav, time.monotonic())
        return any(n < nav or (n == nav and t <= at) for n, t in self.posts)


def _submit_button(page):
    """A button named "Submit ...", else (Recruitee's "Send") a button[type=submit] inside a form whose whole text is one of
    SUBMIT_WORD_RE's words; anything else (Cancel, Back, Save, Share, "Apply with ...") is never taken for Submit."""
    btn = page.get_by_role("button", name=SUBMIT_RE)
    if btn.count():
        return btn.last
    btns = page.locator("form").locator('button[type="submit"]')
    for i in reversed(range(min(btns.count(), 20))):
        b = btns.nth(i)
        if SUBMIT_WORD_RE.fullmatch((b.inner_text(timeout=ACTION_TIMEOUT_MS) or "").strip()):
            return b
    return None


# A cookie banner is the person's own choice: jobwatch never clicks it. A field it covers is reported, never forced.
COVERED_BY_COOKIES = "covered by the site's cookie banner"
COOKIE_BANNER_NOTE = ("the site's cookie banner covers part of the form and jobwatch never answers cookie banners: choose a cookie "
                      "setting in the browser window, then answer the fields listed as covered")


def _cookie_banner(page) -> bool:
    try:
        return bool(page.get_by_role("dialog", name=re.compile(r"cookie", re.I)).count())
    except Exception:
        return False


def _fill_all(page, fills: List[Fill], on_event, strict: bool = False, results: Optional[Dict[str, str]] = None,
              guard: Optional[Callable[[], None]] = None) -> List[str]:
    """strict (the run may submit by itself): a value that could not be read back counts as a failed field. results (when given)
    receives each field's outcome by name: "ok", "unverified" or "failed". guard (when given) runs before every field and every
    file choice; what it raises (_Moved) ends the fill at once."""
    failed: List[str] = []
    results = results if results is not None else {}
    fills = sorted(fills, key=lambda x: 0 if x.kind == "file" else 1)   # the resume first: the site may re-fill fields from it
    for f in fills:
        err = note = ""
        memo: Dict[str, Any] = {}
        for attempt in (1, 2):
            try:
                note = fill_one(page, f, guard, memo)
                if note:
                    on_event("info", f"filled '{f.label[:50]}' ({note})")
                if f.how.startswith("profile: your "):
                    on_event("info", f"answered '{f.label[:50]}' from {f.how[len('profile: '):]}")
                if f.kind == "file":
                    page.wait_for_timeout(UPLOAD_SETTLE_MS)
                    _settle(page)
                    if _upload_failed_shown(page, re.split(r"[\\/]", str(f.value))[-1]):
                        raise FillError("upload did not register")
                err = ""
                break
            except _Moved:
                raise
            except Exception as e:
                err = (str(e).splitlines() or [type(e).__name__])[0][:60] or type(e).__name__
                if "intercepts pointer events" in str(e) and _cookie_banner(page):
                    err = COVERED_BY_COOKIES
                    break
                page.wait_for_timeout(400)
        if err == COVERED_BY_COOKIES and not any(COVERED_BY_COOKIES in x for x in failed):
            on_event("warn", COOKIE_BANNER_NOTE)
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
REQUIRED_SCAN_SOURCES = ("lever", "workable", "recruitee", "breezy")    # DOMs whose `required` attributes were checked on real pages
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


def _confirmed(page, on_record, start_url: str = "", by_you: bool = False, seen: Optional[Dict[str, Any]] = None,
               posted: bool = False) -> None:
    """Hand the application log the confirmation wording and address the page shows now. `by_you` (the person clicked Submit):
    also the form's address, whether the form is gone, any CAPTCHA or code step seen and `posted` (a form request was seen
    before the confirmation), for learned.capture."""
    if on_record is None:
        return
    text = _body(page) or ""
    m = SUCCESS_RE.search(text)
    data: Dict[str, Any] = {"text": text[max(0, m.start() - 40):] if m else "", "url": getattr(page, "url", "") or ""}
    if by_you:
        data.update(start_url=start_url, form_gone=not _still_on_form(page), check=str((seen or {}).get("check") or ""),
                    posted=bool(posted))
    name = _sent_shot(page)
    if name:
        data["screenshot"] = name
    _emit(on_record, "confirmation", data)


def _sent_shot(page) -> str:
    """One small picture (viewport JPEG, quality 50) of a sent application's page in screenshots/sent for its record (proof.py
    keeps it 60 days) -> its file name, "" when there is no page or it could not be taken."""
    if page is None:
        return ""
    try:
        url = str(getattr(page, "url", "") or "")
        name = "%s-%s.jpg" % (time.strftime("%Y%m%d-%H%M%S"), hashlib.sha1(url.encode()).hexdigest()[:8])
        page.screenshot(path=str(paths.sent_screenshots_dir() / name), type="jpeg", quality=50, timeout=5000)
        return name
    except Exception:
        return ""


def _unconfirmed(page, on_record, note: str) -> Tuple[str, str]:
    """An UNCONFIRMED end of a run whose page is still open: its small picture goes to the lane as a "sent_screenshot"
    record (proof.capture), then ("UNCONFIRMED", note)."""
    name = _sent_shot(page) if on_record is not None else ""
    if name:
        _emit(on_record, "sent_screenshot", {"screenshot": name})
    return "UNCONFIRMED", note


def _planned(el, fills: List[Fill]) -> bool:
    names = {f.name for f in fills if f.name}
    return bool({_attr(el, "name") or "\0", _attr(el, "id") or "\0"} & names)


def _fill_required_checkboxes(page, fills: List[Fill], answers: Dict[str, Any], on_event,
                              guard: Optional[Callable[[], None]] = None) -> List[str]:
    """Required checkboxes the form JSON did not list (Recruitee legal agreements): resolved with the same rules as everything
    else (consent boxes only when answers["consent"] is on; marketing never). Returns failure notes. guard: as in _fill_all."""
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
        if guard is not None:
            guard()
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
    (re.compile(r"(^|\.)darwinbox\.(in|com)$"), "Darwinbox's apply flow is not automated"),
    (re.compile(r"(^|\.)(linkedin|indeed|naukri|glassdoor|instahyre|wellfound|cutshort)\.(com|co\.in|in)$"),
     "this site is never automated (login wall / terms)"),
]
_ALERT_SOURCES = {"smartrecruiters": "SmartRecruiters' apply page sits behind DataDome bot protection",
                  "workday": "Workday requires creating an account to apply", "icims": "iCIMS requires an account to apply",
                  "taleo": "Taleo requires an account to apply", "successfactors": "SuccessFactors requires an account to apply",
                  "darwinbox": "Darwinbox's apply flow is not automated",
                  "atlassian": "Atlassian's careers page sends applications to an iCIMS site, which requires an account to apply",
                  "zohorecruit": "Zoho Recruit's application opens only after a click on the company's page; jobwatch does not "
                                 "click Apply"}
# Sources whose form can be filled but that a person must submit (page DOM not verified, a check only a person passes, or no
# confirmation page seen yet): fill and let the human check and submit.
ASSIST_ONLY_SOURCES = {
    "workable": "Workable's page layout is not verified yet: jobwatch fills what it can, you check and submit",
    "breezy": "Breezy's confirmation page has not been seen yet, so jobwatch cannot tell that an application went through: "
              "jobwatch fills the form, you check and submit",
    "teamtailor": "Teamtailor's form sends hidden typing, pasting, pointer and device signals that jobwatch never fakes: jobwatch "
                  "fills the form, you check and submit",
    "personio": "Personio keeps the Submit button switched off until a Cloudflare Turnstile check passes: jobwatch fills the form, "
                "you pass the check and submit",
    "pinpoint": "Pinpoint's form has a required consent box that jobwatch never ticks: jobwatch fills the form, you decide on the "
                "box and submit",
    "keka": "Keka's form shows a picture CAPTCHA and two consent boxes that only you may answer: jobwatch fills the rest, you type "
            "the CAPTCHA, decide on the boxes and submit",
    "freshteam": "Freshteam's form shows a reCAPTCHA checkbox that only you may tick: jobwatch fills the form, you tick it and submit",
    "jazzhr": "JazzHR's form shows a reCAPTCHA checkbox that only you may tick, marks required fields only with an asterisk and "
              "sends through a link instead of a Submit button: jobwatch fills the form, you tick the box and submit",
    "jobvite": "Jobvite's later steps, its confirmation page and any check at Submit have not been seen yet: jobwatch fills the "
               "first step, you finish the form and submit",
}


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
    assist_only = src in ASSIST_ONLY_SOURCES and not learned.promoted_on(src)      # learned: a confirmation the person completed
    if plan_or_none is None:
        return ("assist", ASSIST_ONLY_SOURCES[src]) if assist_only else ("auto", "")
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
    if assist_only:
        return "assist", ASSIST_ONLY_SOURCES[src]
    return "auto", ""


def run_apply(job: Any, answers: Dict[str, Any], *, auto_submit: bool = False,
              on_event: Callable[[str, str], None] = lambda level, msg: None, headless: bool = False,
              unattended: bool = False, strict_captcha: bool = False,
              should_stop: Optional[Callable[[], bool]] = None,
              on_record: Optional[Callable[[str, Any], None]] = None,
              pre_submit: Optional[Callable[[str], Optional[Tuple[str, str]]]] = None, attended: bool = False,
              code_wait: bool = False) -> Tuple[str, str]:
    """Plan the application, fill it in the user's browser, and (only when everything is answered) optionally submit.
    code_wait: after jobwatch's own Submit, Greenhouse's emailed code step (gh_step) keeps the visible window open up to
    GH_HOLD_S for the person to type the code and press Submit application (gh_wait); an unattended run does so only while it
    holds the one slot (_GH_HOLD) and never headless. jobwatch never types into the code boxes.
    attended: a person started this run and watches its visible window (never with auto_submit, unattended or headless): a
    form with required questions jobwatch cannot answer still opens, every known answer filled and the rest left for them.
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
        if not (attended and not auto_submit and not unattended and not headless):
            on_event("alert", f"{len(plan.missing)} required question(s) need your answer: {labels}")
            return "NEEDS_HUMAN", f"missing: {labels} [{cats}]"
        on_event("alert", f"{len(plan.missing)} required question(s) are left for you to answer in the window: {labels}")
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
                               should_stop=should_stop, on_record=on_record, pre_submit=pre_submit,
                               code_wait=code_wait and not headless)
    except Exception as e:
        from .. import diagnostics
        diagnostics.log_exception("run_apply", e)
        on_event("error", f"{type(e).__name__}: {e}")
        return "ERROR", f"{type(e).__name__}: {str(e)[:200]}"


CAPTCHA_PAGE_NOTE = "missing: a CAPTCHA / human verification page is showing (only a person may solve it) [captcha]"


def _run_in_browser(job, plan: Plan, sync_playwright, auto_submit: bool, on_event, headless: bool,
                    answers: Optional[Dict[str, Any]] = None, assist_reason: str = "",
                    unattended: bool = False, should_stop: Optional[Callable[[], bool]] = None,
                    on_record: Optional[Callable[[str, Any], None]] = None, pre_submit=None,
                    code_wait: bool = False) -> Tuple[str, str]:
    """One browser session. unattended: a fresh throwaway profile directory (always removed; one left behind is swept later, see
    housekeeping) and no waiting for a human; the run counts in abandoned_runs() while it outlives a stop request."""
    if unattended:
        maybe_housekeeping()
    profile_dir = tempfile.mkdtemp(prefix=paths.TEMP_PROFILE_PREFIX) if unattended else None
    key = None
    try:
        key = _track_run(job, profile_dir, should_stop) if unattended else None
        return _browse(job, plan, sync_playwright, auto_submit, on_event, headless, answers, assist_reason, unattended,
                       profile_dir, should_stop, on_record, pre_submit, code_wait)
    finally:
        if profile_dir:
            shutil.rmtree(profile_dir, ignore_errors=True)
        if key is not None:
            with _runs_lock:
                _live_runs.pop(key, None)


# ------------------------------------------------------------------------------------------- hung runs and disk hygiene
HOUSEKEEPING_EVERY_S = 3600.0
ABANDONED_LIMIT = 8
KEEP_SCREENSHOT_STATUSES = ("NEEDS_HUMAN", "UNCONFIRMED", "ERROR", "NO_BROWSER", "QUEUED")
_SHOT_RX = re.compile(r"screenshot: (.+?\.png)")
_runs_lock = threading.Lock()
_live_runs: Dict[int, Dict[str, Any]] = {}
_run_seq = [0]
_hk: Dict[str, Any] = {"at": None, "store": None, "running": False}
_wall = time.time           # bound at import: tests swap the module's `time` for a fake clock without a wall clock


def _track_run(job, profile_dir: Optional[str], should_stop) -> int:
    with _runs_lock:
        _run_seq[0] += 1
        _live_runs[_run_seq[0]] = {"job": dict(job_ref(job)), "started": _wall(), "profile_dir": profile_dir,
                                   "should_stop": should_stop}
        return _run_seq[0]


def abandoned_runs() -> List[Dict[str, Any]]:
    """Unattended browser runs still alive although they were told to stop (the apply watchdog gave up on them: a page call
    hangs and their browser is still open): [{job (source, token, id, url, apply_url), started (epoch), profile_dir}]."""
    with _runs_lock:
        runs = list(_live_runs.values())
    out = []
    for r in runs:
        try:
            if r["should_stop"] is not None and r["should_stop"]():
                out.append({k: r[k] for k in ("job", "started", "profile_dir")})
        except Exception:
            continue
    return out


def too_many_abandoned(limit: int = ABANDONED_LIMIT) -> bool:
    """True when `limit` or more abandoned runs (abandoned_runs) are still alive: the pool should take no new work."""
    return len(abandoned_runs()) >= int(limit)


def screenshots_to_keep(store) -> set:
    """File names of the screenshots of jobs whose latest application row waits for a person, was not confirmed or failed
    (KEEP_SCREENSHOT_STATUSES): the job's own screenshot name (screenshot_path), the stored screenshot and every one its note
    names (a folder name may hold spaces; a note cut short loses its last words, never the job's own name)."""
    keep = set()
    for r in store.latest_applications():
        if r.get("status") in KEEP_SCREENSHOT_STATUSES:
            found = [m.group(1) for m in _SHOT_RX.finditer(str(r.get("note") or ""))]
            job = store.get_job(int(r.get("job_id") or r.get("id") or 0))
            if job:
                found += [str(job.get("app_screenshot") or ""), screenshot_path(job)]
            keep.update(os.path.basename(p.replace("\\", "/")) for p in found if p)
    return keep


def housekeeping(store=None, now: Optional[float] = None) -> Dict[str, Any]:
    """Remove throwaway browser profiles left behind (paths.sweep_temp_profiles; the profiles of runs still alive are kept) and,
    with a store, old screenshots (paths.sweep_screenshots, keeping screenshots_to_keep). Never raises."""
    out: Dict[str, Any] = {"temp_profiles": 0, "screenshots": None}
    try:
        with _runs_lock:
            live = [r["profile_dir"] for r in _live_runs.values() if r["profile_dir"]]
        out["temp_profiles"] = paths.sweep_temp_profiles(now=now, skip=live)
        if store is not None:
            try:
                keep = screenshots_to_keep(store)
            except Exception:
                keep = None             # what to keep is unknown: delete nothing
            if keep is not None:
                out["screenshots"] = paths.sweep_screenshots(keep, now=now, folder=os.path.join(os.path.dirname(str(store.path)), "screenshots"))
    except Exception:
        pass
    return out


def maybe_housekeeping(store=None, now: Optional[float] = None) -> bool:
    """Start housekeeping in a background thread unless it ran in the last HOUSEKEEPING_EVERY_S. Call it once with the store at
    startup: unattended runs then repeat it at most hourly with that store. True when a sweep was started. Never raises."""
    try:
        now = _wall() if now is None else float(now)
        with _runs_lock:
            if store is not None:
                _hk["store"] = weakref.ref(store)
            if _hk["running"] or (_hk["at"] is not None and now - _hk["at"] < HOUSEKEEPING_EVERY_S):
                return False
            _hk["running"], _hk["at"] = True, now
            ref = _hk["store"]

        def go() -> None:
            try:
                housekeeping(ref() if ref is not None else None, now)
            finally:
                with _runs_lock:
                    _hk["running"] = False

        try:
            threading.Thread(target=go, name="jobwatch-housekeeping", daemon=True).start()
        except Exception:
            with _runs_lock:
                _hk["running"] = False
            return False
        return True
    except Exception:
        return False


def _browse(job, plan: Plan, sync_playwright, auto_submit: bool, on_event, headless: bool, answers, assist_reason: str,
            unattended: bool, profile_dir: Optional[str], should_stop: Optional[Callable[[], bool]] = None,
            on_record: Optional[Callable[[str, Any], None]] = None, pre_submit=None,
            code_wait: bool = False) -> Tuple[str, str]:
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
        watch = None
        try:
            _check_stop(should_stop)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            watch = _Watch(lambda addr: source == "recruitee" or vendor_page_ok(source, addr, url), source)
            watch.attach(page)
            on_event("info", f"opening {url}")
            _emit(on_record, "opened", {"url": url})
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector(FORM_SHOWN_SELECTOR, timeout=30000)
            except Exception:
                pass
            page.wait_for_timeout(SETTLE_MS)
            _check_stop(should_stop)
            start_url = getattr(page, "url", "") or url

            def moved(addr: str) -> Optional[Tuple[str, str]]:
                """The page left the vendor (now, or in any navigation the watch saw). Recruitee keeps its own custom-domain
                check below until the form is chosen."""
                bad = watch.left or ("" if watch.ok(addr) else (addr or "a page that did not load"))
                if not bad:
                    return None
                where = _hostname(bad) or bad[:80]
                on_event("warn", f"the posting moved to the company's own site ({where}): left for you, nothing was filled")
                return "NEEDS_HUMAN", MOVED_NOTE.format(host=where)

            def guard() -> None:
                gone = moved(str(getattr(watch.current, "url", "") or ""))
                if gone:
                    raise _Moved(gone)
            gone = moved(start_url)
            if gone:
                return gone
            text = _body(page) or ""
            start_text_hit = bool(SUCCESS_RE.search(text))
            if ALREADY_RE.search(text):
                return "SKIPPED", "the form says you already applied"
            seen: Dict[str, Any] = {}           # a CAPTCHA or code step that showed while the person completes the form
            if _gate(page, text) == "challenge":
                seen["check"] = "challenge"
                if unattended:
                    on_event("warn", "a CAPTCHA / human-verification page is showing: left for you, nothing was filled")
                    return "NEEDS_HUMAN", CAPTCHA_PAGE_NOTE
                if headless:
                    return "NEEDS_HUMAN", "a CAPTCHA page is showing and the browser is headless; run again with a visible window"
                if not _wait_gate_clear(page, on_event, should_stop):
                    return "NEEDS_HUMAN", "a CAPTCHA / human-verification page was not completed"
                text = _body(page) or ""
            here = str(getattr(page, "url", "") or url)
            gone = moved(here)
            if gone:
                return gone
            if source == "recruitee" and not _hostname(here).endswith(".recruitee.com") \
                    and not _count(page, 'form[id="offer-application-form"]'):
                on_event("warn", f"the company's own site hosts this application ({here}): left for you, nothing was clicked")
                return "NEEDS_HUMAN", (f"missing: the company's own site hosts this application, open it yourself: {here} "
                                       "[needs review]")
            kind = _sense(page, text)
            if kind == "none":
                opened = _open_application(page, ctx)
                if isinstance(opened, str):
                    on_event("warn", f"the Apply button leads to another site ({opened}): left for you, nothing was filled")
                    return "NEEDS_HUMAN", (f"missing: the Apply button leads to {opened}, a site jobwatch does not follow; open it "
                                           "and apply there yourself [needs review]")
                if opened is not None:
                    page = opened
                    if page is not watch.current:
                        watch.attach(page)
                    _check_stop(should_stop)
                    start_url = getattr(page, "url", "") or url
                    gone = moved(start_url)
                    if gone:
                        return gone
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
            fill_base = str(getattr(page, "url", "") or url)
            watch.ok = lambda addr: vendor_page_ok(source, addr, url) or vendor_page_ok(source, addr, fill_base)
            guard()
            host = _hostname(getattr(page, "url", "") or url)
            places_to_pick = [f for f in plan.fills if (f.context or {}).get("city")]
            for f in places_to_pick:
                f.context["remembered"] = {q: _answers.remembered_place(answers or {}, host, q) for q in location.queries(f.context)}
            results: Dict[str, str] = {}
            failed = _fill_all(page, plan.fills, on_event, strict=auto_submit, results=results, guard=guard)
            guard()
            for f in places_to_pick:
                for q, option in (f.context.get("chosen") or {}).items():
                    try:
                        _answers.remember_place(host, q, option)
                    except Exception:
                        pass
            _check_stop(should_stop)
            if source in REQUIRED_SCAN_SOURCES:
                failed += _fill_required_checkboxes(page, plan.fills, answers or {}, on_event, guard)
                failed += _empty_required(page, plan.fills)
                _check_stop(should_stop)
                guard()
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
                watch.arm(getattr(page, "url", "") or url)
                outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url, source, start_text_hit,
                                           should_stop=should_stop, seen=seen, watch=watch, start_text=_body(page) or "",
                                           titles=_titles_of(job))
                if outcome == "success":
                    _confirmed(page, on_record, start_url, by_you=True, seen=seen, posted=bool(watch.posts))
                elif watch.sent_form():
                    return _unconfirmed(page, on_record, BY_YOU_SENT_NOTE)
                return ("SUBMITTED", "finished by hand") if outcome == "success" else ("NEEDS_HUMAN", f"{msg}; screenshot: {shot}")

            if auto_submit and not plan.missing and not failed:
                if unattended and _gate(page, _body(page) or "") == "challenge":    # appeared while filling
                    on_event("warn", "a CAPTCHA challenge showed on the form: left for you, not submitted")
                    return "NEEDS_HUMAN", CAPTCHA_PAGE_NOTE
                person = code_wait and not unattended      # Clear checks: someone is at this window
                btn = _submit_button(page)
                if btn is None:
                    if person:
                        on_event("alert", "no Submit button was found: finish the form in the window and press Submit yourself")
                        return _left_to_person(page, job, watch, on_event, on_record, start_url, source, start_text_hit,
                                               should_stop, seen, ("FILLED", f"filled, not submitted; screenshot: {shot}"), False)
                    return "NEEDS_HUMAN", f"no Submit button found; screenshot: {shot}"
                _check_stop(should_stop)
                held = pre_submit(_body(page) or "") if pre_submit is not None else None
                if held:
                    return held
                blank = _empty_required(page, [], before_submit=True)
                if blank:
                    on_event("warn", f"{len(blank)} required field(s) are empty right before Submit: left for you, not submitted")
                    if person:
                        return _left_to_person(page, job, watch, on_event, on_record, start_url, source, start_text_hit,
                                               should_stop, seen, ("FILLED", f"filled, not submitted; screenshot: {shot}"), False)
                    return "NEEDS_HUMAN", f"missing: {'; '.join(blank)} [unfilled field]"
                on_event("info", "every required field is answered and filled; clicking Submit")
                sent: List[str] = []
                armed = [False]

                def on_request(request) -> None:
                    if armed[0] and _form_post(request, url_before):
                        sent.append(str(request.method))
                url_before = getattr(page, "url", "") or ""
                if code_wait:
                    watch.arm(url_before)                # before our own press: no request of the person's can be missed
                _listen(page, on_request, True)
                try:
                    before = _body(page) or ""
                    _check_stop(should_stop)
                    guard()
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
                        return _unconfirmed(page, on_record, SUBMIT_MAYBE_SENT_NOTE)
                    on_event("warn", f"the Submit click {what} and nothing was sent; the form is still showing: left for you, "
                                     "not submitted")
                    return "NEEDS_HUMAN", SUBMIT_NOT_CLICKED_NOTE
                finally:
                    _listen(page, on_request, False)
                try:
                    outcome = wait_for_outcome(page, SUBMIT_WAIT_S, on_event, start_url, source, start_text_hit,
                                               stop_on_gate=unattended or code_wait, should_stop=should_stop, start_text=before,
                                               titles=_titles_of(job))
                except _Stopped:        # Submit was clicked: an ERROR here would be retried and could apply twice
                    on_event("warn", "stopped by the apply watchdog after clicking Submit, before a confirmation showed")
                    return "UNCONFIRMED", ("submitted, then stopped by the apply watchdog before a confirmation page showed; "
                                           "check your email")
                if outcome == "success":
                    _confirmed(page, on_record)
                    return "SUBMITTED", "auto-submitted"
                gh = gh_step(page, job, start_text_hit) if outcome != "closed" else ""
                if gh == "code" and code_wait and (not unattended or _GH_HOLD.acquire(blocking=False)):
                    try:
                        return gh_wait(page, job, watch, on_event, on_record, start_url, source, should_stop,
                                       start_text_hit=start_text_hit)
                    finally:
                        if unattended:
                            _GH_HOLD.release()
                if gh:
                    on_event("warn", "Greenhouse asked for the code it emailed you; nothing was sent" if gh == "code" else
                             "Greenhouse asked to complete its reCAPTCHA and resubmit; nothing was sent")
                    return "NEEDS_HUMAN", GH_CODE_NOTE if gh == "code" else GH_CAPTCHA_NOTE
                try:
                    page.screenshot(path=shot, full_page=True)
                except Exception:
                    pass
                if outcome == "challenge":           # unattended: stop, never retry, never touch the widget
                    on_event("warn", "a CAPTCHA challenge showed after Submit: left for you")
                    left = ("NEEDS_HUMAN", "missing: a CAPTCHA challenge showed after Submit; open the posting and finish the "
                                           "application yourself [captcha]")
                    if person:
                        on_event("alert", "NEEDS YOU NOW: a CAPTCHA showed after Submit. Solve it in the window and press "
                                          "Submit if the form is still showing.")
                        return _left_to_person(page, job, watch, on_event, on_record, start_url, source, start_text_hit,
                                               should_stop, seen, left, True)
                    return left
                if outcome == "errors":
                    m = FORM_ERROR_RE.search(_body(page) or "")
                    shown = m.group(0) if m else "a form error"
                    on_event("warn", f"the form shows an error after Submit ({shown}): left for you, not clicked again")
                    left = ("NEEDS_HUMAN", f"submit not confirmed: the form shows an error after Submit ({shown}); check the "
                                           f"browser/screenshot: {shot}")
                    if person:
                        on_event("alert", f"NEEDS YOU NOW: the form shows an error after Submit ({shown}). Fix it in the "
                                          "window and press Submit.")
                        return _left_to_person(page, job, watch, on_event, on_record, start_url, source, start_text_hit,
                                               should_stop, seen, left, True)
                    return left
                if outcome == "code":
                    on_event("warn", "an emailed security code step showed after Submit: left for you")
                    return "NEEDS_HUMAN", ("missing: an emailed security code step showed after Submit; open the posting and "
                                           "finish the application yourself [code]")
                if outcome != "closed" and (_still_on_form(page) or _gate(page, _body(page) or "", _titles_of(job), before)):
                    return "NEEDS_HUMAN", f"submit not confirmed: the form (or a code / CAPTCHA step) is still showing; check the browser/screenshot: {shot}"
                on_event("alert", "Submitted, but no confirmation page was detected. Check your email and the screenshot.")
                return _unconfirmed(page, on_record, f"submitted but no confirmation page was detected; screenshot: {shot}")

            if unattended:
                on_event("info", f"the form is filled but not submitted{why}")
            else:
                on_event("alert", f"READY: the form is filled. Review it in the browser window and click Submit.{why}")
            if no_wait:
                return "FILLED", f"filled, not submitted{why}; screenshot: {shot}"
            watch.arm(getattr(page, "url", "") or url)
            outcome = wait_for_outcome(page, HUMAN_WAIT_S, on_event, start_url, source, start_text_hit,
                                       should_stop=should_stop, seen=seen, watch=watch, start_text=_body(page) or "",
                                       titles=_titles_of(job))
            if outcome == "success":
                _confirmed(page, on_record, start_url, by_you=True, seen=seen, posted=bool(watch.posts))
                return "SUBMITTED", "submitted by you"
            if watch.sent_form():
                return _unconfirmed(page, on_record, BY_YOU_SENT_NOTE)
            return "FILLED", f"filled, not submitted{why}; screenshot: {shot}"
        except _Moved as gone:
            return gone.args[0]
        except _Stopped:
            if watch is not None and watch.form_url and watch.sent_form():
                return "UNCONFIRMED", BY_YOU_SENT_NOTE      # the person's form went out: never back to waiting
            on_event("warn", STOPPED_NOTE)
            return "ERROR", STOPPED_NOTE
        finally:
            try:
                ctx.close()
            except Exception:
                pass
