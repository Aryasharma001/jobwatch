"""LinkedIn Easy Apply, opt-in: one job page the person pasted, in jobwatch's own visible browser window where the person signed in
to LinkedIn themselves. Off by default (setting `linkedin_apply`); while it is off LinkedIn stays alert only, as before.

Rules (covered by tests/apply/test_linkedin.py, every page there is a scripted fake: no browser, no network):
* This module opens only `https://<...>.linkedin.com/jobs/view/<id>/` pages (parse_job_link). The owner's own LinkedIn search
  results are read only by the site search (sessionlane.search_run with apply/sitesearch.py), in this same signed-in window,
  when the owner turned LinkedIn on under Settings, Signed-in sites; pasted links keep working. No feeds, profiles or messages
  are read, and nothing on LinkedIn is fetched outside this window.
* jobwatch never signs in: a sign-in page, authwall or sign-in form parks the job (SIGNED_OUT_NOTE). It never reads cookies,
  tokens or credentials.
* A CAPTCHA, security check, verification code, checkpoint, "unusual activity" or restricted-account page stops at once: the
  window closes, the job waits for the person and the whole LinkedIn lane pauses (Result.pause). Nothing is solved or bypassed;
  only standard Playwright actions are used.
* Only Easy Apply is filled, and only the job's own button in its top card is pressed. An external Apply is followed only when
  its href is a form vendor jobwatch fills (Result.external); anything else is left for the person with the link. Only a dialog
  that is the application (easy_apply_dialog) is filled; a Review-mode form waiting for the person is never discarded.
* Every question in every step is answered by apply.resolver (build_plan) exactly as on the other vendors. A required question it
  cannot answer: the dialog is closed, LinkedIn's Discard is confirmed, and the questions are recorded for Needs you.
* At most MAX_STEPS steps; a step that does not move on, an unknown dialog or no recognisable button ends the run safely.
* Review mode (no submit) fills the first step and presses no Easy Apply control (no Next, Review or Submit); the person
  finishes it in the window. Auto mode writes the "submitting" record before every press of Next, Review or Submit; a refused
  record presses nothing. After a step was pressed a stop or an error is UNCONFIRMED (STEP_STOPPED_NOTE) and a later stop for
  the person says a step was sent, except a stop for a question with no form request since the first record: the
  "nothing_sent" record follows (nothing reached LinkedIn).
* After jobwatch's Submit click success is read only from a dialog, alert or toast region (SENT_RE), never from the page body or
  the job description; otherwise the result is UNCONFIRMED, and any exception after the click is UNCONFIRMED too (maybe sent,
  never retried). In Review mode SUBMITTED needs the filled dialog gone and such a confirmation; else FILLED or UNCONFIRMED.
* Security checks and sign-in prompts are read from the address, title, headings and alert regions; closed and already applied
  from the job's top card. Never from the description.

Every page landmark lives in LOCATORS. None of them was checked against the live site: see docs/LINKEDIN.md for where each came
from.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from .. import record
from . import runner
from .forms import APPLY_SOURCES, Question
from .resolver import Fill, build_plan

SOURCE = "linkedin"
SETTING_ON = "linkedin_apply"
SETTING_CAP = "linkedin_max_per_day"
SETTING_PAUSE = "linkedin_paused_until"
CAP_DEFAULT = 15
CAP_LIMITS = (0, 50)
PAUSE_S = 6 * 3600
MAX_STEPS = 12
SUBMIT_WAIT_S = 60
HUMAN_WAIT_S = runner.HUMAN_WAIT_S
POLL_MS = 1500
SETTLE_MS = 1500
SIGN_IN_URL = "https://www.linkedin.com/login"

# Every landmark in one place. ("role", name pattern) pairs are tried in order with get_by_role; "css" lists with locator().
LOCATORS: Dict[str, Any] = {
    "easy_apply": (("button", r"\beasy apply\b"), ("link", r"\beasy apply\b")),
    "external_apply": (("link", r"^\s*apply(\s+on\s+.+|\s+to\s+.+)?\s*$"), ("button", r"^\s*apply(\s+on\s+.+|\s+to\s+.+)?\s*$")),
    "dialog": ('[role="dialog"]', ".jobs-easy-apply-modal", ".artdeco-modal"),
    "easy_apply_dialog": (".jobs-easy-apply-modal", ".jobs-easy-apply-content"),
    "submit": (("button", r"^\s*submit( application)?\s*$"),),
    "review": (("button", r"^\s*review( your application)?\s*$"),),
    "next": (("button", r"^\s*(next|continue|continue to next step)\s*$"),),
    "dismiss": (("button", r"^\s*(dismiss|close)\s*$"),),
    "dismiss_css": ("[data-test-modal-close-btn]", ".artdeco-modal__dismiss"),
    "discard": (("button", r"^\s*discard\s*$"),),
    "discard_css": ('[data-control-name="discard_application_confirm_btn"]',),
    "follow": ('[id="follow-company-checkbox"]',),
    "follow_label": r"\bfollow\b.*\bstay up to date\b",
    "errors": (".artdeco-inline-feedback--error", ".artdeco-inline-feedback__message"),
    "password": ('input[type="password"]',),
    "sign_in": (("link", r"^\s*sign in\s*$"), ("button", r"^\s*sign in\s*$")),
    # Where a security check, sign-in prompt or account notice shows (never the job description).
    "notice": ("h1", "h2", '[role="alert"]', '[role="alertdialog"]', '[role="dialog"] h2', '[role="dialog"] h3'),
    # Where LinkedIn's "application sent" message shows after Submit (never the page body).
    "confirmation": ('[role="alertdialog"]', '[role="alert"]', '[role="status"]', '[role="dialog"]', ".artdeco-modal",
                     ".artdeco-toast-item", ".artdeco-toasts"),
    "question_boxes": "[data-test-form-element], .jobs-easy-apply-form-element, .fb-dash-form-element, "
                      ".jobs-easy-apply-form-section__grouping",
    "question_titles": "label, legend, .fb-form-element-label, [data-test-form-builder-radio-button-form-component__title], "
                       ".fb-dash-form-element__label",
    "job": {
        "title": (".job-details-jobs-unified-top-card__job-title h1", ".job-details-jobs-unified-top-card__job-title",
                  ".jobs-unified-top-card__job-title", ".top-card-layout__title", "main h1", "h1"),
        "company": (".job-details-jobs-unified-top-card__company-name a", ".job-details-jobs-unified-top-card__company-name",
                    ".jobs-unified-top-card__company-name", ".topcard__org-name-link", ".jobs-company__box a"),
        "location": (".job-details-jobs-unified-top-card__primary-description-container .tvm__text",
                     ".job-details-jobs-unified-top-card__bullet", ".jobs-unified-top-card__bullet", ".topcard__flavor--bullet"),
        "description": ("#job-details", ".jobs-description__content", ".jobs-box__html-content", ".description__text"),
        # The top card with the apply area: where "no longer accepting applications" and "Applied" show.
        "top": (".job-details-jobs-unified-top-card__container--two-pane", ".job-details-jobs-unified-top-card",
                ".jobs-unified-top-card", ".top-card-layout"),
    },
}

SIGNED_OUT_URL_RE = re.compile(r"/(login|uas/login|authwall|signup|reg/join|start/join)\b", re.I)
CHALLENGE_URL_RE = re.compile(r"/checkpoint\b", re.I)
SIGNED_OUT_RE = re.compile(r"sign in to (view|see|apply|continue)|join (now )?to (see|view|apply)|join linkedin|"
                           r"new to linkedin\?|you.re signed out|sign in with email", re.I)
CHALLENGE_RE = re.compile(r"security (check|verification)|let.s do a quick security check|unusual activity|verification code|"
                          r"verify (your identity|you.re human|that you.re (not a robot|human))|"
                          r"(account|profile) (has been |is )?(temporarily )?restricted|we.ve restricted|"
                          r"too many (requests|attempts)", re.I)
CLOSED_RE = re.compile(r"no longer accepting applications|this job is no longer available|job (is )?closed", re.I)
APPLIED_RE = re.compile(r"\bapplied \d+ (second|minute|hour|day|week|month)s? ago\b|you applied (on|\d)|application submitted \d", re.I)
SENT_RE = re.compile(r"(your )?application (was )?sent\b|application submitted\b|you.ve applied\b", re.I)
# Landmarks only the Easy Apply dialog shows; it also names itself "Apply to <the job's company>" (easy_apply_dialog). Any other
# dialog with a Continue button (an upsell, a share prompt) is never driven.
EASY_DIALOG_RE = re.compile(r"\bcontact info\b|\breview your application\b", re.I)
_NOTICE_MAX = 120                 # a security check is a short heading or alert, never a paragraph
_PLACEHOLDER_RE = re.compile(r"^\s*((please )?(select|choose)( (an? )?option| one)?|none selected|-+|—+)\s*(\.\.\.|…)?\s*$", re.I)
_REQUIRED_MARK_RE = re.compile(r"\s*(\*|\(\s*required\s*\)|[-–—:,]\s*required)\s*$", re.I)
STEP_ERROR_RE = re.compile(r"please enter a valid|please make a selection|file is required|enter a (valid|whole) |"
                           r"must be (a|an|between)|this field is required", re.I)

SIGNED_OUT_NOTE = ("jobwatch's LinkedIn window is not signed in. Sign in to LinkedIn in jobwatch's window (Settings, Signed-in "
                   "sites, Sign in), then press I'm signed in; in Auto mode jobwatch tries this job again by itself. jobwatch "
                   "never types or stores your password.")
CHALLENGE_NOTE = ("LinkedIn showed a security check (CAPTCHA, verification code, checkpoint or account notice). jobwatch closed "
                  "its window and pauses LinkedIn applying for %d hours; open LinkedIn yourself to clear it." % (PAUSE_S // 3600))
CLOSED_NOTE = "the posting is closed (LinkedIn says it is no longer accepting applications)"
APPLIED_NOTE = "LinkedIn shows you already applied to this job"
NO_BUTTON_NOTE = ("missing: the LinkedIn page shows no Easy Apply or Apply button jobwatch recognises; open the posting and apply "
                  "yourself [needs review]")
SENT_NOTE = "submitted with LinkedIn Easy Apply"
UNSEEN_NOTE = "Submit was clicked on LinkedIn but no confirmation was seen: check My jobs on LinkedIn before applying again"
WAITING_NOTE = ("jobwatch filled the first step on LinkedIn and pressed nothing, but it did not see the application sent from its "
                "LinkedIn window within %d minutes and then closed the window, so jobwatch sent nothing: check My jobs on "
                "LinkedIn; if it is not there, apply again or apply on LinkedIn yourself" % (HUMAN_WAIT_S // 60))
READY_ALERT = ("READY: jobwatch filled the first step of the LinkedIn application and pressed nothing. Finish it in jobwatch's "
               "LinkedIn window and press Submit yourself.")
STEP_MARKER_NOTE = ("missing: the application log could not be written before LinkedIn's '{button}' button, so it was not "
                    "pressed; open the posting and apply yourself [needs review]")
STEP_STOPPED_NOTE = ("a step of the LinkedIn application was pressed, then jobwatch stopped before a confirmation showed: check "
                     "My jobs on LinkedIn before applying again")
CLOSED_BY_YOU_NOTE = ("the LinkedIn Easy Apply window was closed without a confirmation jobwatch could read: check My jobs on "
                      "LinkedIn")
NO_LINK_NOTE = ("missing: the LinkedIn Apply button does not say where it leads, so jobwatch did not click it; open the posting "
                "and apply yourself [needs review]")
OFF_NOTE = ("LinkedIn applying is off (Settings, LinkedIn): apply on LinkedIn yourself")
STOPPED_WAITING_NOTE = ("jobwatch filled the first step on LinkedIn, then it was stopped while it waited for you to finish and "
                        "closed its LinkedIn window, so jobwatch sent nothing: check My jobs on LinkedIn; if it is not there, "
                        "apply again or apply on LinkedIn yourself")
NO_COMPANY_NOTE = ("missing: jobwatch could not read the company from the LinkedIn page, so it did not apply by itself; open "
                   "the posting and apply yourself [needs review]")
MOVED_NOTE = ("missing: LinkedIn left the job page you added after Easy Apply was pressed, so jobwatch stopped; open the posting "
              "and apply yourself [needs review]")
_STATUS_OK = ("SUBMITTED", "UNCONFIRMED", "FILLED")


class Result(NamedTuple):
    status: str
    note: str
    external: str = ""        # the employer's own form this job's Apply leads to (a vendor jobwatch fills)
    pause: bool = False       # a security check showed: pause the LinkedIn lane


class Link(NamedTuple):
    ok: bool
    job_id: str = ""
    url: str = ""
    title: str = ""
    company: str = ""
    error: str = ""


# ---------------------------------------------------------------------------------------------------------- the settings
def _setting(store, key: str, default: Any) -> Any:
    try:
        return store.get_setting(key, default)
    except Exception:
        return default


def enabled(store) -> bool:
    """The owner switched LinkedIn applying on in Settings (default off)."""
    v = _setting(store, SETTING_ON, 0)
    return v is True or (not isinstance(v, bool) and str(v).strip().lower() in ("1", "on", "true", "yes"))


def max_per_day(store) -> int:
    lo, hi = CAP_LIMITS
    try:
        v = int(_setting(store, SETTING_CAP, CAP_DEFAULT))
    except (TypeError, ValueError):
        return CAP_DEFAULT
    return v if lo <= v <= hi else CAP_DEFAULT


def paused_until(store) -> float:
    try:
        return float(_setting(store, SETTING_PAUSE, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def pause(store, now: float) -> float:
    until = float(now) + PAUSE_S
    try:
        store.set_setting(SETTING_PAUSE, until)
    except Exception:
        pass
    return until


def settings(store) -> Dict[str, Any]:
    return {SETTING_ON: int(enabled(store)), SETTING_CAP: max_per_day(store), "paused_until": paused_until(store)}


def save_settings(store, *, linkedin_apply: Any = None, linkedin_max_per_day: Any = None) -> Dict[str, Any]:
    """Validate and save; None or blank keeps a value. Raises ValueError with a plain sentence (nothing is saved)."""
    new = settings(store)
    if linkedin_apply is not None and str(linkedin_apply).strip() != "":
        v = str(linkedin_apply).strip().lower()
        if v not in ("0", "1", "on", "off", "true", "false", "yes", "no"):
            raise ValueError("LinkedIn applying must be on (1) or off (0).")
        new[SETTING_ON] = int(v in ("1", "on", "true", "yes"))
    if linkedin_max_per_day is not None and str(linkedin_max_per_day).strip() != "":
        lo, hi = CAP_LIMITS
        try:
            f = float(str(linkedin_max_per_day).strip())
            if f != int(f):
                raise ValueError
            n = int(f)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("LinkedIn applications per day must be a whole number.") from None
        if not lo <= n <= hi:
            raise ValueError(f"LinkedIn applications per day must be between {lo} and {hi}.")
        new[SETTING_CAP] = n
    was_on = enabled(store)
    store.set_setting(SETTING_ON, new[SETTING_ON])
    store.set_setting(SETTING_CAP, new[SETTING_CAP])
    if new[SETTING_ON] and not was_on:      # turned on again: LinkedIn's next automatic application is its probe again
        from . import siteflows
        siteflows.probe_reset(store, SOURCE)
    return settings(store)


# ------------------------------------------------------------------------------------------------------------- the link
_LINK_HELP = "Paste a LinkedIn job link such as https://www.linkedin.com/jobs/view/1234567890/."
_NOT_JOB = {"in": "a person's profile", "pub": "a person's profile", "feed": "the LinkedIn feed", "messaging": "your messages",
            "company": "a company page", "school": "a school page", "posts": "a post", "groups": "a group",
            "notifications": "your notifications", "mynetwork": "your network", "search": "search results", "events": "an event",
            "pulse": "an article", "learning": "a course"}
_SLUG_RE = re.compile(r"^(?:(.+)-)?(\d{6,20})$")


def _is_linkedin_host(host: str) -> bool:
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _words(slug: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in slug.split("-") if w)


def _from_slug(slug: str) -> Tuple[str, str]:
    if not slug:
        return "", ""
    if "-at-" in slug:
        title, company = slug.rsplit("-at-", 1)
        return _words(title), _words(company)
    return _words(slug), ""


def parse_job_link(text: Any) -> Link:
    """A pasted LinkedIn job link -> Link(ok, job_id, canonical url, title and company from the slug when it carries them), or
    Link(ok=False, error=<plain sentence>). Pure: nothing is fetched. Only https on linkedin.com or one of its subdomains."""
    s = str(text or "").strip()
    if any(c == "\\" or ord(c) < 32 or ord(c) == 127 for c in s):
        return Link(False, error="That link holds characters a web address cannot have. " + _LINK_HELP)
    if re.match(r"(?:www\.)?linkedin\.com/", s, re.I):
        s = "https://" + s
    try:
        parts = urlsplit(s)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return Link(False, error="That is not a web address jobwatch can read. " + _LINK_HELP)
    if host in ("lnkd.in",) or host.endswith(".lnkd.in"):
        return Link(False, error="Short lnkd.in links hide the job they lead to. Open it and paste the full job link. " + _LINK_HELP)
    if not _is_linkedin_host(host):
        return Link(False, error="That is not a LinkedIn address. " + _LINK_HELP)
    if parts.scheme.lower() != "https" or parts.username or parts.password or port not in (None, 443):
        return Link(False, error="Only plain https LinkedIn links are taken. " + _LINK_HELP)
    seg = [x for x in unquote(parts.path).split("/") if x]
    if len(seg) >= 3 and seg[0].lower() == "jobs" and seg[1].lower() == "view":
        m = _SLUG_RE.match(seg[2])
        if m:
            title, company = _from_slug(m.group(1) or "")
            jid = m.group(2)
            return Link(True, jid, f"https://www.linkedin.com/jobs/view/{jid}/", title or f"LinkedIn job {jid}", company)
    if seg and seg[0].lower() == "jobs":
        cur = (parse_qs(parts.query).get("currentJobId") or [""])[0]
        if re.fullmatch(r"\d{6,20}", cur):
            return Link(True, cur, f"https://www.linkedin.com/jobs/view/{cur}/", f"LinkedIn job {cur}", "")
        return Link(False, error="That LinkedIn link is a job search or list, not one job. jobwatch never reads LinkedIn search "
                                 "results. " + _LINK_HELP)
    what = _NOT_JOB.get(seg[0].lower(), "not a job posting") if seg else "the LinkedIn home page"
    return Link(False, error=f"That LinkedIn link is {what}, not a job posting. " + _LINK_HELP)


# ------------------------------------------------------------------------------------------------------- reading a page
def page_state(url: str, text: str, password_fields: int = 0, sign_in_buttons: int = 0) -> str:
    """"challenge" | "signed_out" | "" for what LinkedIn shows right now: its address and the text of its title, headings and
    alert regions (`text`, never the job description), password fields and "Sign in" buttons."""
    path = runner.urlsplit_path(url or "")
    if CHALLENGE_URL_RE.search(path) or CHALLENGE_RE.search(text or "") or runner.CHALLENGE_RE.search(text or ""):
        return "challenge"
    if SIGNED_OUT_URL_RE.search(path) or password_fields or sign_in_buttons or SIGNED_OUT_RE.search(text or ""):
        return "signed_out"
    return ""


def is_closed(text: str) -> bool:
    return bool(CLOSED_RE.search(text or ""))


def confirmed(text: str) -> bool:
    """Confirmation wording in a text taken from a dialog, alert or toast region (never the whole page)."""
    return bool(SENT_RE.search(text or "") or runner.SUCCESS_RE.search(text or ""))


_JOB_JS = ("(sel) => { const pick = (list, keep) => { for (const s of list) { let n = null; try { n = document.querySelector(s); } "
           "catch (e) { continue; } if (!n) continue; const v = keep ? (n.innerText || '').trim() : "
           "(n.innerText || n.textContent || '').replace(/\\s+/g, ' ').trim(); if (v) return v; } return ''; }; "
           "return {title: pick(sel.title), company: pick(sel.company), location: pick(sel.location), "
           "description: pick(sel.description, true), top: pick(sel.top, true)}; }")


def read_job(page) -> Dict[str, str]:
    """The posting's title, company, location and description as the page shows them (text only, "" when not found)."""
    try:
        d = page.evaluate(_JOB_JS, {k: list(v) for k, v in LOCATORS["job"].items()})
    except Exception:
        d = {}
    d = d if isinstance(d, dict) else {}
    out = {k: re.sub(r"\s+", " ", str(d.get(k) or "")).strip()[:300] for k in ("title", "company", "location")}
    out["description"] = str(d.get("description") or "").strip()[:20000]
    out["top"] = str(d.get("top") or "").strip()[:3000]
    return out


