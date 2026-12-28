"""Why an application did not finish without the user, and how much of its form was answered.

Every attempt that ends (extension result or server runner) becomes one `apply_attempts` row: a list of reason codes from the
closed set below, the required-field and all-field coverage, the ATS vendor and the time. Nothing from the user's profile,
answers or the page text is kept; the only free text is the label of a required question jobwatch did not recognise, cut to
MAX_QUESTION characters, so the long tail can be turned into saved rules. Recording never raises: statistics must not break applying.

Reason codes: missing_required:<category> (a required question without a confident answer; the category is the resolver's
`Plan.categories` key), captcha, emailed_code, review_mode, unconfirmed_fill, no_matching_option, file_missing, off_limits_site,
site_not_automated, no_form_found, no_submit_button, no_confirmation, timeout, no_browser, other.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .. import record
from ..apply import runner
from ..dedupe import ats_triple
from .queue import off_limits, off_limits_url

MISSING = "missing_required:"
UNKNOWN_QUESTION = "unknown question"
CAPTCHA, EMAILED_CODE, REVIEW_MODE, UNCONFIRMED_FILL = "captcha", "emailed_code", "review_mode", "unconfirmed_fill"
NO_MATCHING_OPTION, FILE_MISSING, OFF_LIMITS_SITE = "no_matching_option", "file_missing", "off_limits_site"
SITE_NOT_AUTOMATED, NO_FORM_FOUND, NO_SUBMIT_BUTTON = "site_not_automated", "no_form_found", "no_submit_button"
NO_CONFIRMATION, TIMEOUT, NO_BROWSER, OTHER = "no_confirmation", "timeout", "no_browser", "other"
FIXED_CODES = (CAPTCHA, EMAILED_CODE, REVIEW_MODE, UNCONFIRMED_FILL, NO_MATCHING_OPTION, FILE_MISSING, OFF_LIMITS_SITE,
               SITE_NOT_AUTOMATED, NO_FORM_FOUND, NO_SUBMIT_BUTTON, NO_CONFIRMATION, TIMEOUT, NO_BROWSER, OTHER)
MAX_QUESTION = 120
MAX_QUESTIONS = 20
MAX_ASKED_OPTIONS = 60
WINDOW_DAYS = 30
TOP = 8
MAX_OBSERVED = 256
_CODE_RE = re.compile(r"(?:%s[a-z0-9 /:_.-]{1,80}|%s)\Z" % (re.escape(MISSING), "|".join(FIXED_CODES)))
_BRACKET_RE = re.compile(r"\[([^\]]*)\]\s*\Z")
_RUN_TAGS = {"captcha": CAPTCHA, "code": EMAILED_CODE, "unfilled field": UNCONFIRMED_FILL, "needs review": SITE_NOT_AUTOMATED}
_EXT_NOTES = (
    (re.compile(r"deny list"), OFF_LIMITS_SITE), (re.compile(r"Only https job pages"), SITE_NOT_AUTOMATED),
    (re.compile(r"No application form was found|No form fields in this frame"), NO_FORM_FOUND),
    (re.compile(r"No submit button was found\."), NO_SUBMIT_BUTTON),
    (re.compile(r"did not finish in time|Site access was not granted in time"), TIMEOUT),
    (re.compile(r"^(Submitted, then )?(A visible CAPTCHA challenge is on the page|The page asks to verify you are human)\."),
     CAPTCHA),
    (re.compile(r"^(Submitted, then )?((A visible CAPTCHA challenge is on the page|The page asks to verify you are human)\. )?"
                r"The page asks for a code sent to you\.$"), EMAILED_CODE),
)
_RUN_NOTES = (
    (re.compile(r"^unfilled:"), UNCONFIRMED_FILL), (re.compile(r"^no Submit button found"), NO_SUBMIT_BUTTON),
    (re.compile(r"^submit not confirmed"), NO_CONFIRMATION), (re.compile(r"^a CAPTCHA page"), CAPTCHA),
    (re.compile(r"^the application form did not load|^could not read the (application )?form"), NO_FORM_FOUND),
    (re.compile(r"^stopped"), TIMEOUT),
)


def note_codes(note: Any) -> List[str]:
    """The reason codes the extension's note patterns find in a note, in pattern order."""
    text = str(note or "")
    return [code for rx, code in _EXT_NOTES if rx.search(text)]


