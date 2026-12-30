"""One applier for any page jobwatch has no vendor filler for: a job board after the owner signed in, a company's careers site,
an iCIMS or Workday tenant after the owner signed in. docs/SESSIONS.md ("Generic applier") is the contract.

* `scan(page)`: one page.evaluate of the extension's own scanner (extension/src: labels, fields, captcha, b64, scan, gate,
  browser), run in a private scope so nothing is added to the page's window, then ext/plan.py's field model (`_field`,
  `_relabel`, `to_question`). Only the main form area counts: the form (or the fields' common container) with the most
  application fields outside the page's header, footer and navigation; search, newsletter, cookie and sign-in boxes elsewhere
  never count. Hidden, honeypot, off-screen, aria-hidden, disabled, read-only and password controls are never questions. A
  control with no stable id or name gets a `data-field-path="jw-<n>"` on its own field wrapper (a data attribute, not input),
  the attribute runner.find_control already resolves. A visible password field is returned as a marker (meta["password"]).
* `apply_page(...)`: sign-in page or challenge -> NEEDS_HUMAN; plan with resolver.build_plan; anything missing -> NEEDS_HUMAN
  "missing: <labels> [<categories>]"; fill with the runner's helpers (runner._fill_all: find_control, fill_one, the upload rules);
  the page must stay on the job's own site (`expected_url`, else the page it started on); a sign-in box (a password field, or
  an email, username, phone or code box with sign-in words) is a sign-in page and nothing is typed or pressed there. A box that
  asks only for a phone, an email or a code and speaks of sending a code or confirming the number (_verify_shape, whatever its
  button says) is the owner's verification step in every mode: VERIFY_NOTE, nothing typed or pressed, no sign-out, no pause.
  Practice and Review mode fill the page that shows and press nothing of the form (any press may send it): FILLED. Auto mode:
  a code or verification control in the form ("Send OTP", "Get code", "Verify phone") is the owner's step (VERIFY_NOTE,
  nothing pressed); else the final control (an allow-list of Submit phrasings without a code word) or a Next / Continue /
  Review step (never Back, Cancel, Save draft, Withdraw, Sign out, "Apply to similar", never a control that leaves for other
  jobs), each press right after the "submitting" record; Submit only with nothing missing, every field verified, no required
  control empty and no challenge showing, pressed once; SUBMITTED only on a confirmation that followed a form request. A
  NEEDS_HUMAN after a step was pressed says so (STEP_KEPT), except a stop for a question or a code step with no form request
  since the first marker: nothing was sent, the plain note and the "nothing_sent" record.
* `one_click(...)`: the site applies with the profile stored on it when Apply is pressed: that press is the Submit. A press
  after which only a form, a verification step or a sign-in box showed and no form request went out sent nothing: the
  "nothing_sent" record says so (the lane then treats the marker as no press).
"""
from __future__ import annotations

import dataclasses
import functools
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import record
from ..ext import plan as ext_plan
from . import answers as _answers
from . import location, runner
from . import options as _opt
from .forms import Form, Question
from .resolver import Fill, build_plan

MAX_STEPS = 8
MAX_ROUNDS = 3              # re-reads of one step for fields an earlier answer revealed
SETTLE_MS = 1200            # after a step button: let the next step render
EXT_DIR = Path(__file__).resolve().parents[3] / "extension" / "src"
EXT_FILES = ("shared/labels.js", "shared/fields.js", "shared/captcha.js", "shared/b64.js", "content/scan.js", "content/gate.js",
             "content/browser.js")

SIGNED_OUT_NOTE = "missing: {host} shows a sign-in page; sign in there yourself in jobwatch's window, jobwatch never signs in [login]"
SIGNED_OUT_RE = re.compile("^" + re.escape(SIGNED_OUT_NOTE).replace(re.escape("{host}"), ".+") + "$")
CODE_NOTE = "missing: the site asks for a security code sent to you; only you may enter it [code]"
SECURITY_NOTE = "missing: the site reports unusual activity or too many requests; jobwatch stopped on this site [captcha]"
NO_FORM_NOTE = "missing: no application form jobwatch recognises on this page; open it and apply yourself [needs review]"
NO_CONTROL_NOTE = ("missing: the form shows no Next, Continue or Submit button jobwatch recognises; finish it yourself "
                   "[needs review]")
STUCK_NOTE = "missing: the form did not move past this step after '{button}'{error}; finish it yourself [needs review]"
TOO_MANY_STEPS_NOTE = "missing: the form still had steps after {n}; finish it yourself [needs review]"
STEP_NOT_PRESSED_NOTE = "missing: the form's '{button}' button could not be pressed; finish it yourself [needs review]"
STEP_SENT_NOTE = ("the step button '{button}' sent the application without a Submit: check the site before applying again")
STEP_STOPPED_NOTE = ("a step of the application was sent, then jobwatch stopped before a confirmation showed: check the site "
                     "before applying again")
STEP_KEPT = "a step of this application was already sent, so the site may have kept your earlier steps"
MARKER_NOTE = ("missing: the application log could not be written before Submit, so Submit was not pressed; check the form and "
               "submit it yourself [needs review]")
STEP_MARKER_NOTE = ("missing: the application log could not be written before '{button}', so it was not pressed; check the "
                    "form and finish it yourself [needs review]")
VERIFY_NOTE = ("missing: the form asks to send a code to your phone or email ('{button}'); only you may ask for it and enter it "
               "[code]")
PRESSED_CONTROL_NOTE = "jobwatch pressed a control that could send this application"   # a marker before a press other than Submit
FILLED_NOTE = "filled, not submitted"
FIRST_PAGE_NOTE = "filled the first page; the next steps and Submit are yours"
SENT_NOTE = "submitted on the site and the site confirmed it"
UNSEEN_NOTE = "submitted, but no confirmation was seen: check the site before applying again"
STOPPED_AFTER_NOTE = "submitted, then stopped before a confirmation showed: check the site before applying again"
READY_NOTE = "ready: press Apply yourself"
NOT_PRESSED_NOTE = "missing: the Apply button could not be pressed, so nothing was sent; apply yourself [needs review]"
ONE_CLICK_SENT_NOTE = "applied with the site's own Apply button and the site confirmed it"
ONE_CLICK_UNSEEN_NOTE = "Apply was pressed but no confirmation was seen: check the site before applying again"
ONE_CLICK_QUIET_NOTE = ("Apply was pressed and the site says applied, but jobwatch saw no request go out: check the site before "
                        "applying again")
FORM_OPENED_NOTE = "missing: pressing Apply opened a form that was not filled here; finish it yourself [needs review]"
CHANGED_NOTE = ("missing: the Apply button changed on the page right before it was pressed, so nothing was pressed; open the "
                "posting and apply yourself [needs review]")
PRESSED_THEN_NOTE = "Apply was pressed, so the site may have applied; after it: {what}. Check the site before applying again"

# The final control, as a whole button name: Submit (with now / application), "Send application", Apply (now, for this job),
# "Finish application", and Submit or "Send application" after Review / Continue / Proceed / Next / Save / Confirm ("Review and
# submit", "Next: submit application"). A name that starts with Submit counts too (runner.SUBMIT_RE); none with a code word.
_FINAL_RE = re.compile(
    r"^\s*(?:(?:review|continue|proceed|next|save|confirm)\s*(?:and|&|:|-|to)?\s+)?(?:submit(?:\s+(?:now|(?:my |your |the |this )?"
    r"(?:job )?application))?|send\s+(?:my |your |the |this )?(?:job )?application)\s*[!.]?\s*$|"
    r"^\s*(?:apply(?:\s+now|\s+(?:for|to) this (?:job|position|role))?|(?:finish|complete)\s+(?:my |your |the )?application)"
    r"\s*[!.]?\s*$", re.I)
_CODE_WORDS_RE = re.compile(r"\b(?:codes?|otp|pin|passcode|one[- ]time|verif\w*|resend)\b", re.I)
# A code or verification control: the owner's step, never pressed ("Send OTP", "Get code", "Resend", "Verify phone"). A code
# noun, or verify / confirm / validate applied to a phone, number, email or code; "Verify", "Resend", "Text me" and "Call me"
# only as the whole name ("E-Verify", "How we verify employment history", "Email me a link", "Text me updates" are none).
_VERIFY_RE = re.compile(
    r"\b(?:otp|passcode|one[- ]time (?:code|password|passcode|pin)|(?:verification|security|confirmation|sms|\d+[- ]?digit) "
    r"code)\b|"
    r"\b(?:send|get|request|resend|re-send|email|text|sms|generate)\s+(?:me\s+)?(?:(?:a|an|the|my|your|new|another)\s+)*"
    r"(?:\d+[- ]?digit\s+)?(?:codes?|otp|pin|passcode|sms|(?:verification|confirmation) (?:link|e-?mail|message))\b|"
    r"\b(?:submit|enter|confirm|verify|validate)\s+(?:the\s+|your\s+|my\s+)?code\b|"
    r"\b(?:verify|confirm|validate)\s+(?:your\s+|my\s+|the\s+|this\s+)?(?:mobile\s+|phone\s+|cell\s+)?"
    r"(?:phone|mobile|cell|number|e-?mail)\b|\b(?:phone|mobile|e-?mail|number)\s+verification\b|"
    r"^\s*(?:verify|resend|re-send|text me|call me|validate)\s*[!.]?\s*$", re.I)