# The questions of the dialog's current step: one entry per control (radios and checkboxes grouped by name), no values sent anywhere.
_QUESTIONS_JS = (
    "(root, cfg) => { const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim(); "
    "const txt = (n) => n ? clean(n.innerText || n.textContent) : ''; "
    "const labelFor = (id) => { if (!id) return ''; for (const l of root.querySelectorAll('label')) if (l.htmlFor === id) return txt(l); "
    "return ''; }; "
    "const titleOf = (el) => { const fs = el.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); "
    "if (lg && txt(lg)) return txt(lg); } const by = el.getAttribute('aria-labelledby'); if (by) { const t = clean(by.split(/\\s+/)"
    ".map(i => txt(document.getElementById(i))).join(' ')); if (t) return t; } const box = el.closest(cfg.boxes); "
    "if (box) { const l = box.querySelector(cfg.titles); if (l && txt(l)) return txt(l); } return ''; }; "
    "const req = (el) => !!(el.required || el.getAttribute('aria-required') === 'true' || "
    "(el.closest('fieldset') && el.closest('fieldset').getAttribute('aria-required') === 'true')); "
    "const out = [], groups = {}; "
    "for (const el of root.querySelectorAll('input, select, textarea')) { "
    "const tag = el.tagName.toLowerCase(); const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag; "
    "if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type) || el.disabled || cfg.skip.includes(el.id)) continue; "
    "if (!['radio', 'checkbox', 'file'].includes(type)) { const s = getComputedStyle(el); "
    "if (s.display === 'none' || s.visibility === 'hidden') continue; } "
    "if (type === 'radio' || type === 'checkbox') { const fs = el.closest('fieldset'); const gk = el.name || el.id || ''; "
    "let g = gk ? groups[type + ':' + gk] : null; if (!g) { g = {key: gk, by: el.name ? 'name' : 'id', tag, type, label: titleOf(el), "
    "options: [], ids: [], checked: [], required: false, value: ''}; if (gk) groups[type + ':' + gk] = g; out.push(g); } "
    "g.options.push(labelFor(el.id) || el.getAttribute('aria-label') || el.value || ''); g.ids.push(el.id || ''); "
    "g.checked.push(!!el.checked); g.required = g.required || req(el); continue; } "
    "const e = {key: el.id || el.name || '', by: el.id ? 'id' : 'name', tag, type, label: labelFor(el.id) || "
    "el.getAttribute('aria-label') || titleOf(el), required: req(el), options: [], ids: [], checked: [], value: '', "
    "combo: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete')}; "
    "if (tag === 'select') { for (const o of el.options) if (o.value !== '' && !/^select an option$/i.test(clean(o.text))) "
    "e.options.push(clean(o.text)); e.value = el.value ? clean((el.options[el.selectedIndex] || {}).text) : ''; } "
    "else if (type === 'file') { e.value = (el.files && el.files.length) ? el.files[0].name : ''; } else { e.value = el.value || ''; } "
    "out.push(e); } return out; }")


