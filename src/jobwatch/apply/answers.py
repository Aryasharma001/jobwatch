"""The answers bank: what the user wants typed into application forms. Stored as JSON at paths.answers_path().

Unknown/empty values are never guessed: a required question without an answer goes to the "needs you" queue.
Tri-state booleans use None for "not answered yet" (so a required Yes/No question becomes a missing answer instead of a wrong one).
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Optional

from .. import paths

SKIP = "__skip__"   # rule answer: leave a conditional question alone

_STRING_KEYS = ("first_name", "last_name", "email", "phone", "linkedin", "github", "website", "resume_path", "cover_letter_path",
                "city", "country", "current_company", "current_title", "notice_days", "current_ctc", "expected_ctc",
                "how_heard", "university", "graduation_year", "degree")
_BOOL_KEYS = ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite", "worked_here_before", "adult")


def default_answers() -> Dict[str, Any]:
    a: Dict[str, Any] = {k: "" for k in _STRING_KEYS}
    a["yoe"] = None
    for k in _BOOL_KEYS:
        a[k] = None
    a["consent"] = False   # only ever ticks privacy/consent/"information is accurate" boxes when the user turned this on
    a["rules"] = []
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
    if not isinstance(a.get("rules"), list):
        a["rules"] = []
    return a


def save_answers(a: Dict[str, Any]) -> None:
    p = paths.answers_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(a, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(p))


def add_rule(match_regex: str, answer: Any, kind_hint: Optional[str] = None) -> None:
    """Remember an answer for any question whose (lowercased) label matches `match_regex`.

    answer may be a string, bool, list (multi-select) or SKIP. kind_hint (text|textarea|select|multiselect|bool|checkbox|file)
    limits the rule to that kind of question. A rule with the same regex and hint is replaced, not duplicated.
    """
    re.compile(match_regex, re.I)   # raises re.error for a bad pattern before anything is saved
    a = load_answers()
    rule: Dict[str, Any] = {"match": match_regex, "answer": answer}
    if kind_hint:
        rule["kind"] = kind_hint
    a["rules"] = [r for r in a["rules"] if not (r.get("match") == match_regex and r.get("kind") == rule.get("kind"))]
    a["rules"].append(rule)
    save_answers(a)