# What a verification step says (the words of a box that asks only for a phone, an email or a code; _verify_shape). The
# strong words name a code or verifying the number or email; they hold even where the box also speaks of updates, alerts or
# interest (_NOT_LOGIN_RE), which a job alert or newsletter box says but never with a code. The soft words (a link that
# confirms the email, confirming the number) count only in a box without those words, without checkboxes and without the
# application's final control: an application's last step says them too ("we will email you a confirmation link", "please
# confirm your phone number so the recruiter can reach you"), and a newsletter box sends "a link to confirm your subscription".
# A bare "SMS" or "text message" counts only without the alert words.
_VERIFY_STRONG_RE = re.compile(
    r"\b(?:otp|passcode|one[- ]time (?:code|password|passcode|pin))\b|"
    r"\b(?:verification|security|confirmation|one[- ]time|\d+[- ]?digit)\s+code\b|"
    r"\b(?:send|sends|sent|text|texts|texted|email|emails|emailed|receive|get|enter|type)\s+(?:you\s+|me\s+)?"
    r"(?:(?:a|an|the|your|this|new)\s+)?(?:\d+[- ]?digit\s+)?codes?\b|\bcodes?\b[^.]{0,20}?\b(?:sent|send|texted|emailed)\b|"
    r"\bcalls?\s+(?:you\s+|me\s+)?with\s+(?:a|an|the|your)\s+(?:\d+[- ]?digit\s+)?code\b|"
    r"\bcodes?\s+by\s+(?:a\s+)?(?:phone\s+)?call\b|"
    r"\b(?:verify|verifying|validate|validating|verification of|validation of)\s+(?:your\s+|my\s+|the\s+|this\s+)?"
    r"(?:mobile\s+|phone\s+|cell\s+)?(?:phone|mobile|cell|number|e-?mail)\b|"
    r"\b(?:phone|mobile|cell|number|e-?mail)\s+(?:number\s+|address\s+)?(?:verification|validation)\b|"
    r"\b(?:number|phone|mobile|e-?mail(?:\s+address)?|it)\s+is\s+(?:really\s+)?yours\b",
    re.I)
_VERIFY_SOFT_RE = re.compile(
    r"\bconfirm(?:ed|ing)?\s+(?:your\s+|my\s+|the\s+|this\s+|a\s+)?(?:mobile\s+|phone\s+|cell\s+)?(?:number|phone|mobile)\b|"
    r"\b(?:verification|confirmation)\s+link\b|"
    r"\blink\s+to\s+(?:confirm|verify|validate)\b(?!\s+(?:your\s+|the\s+|my\s+)?(?:subscription|sign[- ]?up|preferences)\b)|"
    r"\b(?:send|sends|sent|email|emails|emailed)\s+(?:you\s+|me\s+)?(?:a|an|the)\s+(?:confirmation\s+|verification\s+)?link\b"
    r"(?!\s+to\s+(?:confirm|verify|validate)\s+(?:your\s+|the\s+|my\s+)?(?:subscription|sign[- ]?up|preferences)\b)",
    re.I)
_VERIFY_STEP_RE = re.compile(r"\b(?:sms|text message)\b|" + _VERIFY_STRONG_RE.pattern, re.I)
# A heading that asks to confirm the email address (the box then sends a link or a code to it): a soft word.
_CONFIRM_MAIL_HEAD_RE = re.compile(r"^\s*(?:please\s+)?confirm\s+(?:your\s+)?e-?mail(?:\s+address)?\s*[!.]?\s*$", re.I)
# A "code" that is no one-time code: postal, dialling, promotion and similar codes, a code of conduct.
_BENIGN_CODE_RE = runner.BENIGN_CODE_RE
# Words only a sign-in or create-account box says: such a box is the sign-in rules' (_login_shape), never a verification step.
_SIGNIN_WORDS_RE = re.compile(r"\b(?:sign ?in|sign ?up|log ?in|login|register|registration|create (?:an |your |a )?account|"
                              r"passwords?|account|user ?name|welcome back|magic link)\b", re.I)
_CONTACT_FIELD_RE = re.compile(r"e-?mail|phone|mobile|(?<![a-z])(?:cell|tel)(?![a-z])", re.I)
_CODE_FIELD_RE = re.compile(r"(?<![a-z])(?:otp|code|passcode|pin)(?![a-z])", re.I)
_DIAL_FIELD_RE = re.compile(r"country|dial|calling|prefix|area code", re.I)
_STEP_RE = re.compile(r"^\s*(next|continue|next step|review|review (my |your |the )?application|save (and|&) (continue|next)|"
                      r"proceed)\b", re.I)
# A control with one of these words sends the form ("Continue to apply", "Send OTP"): never a step.
_SENDS_RE = re.compile(r"\b(submit|send|apply)\b", re.I)
_SUBMIT_ANY_RE = re.compile(r"\bsubmit\b", re.I)
# A "step" that leaves the form for other jobs or pages ("Continue browsing jobs", "Next job").
_LEAVES_RE = re.compile(r"\b(jobs?|postings?|openings?|careers?|brows\w*|search\w*|home|shopping|later)\b", re.I)
# Controls that leave the form, undo it or apply elsewhere: never pressed, whatever else they say.
_NEVER_RE = re.compile(r"\b(back|previous|prev|cancel|close|withdraw|discard|delete|remove|draft|save for later|exit|quit|"
                       r"sign ?out|log ?out|similar|apply to all|all jobs|share|skip|with|using|via)\b", re.I)
_SECURITY_RE = re.compile(r"\bunusual (activity|traffic)\b|\btoo many requests\b", re.I)
# What a site says once its own Apply button applied ("Applied", "Application sent"), never "not applied".
_APPLIED_RE = re.compile(r"(?<!not )(?<!n't )(?<!never )\bapplied\b|\bapplication (was |has been )?(sent|submitted|received)\b",
                         re.I)
# Page chrome: navigation and the landmark roles always (true); a header or footer outside sectioning content: true, or the
# texts of its h1 headings when it has any (_chrome: it belongs to the job only when one holds the job's title, as Glassdoor's
# detail pane; a logo in an h1 is chrome); anything else false.
_PAGE_CHROME_JS = ("e => { if (e.closest('nav, [role=\"banner\"], [role=\"contentinfo\"], [role=\"navigation\"], [role=\"search\"]')) "
                   "return true; for (let n = e.closest('header, footer'); n; n = n.parentElement ? "
                   "n.parentElement.closest('header, footer') : null) { if (!(n.parentElement && n.parentElement.closest("
                   "'article, aside, main, section, [role=\"main\"], [role=\"article\"], [role=\"region\"]'))) { "
                   "const hs = Array.from(n.querySelectorAll('h1')).map((h) => String(h.innerText || h.textContent || '')"
                   ".replace(/\\s+/g, ' ').trim()); return hs.length ? hs : true; } } return false; }")
# The form area's own words: the dialog holding it (else the form and the headings right above it): its name, headings, text
# and buttons. Read to tell a sign-in or create-account box from an application.
_AREA_JS = r"""() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const H = 'h1, h2, h3, h4, h5, h6, legend, [role="heading"]';
  const s = document.querySelector('[data-jw-form]');
  if (!s) return null;
  const box = s.closest('[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog') || s;
  const heads = [clean(box.getAttribute('aria-label'))];
  for (const i of String(box.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)) {
    const n = document.getElementById(i);
    if (n) heads.push(clean(n.innerText || n.textContent));
  }
  for (const n of box.querySelectorAll(H)) heads.push(clean(n.innerText || n.textContent));
  let text = clean(box.innerText || box.textContent);
  if (box === s) for (let p = s.previousElementSibling, i = 0; p && i < 3; p = p.previousElementSibling, i++) {
    const t = clean(p.innerText || p.textContent);
    if (t.length > 300) break;
    if (p.matches(H)) heads.push(t); else for (const h of p.querySelectorAll(H)) heads.push(clean(h.innerText || h.textContent));
    text = t + ' ' + text;
  }
  const shown = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width >= 2 && r.height >= 2 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const buttons = Array.from(box.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]'))
    .filter(shown).map((b) => clean(b.innerText || b.value || b.getAttribute('aria-label'))).filter(Boolean).slice(0, 20);
  return { heads: heads.filter(Boolean).map((h) => h.slice(0, 200)).slice(0, 12), text: text.slice(0, 3000), buttons };
}"""
_LOGIN_HEAD_RE = re.compile(r"^\s*(?:candidate |applicant )?(?:sign ?in|log ?in|login|sign ?up|register|create (?:an |your |a )?"
                            r"(?:account|password)|set (?:a |your )?password|verify your (?:e-?mail|phone|account|identity)|"
                            r"enter (?:the |your )?(?:code|one[- ]time)|check your (?:inbox|e-?mail)|welcome back)\b", re.I)
_LOGIN_WORDS_RE = re.compile(r"\b(?:sign ?in|log ?in|login|sign ?up|create (?:an |your |a )?(?:account|password)|"
                             r"set (?:a |your )?password|one[- ]time (?:code|password|passcode|pin)|verification code|"
                             r"enter (?:the |your )?code|verify your (?:e-?mail|phone|account)|check your (?:inbox|e-?mail)|"
                             r"magic link|otp|passcode|password|account|e-?mail or user ?name|user ?name or e-?mail)\b", re.I)