def _clean_label(label: str) -> str:
    s = re.sub(r"\s+", " ", str(label or "")).strip()
    s = _REQUIRED_MARK_RE.sub("", s).strip()
    half = len(s) // 2
    if half and len(s) % 2 == 1 and s[:half] == s[half + 1:]:
        s = s[:half]
    return s[:500]


def read_questions(dialog) -> List[Dict[str, Any]]:
    cfg = {"skip": [x.strip('[]').split('"')[1] for x in LOCATORS["follow"]], "boxes": LOCATORS["question_boxes"],
           "titles": LOCATORS["question_titles"]}
    raw = dialog.evaluate(_QUESTIONS_JS, cfg)
    out: List[Dict[str, Any]] = []
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        e = dict(e)
        raw = re.sub(r"\s+", " ", str(e.get("label") or "")).strip()
        e["label"] = _clean_label(raw)
        if e.get("type") == "checkbox" and len(e.get("options") or []) == 1:
            raw = re.sub(r"\s+", " ", str(e["options"][0] or "")).strip() + " " + raw
            e["label"] = _clean_label(e["options"][0]) or e["label"]
        if re.search(LOCATORS["follow_label"], e["label"], re.I):
            continue
        e["required"] = bool(e.get("required")) or bool(_REQUIRED_MARK_RE.search(raw))
        out.append(e)
    return out


