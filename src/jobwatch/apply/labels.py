"""Question text for a field the page does not label, shared by the extension plan and the runner.

Cascade (ext/plan.py): the label the page gives, aria-label / aria-labelledby, legend, then a placeholder that is not an
example ("e.g. ...", an address, a number), then the field's name / id split into words with the words most of the form's
fields share dropped (`common_tokens`, the way browsers' own autofill drops "applicant" from "applicant.firstName"). The
autocomplete attribute is read separately as a hint. `rationalise` fixes combinations that cannot be right on one form.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Set

SHARE = 0.85
MIN_FIELDS = 4
_ABBREV = {"fname": ["first", "name"], "lname": ["last", "name"], "firstname": ["first", "name"], "lastname": ["last", "name"],
           "tel": ["phone"], "mob": ["mobile"], "addr": ["address"], "zipcode": ["zip", "code"], "postcode": ["postal", "code"],
           "dob": ["date", "of", "birth"], "org": ["company"], "linkedinurl": ["linkedin", "url"]}
_EXAMPLE_RE = re.compile(r"^\s*(e\.?\s?g\b\.?|for example\b|ex\s*[:.]|example\s*[:.]|such as\b)|@|https?://|www\.|^\s*[+\d][\d\s().-]{5,}$",
                         re.I)


def split_name(raw: Any) -> List[str]:
    """'candidateFirstName' -> ['candidate', 'first', 'name']; separators, brackets and numbers dropped."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", str(raw or "")))
    out: List[str] = []
    for t in re.split(r"[^A-Za-z]+", s):
        t = t.lower()
        if len(t) < 2:
            continue
        out.extend(_ABBREV.get(t, [t]))
    return out


def common_tokens(names: Iterable[Any], share: float = SHARE) -> Set[str]:
    """Words found in at least `share` of the fields' names (only on forms of MIN_FIELDS or more named fields)."""
    sets = [set(split_name(n)) for n in names if str(n or "").strip()]
    if len(sets) < MIN_FIELDS:
        return set()
    counts: Dict[str, int] = {}
    for s in sets:
        for t in s:
            counts[t] = counts.get(t, 0) + 1
    return {t for t, c in counts.items() if c >= share * len(sets)}


_GENERIC = frozenset("field fields input value text question questions answer answers attributes custom data form entry item "
                     "control select dropdown radio checkbox option string response val".split())


def from_name(raw: Any, common: Set[str]) -> str:
    """The name / id as words, without the form's shared words and words that name no question ("field", "input")."""
    return " ".join(t for t in split_name(raw) if t not in common and t not in _GENERIC)


def example_placeholder(text: Any) -> bool:
    """A placeholder showing an example value, not asking the question."""
    return bool(_EXAMPLE_RE.search(str(text or "")))


_FIRST_RE = re.compile(r"\b(first|given|fore)\b|^f ?name$|given-name", re.I)
_LAST_RE = re.compile(r"\b(last|family|sur)\b|surname|^l ?name$|family-name", re.I)


def _signal_words(fd: Dict[str, Any]) -> str:
    sig = fd.get("signals") or {}
    return " ".join([str(sig.get("placeholder") or "")] + [" ".join(split_name(sig.get(k))) for k in ("name", "id")]
                    + [str(sig.get("autocomplete") or "")])


def rationalise(fds: List[Dict[str, Any]]) -> None:
    """In place: an unlabelled select right after the city field is the state / province; two neighbouring fields both labelled
    just "Name" become first and last name when their own signals say which is which."""
    for i, fd in enumerate(fds):
        prev = fds[i - 1] if i else None
        if prev is None:
            continue
        if fd.get("weak") and fd.get("kind") == "select" and re.search(r"\bcity\b", str(prev.get("label", "")), re.I):
            fd["label"] = "State / Province"
        both = [re.sub(r"[\s*:]+", " ", str(x.get("label", ""))).strip().lower() for x in (prev, fd)]
        if both[0] == both[1] == "name" and prev.get("kind") == fd.get("kind") == "text":
            a, b = _signal_words(prev), _signal_words(fd)
            if _FIRST_RE.search(a) and not _LAST_RE.search(a) and _LAST_RE.search(b) and not _FIRST_RE.search(b):
                prev["label"], fd["label"] = "First name", "Last name"