_NOT_LOGIN_RE = re.compile(r"\b(?:alerts?|newsletter|updates|talent (?:community|network|pool)|subscribe|interest)\b", re.I)
_LOGIN_FIELD_RE = re.compile(r"e-?mail|user ?name|log ?in|phone|mobile|(?<![a-z])(?:otp|code|passcode|pin)(?![a-z])", re.I)
_NOTICE_CSS = '[role="status"], [role="alert"], [aria-live="polite"], [aria-live="assertive"]'
# Every dialog showing on the page: its name and headings, text, buttons and the fields it shows (type, name, label).
_DIALOGS_JS = r"""() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width >= 2 && r.height >= 2 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const H = 'h1, h2, h3, h4, h5, h6, legend, [role="heading"]';
  const SKIP = ['hidden', 'submit', 'button', 'image', 'reset'];
  return Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog'))
    .filter(shown).slice(0, 6).map((box) => {
      const heads = [clean(box.getAttribute('aria-label'))];
      for (const i of String(box.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)) {
        const n = document.getElementById(i);
        if (n) heads.push(clean(n.innerText || n.textContent));
      }
      for (const n of box.querySelectorAll(H)) heads.push(clean(n.innerText || n.textContent));
      const fields = Array.from(box.querySelectorAll('input, select, textarea')).filter((i) => shown(i) &&
          !SKIP.includes(String(i.getAttribute('type') || '').toLowerCase())).slice(0, 12).map((i) => ({
        type: String(i.getAttribute('type') || i.tagName).toLowerCase(), name: String(i.getAttribute('name') || i.id || ''),
        auto: String(i.getAttribute('autocomplete') || ''),
        label: clean((i.labels && i.labels[0] ? i.labels[0].innerText : '') || i.getAttribute('aria-label') ||
                     i.getAttribute('placeholder') || '') }));
      const buttons = Array.from(box.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]'))
        .filter(shown).map((b) => clean(b.innerText || b.value || b.getAttribute('aria-label'))).filter(Boolean).slice(0, 12);
      return { heads: heads.filter(Boolean).slice(0, 12), text: clean(box.innerText || box.textContent).slice(0, 2000), buttons, fields };
    });
}"""
_GARBLED = re.compile(r"[\\\x00-\x1f\x7f]")

# Runs after the extension's files inside the scan's private scope (see _script).
_SCAN_JS = r"""(ns, arg) => {
  const L = ns.labels;
  const base = ns.browser.makeBrowserDom(window);
  const shown = (el) => {
    if (!base.isVisible(el)) return false;
    if (typeof el.checkVisibility === "function" && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 2 && r.height >= 2;
  };
  const dom = Object.assign({}, base, { isVisible: shown });
  const scan = ns.scan.scanFields(document, dom);
  const CHROME = 'header, footer, nav, [role="banner"], [role="contentinfo"], [role="navigation"], [role="search"]';
  const noise = new RegExp(arg.noise, "i"), identity = new RegExp(arg.identity, "i"), resume = new RegExp(arg.resume, "i");
  const sel = (a, v) => "[" + a + '="' + String(v).replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"]';
  const all = (s) => { try { return Array.from(document.querySelectorAll(s)); } catch (e) { return null; } };
  const only = (s, el) => { const l = all(s); return l !== null && l.length === 1 && l[0] === el; };
  const none = (s) => { const l = all(s); return l !== null && l.length === 0; };
  const usable = (el) => !(el.matches && el.matches(":disabled")) && el.getAttribute("aria-disabled") !== "true";
  const onPage = (n) => { const r = base.rect(n); return r.width > 0 && r.height > 0 && r.x + r.width > 0 && r.y + r.height > 0; };
  // A file, checkbox or radio input styled out of sight still counts while its field wrapper or label shows (an upload behind
  // its own button), never inside a hidden step, an off-screen box or an aria-hidden box.
  const proxy = (m) => shown(m) || [m.parentElement, ...(m.labels ? Array.from(m.labels) : [])].some((n) =>
    n && base.isVisible(n) && onPage(n) && !n.closest('[aria-hidden="true"]'));
  const items = [];
  for (const record of scan.records) {
    const entry = scan.lookup.get(record.ref);
    if (!usable(entry.el) || (entry.el.readOnly && record.type !== "combobox")) continue;
    if (["file", "checkbox", "radio"].includes(record.kind) && !entry.members.some(proxy)) continue;
    items.push({ record, entry, el: entry.el });
  }
  // ARIA comboboxes and listboxes that are not inputs: the extension's scanner reads inputs, selects and text areas only.
  const ctx = { byId: { get: (id) => (id ? document.getElementById(id) : null) },
                labelsFor: { get: (id) => (id ? document.querySelector(sel("for", id)) : null) } };
  const known = new Set(items.map((x) => x.el));
  const taken = new Set(scan.records.map((r) => r.ref));
  const owned = new Set((all("[aria-controls], [aria-owns]") || []).flatMap((n) =>
    ((n.getAttribute("aria-controls") || "") + " " + (n.getAttribute("aria-owns") || "")).split(/\s+/).filter(Boolean)));
  (all('[role="combobox"]:not(input), [role="listbox"]') || []).forEach((el, i) => {
    const list = el.getAttribute("role") === "listbox";
    if (known.has(el) || !shown(el) || !usable(el) || el.closest('[aria-hidden="true"]')) return;
    if (Array.from(el.querySelectorAll("input, select, textarea")).some((c) => known.has(c))) return;
    if (list && ((el.parentElement && el.parentElement.closest('[role="combobox"]')) || (el.id && owned.has(el.id)) ||
                 !(el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")))) return;
    const s = ns.scan.labelSignals(el, ctx);
    const nearby = s.nearby || ns.scan.nearbyLabel(el);
    const label = L.firstNonEmpty(s.for, s.wrap, s.labels, s.labelledby, s.ariaLabel, nearby, s.legend);
    const box = list ? el : ctx.byId.get(el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "");
    const options = ns.scan.listOptions(box).map((o) => L.collapse(o.textContent)).filter(Boolean).map((t) => ({ value: t, text: t }));
    const r = base.rect(el);
    if (ns.fields.exclusionReason({ id: el.id || "", className: el.getAttribute("class") || "", label, kind: "select",
                                    offscreen: r.x + r.width <= 0 || r.y + r.height <= 0 })) return;
    const ref = ns.fields.makeRef({ id: el.id || "", path: "aria" + i }, taken);
    taken.add(ref);
    const many = Boolean(box) && box.getAttribute("aria-multiselectable") === "true";
    items.push({ el, entry: { el, members: [el] }, record: {
      ref, label: L.normalizeLabel(label), kind: options.length ? (many ? "multiselect" : "select") : "text", type: "combobox",
      required: L.isRequired({ ariaRequired: el.getAttribute("aria-required") || null, labelTexts: [label, s.labelledby] }),
      options, accept: "", multiple: many,
      signals: { label: L.normalizeLabel(s.for || s.wrap || s.labels || nearby), aria: L.normalizeLabel(s.labelledby || s.ariaLabel),
                 placeholder: "", name: "", id: el.id || "", autocomplete: "", legend: L.normalizeLabel(s.legend), section: "",
                 automation: "" } } });
  });
  // The main form area: the form (or the fields' common container) with the most application fields outside page chrome.
  const words = (x) => { const s = x.record.signals; return [x.record.label, s.aria, s.placeholder, s.name, s.id].join(" "); };
  const groups = new Map();
  for (const x of items) {
    const s = x.record.signals;
    if (x.el.closest(CHROME) || x.record.type === "search" || noise.test([words(x), s.autocomplete, s.automation].join(" "))) continue;
    const form = x.el.closest("form");
    if (!groups.has(form)) groups.set(form, []);
    groups.get(form).push(x);
  }
  const score = (xs) => [xs.some((x) => x.record.kind === "file" || resume.test(words(x))) ? 1 : 0,
    Math.min(3, xs.filter((x) => x.record.kind === "text" && identity.test(words(x))).length),
    xs.filter((x) => x.record.required).length, xs.length];
  const better = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] > b[i]; return false; };
  let best = null, top = null;
  for (const [form, xs] of groups) {
    const sc = score(xs);
    if (!top || better(sc, top)) { best = [form, xs]; top = sc; }
  }
  const scope = best ? best[0] || ns.gate.formScope(best[1].map((x) => x.el)).scope : null;
  for (const n of all("[data-jw-form]") || []) n.removeAttribute("data-jw-form");
  if (scope) scope.setAttribute("data-jw-form", "");
  const inside = (el) => { for (let n = el; n; n = n.parentNode || n.host) if (n === scope) return true; return false; };
  // A locator hint runner.find_control resolves to this control: its id, its name, its field wrapper's data-field-path.
  const ENTRY = '[role="combobox"], textarea, select, input:not([type="hidden"]):not([type="file"]):not([type="radio"]):not([type="checkbox"])';
  const entries = (n) => Array.from(n.querySelectorAll(ENTRY)).filter((c) => base.isVisible(c));
  const bare = (v) => [v, v.replace(/\[\]/g, "")];
  const noId = (v) => bare(v).every((w) => none(sel("id", w)));
  const noName = (v) => bare(v).every((w) => none(sel("name", w)));
  let seq = 0;
  for (const n of all('[data-field-path^="jw-"]') || []) seq = Math.max(seq, parseInt(n.getAttribute("data-field-path").slice(3), 10) || 0);
  const hintOf = (x) => {
    const { record, el, entry } = x;
    if (record.type === "buttons") {
      const cid = entry.container ? entry.container.getAttribute("id") : "";
      return cid && only(sel("id", cid), entry.container) ? cid : "";
    }
    if (record.kind === "radio" || (record.kind === "checkbox" && entry.members.length > 1)) return record.signals.name || "";
    const id = el.getAttribute("id") || "", name = el.getAttribute("name") || "";
    if (id && only(sel("id", id), el)) return id;
    if (name && noId(name) && (all(sel("name", name)) || [])[0] === el) return name;
    if (["file", "checkbox", "radio"].includes(record.kind)) return "";
    let box = null;
    for (let n = el.parentElement, d = 0; n && d < 5 && n !== document.body; n = n.parentElement, d++) {
      const mine = entries(n);
      if (mine.length !== 1 || mine[0] !== el) break;
      const p = n.getAttribute("data-field-path");
      if (p) return noId(p) && noName(p) && only(sel("data-field-path", p), n) ? p : "";
      box = box || n;
    }
    if (!box) return "";
    const p = "jw-" + (++seq);
    box.setAttribute("data-field-path", p);
    return p;
  };
  const out = scope ? items.filter((x) => inside(x.el)).map((x) => Object.assign({}, x.record, { hint: hintOf(x) })) : [];
  return { records: out, password: ns.gate.visiblePassword(document, dom), scope: Boolean(scope), url: String(location.href) };
}"""


