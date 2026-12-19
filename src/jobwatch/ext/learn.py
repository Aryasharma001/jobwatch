"""POST /api/ext/learn: answers the user typed into a form themselves -> remembered rules (pending approval when they change one).

An answer to a plain question is remembered at once (the user sees and removes it under Profile, Remembered answers); one that
would change an answer already remembered waits for the user's approval on Needs you. The questions whose answers belong to the
user alone (resolver.learn_block) are never learned.
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Tuple

from ..apply import resolver
from ..apply.answers import label_regex, option_key
from ..apply.forms import Question
from . import plan as ext_plan

MAX_ITEMS = 60
MAX_VALUE = 200
KINDS = ("text", "select", "radio", "multiselect", "checkbox")


def _text(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", v).strip()[:n] if isinstance(v, str) else ""


def _question(item: Dict[str, Any]) -> Tuple[Question, List[str]]:
    opts = [_text(o, 300) for o in (item.get("options") if isinstance(item.get("options"), list) else [])[:ext_plan.MAX_OPTIONS]]
    opts = [o for o in opts if o]
    vals = [_text(v, 300) for v in (item.get("values") if isinstance(item.get("values"), list) else [])[:20]]
    kind = item.get("kind") if item.get("kind") in KINDS else "other"
    fd = ext_plan._field({"ref": "learn", "kind": kind, "label": _text(item.get("label"), 300),
                          "options": [{"value": o, "text": o} for o in opts], "required": False})
    return ext_plan.to_question(fd), [v for v in vals if v]


def _answer(q: Question, values: List[str]) -> Any:
    """The user's value in the rule's own terms, or None when it is not one of the question's choices / is unusable."""
    if q.kind == "text":
        v = values[0] if values else ""
        return v if v and len(v) <= MAX_VALUE else None
    keyed = {option_key([o])[0]: o for o in q.options}
    picked = [keyed.get(option_key([v])[0] if option_key([v]) else "") for v in values]
    if not picked or any(p is None for p in picked):
        return None
    return picked[0] if q.kind == "select" else picked


def candidates(job: Dict[str, Any], body: Dict[str, Any], answers: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    items = body.get("answers")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ext_plan.BadPlan(f"answers must be a list of at most {MAX_ITEMS}")
    company = str(job.get("company") or "")
    today = datetime.date.today().isoformat()
    out: List[Dict[str, Any]] = []
    skipped: Dict[str, int] = {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    for item in items:
        if not isinstance(item, dict):
            skip("malformed")
            continue
        q, values = _question(item)
        why = resolver.learn_block(q, company)
        if why:
            skip(why)
            continue
        fill = resolver.resolve(q, answers)
        if fill is not None and not fill.how.startswith("saved rule"):
            skip("already answered from your profile")
            continue
        ans = _answer(q, values)
        if ans is None:
            skip("not one of the choices")
            continue
        if fill is not None and (fill.options if q.kind == "multiselect" else fill.option if q.kind == "select" else fill.value) == ans:
            skip("already remembered")
            continue
        c = {"match": label_regex(q.label), "answer": ans, "kind": q.kind, "options": option_key(q.options) if q.options else [],
             "label": q.label, "company": company, "learned": today}
        out.append(dict(c, pending=True) if fill is not None else c)
    return out, skipped
