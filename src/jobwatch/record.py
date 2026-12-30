"""The per-application record: what the application log may hold, and the privacy rules that apply to it. Pure, standard library only.

`Store.add_application_event` keeps one row per thing that happened to a job's application (via, kind, text, data). This module is
the one place that decides what may go into `text` and `data`:

  * a question about demographics, disability, veteran status, work authorisation, sponsorship, pay, consent or a credential is
    "sensitive": only its label, its source and a fixed category name are kept, never the answer or the provenance text (which can
    quote the answer);
  * every other answer is kept as text cut to MAX_VALUE characters; a file is kept as its name, never its contents;
  * a confirmation keeps at most MAX_CONFIRMATION characters of the page's visible wording and the final address without its query.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

VIAS = ("server", "extension", "you")
KINDS = ("queued", "started", "opened", "filled", "answer_summary", "needs_you", "blocked", "submitted", "confirmation",
         "unconfirmed", "not_sent", "failed", "skipped", "not_interested", "restored", "released", "outcome", "closed_unsent")
MAX_VALUE = 120
MAX_LABEL = 160
MAX_ASKED_LABEL = 1000      # a question that needs the person keeps its whole wording: its answer is saved for that wording
MAX_TEXT = 500
MAX_CONFIRMATION = 300
MAX_ROWS = 80
NO_CONFIRMATION = "no confirmation seen"
NOTHING_SENT = "nothing was sent: "        # sessionlane.NOTHING_SENT_NOTE: the press after a Submit marker sent nothing
NOT_SENT_TEXT = "nothing reached the site"
MARKER_NOTE = ("Submit was clicked but jobwatch stopped before the result was seen: check the employer's confirmation "
               "email before applying again")       # applyqueue.SUBMIT_CLICKED_NOTE: the row written right before a press
PRESSED_TEXT = "jobwatch pressed a control that could send this application"    # apply.generic.PRESSED_CONTROL_NOTE
_STATUS_KIND = {"QUEUED": "queued", "NEEDS_HUMAN": "needs_you", "FILLED": "filled", "SUBMITTED": "submitted",
                "UNCONFIRMED": "unconfirmed", "ERROR": "failed", "NO_BROWSER": "failed", "SKIPPED": "skipped",
                "NOT_INTERESTED": "not_interested"}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")

_SENSITIVE: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple((name, re.compile(rx, re.I)) for name, rx in (
    ("credential", r"password|passcode|secret|\btoken\b|api[\s_-]?key|\bssn\b|social security|national id|passport|date of birth|"
                   r"\bdob\b|bank account|\biban\b|card number"),
    ("disability", r"disab"),
    ("veteran status", r"veteran|military|armed forces"),
    ("demographics", r"\b(gender|sex|race|ethnicity|ethnic|hispanic|latino|latinx|pronouns?|sexual orientation|transgender|lgbtq?\w*|"
                     r"religio\w*|caste|marital status|age (range|group|bracket)|protected class|demographic\w*|equal opportunity|"
                     r"eeo\w*)\b|self[\s-]?identif\w*|identify as"),
    ("sponsorship", r"sponsor"),
    ("work authorisation", r"authori[sz]\w*|right to work|eligible to work|work permit|\bvisa\b|citizen\w*|immigration|"
                           r"work status|legally (allowed|entitled|able)|residen\w+ status"),
    ("pay", r"salary|compensation|\bpay\b|\bctc\b|remuneration|\bwages?\b|\bbonus\b|expected (earnings|rate)|hourly rate|"
            r"rate expectation|\bequity\b"),
    ("consent", r"consent|\bagree\w*|acknowledg\w*|attest\w*|certif\w*|declar\w*|privacy|gdpr|terms (and|&) conditions|"
                r"i confirm|\baccept\b"),
))
_BASIS_SENSITIVE = re.compile(r"your pay|declared status|authori[sz]ed|sponsorship|work_status|consent", re.I)


def clean(text: Any, limit: int = MAX_TEXT) -> str:
    return _SPACE_RE.sub(" ", _CTRL_RE.sub(" ", text if isinstance(text, str) else "" if text is None else str(text))).strip()[:limit]


def status_kind(status: str, note: str = "") -> str:
    """The event kind of one application status: an ERROR that says it never started is a release, one that says a press sent
    nothing is "not_sent"; neither is a failure."""
    if status == "ERROR" and str(note or "").startswith("not started"):
        return "released"
    if status == "ERROR" and str(note or "").startswith(NOTHING_SENT):
        return "not_sent"
    return _STATUS_KIND.get(status, "failed")


def status_text(status: str, note: str = "") -> str:
    """The log line of one application row. The Submit marker's row (MARKER_NOTE) is written before the press, so it says
    only that a control that could send was pressed (PRESSED_TEXT); the next line says what followed."""
    note = clean(note)
    if status == "UNCONFIRMED" and note == MARKER_NOTE:
        return PRESSED_TEXT
    if status == "UNCONFIRMED":
        return NO_CONFIRMATION + (f": {note}" if note else "")
    if status == "ERROR" and note.startswith(NOTHING_SENT):
        return f"{NOT_SENT_TEXT}: {note[len(NOTHING_SENT):]}"
    return note or status.replace("_", " ").lower()


def safe_url(url: Any) -> str:
    """host and path of an address, never its query string, fragment or credentials ("" when it is not an http(s) address)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    return (parts.hostname + parts.path)[:300]