@functools.lru_cache(maxsize=1)
def _script() -> str:
    """The extension's files and _SCAN_JS as one function. `globalThis` is shadowed so the files register on a private object."""
    try:
        parts = [(EXT_DIR / rel).read_text(encoding="utf-8") for rel in EXT_FILES]
    except OSError as e:
        raise RuntimeError(f"the page scanner is missing ({EXT_DIR} could not be read: {type(e).__name__})") from None
    return ("(arg) => {\nconst globalThis = {};\n" + "\n".join(parts) +
            "\nreturn (" + _SCAN_JS + ")(globalThis.JobwatchHelper, arg);\n}")


# ----------------------------------------------------------------------------------------------------------------- scan
def _question(fd: Dict[str, Any]) -> Question:
    """ext_plan.to_question with the locator the runner's fillers use: radios and checkbox groups by name and value (values
    differ from the visible text on most sites: see _on_page), Yes / No button pairs as a yes / no question."""
    q = ext_plan.to_question(fd)
    kind, texts, name = fd["kind"], [t for _v, t in fd["options"]], fd["signals"]["name"]
    if fd["type"] == "buttons":
        if len(texts) == 2 and {_opt.polarity(t) for t in texts} == {"yes", "no"} and _opt.bare_yes_no(texts):
            return dataclasses.replace(q, kind="bool", options=[], name=fd["hint"])
        return dataclasses.replace(q, name=fd["hint"])
    if kind == "radio":
        return dataclasses.replace(q, name=name, widget="radio") if name and texts else dataclasses.replace(q, kind="other")
    if kind == "checkbox" and len(texts) > 1:
        return dataclasses.replace(q, name=name, widget="checkboxes")
    return dataclasses.replace(q, name=fd["hint"])


def _navigation(fd: Dict[str, Any]) -> bool:
    """A row of buttons that moves through the form (Back / Next) is no question."""
    texts = [t for _v, t in fd["options"]]
    return fd["type"] == "buttons" and bool(texts) and all(
        _STEP_RE.search(t) or _FINAL_RE.search(t) or _SENDS_RE.search(t) or _NEVER_RE.search(t) for t in texts)


def questions_of(raw: Any) -> Form:
    """Pure: the scan's records -> Questions (Form.meta: "password" a visible password field, "application" a field only an
    application asks for (ext_plan._application_field), "values" group name -> {option text: input value}, "scope")."""
    raw = raw if isinstance(raw, dict) else {}
    fds = []
    for r in list(raw.get("records") or [])[:ext_plan.MAX_FIELDS]:
        try:
            fd = ext_plan._field(r)
        except ext_plan.BadPlan:
            continue
        fd["hint"] = str(r.get("hint") or "")[:200]
        if not _navigation(fd):
            fds.append(fd)
    ext_plan._relabel(fds)
    qs: List[Question] = []
    values: Dict[str, Dict[str, str]] = {}
    for fd in fds:
        q = _question(fd)
        if q.widget in ("radio", "checkboxes"):
            values[q.name] = {t: v for v, t in reversed(fd["options"])}
        qs.append(q)
    return Form(qs, {"password": raw.get("password") is True, "scope": raw.get("scope") is True, "values": values,
                     "application": any(ext_plan._application_field(fd) for fd in fds)})


def scan(page) -> Form:
    """The visible form controls of the page's main form area, one page.evaluate pass (see the module docstring)."""
    raw = page.evaluate(_script(), {"noise": ext_plan._NOISE_RE.pattern, "identity": ext_plan._IDENTITY_RE.pattern,
                                    "resume": ext_plan._RESUME_RE.pattern})
    return questions_of(raw)


def _on_page(fills: List[Fill], values: Dict[str, Dict[str, str]]) -> List[Fill]:
    """Radio and checkbox groups are chosen by input value (runner._fill_by_value): the planned option text -> its value."""
    out = []
    for f in fills:
        vals = values.get(f.name) if f.widget in ("radio", "checkboxes") else None
        if vals:
            f = dataclasses.replace(f, option=vals.get(f.option, f.option) if f.option else f.option,
                                    options=[vals.get(o, o) for o in f.options])
        out.append(f)
    return out


# ------------------------------------------------------------------------------------------------------------ the site
def same_site(url: str, start: str) -> bool:
    """May the page at `url` still be filled when it started at `start`: runner.vendor_page_ok's same origin / same host rule,
    else over https on the default port the same registrable site (a tenant host under shared hosting such as
    acme.wd5.myworkdayjobs.com is its own site)."""
    if runner.vendor_page_ok("", url, start):
        return True
    if _GARBLED.search(str(url or "")):
        return False
    scheme, host, port = runner._origin(url)
    there = runner._hostname(start)
    return scheme == "https" and port in (None, 443) and bool(host) and bool(there) and \
        runner._registrable(host) == runner._registrable(there)


def _listen(page, event: str, fn, on: bool) -> None:
    try:
        page.on(event, fn) if on else page.remove_listener(event, fn)
    except Exception:
        pass


def _blocked(page, text: str, titles: Tuple[str, ...] = (), before: str = "") -> Optional[Tuple[str, str]]:
    """A CAPTCHA, a code step or a security check on the page (runner._gate, `before` the page's text before a press; the
    security words, like the code words, where a site shows a check, runner._check_text with the job's `titles`, and after a
    press in the lines it brought)."""
    g = runner._gate(page, text, titles, before)
    if g == "challenge":
        return "NEEDS_HUMAN", runner.CAPTCHA_PAGE_NOTE
    if g == "code":
        return "NEEDS_HUMAN", CODE_NOTE
    if _SECURITY_RE.search(text or ""):
        new = runner._new_lines(text or "", before) if before else ""
        if _SECURITY_RE.search(new) or _SECURITY_RE.search(runner._check_text(page, text or "", titles, whole=not before)):
            return "NEEDS_HUMAN", SECURITY_NOTE
    return None


def _signed_out(form: Form, text: str) -> bool:
    return bool(form.meta.get("password")) or runner.classify_page(text, files=sum(q.kind == "file" for q in form)) == "login"


def _login_box(page, form: Form) -> bool:
    """A sign-in or create-account box rather than an application: its dialog or form says so in a heading (Sign in, Log in,
    Create an account, Enter the code, Verify your email), or it asks only for an email, a username, a phone or a code and its
    words say sign in, log in, password, account, verification code, one-time code or OTP, or its one identity field takes
    "Email or username" (a step asking only for your email and phone, with Next, is an application step). Job alert and
    newsletter boxes never count."""
    try:
        area = page.evaluate(_AREA_JS)
    except Exception:
        area = None
    area = area if isinstance(area, dict) else {}
    heads = [str(h) for h in area.get("heads") or [] if isinstance(h, str) and h]
    buttons = [str(b) for b in area.get("buttons") or [] if isinstance(b, str) and b]
    fields = [(q.kind, " ".join([q.label, q.name, str((q.hints or {}).get("autocomplete") or "")])) for q in form]
    return bool(form) and _login_shape(heads, str(area.get("text") or ""), buttons, fields)


def _login_shape(heads: List[str], text: str, buttons: List[str], fields: List[Tuple[str, str]]) -> bool:
    """The words and fields of one box -> a sign-in or create-account box (see _login_box); `fields`: (kind, words)."""
    if any(_NOT_LOGIN_RE.search(h) for h in heads):
        return False
    if any(_LOGIN_HEAD_RE.match(h) for h in heads):
        return True
    if not fields or len(fields) > 3 or _NOT_LOGIN_RE.search(text):
        return False
    if not all(kind == "text" and _LOGIN_FIELD_RE.search(words) for kind, words in fields):
        return False
    return bool(_LOGIN_WORDS_RE.search(" ".join([text] + heads + buttons)))


def _boxes(page) -> List[Tuple[List[str], str, List[str], List[Dict[str, Any]], List[Tuple[str, str]]]]:
    """Every dialog showing (_DIALOGS_JS): (heads, text, buttons, raw fields, (kind, words) of each field)."""
    try:
        boxes = page.evaluate(_DIALOGS_JS)
    except Exception:
        return []
    out = []
    for box in boxes if isinstance(boxes, list) else []:
        if not isinstance(box, dict):
            continue
        fields = [f for f in box.get("fields") or [] if isinstance(f, dict)]
        kinds = [("text" if str(f.get("type")) in ("text", "email", "tel", "input", "") else str(f.get("type")),
                  " ".join(str(f.get(k) or "") for k in ("label", "name", "auto"))) for f in fields]
        out.append(([str(h) for h in box.get("heads") or []], str(box.get("text") or ""),
                    [str(b) for b in box.get("buttons") or []], fields, kinds))
    return out