def _kind(e: Dict[str, Any]) -> str:
    typ, tag, opts = str(e.get("type") or ""), str(e.get("tag") or ""), list(e.get("options") or [])
    ids = list(e.get("ids") or [])
    if not e.get("key") or (typ in ("radio", "checkbox") and (not ids or not all(ids))):
        return "other"
    if tag == "select":
        return "select"
    if tag == "textarea":
        return "textarea"
    if typ == "file":
        return "file"
    if typ == "radio":
        return "select"
    if typ == "checkbox":
        return "checkbox" if len(opts) <= 1 else "multiselect"
    if typ in ("text", "email", "tel", "number", "url", "search", "date"):
        return "text"
    return "other"


def to_question(e: Dict[str, Any]) -> Question:
    kind = _kind(e)
    opts = [str(o) for o in e.get("options") or []] if kind in ("select", "multiselect") else []
    return Question(label=e.get("label") or e.get("key") or "unnamed field", required=bool(e.get("required")), kind=kind,
                    name=str(e.get("key") or ""), options=opts, ftype="linkedin-" + str(e.get("type") or ""))


def _has_value(e: Dict[str, Any]) -> bool:
    if e.get("type") in ("radio", "checkbox"):
        return any(e.get("checked") or [])
    v = str(e.get("value") or "").strip()
    return bool(v) and not (e.get("tag") == "select" and _PLACEHOLDER_RE.match(v))


# --------------------------------------------------------------------------------------------------------- filling a step
def _control(dialog, e: Dict[str, Any], key: Optional[str] = None):
    attr = "id" if key is not None or e.get("by") == "id" else "name"
    return dialog.locator(runner._attr_sel(attr, key if key is not None else str(e["key"]))).first


def _tick(dialog, el_id: str, on: bool) -> None:
    ctrl = _control(dialog, {}, el_id)
    try:
        ctrl.check(timeout=runner.ACTION_TIMEOUT_MS) if on else ctrl.uncheck(timeout=runner.ACTION_TIMEOUT_MS)
    except Exception:
        dialog.locator("label" + runner._attr_sel("for", el_id)).first.click(timeout=runner.ACTION_TIMEOUT_MS)
    if bool(ctrl.is_checked(timeout=runner.ACTION_TIMEOUT_MS)) != on:
        raise runner.FillError("choice did not stay selected")


def _option_id(e: Dict[str, Any], option: str) -> str:
    opts, ids = list(e.get("options") or []), list(e.get("ids") or [])
    for i, o in enumerate(opts):
        if runner._norm(o) == runner._norm(option) and i < len(ids):
            return ids[i]
    raise runner.FillError(f"choice '{str(option)[:40]}' not found")


