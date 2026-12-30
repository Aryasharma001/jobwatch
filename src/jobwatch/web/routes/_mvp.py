"""What Setup and Profile share: the core stack words (Profile.stack_words, 3 to 8), every skill from the resume (Profile.skills,
in resume order), the answers file, and the list of what Setup still needs. Each with a quiet fallback while the profile has no
field for it yet (the value then lives in the settings). Not an area (no ROUTES)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from ... import engine
from ...apply import answers as answers_mod

STACK_KEY = "stack_words"           # settings: the stack words while Profile has no stack_words field
SKILLS_KEY = "profile_skills"       # settings: every skill while Profile has no skills field
STACK_MIN, STACK_MAX = 3, 8
SKILLS_MAX = 80


def _words(store: Any, profile: Any, attr: str, key: str, cap: int) -> List[str]:
    words = getattr(profile, attr, None)
    if words is None:
        try:
            words = store.get_setting(key, []) or []
        except Exception:
            words = []
    return [str(w) for w in words if str(w).strip()][:cap]


def _set_words(store: Any, profile: Any, attr: str, key: str, words: Sequence[str], cap: int) -> None:
    words = list(words)[:cap]
    if hasattr(profile, attr):
        setattr(profile, attr, words)
    else:
        store.set_setting(key, words)


def stack_words(store: Any, profile: Any) -> List[str]:
    return _words(store, profile, "stack_words", STACK_KEY, STACK_MAX)


def set_stack_words(store: Any, profile: Any, words: Sequence[str]) -> None:
    """On the profile when it has the field (engine.save_profile then keeps it), else in the settings."""
    _set_words(store, profile, "stack_words", STACK_KEY, words, STACK_MAX)


def skills(store: Any, profile: Any) -> List[str]:
    return _words(store, profile, "skills", SKILLS_KEY, SKILLS_MAX)


def set_skills(store: Any, profile: Any, words: Sequence[str]) -> None:
    _set_words(store, profile, "skills", SKILLS_KEY, words, SKILLS_MAX)


def split_words(text: Any) -> List[str]:
    """"Go, Postgres; Kafka" -> ["Go", "Postgres", "Kafka"] (each once, as typed)."""
    out: List[str] = []
    for w in re.split(r"[,;\n]+", str(text or "")):
        w = " ".join(w.split())[:40]
        if w and w.lower() not in {x.lower() for x in out}:
            out.append(w)
    return out


def _set(v: Any) -> bool:
    return v is not None and str(v).strip() != ""


def _resume_ok(answers: Dict[str, Any]) -> bool:
    import os
    path = str(answers.get("resume_path") or "").strip().strip('"')
    try:
        return bool(path) and os.path.isfile(os.path.expanduser(path))
    except (OSError, ValueError):
        return False


def setup_missing(store: Any, profile: Any, answers: Optional[Dict[str, Any]]) -> List[str]:
    """What Setup still needs, in Setup's order and words ([] when complete). Assisted apply works without any of it; a missing
    fact only means that question waits for you in the form."""
    a = answers or {}
    out = []
    if not engine.profile_exists():
        return ["Setup has not been saved yet"]
    if not _resume_ok(a):
        out.append("your resume file")
    if not (a.get("first_name") and a.get("last_name") and "@" in str(a.get("email") or "") and a.get("phone")):
        out.append("your name, email and phone")
    if not (getattr(profile, "families", None) or getattr(profile, "current_title", "")):
        out.append("the roles you want")
    if len(stack_words(store, profile)) < STACK_MIN:
        out.append("%d to %d stack words" % (STACK_MIN, STACK_MAX))
    if not (getattr(profile, "locations", None) or getattr(profile, "allow_remote", False)):
        out.append("where you want to work")
    for key, label in (("authorized_to_work", "work authorisation"), ("needs_sponsorship", "sponsorship"),
                       ("notice_days", "notice period"), ("current_ctc", "current CTC"), ("expected_ctc", "expected CTC"),
                       ("willing_to_relocate", "relocation"), ("available_from", "start date"),
                       ("willing_onsite", "on-site work")):
        if not _set(a.get(key)):
            out.append(label)
    return out


def load_answers() -> Dict[str, Any]:
    try:
        return engine.apply_api().load_answers() or {}
    except Exception:
        return {}


def save_answers(values: Dict[str, Any]) -> None:
    api = engine.apply_api()
    with answers_mod.LOCK:
        a = api.load_answers() or {}
        a.update(values)
        api.save_answers(a)
