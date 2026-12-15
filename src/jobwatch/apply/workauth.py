"""The user's declared work status per country and the fixed table that turns it into answers to work-authorisation questions.

Nothing here infers a status: the user types "Canada: permanent resident" once, and only the wordings listed below ever map to it.
A question or option that does not match exactly is left for the human. Visa types (H-1B, TN, Blue Card, OPT...) are never mapped.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from . import places

CITIZEN, RESIDENT, WORK_VISA, STUDENT_VISA, NO_RIGHT = ("citizen", "permanent resident", "work visa", "student visa with work rights",
                                                        "no right to work yet")
STATUSES = (CITIZEN, RESIDENT, WORK_VISA, STUDENT_VISA, NO_RIGHT)
ALIASES = {"work visa holder": WORK_VISA, "no right to work": NO_RIGHT}
MAX_LINES = 30

# status -> (authorised to work now, needs sponsorship). None = the status alone does not say.
#   work visa: sponsorship only when the user also listed the country in `needs_sponsorship_in`.
#   student visa with work rights: the right to work depends on hours and employer, so a person always answers.
TABLE: Dict[str, Tuple[Optional[bool], Optional[bool]]] = {
    CITIZEN: (True, False), RESIDENT: (True, False), WORK_VISA: (True, None), STUDENT_VISA: (None, None), NO_RIGHT: (False, True)}

# status -> the option wordings (lowercase, no punctuation, no leading "I am a", no country name) that mean it.
WORDINGS: Dict[str, Tuple[str, ...]] = {
    CITIZEN: ("citizen",),
    RESIDENT: ("permanent resident", "permanent residency", "lawful permanent resident", "pr", "pr holder"),
    WORK_VISA: ("work visa", "work visa holder", "holder of a work visa", "on a work visa", "work permit", "work permit holder",
                "employment visa", "employment visa holder", "temporary work visa"),
    STUDENT_VISA: ("student visa", "student visa holder", "on a student visa", "student visa with work rights",
                   "student visa with work permission", "student visa with work authorisation", "student visa with work authorization"),
    NO_RIGHT: ("no right to work", "no right to work yet", "do not have the right to work", "do not have right to work",
               "not authorised to work", "not authorized to work", "not yet authorised to work", "not yet authorized to work",
               "require sponsorship", "need sponsorship", "require visa sponsorship", "need visa sponsorship",
               "will require sponsorship", "will need sponsorship", "require immigration sponsorship"),
}
COUNTRY_WORDINGS: Dict[Tuple[str, str], Tuple[str, ...]] = {("us", RESIDENT): ("green card holder",)}
_VOCAB = {w for ws in WORDINGS.values() for w in ws} | {w for ws in COUNTRY_WORDINGS.values() for w in ws}


def canonical(text: object) -> Optional[str]:
    s = re.sub(r"\s+", " ", str(text or "").strip().lower())
    s = ALIASES.get(s, s)
    return s if s in STATUSES else None


def parse_lines(text: object) -> Tuple[Dict[str, str], List[str]]:
    """"Country: status" lines -> ({country key: status}, rejected lines). One line per country, a single country (no regions
    such as Europe), a status from STATUSES."""
    out: Dict[str, str] = {}
    bad: List[str] = []
    for line in re.split(r"[\n;]", str(text or "")):
        line = line.strip()
        if not line:
            continue
        name, sep, status = line.rpartition(":")
        key = places.country_key(name.strip()) if sep else None
        st = canonical(status)
        if key is None or key in places.GROUPS_OF_COUNTRIES or st is None or key in out or len(out) >= MAX_LINES:
            bad.append(line[:40])
            continue
        out[key] = st
    return out, bad


def format_lines(statuses: Dict[str, str]) -> str:
    return "\n".join(f"{places.country_name(k)}: {s}" for k, s in statuses.items())


_DEMONYMS = {"american": "us", "canadian": "canada", "british": "uk", "indian": "india", "australian": "australia", "german": "germany",
             "french": "france", "irish": "ireland", "singaporean": "singapore", "dutch": "netherlands", "spanish": "spain",
             "italian": "italy", "swiss": "switzerland", "swedish": "sweden", "japanese": "japan", "chinese": "china",
             "brazilian": "brazil", "mexican": "mexico", "polish": "poland", "israeli": "israel", "emirati": "uae"}
_NAMES = [(k, rx) for k, rx in places._COUNTRY_RXS] + [(k, re.compile(r"\b" + d + r"\b", re.I)) for d, k in _DEMONYMS.items()] + \
    [("us", re.compile(r"\bus(?= (?:citizen|national|permanent|resident))", re.I))]


def _core(option: str, country: Optional[str]) -> Tuple[str, str, bool]:
    """(plain wording, leading yes/no or "", names a country other than `country`) of one option."""
    s = option.lower()
    lead = ""
    m = re.match(r"\s*(yes|no)\b[\s,.:;-]*", s)
    if m:
        lead, s = m.group(1), s[m.end():]
    other = False
    for k, rx in _NAMES:
        if rx.search(s):
            other = other or k != country
            s = rx.sub(" ", s)
    s = places.fold(s)
    s = re.sub(r"^(?:i\s*(?:am|m|hold|have)|i)\s+", "", s.strip())
    s = re.sub(r"^(?:currently|an?|the)\s+", "", s)
    s = re.sub(r"\s+(?:of|in|for|and)$", "", re.sub(r"\s+", " ", s).strip())
    return s, lead, other


def engaged(options: Sequence[str]) -> bool:
    """True when some option is worded as a work status ("I am a citizen", "Permanent resident")."""
    return any(_core(o, None)[0] in _VOCAB for o in options)


def pick_option(options: Sequence[str], country: str, status: str, answer: Optional[bool]) -> Optional[str]:
    """The one option that names `status` for `country`. A leading Yes / No on the option must equal `answer` (the table's answer to
    the question asked); with no answer to compare, an option with a leading Yes / No is never chosen."""
    wanted = set(WORDINGS[status]) | set(COUNTRY_WORDINGS.get((country, status), ()))
    hits = []
    for o in options:
        core, lead, other = _core(o, country)
        if other or core not in wanted or (lead and (answer is None or (lead == "yes") != answer)):
            continue
        hits.append(o)
    return hits[0] if len(hits) == 1 else None