def fill_entry(page, dialog, e: Dict[str, Any], f: Fill) -> None:
    """Fill one control from its resolver answer and read it back; raises runner.FillError when it does not stick."""
    kind, t = f.kind, runner.ACTION_TIMEOUT_MS
    typ = e.get("type")
    if typ == "radio":
        want = f.option or str(f.value if not isinstance(f.value, bool) else ("Yes" if f.value else "No"))
        el_id = _option_id(e, want)
        if not dict(zip(e.get("ids") or [], e.get("checked") or [])).get(el_id):
            _tick(dialog, el_id, True)
        return
    if typ == "checkbox":
        if kind == "multiselect":
            for w in (f.options or [f.option or str(f.value)]):
                _tick(dialog, _option_id(e, w), True)
            return
        on = bool(f.value)
        if bool((e.get("checked") or [False])[0]) != on:
            _tick(dialog, (e.get("ids") or [""])[0], on)
        return
    ctrl = _control(dialog, e)
    if kind == "file":
        ctrl.set_input_files(str(f.value), timeout=t)
        if not ctrl.evaluate("e => (e.files && e.files.length) ? e.files[0].name : ''", timeout=t):
            raise runner.FillError("upload did not register")
        return
    if e.get("tag") == "select":
        option = f.option or str(f.value)
        if runner._norm(str(e.get("value") or "")) != runner._norm(option):
            ctrl.select_option(label=option, timeout=t)
        got = ctrl.evaluate("e => (e.options[e.selectedIndex] || {}).text || ''", timeout=t)
        if not runner._shows(str(got or ""), option):
            raise runner.FillError("selection did not stick")
        return
    want = str(f.option or f.value)
    if runner._same_text(str(e.get("value") or ""), want):
        return
    if e.get("combo"):
        runner.pick_in_combobox(page, ctrl, want, loose=True)
        got = ctrl.input_value(timeout=t)
        if not runner._shows_place(want, got):
            raise runner.FillError("suggestion was not accepted")
        return
    ctrl.fill(want, timeout=t)
    if not runner._same_text(ctrl.input_value(timeout=t), want):
        raise runner.FillError("value did not stick")


# ----------------------------------------------------------------------------------------------------------- page helpers
def _first_role(scope, entries) -> Any:
    for role, rx in entries:
        loc = scope.get_by_role(role, name=re.compile(rx, re.I))
        if loc.count():
            return loc.first
    return None


def _first_css(scope, sels) -> Any:
    for sel in sels:
        loc = scope.locator(sel)
        if loc.count():
            return loc.first
    return None


def _visible(loc) -> bool:
    try:
        return bool(loc.is_visible())
    except Exception:
        return False


def dialogs(page) -> List[Any]:
    out = []
    for sel in LOCATORS["dialog"]:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 5)):
            if _visible(loc.nth(i)):
                out.append(loc.nth(i))
        if out:
            break
    return out


def _step_button(scope) -> Tuple[Optional[str], Any]:
    for which in ("submit", "review", "next"):
        btn = _first_role(scope, LOCATORS[which])
        if btn is not None and _visible(btn):
            return which, btn
    return None, None


def _is_application(text: str, company: str) -> bool:
    if EASY_DIALOG_RE.search(text or ""):
        return True
    words = [re.escape(w) for w in re.findall(r"\w+", company or "")]
    return bool(words) and bool(re.search(r"\bapply to\s+" + r"\W+".join(words) + r"\b", text or "", re.I))


def easy_apply_dialog(page, company: str = "") -> Tuple[Any, bool]:
    """(the Easy Apply dialog or None, whether some other dialog is showing). A dialog counts only when it carries the Easy Apply
    class, names itself "Apply to <company>" or shows the dialog's own landmarks (EASY_DIALOG_RE); a Next or Continue button
    alone never makes one."""
    shown = dialogs(page)
    for d in shown:
        if _first_css(d, LOCATORS["easy_apply_dialog"]) is not None or _is_application(_text(d), company):
            return d, False
    for sel in LOCATORS["easy_apply_dialog"]:
        loc = page.locator(sel)
        if loc.count() and _visible(loc.first):
            return loc.first, False
    return None, bool(shown)


def _errors(dialog, text: str) -> str:
    for sel in LOCATORS["errors"]:
        try:
            loc = dialog.locator(sel)
            for i in range(min(loc.count(), 10)):
                t = re.sub(r"\s+", " ", loc.nth(i).inner_text(timeout=runner.ACTION_TIMEOUT_MS) or "").strip()
                if t:
                    return t[:120]
        except Exception:
            continue
    m = STEP_ERROR_RE.search(text or "")
    return m.group(0) if m else ""


def _text(scope) -> str:
    try:
        return scope.inner_text(timeout=3000) or ""
    except Exception:
        return ""


def _password_fields(page) -> int:
    return sum(runner._count(page, sel) for sel in LOCATORS["password"])


def _notice_text(page, titles: Tuple[str, ...] = ()) -> str:
    """The page title and the text of its headings and alert regions (LOCATORS["notice"]): where LinkedIn shows a security check
    or a sign-in prompt. Never the job description, and never a part that holds the job's own title (`titles`): a job called
    "Security Verification Engineer" is not a security check. Only short parts count (_NOTICE_MAX)."""
    own = [runner._norm(t) for t in titles if runner._norm(t)]
    parts: List[str] = []
    try:
        parts.append(str(page.title() or ""))
    except Exception:
        pass
    for sel in LOCATORS["notice"]:
        try:
            loc = page.locator(sel)
            for i in range(min(loc.count(), 5)):
                parts.append(loc.nth(i).inner_text(timeout=runner.ACTION_TIMEOUT_MS) or "")
        except Exception:
            continue
    keep = []
    for p in parts:
        p = re.sub(r"\s+", " ", p or "").strip()
        if p and len(p) <= _NOTICE_MAX and not any(t in runner._norm(p) for t in own):
            keep.append(p)
    return "\n".join(keep)


def _sign_in_buttons(page) -> int:
    try:
        return 1 if _first_role(page, LOCATORS["sign_in"]) is not None else 0
    except Exception:
        return 0


def _confirmation(page) -> str:
    """LinkedIn's "application sent" wording from a dialog, alert or toast region ("" when none shows)."""
    for sel in LOCATORS["confirmation"]:
        try:
            loc = page.locator(sel)
            for i in range(min(loc.count(), 5)):
                t = re.sub(r"\s+", " ", loc.nth(i).inner_text(timeout=runner.ACTION_TIMEOUT_MS) or "").strip()
                if t and confirmed(t):
                    return t[:300]
        except Exception:
            continue
    return ""


def _state(page, titles: Tuple[str, ...] = ()) -> str:
    st = page_state(getattr(page, "url", "") or "", _notice_text(page, titles), _password_fields(page), _sign_in_buttons(page))
    if not st:
        try:
            if page.evaluate(runner._CAPTCHA_JS):
                st = "challenge"
        except Exception:
            pass
    return st