def _login_dialog(page) -> bool:
    """A dialog showing a password field or a sign-in or create-account box (_login_shape), whatever the scan made of it (a
    username-only box is no application field, so the scan finds no form there)."""
    for heads, text, buttons, fields, kinds in _boxes(page):
        if any(str(f.get("type")) == "password" for f in fields):
            return True
        if fields and _login_shape(heads, text, buttons, kinds):
            return True
    return False


def _verify_shape(heads: List[str], text: str, buttons: List[str], fields: List[Tuple[str, str]], any_code: bool = True) -> bool:
    """The words and fields of one box -> the owner's verification step: at most three fields, each a phone, an email or a
    code field (a country or dialling code beside them), and words about a code, an OTP, a one-time password, an SMS or text
    message, or verifying the number or email (_VERIFY_STEP_RE), or the soft words (_VERIFY_SOFT_RE: a verification link,
    confirming the number, a heading asking to confirm the email) in a box without checkboxes and without the application's
    final control (_FINAL_RE). Never a box with sign-in words (the sign-in rules decide those), a box headed as a job alert or
    newsletter box, or one with a postal or other ordinary code field. A box whose text also speaks of updates, alerts or
    interest counts only with the strong words (_VERIFY_STRONG_RE), and only those may hold consent checkboxes too. Without
    `any_code` a code field alone is not enough: the box must ask for the phone or email the code goes to."""
    words = _BENIGN_CODE_RE.sub(" ", " ".join(list(heads) + [text] + list(buttons)))
    strong = bool(_VERIFY_STRONG_RE.search(words))
    soft = not any(_FINAL_RE.search(b) for b in buttons) and \
        (bool(_VERIFY_SOFT_RE.search(words)) or any(_CONFIRM_MAIL_HEAD_RE.match(h) for h in heads))
    if not fields or len(fields) > 4 or any(_NOT_LOGIN_RE.search(h) for h in heads) \
            or (_NOT_LOGIN_RE.search(text) and not strong) or _SIGNIN_WORDS_RE.search(words):
        return False
    contact = code = boxes = 0
    for kind, w in fields:
        if kind == "text" and _CONTACT_FIELD_RE.search(w):
            contact += 1
        elif kind in ("text", "select") and _DIAL_FIELD_RE.search(w):
            continue
        elif kind == "text" and not _BENIGN_CODE_RE.search(w) and _CODE_FIELD_RE.search(w):
            code += 1
        elif kind == "checkbox" and strong:
            boxes += 1
        else:
            return False
    if not contact and not (code and any_code):
        return False
    if len(fields) - boxes > 3:
        return False
    return strong or soft or bool(_VERIFY_STEP_RE.search(words))


def _verify_word(heads: List[str], buttons: List[str]) -> str:
    """What VERIFY_NOTE names for a verification step: the button that would send the code, else its heading."""
    shown = [b for b in buttons if b and not _NEVER_RE.search(b)]
    pick = next((b for b in shown if _STEP_RE.search(b) or _FINAL_RE.search(b) or _VERIFY_RE.search(b)), "")
    return (pick or (shown[0] if shown else "") or next((h for h in reversed(heads) if h), "") or "Continue")[:80]


def _verify_box(page, form: Form, any_code: bool = True) -> str:
    """The form area (its dialog, else the form and the headings right above it) is the owner's verification step
    (_verify_shape): the words VERIFY_NOTE names, else ""."""
    if not form:
        return ""
    try:
        area = page.evaluate(_AREA_JS)
    except Exception:
        area = None
    area = area if isinstance(area, dict) else {}
    heads = [str(h) for h in area.get("heads") or [] if isinstance(h, str) and h]
    buttons = [str(b) for b in area.get("buttons") or [] if isinstance(b, str) and b]
    fields = [(q.kind, " ".join([q.label, q.name, str((q.hints or {}).get("autocomplete") or "")])) for q in form]
    return _verify_word(heads, buttons) if _verify_shape(heads, str(area.get("text") or ""), buttons, fields, any_code) else ""


def _verify_dialog(page) -> str:
    """A dialog showing that is the owner's verification step (_verify_shape, a code field alone counts): the words
    VERIFY_NOTE names, else ""."""
    for heads, text, buttons, _fields, kinds in _boxes(page):
        if _verify_shape(heads, text, buttons, kinds):
            return _verify_word(heads, buttons)
    return ""


def titled(text: Any, title: Any) -> bool:
    """Does a heading's text hold the job's title (at least 3 letters)?"""
    own = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    return len(own) >= 3 and own in re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _title_of(job: Any) -> str:
    return str((job.get("title") if isinstance(job, dict) else getattr(job, "title", "")) or "")


def _chrome(b, title: str = "") -> bool:
    """Is the control in the page's chrome (_PAGE_CHROME_JS): a top bar holds the job's own control only when one of its h1
    headings holds the job's `title`."""
    v = b.evaluate(_PAGE_CHROME_JS)
    if isinstance(v, list):
        return not any(titled(h, title) for h in v)
    return bool(v)


def _scope(page):
    loc = page.locator("[data-jw-form]")
    return loc.first if loc.count() else page.locator("body")


def _button_text(b) -> str:
    try:
        return re.sub(r"\s+", " ", b.inner_text(timeout=runner.ACTION_TIMEOUT_MS) or b.get_attribute("value") or
                      b.get_attribute("aria-label") or "").strip()
    except Exception:
        return ""


def _usable(b, title: str = "") -> bool:
    try:
        if not (b.is_visible() and b.is_enabled()) or b.get_attribute("aria-disabled") == "true":
            return False
    except Exception:
        return False
    try:
        return not _chrome(b, title)
    except Exception:
        return True


def _aria(b) -> str:
    try:
        return str(b.get_attribute("aria-label") or "")
    except Exception:
        return ""


def _buttons(scope, rx, title: str = "") -> List[Tuple[Any, str]]:
    loc = scope.get_by_role("button", name=rx)
    out = []
    for i in range(min(loc.count(), 20)):
        b = loc.nth(i)
        text = _button_text(b)
        if text and not _NEVER_RE.search(text) and _usable(b, title):
            out.append((b, text))
    return out


def _areas(scope) -> List[Any]:
    """Where the form's own buttons may be: the form area, then the dialog holding it (a modal's footer)."""
    try:
        box = scope.locator("xpath=ancestor::*[@role='dialog' or @aria-modal='true' or self::dialog][1]")
        return [scope, box.first] if box.count() else [scope]
    except Exception:
        return [scope]


def _final_button(scope, any_word: bool = True, title: str = "") -> Tuple[Any, str]:
    """The form's own Submit: a button named "Submit ..." (runner.SUBMIT_RE), else one whose whole name is a final phrasing
    (_FINAL_RE: "Submit application", "Send application", "Apply now", "Finish application", "Review and submit"; without
    `any_word`, outside a form area the scan found, only those that say submit); never one with a code or verification word
    ("Send OTP", "Submit code") and never one that leaves or undoes the form."""
    def final(t: str, b) -> bool:
        return not any(_CODE_WORDS_RE.search(w) for w in (t, _aria(b))) and (any_word or bool(_SUBMIT_ANY_RE.search(t)))
    for box in _areas(scope):
        for rx in (runner.SUBMIT_RE, _FINAL_RE):
            found = [(b, t) for b, t in _buttons(box, rx, title) if final(t, b)]
            if found:
                return found[-1]
    return None, ""


def _step_button(scope, title: str = "") -> Tuple[Any, str]:
    """Next / Continue / Review / Save and continue in the form area (or its dialog); never one whose words say submit, send or
    apply, or a code or verification word, or that leaves for other jobs or pages."""
    for box in _areas(scope):
        found = [(b, t) for b, t in _buttons(box, _STEP_RE, title)
                 if not any(_SENDS_RE.search(w) or _CODE_WORDS_RE.search(w) or _LEAVES_RE.search(w) for w in (t, _aria(b)))]
        if found:
            return found[0]
    return None, ""


def _verify_control(scope, title: str = "") -> str:
    """The words of a code or verification button or link showing in the form area or its dialog (_VERIFY_RE: "Send OTP",
    "Get code", "Resend", "Verify phone"), else "": an emailed or texted code is the owner's step."""
    for box in _areas(scope):
        for role in ("button", "link"):
            try:
                loc = box.get_by_role(role, name=_VERIFY_RE)
                found = [loc.nth(i) for i in range(min(loc.count(), 10))]
            except Exception:
                continue
            for b in found:
                text = _button_text(b) or _aria(b)
                if text and _VERIFY_RE.search(text) and _shows(b):
                    try:
                        if _chrome(b, title):
                            continue
                    except Exception:
                        pass
                    return text[:80]
    return ""


def is_verify_note(note: Any) -> bool:
    """A note naming a code or verification control in the form (VERIFY_NOTE, also inside PRESSED_THEN_NOTE): the job's own
    step, no site pause."""
    return VERIFY_NOTE.split("{", 1)[0][len("missing: "):] in str(note or "")


def _kept(note: str) -> str:
    """A NEEDS_HUMAN note after a step was pressed: it says so (STEP_KEPT), before a "missing: ... [kinds]" note's kinds."""
    m = re.match(r"^(missing:.*?)(\s*\[[^\]]*\])\s*$", str(note or ""), re.S)
    return f"{m.group(1)} ({STEP_KEPT}){m.group(2)}" if m else f"{note} ({STEP_KEPT})"