def confirmation_text(text: Any) -> str:
    return clean(text, MAX_CONFIRMATION)


def sensitive_category(label: Any, basis: Any = "") -> str:
    """The sensitive category a question belongs to ("" for an ordinary question), judged from its label and how it was answered."""
    text = str(label or "")
    for name, rx in _SENSITIVE:
        if rx.search(text):
            return name
    if _BASIS_SENSITIVE.search(str(basis or "")):
        return "pay" if re.search(r"your pay", str(basis), re.I) else "work authorisation"
    return ""


def source_of(how: str) -> str:
    how = str(how or "").strip()
    if how.startswith("saved rule"):
        return "saved rule"
    if how.startswith("profile"):
        return "profile"
    if how in ("resume file", "cover letter file") or how.startswith("resume"):
        return "resume"
    if how.startswith(("autocomplete", "field id")):
        return "page hint"
    return clean(how.split(":")[0], 30) or "rule"


def _value_text(value: Any, kind: str = "") -> str:
    if kind == "file":
        return clean(os.path.basename(str(value or "").replace("\\", "/")), MAX_VALUE)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return clean(", ".join(str(v) for v in value), MAX_VALUE)
    return clean(value, MAX_VALUE)


def answer_row(label: Any, value: Any, how: str, filled: bool, verified: Optional[bool] = None, kind: str = "",
               source: str = "") -> Dict[str, Any]:
    """One line of "what was sent": {label, source, basis, answer, filled, verified, sensitive}. A sensitive question keeps no
    answer and no provenance text, only its category as the basis."""
    label_text = clean(label, MAX_LABEL)
    category = sensitive_category(label_text, how)
    return {"label": label_text, "source": clean(source, 30) or source_of(how),
            "basis": category or clean(how, MAX_VALUE), "answer": "" if category else _value_text(value, kind),
            "filled": bool(filled), "verified": verified if isinstance(verified, bool) else None, "sensitive": bool(category)}


def missing_row(label: Any, reason: Any) -> Dict[str, Any]:
    """A required question nobody could answer: it was not sent, the reason is the resolver's category."""
    return {"label": clean(label, MAX_ASKED_LABEL), "source": "needs you", "basis": clean(reason, MAX_VALUE), "answer": "",
            "filled": False, "verified": None, "sensitive": bool(sensitive_category(label))}


def fill_rows(fills: Iterable[Any], results: Optional[Dict[str, str]] = None, filled_default: bool = False) -> List[Dict[str, Any]]:
    """Rows for resolver Fill objects. results maps a fill's name to "ok", "unverified" or "failed" (what the runner saw);
    without one a fill counts as filled when `filled_default` is true and its verification is unknown."""
    rows = []
    for f in list(fills or [])[:MAX_ROWS]:
        res = (results or {}).get(getattr(f, "name", ""), "")
        value = list(f.options) if getattr(f, "options", None) else (getattr(f, "option", None) or getattr(f, "value", ""))
        rows.append(answer_row(getattr(f, "label", ""), value, getattr(f, "how", ""),
                               res in ("ok", "unverified") if res else filled_default,
                               {"ok": True, "unverified": False, "failed": False}.get(res), getattr(f, "kind", "")))
    return rows


def summary_data(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"rows": rows[:MAX_ROWS]}


def summary_text(rows: List[Dict[str, Any]]) -> str:
    sent = sum(1 for r in rows if r["filled"])
    return f"{sent} of {len(rows)} answers filled"
