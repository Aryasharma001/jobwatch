"""The answers bank: what the user wants typed into application forms. Stored as JSON at paths.answers_path().

Unknown/empty values are never guessed: a required question without an answer goes to the "needs you" queue.
Tri-state booleans use None for "not answered yet" (so a required Yes/No question becomes a missing answer instead of a wrong one).
"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Dict, List, Optional

from .. import paths

SKIP = "__skip__"   # rule answer: leave a conditional question alone
MAX_PENDING = 100
_LOCK = threading.RLock()


def label_regex(label: str) -> str:
    return re.escape(re.sub(r"\s+", " ", re.sub(r"[*:]", "", str(label).lower())).strip())


def option_key(options: Any) -> List[str]:
    """The sorted, punctuation-insensitive option texts that identify one question among look-alikes with other choices."""
    return sorted({re.sub(r"[^a-z0-9]+", " ", str(o).lower()).strip() for o in (options or []) if str(o).strip()})

_STRING_KEYS = ("first_name", "last_name", "email", "phone", "linkedin", "github", "website", "resume_path", "cover_letter_path",
                "city", "country", "current_company", "current_title", "notice_days", "current_ctc", "expected_ctc",
                "how_heard", "university", "graduation_year", "degree",
                "region", "postal_code", "work_authorised_in", "needs_sponsorship_in", "work_status", "available_from",
                "expected_pay_other", "min_pay", "field_of_study", "graduation_month", "languages", "former_employers")
_BOOL_KEYS = ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite", "worked_here_before", "adult")


def default_answers() -> Dict[str, Any]:
    a: Dict[str, Any] = {k: "" for k in _STRING_KEYS}
    a["yoe"] = None
    for k in _BOOL_KEYS:
        a[k] = None
    a["preferred_work_mode"] = []   # any of "remote", "hybrid", "onsite"; empty = not answered
    a["consent"] = False   # only ever ticks privacy/consent/"information is accurate" boxes when the user turned this on
    a["rules"] = []
    a["pending_rules"] = []   # answers learned from the user's own typing in a form, waiting for the user's approval
    return a


def load_answers() -> Dict[str, Any]:
    """Saved answers merged over defaults (so new keys always exist). A missing or corrupt file yields the defaults."""
    a = default_answers()
    p = paths.answers_path()
    try:
        saved = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return a
    if isinstance(saved, dict):
        a.update(saved)
    for key in ("rules", "pending_rules"):
        if not isinstance(a.get(key), list):
            a[key] = []
    return a


def save_answers(a: Dict[str, Any]) -> None:
    p = paths.answers_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(a, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(p))


def add_rule(match_regex: str, answer: Any, kind_hint: Optional[str] = None, options: Optional[List[str]] = None) -> None:
    """Remember an answer for any question whose (lowercased) label matches `match_regex`.

    answer may be a string, bool, list (multi-select) or SKIP. kind_hint (text|textarea|select|multiselect|bool|checkbox|file)
    limits the rule to that kind of question; options (the question's choice texts) limits it to questions offering exactly those
    choices. A rule with the same regex, hint and options is replaced, not duplicated.
    """
    re.compile(match_regex, re.I)   # raises re.error for a bad pattern before anything is saved
    rule: Dict[str, Any] = {"match": match_regex, "answer": answer}
    if kind_hint:
        rule["kind"] = kind_hint
    if options:
        rule["options"] = option_key(options)
    with _LOCK:
        a = load_answers()
        a["rules"] = [r for r in a["rules"] if not (r.get("match") == match_regex and r.get("kind") == rule.get("kind")
                                                    and r.get("options") == rule.get("options"))]
        a["rules"].append(rule)
        save_answers(a)


def add_pending(candidates: List[Dict[str, Any]]) -> int:
    """Queue learned answers for approval. A candidate is {match, answer, kind, options, label, company, learned}. One with the same
    question (regex, kind, options) as a rule or a pending entry replaces nothing and is dropped. Returns how many were queued."""
    added = 0
    with _LOCK:
        a = load_answers()
        seen = {(r.get("match"), r.get("kind"), tuple(r.get("options") or ())) for r in a["rules"] + a["pending_rules"]}
        for c in candidates:
            sig = (c.get("match"), c.get("kind"), tuple(c.get("options") or ()))
            if sig in seen or len(a["pending_rules"]) >= MAX_PENDING:
                continue
            seen.add(sig)
            a["pending_rules"].append(dict(c))
            added += 1
        if added:
            save_answers(a)
    return added


def resolve_pending(index: int, approve: bool) -> bool:
    """Approve (becomes a saved rule, replacing one for the same question) or discard the pending entry at `index`."""
    with _LOCK:
        a = load_answers()
        if not 0 <= index < len(a["pending_rules"]):
            return False
        c = a["pending_rules"].pop(index)
        if approve:
            rule: Dict[str, Any] = {"match": c["match"], "answer": c["answer"]}
            if c.get("kind"):
                rule["kind"] = c["kind"]
            if c.get("options"):
                rule["options"] = list(c["options"])
            a["rules"] = [r for r in a["rules"] if not (r.get("match") == rule["match"] and r.get("kind") == rule.get("kind")
                                                        and r.get("options") == rule.get("options"))]
            a["rules"].append(rule)
        save_answers(a)
    return True