def _shows(b) -> bool:
    try:
        return bool(b.is_visible())
    except Exception:
        return False


def _settled(page) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(SETTLE_MS)
    runner._settle(page)


def _practice_note() -> str:
    from ..engine import PRACTICE_NOTE   # here, not at the top: the engine imports the lanes that import this module
    return PRACTICE_NOTE


def _quiet(level: str, message: str) -> None:
    pass


def _marker(on_record, url: str, final: bool = False) -> bool:
    """The "submitting" record, right before the one press (`final`: the form's Submit; any other press carries
    PRESSED_CONTROL_NOTE): False (returned or raised) means it was not stored."""
    if on_record is None:
        return True
    data = {"url": url, "final": True} if final else {"url": url, "final": False, "note": PRESSED_CONTROL_NOTE}
    try:
        return on_record("submitting", data) is not False
    except Exception:
        return False


def _key(q: Question) -> Tuple[str, str, str]:
    return q.name, q.label, q.kind


# ---------------------------------------------------------------------------------------------------------- apply_page
def apply_page(page, job: Any, answers: Dict[str, Any], *, auto_submit: bool, practice: bool,
               on_event: Optional[Callable[[str, str], None]], on_record: Optional[Callable[[str, Any], None]],
               should_stop: Optional[Callable[[], bool]], max_steps: int = MAX_STEPS, expected_url: str = "",
               before_text: str = "", store: Any = None) -> Tuple[str, str]:
    """Fill the application showing on `page` (already open on the job's site) and, only with auto_submit, nothing missing,
    every field verified and the page still on the job's site (`expected_url`, else the page it started on), walk its steps and
    submit it. Practice and review mode fill the page that shows and press nothing. Returns (APP_STATUS, note); never raises.
    on_record: "answers" (record.answer_row lines), "submitting" right before every press of a step or the final control
    (False / raising: not pressed), "confirmation". store: required questions a plan misses are first answered from the
    owner's data or by their AI model (ai.answer.plan_again)."""
    on_event = on_event or _quiet
    start = str(expected_url or getattr(page, "url", "") or "")
    watch = runner._Watch(lambda addr: same_site(addr, start), "")
    watch.current = page

    def nav(frame) -> None:
        watch._nav(page, frame)
    _listen(page, "framenavigated", nav, True)
    sent = runner._Watch(lambda addr: True, "")       # every form request from the run's first marker on
    sent.current = page
    state = {"pressed": False, "stepped": False, "sent": sent, "before": str(before_text or ""), "store": store}
    try:
        return _apply(page, job, answers or {}, watch, state, bool(auto_submit) and not practice, bool(practice), on_event,
                      on_record, should_stop, max(1, int(max_steps)))
    except runner._Moved as gone:
        return gone.args[0]
    except runner._Stopped:
        if state["pressed"]:
            return "UNCONFIRMED", STOPPED_AFTER_NOTE
        if state["stepped"]:
            return "UNCONFIRMED", STEP_STOPPED_NOTE
        on_event("warn", runner.STOPPED_NOTE)
        return "ERROR", runner.STOPPED_NOTE
    except Exception as e:
        from .. import diagnostics
        diagnostics.log_exception("generic apply", e)
        if state["pressed"]:
            return "UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE
        if state["stepped"]:
            return "UNCONFIRMED", STEP_STOPPED_NOTE
        on_event("error", f"{type(e).__name__}: {e}")
        return "ERROR", f"{type(e).__name__}: {str(e)[:200]}"
    finally:
        _listen(page, "framenavigated", nav, False)
        _listen(page, "request", watch._request, False)
        _listen(page, "request", sent._request, False)


def _apply(page, job, answers, watch, state, submit: bool, practice: bool, on_event, on_record, should_stop,
           max_steps: int) -> Tuple[str, str]:
    rows: List[Dict[str, Any]] = []
    title = _title_of(job)
    planned: set = set()
    filled_any = False

    emitted = [False]

    def flush() -> None:
        if rows and not emitted[0]:
            emitted[0] = True
            runner._emit(on_record, "answers", list(rows))

    def finish(status: str, note: str, asks: bool = False) -> Tuple[str, str]:
        """`asks`: the run stops for the owner (a question, a code step). After a step was pressed with no form request since
        the first marker, nothing was sent: the plain note and the "nothing_sent" record; else the note says a step was sent."""
        flush()
        if status == "NEEDS_HUMAN" and state["stepped"] and not state["pressed"]:
            if asks and not state["sent"].sent():
                runner._emit(on_record, "nothing_sent", {"url": str(getattr(page, "url", "") or ""), "why": "form"})
            else:
                note = _kept(note)
        if status == "UNCONFIRMED":
            return runner._unconfirmed(page, on_record, note)       # its small picture for the record (proof.py)
        return status, note

    def guard() -> None:
        here = str(getattr(page, "url", "") or "")
        bad = watch.left or ("" if watch.ok(here) else (here or "a page that did not load"))
        if bad:
            where = runner._hostname(bad) or bad[:80]
            on_event("warn", f"the page moved to another site ({where}): left for you, nothing more was filled")
            raise runner._Moved(finish("NEEDS_HUMAN", runner.MOVED_NOTE.format(host=where)))

    pressed_step: Optional[Tuple[Any, str]] = None
    pressed_text = state["before"]      # the page's text right before the last press (what that press brought is new)
    for step in range(1, max_steps + 1):
        runner._check_stop(should_stop)
        guard()
        runner._settle(page)
        text = runner._body(page) or ""
        blocked = _blocked(page, text, runner._titles_of(job), pressed_text)
        if blocked and blocked[1] != CODE_NOTE:
            on_event("warn", f"the page shows a check only you may pass: left for you ({blocked[1]})")
            return finish(*blocked)
        form = scan(page)
        out = _signed_out(form, text)
        # A box that asks only for a phone, an email or a code and speaks of sending a code is the owner's step: nothing is
        # typed or pressed there (a code box alone counts only after a step of this run was pressed).
        word = "" if out else _verify_box(page, form, any_code=state["stepped"])
        if word:
            on_event("warn", f"the form asks to send a code to your phone or email ('{word}'): left for you, nothing was typed")
            return finish("NEEDS_HUMAN", VERIFY_NOTE.format(button=word), asks=True)
        if blocked:
            on_event("warn", f"the page shows a check only you may pass: left for you ({blocked[1]})")
            return finish(*blocked)
        if out or _login_box(page, form):
            host = runner._hostname(getattr(page, "url", "") or "") or "the site"
            on_event("warn", f"{host} shows a sign-in page: left for you, nothing was typed")
            return finish("NEEDS_HUMAN", SIGNED_OUT_NOTE.format(host=host))
        sig = (str(getattr(page, "url", "") or ""), tuple(_key(q) for q in form))
        if pressed_step is not None and sig == pressed_step[0]:
            m = runner.FORM_ERROR_RE.search(text)
            return finish("NEEDS_HUMAN", STUCK_NOTE.format(button=pressed_step[1], error=f" ({m.group(0)})" if m else ""))
        if not form and not filled_any:
            if runner.ALREADY_RE.search(text):
                return finish("SKIPPED", "the page says you already applied")
            if runner.CLOSED_RE.search(text):
                return finish("SKIPPED", runner.CLOSED_NOTE)
        for _round in range(MAX_ROUNDS):
            fresh = [q for q in form if _key(q) not in planned]
            if not fresh:
                break
            planned.update(_key(q) for q in fresh)
            plan = build_plan(job, answers, questions=fresh)
            if plan.missing and state.get("store") is not None:
                from ..ai import answer as _ai
                plan, answers = _ai.plan_again(state["store"], job, plan, answers,
                                               lambda more, fresh=fresh: build_plan(job, more, questions=fresh))
            if plan.missing:
                labels = "; ".join(q.label[:50] for q in plan.missing)
                cats = ", ".join(sorted({plan.why.get(q.label, "unknown question") for q in plan.missing}))
                rows += record.fill_rows(plan.fills) + [record.missing_row(q.label, plan.why.get(q.label, "")) for q in plan.missing]
                on_event("alert", f"{len(plan.missing)} required question(s) need your answer: {labels}")
                return finish("NEEDS_HUMAN", f"missing: {labels} [{cats}]", asks=True)
            host = runner._hostname(getattr(page, "url", "") or "")
            places = [f for f in plan.fills if (f.context or {}).get("city")]
            for f in places:
                f.context["remembered"] = {q: _answers.remembered_place(answers, host, q) for q in location.queries(f.context)}
            results: Dict[str, str] = {}
            failed = runner._fill_all(page, _on_page(plan.fills, form.meta.get("values") or {}), on_event, strict=submit,
                                      results=results, guard=guard)
            for f in places:
                for q, option in (f.context.get("chosen") or {}).items():
                    try:
                        _answers.remember_place(host, q, option)
                    except Exception:
                        pass
            rows += record.fill_rows(plan.fills, results)
            filled_any = filled_any or bool(plan.fills)
            if failed:
                on_event("warn", f"{len(failed)} field(s) could not be filled: left for you, not submitted")
                return finish("NEEDS_HUMAN", f"missing: {'; '.join(failed)} [unfilled field]")
            runner._check_stop(should_stop)
            guard()
            form = scan(page)
        text = runner._body(page) or ""
        blocked = _blocked(page, text, runner._titles_of(job), pressed_text)
        if blocked:
            on_event("warn", f"a check showed while filling: left for you ({blocked[1]})")
            return finish(*blocked)
        scoped = bool(form.meta.get("scope"))
        if not scoped and pressed_step is None:
            return finish("NEEDS_HUMAN", NO_FORM_NOTE)    # never a button of a page that holds no form (the posting's Apply)
        if form.meta.get("password") or (form and _login_box(page, form)):
            host = runner._hostname(getattr(page, "url", "") or "") or "the site"
            on_event("warn", f"{host} shows a sign-in box: left for you, nothing was pressed")
            return finish("NEEDS_HUMAN", SIGNED_OUT_NOTE.format(host=host))
        scope = _scope(page)
        if not submit:          # practice and review mode press nothing of the form: any press may send it
            last = _final_button(scope, any_word=scoped, title=title)[0] is not None
            if practice:
                on_event("info", "practice: this page is filled; jobwatch presses nothing of the form in practice")
                return finish("FILLED", _practice_note())
            on_event("info", "this page is filled; " + ("Submit is left for you" if last else
                                                         "the next steps and Submit are left for you"))
            return finish("FILLED", FILLED_NOTE if last else FIRST_PAGE_NOTE)
        word = _verify_control(scope, title)
        if word:
            on_event("warn", f"the form asks to send a code ('{word}'): left for you, nothing was pressed")
            return finish("NEEDS_HUMAN", VERIFY_NOTE.format(button=word), asks=True)
        btn, name = _final_button(scope, any_word=scoped, title=title)
        if btn is not None:
            return _submit(page, scope, btn, name, watch, state, on_event, on_record, should_stop, finish, flush, guard,
                           runner._titles_of(job))
        nxt, name = _step_button(scope, title)
        if nxt is None:
            return finish("NEEDS_HUMAN", NO_CONTROL_NOTE if form or filled_any else NO_FORM_NOTE)
        blank = runner._empty_required(scope, [], before_submit=True)
        if blank:
            on_event("warn", f"{len(blank)} required field(s) are still empty: left for you")
            return finish("NEEDS_HUMAN", f"missing: {'; '.join(blank)} [unfilled field]")
        pressed_step = ((str(getattr(page, "url", "") or ""), tuple(_key(q) for q in form)), name)
        runner._check_stop(should_stop)
        guard()
        if not _marker(on_record, str(getattr(page, "url", "") or "")):      # a step may send the form too
            on_event("warn", f"the application log could not be written before '{name}': left for you, not pressed")
            return finish("NEEDS_HUMAN", STEP_MARKER_NOTE.format(button=name))
        if not state["sent"].form_url:
            state["sent"].arm(str(getattr(page, "url", "") or ""))
        state["stepped"] = True
        pressed_text = state["before"] = text
        on_event("info", f"step {step}: pressing '{name}'")
        try:
            nxt.click(timeout=runner.ACTION_TIMEOUT_MS)
        except Exception as e:
            on_event("warn", f"'{name}' could not be pressed ({type(e).__name__}): left for you")
            return finish("NEEDS_HUMAN", STEP_NOT_PRESSED_NOTE.format(button=name))
        _settled(page)
        guard()
        after = runner._body(page) or ""
        if runner.SUCCESS_RE.search(after) and not runner.SUCCESS_RE.search(text):
            on_event("warn", f"'{name}' sent the application: check the site")
            return finish("UNCONFIRMED", STEP_SENT_NOTE.format(button=name))
    return finish("NEEDS_HUMAN", TOO_MANY_STEPS_NOTE.format(n=max_steps))