def discard(page, dialog) -> bool:
    """Close the Easy Apply dialog and confirm LinkedIn's Discard prompt, so no half-finished application is kept."""
    try:
        btn = _first_role(dialog, LOCATORS["dismiss"]) if dialog is not None else None
        btn = btn or _first_css(page, LOCATORS["dismiss_css"])
        if btn is not None:
            btn.click(timeout=runner.ACTION_TIMEOUT_MS)
        else:
            page.keyboard.press("Escape")
        page.wait_for_timeout(SETTLE_MS)
        confirm = _first_role(page, LOCATORS["discard"]) or _first_css(page, LOCATORS["discard_css"])
        if confirm is None:
            return False
        confirm.click(timeout=runner.ACTION_TIMEOUT_MS)
        page.wait_for_timeout(SETTLE_MS)
        return True
    except Exception:
        return False


def untick_follow(dialog, on_event) -> None:
    """Untick "Follow <company> to stay up to date" when it is ticked (no side effect on the owner's account)."""
    try:
        for sel in LOCATORS["follow"]:
            loc = dialog.locator(sel)
            if loc.count() and loc.first.is_checked(timeout=runner.ACTION_TIMEOUT_MS):
                _tick(dialog, sel.split('"')[1], False)
                on_event("info", "unticked following the company on LinkedIn")
                return
    except Exception:
        on_event("warn", "could not untick following the company on LinkedIn")


def apply_area(page) -> Any:
    """The job's top card (LOCATORS["job"]["top"]), where its own Easy Apply or Apply button is; None when not found. Buttons are
    only looked up there, so a link to another job elsewhere on the page is never pressed."""
    for sel in LOCATORS["job"]["top"]:
        try:
            loc = page.locator(sel)
            if loc.count() and _visible(loc.first):
                return loc.first
        except Exception:
            continue
    return None


def _external_link(area) -> Tuple[bool, str]:
    """(an external Apply shows in the job's top card, where it leads or ""): only its href is read (LinkedIn's redirect
    unwrapped). It is never clicked, so a button that does not say where it leads stays with the person."""
    btn = _first_role(area, LOCATORS["external_apply"])
    if btn is None:
        return False, ""
    try:
        href = str(btn.get_attribute("href", timeout=runner.ACTION_TIMEOUT_MS) or "")
    except Exception:
        href = ""
    if href.startswith("http") and _is_linkedin_host(runner._hostname(href)):
        href = (parse_qs(urlsplit(href).query).get("url") or [""])[0]
    return True, href if href.startswith("http") and not _is_linkedin_host(runner._hostname(href)) else ""


def fillable_vendor(url: str) -> str:
    """The form vendor of an employer address jobwatch fills (one of forms.APPLY_SOURCES, https, one posting), else ""."""
    from ..sources import leads
    if runner._origin(url)[0] != "https" or not runner._hostname(url):
        return ""
    try:
        parsed = leads.parse_job_url(url)
    except Exception:
        return ""
    if not parsed or parsed[0] not in APPLY_SOURCES or not parsed[1] or not parsed[2]:
        return ""
    return parsed[0]