def is_code(code: Any) -> bool:
    return isinstance(code, str) and _CODE_RE.match(code) is not None


def category_code(category: Any) -> str:
    """The reason code of one resolver category ("essay / free text (never invented)" -> missing_required:essay / free text)."""
    c = re.sub(r"[^a-z0-9 /:_.-]", "", re.sub(r"\s*\([^)]*\)", "", str(category or "")).strip().lower())[:80].strip()
    if c == "no option matches your answer":
        return NO_MATCHING_OPTION
    if c.startswith("file upload"):
        return FILE_MISSING
    return MISSING + (c or UNKNOWN_QUESTION)


def vendor_of(job: Dict[str, Any], url: Any = "") -> str:
    triple = ats_triple(url) or ats_triple(job.get("apply_url")) or ats_triple(job.get("url"))
    return re.sub(r"[^a-z0-9._-]", "", str(triple[0] if triple else job.get("source") or "").lower())[:40] or OTHER


def _int(v: Any, hi: int = 10000) -> int:
    return min(hi, v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def _unique(codes: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(codes))


def _question(label: Any) -> str:
    return re.sub(r"\s+", " ", str(label or "")).strip()[:MAX_QUESTION]


def _unknown_labels(pairs: Iterable[Tuple[Any, Any]]) -> List[str]:
    return _unique(q for q in (_question(label) for label, cat in pairs if cat == UNKNOWN_QUESTION) if q)[:MAX_QUESTIONS]


# ------------------------------------------------------------------------------------------------------- extension attempts
class Observed:
    """What the plan endpoint saw while one extension run filled a form (kept in memory until the run's result arrives)."""

    def __init__(self) -> None:
        self.fields: Dict[str, List[bool]] = {}              # ref -> [required, answered by the plan]
        self.missing: Dict[str, Tuple[str, str]] = {}        # ref -> (label, category)
        self.flags: List[str] = []
        self.review = False
        self.url = ""
        self.rows: Dict[str, Dict[str, Any]] = {}            # ref -> one line of "what was sent" (sensitive answers already dropped)
        self.asked: Dict[str, Dict[str, Any]] = {}           # ref -> {kind, options} of the question as the resolver saw it
        self.logged = False

    def plan(self, job: Dict[str, Any], body: Dict[str, Any], response: Dict[str, Any], mode: str) -> None:
        url = str(body.get("url") or "")[:2000]
        self.url = url or self.url
        acted = {f.get("ref"): f.get("action") for f in response.get("fills") or [] if isinstance(f, dict)}
        for f in body.get("fields") or []:
            ref = str(f.get("ref") or "")[:200] if isinstance(f, dict) else ""
            if ref:
                self.fields[ref] = [f.get("required") is True, acted.get(ref, "skip") not in ("skip", None)]
        for m in response.get("missing") or []:
            self.missing[str(m["ref"])] = (str(m["label"]), str(m["category"]))
            if str(m["ref"]) in self.fields:
                self.fields[str(m["ref"])][1] = False
        found: List[str] = []
        if off_limits_url(url) or off_limits(job):
            found.append(OFF_LIMITS_SITE)
        elif runner.preflight(dict(job, apply_url=url))[0] != "auto":
            found.append(SITE_NOT_AUTOMATED)
        found += [CAPTCHA] if body.get("captcha") is True else []
        found += [EMAILED_CODE] if body.get("code_gate") is True else []
        self.flags = _unique(self.flags + found)
        self.review = self.review or (response.get("verdict") == "auto" and mode != "auto")
        self._rows(body, response)

    def _rows(self, body: Dict[str, Any], response: Dict[str, Any]) -> None:
        from . import plan as ext_plan
        labels = {}
        for raw in body.get("fields") or []:
            try:
                fd = ext_plan._field(raw)
                labels[fd["ref"]] = fd["label"]
                q = ext_plan.to_question(fd)
                self.asked[fd["ref"]] = {"kind": q.kind, "options": [o[:MAX_QUESTION] for o in q.options[:MAX_ASKED_OPTIONS]]}
            except Exception:
                continue
        for f in response.get("fills") or []:
            ref = f.get("ref") if isinstance(f, dict) else None
            if ref not in labels or f.get("action") in ("skip", None):
                continue
            how = getattr(f, "how", "")
            upload = f.get("action") == "upload"
            value = {"resume": "resume file", "cover_letter": "cover letter file"}.get(f.get("value"), "") if upload else f.get("value")
            self.rows[ref] = record.answer_row(labels[ref], value, how, True, source="" if how else str(f.get("source") or ""))
        for ref, (label, category) in self.missing.items():
            self.rows[ref] = dict(record.missing_row(label, category), **self.asked.get(ref, {}))

    def summary(self, detail: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The rows of "what was sent": a field the extension filled is verified when it reported no unconfirmed field."""
        unconfirmed = detail.get("unconfirmed")
        ok = (unconfirmed == 0) if isinstance(unconfirmed, int) and not isinstance(unconfirmed, bool) else None
        return [dict(r, verified=ok if r["filled"] else None) for r in list(self.rows.values())[:record.MAX_ROWS]]

    def reasons(self, note: str, detail: Dict[str, Any]) -> List[str]:
        codes = list(self.flags) + [category_code(cat) for _label, cat in self.missing.values()]
        codes += [UNCONFIRMED_FILL] if _int(detail.get("unconfirmed")) else []
        codes += [code for rx, code in _EXT_NOTES if rx.search(note)]
        if not codes and self.review:
            codes.append(REVIEW_MODE)
        return _unique(codes)

    def coverage(self, detail: Dict[str, Any]) -> Tuple[int, int, int, int]:
        req = [a for r, a in self.fields.values() if r]
        every = [a for _r, a in self.fields.values()]
        done = min(len(every), _int(detail["filled"])) if isinstance(detail.get("filled"), int) else sum(every)
        return sum(req), len(req), done, len(every)


def observe(st: Any, job: Dict[str, Any], body: Dict[str, Any], response: Dict[str, Any], mode: str) -> None:
    try:
        with st.lock:
            if job["id"] not in st.observed and len(st.observed) >= MAX_OBSERVED:
                del st.observed[next(iter(st.observed))]
            obs = st.observed.setdefault(job["id"], Observed())
        obs.plan(job, body, response, mode)
    except Exception:
        pass


def ext_attempt(store: Any, st: Any, job: Dict[str, Any], step: str, note: str, confirmation: Any, detail: Any,
                prev: str = "") -> None:
    """Record the end of one extension run: step is needs_human | failed | unconfirmed | submitted."""
    try:
        if step in ("submitted", "unconfirmed") and prev in ("needs_human", "failed"):
            return
        detail = detail if isinstance(detail, dict) else {}
        obs = st.observed.get(job["id"]) or Observed()
        done = step == "submitted" and confirmation is True
        codes = [] if done else _unique(obs.reasons(note, detail) + [NO_CONFIRMATION] * (step == "unconfirmed")) or [OTHER]
        labels = _unknown_labels(obs.missing.values())
        r_done, r_all, a_done, a_all = obs.coverage(detail)
        store.add_attempt(job["id"], "extension", vendor_of(job, obs.url), done, codes, labels, r_done, r_all, a_done, a_all)
    except Exception:
        pass


# ----------------------------------------------------------------------------------------------------------- server runner
def run_reasons(job: Dict[str, Any], status: str, note: str, plan: Any = None, auto_submit: bool = False) -> List[str]:
    """Reason codes of one server-runner outcome (empty when the application finished without the user)."""
    note = str(note or "")
    if status == "SUBMITTED" and note.startswith("auto-submitted"):
        return []
    if status == "SKIPPED":
        return [OFF_LIMITS_SITE if off_limits(job) else SITE_NOT_AUTOMATED]
    codes: List[str] = []
    cats = []
    if plan is not None and getattr(plan, "missing", None):
        cats = list(plan.categories()) if hasattr(plan, "categories") else [UNKNOWN_QUESTION]
    if not cats:
        m = _BRACKET_RE.search(note) if note.startswith("missing:") else None
        for tag in (t.strip() for t in (m.group(1).split(",") if m else [])):
            codes.append(_RUN_TAGS.get(tag) or category_code(tag))
    codes += [category_code(c) for c in cats]
    codes += [code for rx, code in _RUN_NOTES if rx.search(note)]
    if status == "NO_BROWSER":
        codes.append(NO_BROWSER)
    elif status == "UNCONFIRMED":
        codes.append(NO_CONFIRMATION)
    elif status == "SUBMITTED" and note.startswith("finished by hand"):
        codes.append(UNCONFIRMED_FILL)
    elif status in ("FILLED", "SUBMITTED") and not codes:
        codes.append(REVIEW_MODE if not auto_submit else SITE_NOT_AUTOMATED)
    return _unique(codes) or [OTHER]


def run_coverage(plan: Any) -> Tuple[int, int, int, int]:
    """(required answered, required, all answered, all) from a resolver Plan."""
    if plan is None:
        return 0, 0, 0, 0
    fills, missing = list(getattr(plan, "fills", None) or []), list(getattr(plan, "missing", None) or [])
    req_done = sum(1 for f in fills if getattr(f, "required", False))
    optional = len(getattr(plan, "questions", None) or []) - len(fills) - len(missing) - len(getattr(plan, "skipped", None) or [])
    return req_done, req_done + len(missing), len(fills), len(fills) + len(missing) + max(0, optional)


def run_attempt(store: Any, job: Dict[str, Any], status: str, note: str, plan: Any = None, auto_submit: bool = False) -> None:
    try:
        codes = run_reasons(job, status, note, plan, auto_submit)
        why = getattr(plan, "why", None) or {}
        labels = _unknown_labels((q.label, why.get(q.label, UNKNOWN_QUESTION)) for q in getattr(plan, "missing", None) or [])
        store.add_attempt(job["id"], "server", vendor_of(job), not codes, codes, labels, *run_coverage(plan))
    except Exception:
        pass


# ------------------------------------------------------------------------------------------------------------------ report
def since(days: int = WINDOW_DAYS) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def summarize(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate attempt rows: counts, average coverage and the top reasons, vendors and unrecognised questions."""
    reasons: Counter = Counter()
    questions: Counter = Counter()
    vendors: Dict[str, List[Any]] = {}
    req: List[float] = []
    every: List[float] = []
    for r in rows:
        codes = [c for c in r["reasons"] if is_code(c)]
        reasons.update(codes)
        questions.update(r["questions"])
        v = vendors.setdefault(r["vendor"] or OTHER, [0, 0, Counter()])
        v[0] += 1
        v[1] += 1 if r["completed"] else 0
        v[2].update(codes)
        if r["req_total"]:
            req.append(r["req_done"] / r["req_total"])
        if r["all_total"]:
            every.append(r["all_done"] / r["all_total"])
    split = sorted(vendors.items(), key=lambda kv: (-kv[1][0], kv[0]))[:TOP]
    return {"attempts": len(rows), "completed": sum(1 for r in rows if r["completed"]),
            "required_avg": sum(req) / len(req) if req else None, "all_avg": sum(every) / len(every) if every else None,
            "reasons": sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP],
            "vendors": [(name, n, ok, (c.most_common(1)[0][0] if c else "")) for name, (n, ok, c) in split],
            "questions": sorted(questions.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]}