def _submit(page, scope, btn, name: str, watch, state, on_event, on_record, should_stop, finish, flush,
            guard, titles: Tuple[str, ...] = ()) -> Tuple[str, str]:
    blank = runner._empty_required(scope, [], before_submit=True)
    if blank:
        on_event("warn", f"{len(blank)} required field(s) are empty right before Submit: left for you, not submitted")
        return finish("NEEDS_HUMAN", f"missing: {'; '.join(blank)} [unfilled field]")
    before = runner._body(page) or ""
    blocked = _blocked(page, before, titles, state.get("before", ""))      # what the last press brought, not the site's chrome
    if blocked:
        return finish(*blocked)
    runner._check_stop(should_stop)
    guard()
    start_url = str(getattr(page, "url", "") or "")
    flush()
    if not _marker(on_record, start_url, final=True):
        on_event("warn", "the application log could not be written before Submit: left for you, not submitted")
        return finish("NEEDS_HUMAN", MARKER_NOTE)
    watch.arm(start_url)
    state["pressed"] = True
    on_event("info", f"every required field is answered and filled; pressing '{name}'")
    try:
        btn.click(timeout=runner.ACTION_TIMEOUT_MS, no_wait_after=True)
    except Exception as e:
        try:
            moved = (getattr(page, "url", "") or "") != start_url
        except Exception:
            moved = True
        if watch.sent() or moved or not _shows(btn):
            on_event("warn", f"pressing '{name}' failed ({type(e).__name__}) after the form may have been sent")
            return finish("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE)
        on_event("warn", f"pressing '{name}' failed ({type(e).__name__}) and nothing was sent: left for you")
        return finish("NEEDS_HUMAN", runner.SUBMIT_NOT_CLICKED_NOTE)
    try:
        outcome = runner.wait_for_outcome(page, runner.SUBMIT_WAIT_S, on_event, start_url, "", bool(runner.SUCCESS_RE.search(before)),
                                          stop_on_gate=True, should_stop=should_stop, start_text=before, watch=watch,
                                          titles=titles)
    except runner._Stopped:
        return finish("UNCONFIRMED", STOPPED_AFTER_NOTE)
    if outcome == "success":
        runner._confirmed(page, on_record)
        return finish("SUBMITTED", SENT_NOTE)
    if outcome == "challenge":
        return finish("NEEDS_HUMAN", "missing: a CAPTCHA challenge showed after Submit; open the site and finish the application "
                                     "yourself [captcha]")
    if outcome == "code":
        return finish("NEEDS_HUMAN", "missing: a security code step showed after Submit; open the site and finish the "
                                     "application yourself [code]")
    if outcome == "errors":
        m = runner.FORM_ERROR_RE.search(runner._body(page) or "")
        shown = m.group(0) if m else "a form error"
        on_event("warn", f"the form shows an error after Submit ({shown}): left for you, not pressed again")
        return finish("NEEDS_HUMAN", f"submit not confirmed: the form shows an error after Submit ({shown}); check the site")
    if outcome != "closed" and (_shows(btn) or runner._gate(page, runner._body(page) or "", titles, before)):
        return finish("NEEDS_HUMAN", "submit not confirmed: the form is still showing; check the site")
    on_event("alert", "Submitted, but no confirmation was seen. Check the site before applying again.")
    return finish("UNCONFIRMED", UNSEEN_NOTE)


# ------------------------------------------------------------------------------------------------------------ one_click
def _success_count(text: str) -> int:
    return len(runner.SUCCESS_RE.findall(text or ""))


def _notices(page) -> str:
    """The short status and alert messages showing on the page (a toast "Applied", "Application sent"), never a form's text."""
    out: List[str] = []
    try:
        loc = page.locator(_NOTICE_CSS)
        for i in range(min(loc.count(), 10)):
            n = loc.nth(i)
            if n.is_visible():
                t = re.sub(r"\s+", " ", n.inner_text(timeout=runner.ACTION_TIMEOUT_MS) or "").strip()
                if t and len(t) <= 200:
                    out.append(t)
    except Exception:
        pass
    return "\n".join(out)


def _applied_count(page, text: str) -> int:
    """The site's own words that it applied: success wording anywhere (runner.SUCCESS_RE), "applied" only in a status or alert
    message (never a question such as "Have you applied here before?")."""
    return _success_count(text) + len(_APPLIED_RE.findall(_notices(page)))


def _handle_text(handle) -> str:
    try:
        return str(handle.evaluate("e => e.isConnected ? (e.innerText || e.value || '') : ''") or "")
    except Exception:
        return ""


def _tab_address(tab) -> str:
    """A new tab's address once it has one ("" while it is still blank)."""
    try:
        tab.wait_for_load_state("domcontentloaded", timeout=5000)
    except Exception:
        pass
    there = str(getattr(tab, "url", "") or "")
    return "" if there in ("", "about:blank") else there


def _after_press(got: Tuple[str, str], sent: bool) -> Tuple[str, str]:
    """After Apply was pressed the site may already have applied: a NEEDS_HUMAN keeps the UNCONFIRMED marker's status (with
    what the site showed), except a sign-in box or another site's page when no form request went out (nothing was sent). A
    form that opened with no form request is one_click's own case (the "nothing_sent" record)."""
    status, note = got
    if status != "NEEDS_HUMAN":
        return got
    if not sent and (SIGNED_OUT_RE.match(note or "") or note.startswith(runner.MOVED_NOTE.split("{", 1)[0])):
        return got
    what = re.sub(r"^missing:\s*", "", str(note or "")).strip()
    return "UNCONFIRMED", PRESSED_THEN_NOTE.format(what=what)


def one_click(page, button, *, auto_submit: bool, practice: bool, on_record: Optional[Callable[[str, Any], None]],
              on_event: Optional[Callable[[str, str], None]], should_stop: Optional[Callable[[], bool]], job: Any = None,
              answers: Optional[Dict[str, Any]] = None, expected_url: str = "",
              same: Optional[Callable[[], bool]] = None, seen: Optional[Dict[str, str]] = None,
              store: Any = None) -> Tuple[str, str]:
    """A site that applies with the profile stored on it when its Apply button is pressed: that press is the Submit. Practice or
    not auto_submit: FILLED (ready for you), never pressed. Auto: `same` (when given) looks again right before the press that
    it is still the job's one Apply control (else nothing is pressed); the "submitting" record, one press of that element, then
    a form that opens goes to apply_page first (needs `job` and `answers`; a sign-in box there: signed out); else SUBMITTED only
    on the site's own confirmation (success wording, an "applied" status message, or the pressed button now saying Applied)
    after a form request; else UNCONFIRMED. A NEEDS_HUMAN after the press is UNCONFIRMED (_after_press) unless no form request
    went out and only a form (apply_page then pressed nothing) or a sign-in box showed: then the "nothing_sent" record ({"url",
    "why": "form" | "sign-in"}) follows and the result stays as it is. A press that opens a new tab: on the job's site
    (`expected_url`, else this page's) it is read the same way; on another site nothing is typed there (NEEDS_HUMAN naming the
    host, UNCONFIRMED when a form request went out). `seen` (when given) gets "left": the other site's address the press led
    to with no form request. Never raises."""
    on_event = on_event or _quiet
    try:
        blocked = _blocked(page, runner._body(page) or "", runner._titles_of(job))
    except Exception:
        blocked = None
    if blocked:
        return blocked
    if practice:
        return "FILLED", f"{_practice_note()}; {READY_NOTE}"
    if not auto_submit:
        return "FILLED", READY_NOTE
    start = str(expected_url or getattr(page, "url", "") or "")
    watch = runner._Watch(lambda addr: same_site(addr, start), "")
    watch.current = page
    title = _title_of(job)

    def nav(frame) -> None:
        watch._nav(page, frame)
    tabs: List[Any] = []
    here = page                         # the page the press led to: this one, or a new tab on the same site

    def on_tab(tab) -> None:
        tabs.append(tab)

    def tab_nav(frame) -> None:
        watch._nav(here, frame)

    def unlisten(requests: bool = True) -> None:
        _listen(page, "framenavigated", nav, False)
        _listen(page, "popup", on_tab, False)
        if here is not page:
            _listen(here, "framenavigated", tab_nav, False)
        if requests:
            _listen(page, "request", watch._request, False)
            _listen(here, "request", watch._request, False)

    def moved(where: str, there: str) -> Tuple[str, str]:
        if watch.sent():
            return "UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE
        if seen is not None:
            seen["left"] = there
        return "NEEDS_HUMAN", runner.MOVED_NOTE.format(host=where)

    def unsent(got: Tuple[str, str], why: str) -> Tuple[str, str]:
        """Only a form or a sign-in box showed after the press: with no form request seen, the press sent nothing."""
        if watch.sent():
            return _after_press(got, True)
        runner._emit(on_record, "nothing_sent", {"url": str(getattr(here, "url", "") or ""), "why": why})
        return got
    _listen(page, "framenavigated", nav, True)
    _listen(page, "popup", on_tab, True)
    pressed = False
    try:
        _script()                       # the scanner a press that opens a form needs, read before anything is pressed
        runner._check_stop(should_stop)
        if not _usable(button, title):
            return "NEEDS_HUMAN", NOT_PRESSED_NOTE
        before = runner._body(page) or ""
        blocked = _blocked(page, before, runner._titles_of(job))
        if blocked:
            return blocked
        if same is not None and not same():
            on_event("warn", "the Apply button changed on the page right before it was pressed: left for you, nothing pressed")
            return "NEEDS_HUMAN", CHANGED_NOTE
        if not _usable(button, title):
            return "NEEDS_HUMAN", NOT_PRESSED_NOTE
        try:
            handle = button.element_handle(timeout=runner.ACTION_TIMEOUT_MS)
        except Exception:
            handle = None
        label = (_handle_text(handle) if handle is not None else "") or _button_text(button)
        said_before = _applied_count(page, before)
        url = str(getattr(page, "url", "") or "")
        if not _marker(on_record, url):
            on_event("warn", "the application log could not be written before Apply: left for you, not pressed")
            return "NEEDS_HUMAN", MARKER_NOTE
        watch.arm(url)
        pressed = True
        on_event("info", f"pressing the site's '{label.strip() or 'Apply'}' button")
        try:
            (handle if handle is not None else button).click(timeout=runner.ACTION_TIMEOUT_MS, no_wait_after=True)
        except Exception as e:
            if watch.sent() or (getattr(page, "url", "") or "") != url:
                return "UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE
            on_event("warn", f"pressing Apply failed ({type(e).__name__}) and nothing was sent")
            return "NEEDS_HUMAN", NOT_PRESSED_NOTE
        end, first_seen, said = time.monotonic() + runner.SUBMIT_WAIT_S, {}, False
        while time.monotonic() < end:
            runner._check_stop(should_stop)
            there = _tab_address(tabs[0]) if tabs and here is page else ""
            if there:
                where = runner._hostname(there) or there[:80]
                if not same_site(there, start):
                    on_event("warn", f"pressing Apply opened {where} in a new tab: left for you, nothing was typed there")
                    return moved(where, there)
                on_event("info", f"pressing Apply opened a new tab on {where}: reading it")
                here = watch.current = tabs[0]
                _listen(here, "framenavigated", tab_nav, True)
                _listen(here, "request", watch._request, True)
            text = runner._body(here)
            if text is None:
                break
            form = None
            blocked = _blocked(here, text, runner._titles_of(job), before)
            if blocked and blocked[1] != CODE_NOTE:     # a CAPTCHA or security check first, as in apply_page: the site pauses
                return _after_press(blocked, watch.sent())
            word = "" if watch.left else _verify_dialog(here)
            if not word and not watch.left:
                form = scan(here)
                word = _verify_box(here, form)
            if word:        # the press showed a step that sends a code: the owner's, before the code wording or sign-in rules
                on_event("warn", f"pressing Apply showed a step that sends a code ('{word}'): left for you, nothing was typed")
                return unsent(("NEEDS_HUMAN", VERIFY_NOTE.format(button=word)), "form")
            if blocked:
                return _after_press(blocked, watch.sent())
            if watch.left:
                return moved(runner._hostname(watch.left) or watch.left[:80], watch.left)
            if _login_dialog(here):
                host = runner._hostname(getattr(here, "url", "") or "") or "the site"
                on_event("warn", f"pressing Apply showed a sign-in box on {host}: left for you, nothing was typed")
                return unsent(("NEEDS_HUMAN", SIGNED_OUT_NOTE.format(host=host)), "sign-in")
            form = form if form is not None else scan(here)
            if form.meta.get("application") or form.meta.get("password"):
                if _signed_out(form, text) or _login_box(here, form):
                    host = runner._hostname(getattr(here, "url", "") or "") or "the site"
                    on_event("warn", f"pressing Apply showed a sign-in box on {host}: left for you, nothing was typed")
                    return unsent(("NEEDS_HUMAN", SIGNED_OUT_NOTE.format(host=host)), "sign-in")
                if job is None:
                    return unsent(("NEEDS_HUMAN", FORM_OPENED_NOTE), "form")
                on_event("info", "pressing Apply opened a form: filling it")
                marked: List[bool] = []
                cleared: List[bool] = []

                def mark(kind: str, data: Any) -> Any:
                    # apply_page's "nothing_sent" covers the presses since its own first marker; this run's first press was
                    # Apply, so it stands only while no form request went out since that press
                    if kind == "nothing_sent":
                        cleared.append(not watch.sent())
                        if watch.sent():
                            return None
                    got = on_record(kind, data) if on_record is not None else None
                    if kind == "submitting" and got is not False:
                        marked.append(True)
                    return got
                if watch.sent():
                    unlisten()
                    return _after_press(apply_page(here, job, answers or {}, auto_submit=auto_submit, practice=practice,
                                                   on_event=on_event, on_record=mark, should_stop=should_stop,
                                                   expected_url=start, before_text=before, store=store), True)
                unlisten(requests=False)        # a request while the form is filled still counts as sent
                got = apply_page(here, job, answers or {}, auto_submit=auto_submit, practice=practice, on_event=on_event,
                                 on_record=mark, should_stop=should_stop, expected_url=start,
                                 before_text=before, store=store)
                if cleared:
                    return got if cleared[0] or got[0] != "NEEDS_HUMAN" else (got[0], _kept(got[1]))
                if marked or got[0] in ("SUBMITTED", "UNCONFIRMED"):
                    return got                  # it pressed a step or Submit after its own marker: its outcome stands
                return unsent(got, "form")
            now = _handle_text(handle) if handle is not None else ""
            if _applied_count(here, text) > said_before or (now and now.strip() != label.strip() and _APPLIED_RE.search(now)):
                said = True
                if watch.after_request(first_seen):
                    runner._confirmed(here, on_record)
                    return "SUBMITTED", ONE_CLICK_SENT_NOTE
            time.sleep(runner.POLL_S)
        on_event("alert", "Apply was pressed, but no confirmation was seen. Check the site.")
        return "UNCONFIRMED", ONE_CLICK_QUIET_NOTE if said else ONE_CLICK_UNSEEN_NOTE
    except runner._Stopped:
        return ("UNCONFIRMED", STOPPED_AFTER_NOTE) if pressed else ("ERROR", runner.STOPPED_NOTE)
    except Exception as e:
        from .. import diagnostics
        diagnostics.log_exception("one-click apply", e)
        return ("UNCONFIRMED", runner.SUBMIT_MAYBE_SENT_NOTE) if pressed else ("ERROR", f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        unlisten()