# ----------------------------------------------------------------------------------------------------------------- one run
def run(job: Dict[str, Any], answers: Dict[str, Any], *, submit: bool, profile_dir: str,
        on_event: Callable[[str, str], None] = lambda level, msg: None,
        on_record: Optional[Callable[[str, Any], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        check_job: Optional[Callable[[Dict[str, str], str], Optional[Tuple[str, str]]]] = None,
        sync_playwright=None, store: Any = None) -> Result:
    """One LinkedIn job in jobwatch's own visible LinkedIn window. submit: walk the steps and click Submit when every required
    answer is known, each press after its "submitting" record (else fill the first step, press nothing and wait for the person
    to finish it). check_job(details read from the page, page text): the lane's re-check of the
    job once it is read; a (status, note) answer ends the run with it. store: required questions a step's plan misses are
    first answered from the owner's data or by their AI model (ai.answer.plan_again). Never raises."""
    url = str(job.get("url") or "")
    link = parse_job_link(url)
    if not link.ok:
        return Result("ERROR", "the stored LinkedIn link is not a job posting: " + link.error)
    if should_stop is not None and should_stop():
        return Result("ERROR", runner.STOPPED_NOTE)
    sp = sync_playwright or runner._load_playwright()
    if sp is None:
        on_event("warn", runner.PLAYWRIGHT_HINT)
        return Result("NO_BROWSER", runner.PLAYWRIGHT_HINT)
    try:
        with sp() as pw:
            try:
                ctx = runner.launch_browser(pw, False, profile_dir)
            except RuntimeError as e:
                on_event("warn", str(e))
                return Result("NO_BROWSER", str(e))
            try:
                return _browse(ctx, job, link.url, answers, submit, on_event, on_record, should_stop, check_job, store)
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        on_event("error", f"{type(e).__name__}: {e}")
        return Result("ERROR", f"{type(e).__name__}: {str(e)[:200]}")


class _Clicked(Exception):
    pass


class _StoppedWaiting(Exception):
    """Stopped while the filled form waited for the person: it is left as it is, never discarded."""


def _titles(job: Dict[str, Any], details: Optional[Dict[str, str]] = None) -> Tuple[str, ...]:
    return tuple(t for t in (str(job.get("title") or ""), str((details or {}).get("title") or "")) if t)


def _on_job_page(page, job_id: str) -> bool:
    url = str(getattr(page, "url", "") or "")
    if not job_id:
        return False
    return bool(re.search(r"/jobs/view/(?:[^/?#]*-)?%s(?:[/?#]|$)|[?&]currentJobId=%s(?:[&#]|$)" % (job_id, job_id), url))


def _browse(ctx, job, url, answers, submit, on_event, on_record, should_stop, check_job, store=None) -> Result:
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    sent = runner._Watch(lambda addr: True, "")      # every form request from the run's first marker on
    sent.current = page
    run = {"clicked": False, "stepped": False, "sent": sent, "store": store}    # Submit pressed; an Easy Apply step pressed
    job_id = parse_job_link(url).job_id
    try:
        runner._check_stop(should_stop)
        on_event("info", f"opening {url} in jobwatch's LinkedIn window")
        runner._emit(on_record, "opened", {"url": url})
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(SETTLE_MS)
        runner._check_stop(should_stop)
        details = read_job(page)
        st = _state(page, _titles(job, details))
        if st == "challenge":
            on_event("warn", "LinkedIn shows a security check: left for you, LinkedIn applying pauses")
            return Result("NEEDS_HUMAN", CHALLENGE_NOTE, pause=True)
        if st == "signed_out":
            on_event("warn", "jobwatch's LinkedIn window is not signed in: left for you")
            return Result("NEEDS_HUMAN", SIGNED_OUT_NOTE)
        top = details.get("top") or ""     # closed / already applied are read from the top card only, never the description
        held = check_job(details, top) if check_job is not None else None
        if held:
            return Result(*held)
        if is_closed(top):
            return Result("SKIPPED", CLOSED_NOTE)
        if APPLIED_RE.search(top) or runner.ALREADY_RE.search(top):
            return Result("SKIPPED", APPLIED_NOTE)
        job = dict(job, **{k: details[k] for k in ("title", "company", "location") if details.get(k)})
        if submit and not str(job.get("company") or "").strip():
            return Result("NEEDS_HUMAN", NO_COMPANY_NOTE)
        area = apply_area(page)
        btn = _first_role(area, LOCATORS["easy_apply"]) if area is not None else None
        if btn is None:
            shown, there = _external_link(area) if area is not None else (False, "")
            if not shown:
                return Result("NEEDS_HUMAN", NO_BUTTON_NOTE)
            if not there:
                return Result("NEEDS_HUMAN", NO_LINK_NOTE)
            if fillable_vendor(there):
                on_event("info", f"the Apply button leads to the employer's own form ({runner._hostname(there)})")
                return Result("SKIPPED", "", external=there)
            safe = record.safe_url(there) or "another site"
            return Result("NEEDS_HUMAN", f"this LinkedIn job is applied to on another site ({safe}) that jobwatch does not "
                                         f"fill: open {there} and apply there yourself")
        runner._check_stop(should_stop)
        btn.click(timeout=runner.ACTION_TIMEOUT_MS)
        page.wait_for_timeout(SETTLE_MS)
        if not _on_job_page(page, job_id):
            on_event("warn", "LinkedIn left the job page after Easy Apply was pressed: left for you")
            d, _other = easy_apply_dialog(page, str(job.get("company") or ""))
            if d is not None:
                discard(page, d)
            return Result("NEEDS_HUMAN", MOVED_NOTE)
        return _steps(page, job, answers, submit, on_event, on_record, should_stop, run)
    except _StoppedWaiting:
        on_event("warn", "stopped waiting for you: jobwatch's LinkedIn window closes without sending the form")
        return Result("FILLED", STOPPED_WAITING_NOTE)
    except runner._Stopped:
        if run["clicked"]:
            return Result("UNCONFIRMED", "Submit was clicked on LinkedIn, then the run was stopped before a confirmation showed: "
                                         "check My jobs on LinkedIn")
        if run["stepped"]:
            return Result("UNCONFIRMED", STEP_STOPPED_NOTE)
        on_event("warn", runner.STOPPED_NOTE)
        d, _other = easy_apply_dialog(page, str(job.get("company") or ""))
        if d is not None:
            discard(page, d)
        return Result("ERROR", runner.STOPPED_NOTE)
    except Exception as e:
        if run["clicked"]:
            return Result("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE)
        if run["stepped"]:
            return Result("UNCONFIRMED", STEP_STOPPED_NOTE)
        try:
            d, _other = easy_apply_dialog(page, str(job.get("company") or ""))
            if d is not None:
                discard(page, d)
        except Exception:
            pass
        return Result("ERROR", f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        runner._listen(page, sent._request, False)


def _park(page, dialog, note: str, on_event) -> Result:
    on_event("warn", f"left for you: {note[:200]}")
    discard(page, dialog)
    return Result("NEEDS_HUMAN", note)


def _missing_rows(plan) -> List[Dict[str, Any]]:
    from ..applyqueue import _asked
    return [dict(record.missing_row(q.label, plan.why.get(q.label, "")), **_asked(q)) for q in plan.missing]


def _kept(run: Dict[str, Any], note: str, asks: bool = False, page=None, on_record=None) -> str:
    """A stop after an Easy Apply step was pressed (Submit not yet): the note says a step was sent (generic.STEP_KEPT), except
    a stop for a question (`asks`) with no form request since the first marker: nothing was sent, the "nothing_sent" record."""
    if not run["stepped"] or run["clicked"]:
        return note
    if asks and not run["sent"].sent():
        runner._emit(on_record, "nothing_sent", {"url": str(getattr(page, "url", "") or ""), "why": "form"})
        return note
    from . import generic
    return generic._kept(note)


def _mark(page, run: Dict[str, Any], on_record, final: bool = False) -> bool:
    """The "submitting" record right before a press of an Easy Apply control (Next, Review or Submit); False: not stored, so
    nothing may be pressed. The request watch starts at the first one."""
    from . import generic
    url = str(getattr(page, "url", "") or "")
    data = {"url": url, "final": True} if final else {"url": url, "final": False, "note": generic.PRESSED_CONTROL_NOTE}
    if not runner._emit(on_record, "submitting", data):
        return False
    if not run["sent"].form_url:
        run["sent"].arm(url)
    return True


def _steps(page, job, answers, submit, on_event, on_record, should_stop, run) -> Result:
    rows: List[Dict[str, Any]] = []
    company, titles = str(job.get("company") or ""), _titles(job)

    def park(dialog, note: str, asks: bool = False) -> Result:
        return _park(page, dialog, _kept(run, note, asks, page, on_record), on_event)
    for step in range(1, MAX_STEPS + 1):
        runner._check_stop(should_stop)
        if _state(page, titles) == "challenge":
            on_event("warn", "LinkedIn shows a security check during Easy Apply: left for you, LinkedIn applying pauses")
            return Result("NEEDS_HUMAN", CHALLENGE_NOTE, pause=True)
        dialog, other = easy_apply_dialog(page, company)
        if dialog is None:
            why = "a LinkedIn window that is not Easy Apply is showing" if other else "the Easy Apply window did not open"
            if step > 1:        # an application was started: close what shows and confirm Discard, nothing half-done is kept
                discard(page, None)
            return Result("NEEDS_HUMAN", _kept(run, f"missing: {why}; open the posting and apply yourself [needs review]"))
        untick_follow(dialog, on_event)
        entries = read_questions(dialog)
        by_key = {str(e.get("key")): e for e in entries}
        asked = [to_question(e) for e in entries]
        plan = build_plan(job, answers, questions=asked)
        if plan.missing and run.get("store") is not None:
            from ..ai import answer as _ai
            plan, answers = _ai.plan_again(run["store"], job, plan, answers,
                                           lambda more, asked=asked: build_plan(job, more, questions=asked))
        if plan.missing:
            labels = "; ".join(q.label[:50] for q in plan.missing)
            cats = ", ".join(sorted({plan.why.get(q.label, "unknown question") for q in plan.missing}))
            runner._emit(on_record, "answers", rows + record.fill_rows(plan.fills) + _missing_rows(plan))
            on_event("alert", f"{len(plan.missing)} required LinkedIn question(s) need your answer: {labels}")
            return park(dialog, f"missing: {labels} [{cats}]", asks=True)
        results: Dict[str, str] = {}
        failed: List[str] = []
        for f in sorted(plan.fills, key=lambda x: 0 if x.kind == "file" else 1):
            e = by_key.get(f.name)
            try:
                if e is None:
                    raise runner.FillError("field not found on page")
                fill_entry(page, dialog, e, f)
                results[f.name] = "ok"
            except Exception as ex:
                results[f.name] = "failed"
                failed.append(f"{f.label[:45]} ({(str(ex).splitlines() or [type(ex).__name__])[0][:60]})")
        rows += record.fill_rows(plan.fills, results)
        if failed:
            runner._emit(on_record, "answers", rows)
            return park(dialog, f"missing: {'; '.join(failed)} [unfilled field]")
        blank = [e["label"][:45] for e in read_questions(dialog) if e.get("required") and not _has_value(e)]
        if blank:
            runner._emit(on_record, "answers", rows)
            return park(dialog, f"missing: {'; '.join(blank)} (required, still empty) [unfilled field]")
        which, btn = _step_button(dialog)
        if which is None:
            runner._emit(on_record, "answers", rows)
            return park(dialog, "missing: the Easy Apply step shows no Next, Review or Submit button jobwatch recognises; open "
                                "the posting and apply yourself [needs review]")
        on_event("info", f"LinkedIn step {step}: {len(plan.fills)} answer(s) filled")
        if not submit:          # Review mode: the first step is filled and nothing is pressed; the rest is the person's
            runner._emit(on_record, "answers", rows)
            return _wait_for_you(page, on_event, on_record, should_stop, company)
        if which == "submit":
            runner._emit(on_record, "answers", rows)
            return _submit(page, dialog, btn, on_event, on_record, should_stop, run, company, titles)
        name = {"next": "Next", "review": "Review"}[which]
        keys, before = [str(e.get("key")) for e in entries], _text(dialog)
        runner._check_stop(should_stop)
        if not _mark(page, run, on_record):       # a step may send the application too: the marker comes first
            runner._emit(on_record, "answers", rows)
            return park(dialog, STEP_MARKER_NOTE.format(button=name))
        run["stepped"] = True
        btn.click(timeout=runner.ACTION_TIMEOUT_MS)
        page.wait_for_timeout(SETTLE_MS)
        after_dialog, _other = easy_apply_dialog(page, company)
        if after_dialog is not None:
            after = _text(after_dialog)
            err = _errors(after_dialog, after)
            same = [str(e.get("key")) for e in read_questions(after_dialog)] == keys
            if same and (err or after == before):
                runner._emit(on_record, "answers", rows)
                return park(after_dialog, "missing: LinkedIn did not move on to the next step" + (f" ({err})" if err else "")
                            + "; open the posting and apply yourself [needs review]")
    dialog, _other = easy_apply_dialog(page, company)
    runner._emit(on_record, "answers", rows)
    return park(dialog, f"missing: Easy Apply still had steps after {MAX_STEPS}; open the posting and apply yourself "
                        "[needs review]")


def _record_confirmation(page, on_record, text: str) -> None:
    runner._emit(on_record, "confirmation", {"text": text[:300], "url": getattr(page, "url", "") or ""})


def _step_shows(page, company: str = "") -> bool:
    """The Easy Apply dialog jobwatch filled still shows one of its step buttons."""
    d, _other = easy_apply_dialog(page, company)
    return d is not None and _step_button(d)[0] is not None


def _wait_for_you(page, on_event, on_record, should_stop, company: str = "") -> Result:
    """Review mode: jobwatch filled the first step and pressed nothing; the person goes on and presses Submit in the window.
    SUBMITTED only when the filled dialog is gone AND LinkedIn's confirmation shows in a dialog, alert or toast; the dialog
    gone without one is UNCONFIRMED; otherwise the job is filled and waits. A stop while waiting leaves the form as it is
    (never Discard)."""
    on_event("alert", READY_ALERT)
    runner._emit(on_record, "waiting", {"seconds": HUMAN_WAIT_S})
    end, gone = time.monotonic() + HUMAN_WAIT_S, False
    while time.monotonic() < end:
        if should_stop is not None and should_stop():
            raise _StoppedWaiting()
        if runner._body(page) is None:
            break
        gone = not _step_shows(page, company)
        if gone:
            conf = _confirmation(page)
            if conf:
                _record_confirmation(page, on_record, conf)
                return Result("SUBMITTED", "submitted by you on LinkedIn")
        page.wait_for_timeout(POLL_MS)
    return Result("UNCONFIRMED", CLOSED_BY_YOU_NOTE) if gone else Result("FILLED", WAITING_NOTE)


def _submit(page, dialog, btn, on_event, on_record, should_stop, run, company: str = "",
            titles: Tuple[str, ...] = ()) -> Result:
    if _state(page, titles) == "challenge":
        return Result("NEEDS_HUMAN", CHALLENGE_NOTE, pause=True)
    runner._check_stop(should_stop)
    if not _mark(page, run, on_record, final=True):
        return _park(page, dialog, _kept(run, "missing: the application log could not be written before Submit, so Submit "
                                              "was not clicked [needs review]"), on_event)
    on_event("info", "every required LinkedIn answer is known and filled; pressing Submit")
    run["clicked"] = True
    try:
        btn.click(timeout=runner.ACTION_TIMEOUT_MS, no_wait_after=True)
    except Exception as e:
        on_event("warn", f"the LinkedIn Submit click failed ({type(e).__name__}) after it may have gone out")
        return Result("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE)
    end = time.monotonic() + SUBMIT_WAIT_S
    while time.monotonic() < end:
        runner._check_stop(should_stop)
        if runner._body(page) is None:
            break
        conf = "" if _step_shows(page, company) else _confirmation(page)    # never words inside the still open form
        if conf:
            _record_confirmation(page, on_record, conf)
            return Result("SUBMITTED", SENT_NOTE)
        if _state(page, titles) == "challenge":
            return Result("UNCONFIRMED", "Submit was clicked, then LinkedIn showed a security check: check My jobs on LinkedIn. "
                          + CHALLENGE_NOTE, pause=True)
        page.wait_for_timeout(POLL_MS)
    on_event("alert", "Submitted on LinkedIn, but no confirmation was seen. Check My jobs on LinkedIn.")
    return Result("UNCONFIRMED", UNSEEN_NOTE)


# ---------------------------------------------------------------------------------------------------------------- sign in
def sign_in_window(profile_dir: str, *, sync_playwright=None, wait_s: float = 30 * 60, poll_s: float = 1.0,
                   should_stop: Optional[Callable[[], bool]] = None) -> Tuple[bool, str]:
    """Open jobwatch's LinkedIn window on LinkedIn's sign-in page and wait until the person closes it (or `wait_s` passes). The
    person signs in there themselves; jobwatch types nothing and reads nothing. -> (ok, plain message)."""
    sp = sync_playwright or runner._load_playwright()
    if sp is None:
        return False, runner.PLAYWRIGHT_HINT
    try:
        with sp() as pw:
            try:
                ctx = runner.launch_browser(pw, False, profile_dir)
            except RuntimeError as e:
                return False, str(e)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(SIGN_IN_URL, wait_until="domcontentloaded", timeout=60000)
                end = time.monotonic() + wait_s
                while time.monotonic() < end and not (should_stop is not None and should_stop()):
                    if not [p for p in list(getattr(ctx, "pages", []) or []) if not _closed_page(p)]:
                        break
                    time.sleep(poll_s)
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"
    return True, "jobwatch's LinkedIn window was closed"


def _closed_page(p) -> bool:
    try:
        return bool(p.is_closed())
    except Exception:
        return True


__all__ = ["CAP_DEFAULT", "CHALLENGE_NOTE", "LOCATORS", "Link", "MAX_STEPS", "PAUSE_S", "Result", "SIGNED_OUT_NOTE", "SOURCE",
           "confirmed", "enabled", "fillable_vendor", "is_closed", "max_per_day", "page_state", "parse_job_link", "pause",
           "paused_until", "read_job", "read_questions", "run", "save_settings", "settings", "sign_in_window", "to_question"]
