"""Option matching with a score, used by both lanes (the server runner and the extension plan) through apply/resolver.py.

Score ladder for a text answer against one option (after case, accents and punctuation are folded):
  1.0   same text, or the same known name (synonyms.GROUPS: "USA" / "United States")
  0.9   the option starts with the answer, as whole words ("Bachelor's" -> "Bachelor's degree")
  0.85  the option contains the answer as whole words
  0.8   the answer contains the option as whole words ("B.Tech Computer Science" -> "B.Tech")
  0.8 x token overlap (Jaccard) otherwise
An option naming a different known name, decline wording on one side only, or a negation on one side only ("Remote" / "Not
remote") scores 0. The best option must be the only one with its score: a tie is capped at TIE_CAP, and an option under ACCEPT
is never chosen.

Yes/no: each option's polarity (decline first, then a leading Yes / No, then negation words, then a first-person statement) must
match the answer; two options of the same polarity are a tie. A leading No with a "but" ("No, but I will in the future") is mixed.

Bands for a filled answer's final confidence (field classification x option score): HIGH and above fill and may be submitted
unattended; LOW up to HIGH fill but a person checks it (never submitted by an unattended run); under LOW stay blank.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional, Sequence, Tuple

from .answers import concept_tokens
from .synonyms import crosses, group_of, is_decline, pick_synonym

HIGH = 0.75
LOW = 0.55
ACCEPT = 0.6
TIE_CAP = 0.55

_STOP = frozenset("a an the of in and or to for with on at by as is are am be i my we our your".split())
_NEUTRAL = frozenset(("not", "no", "never", "without", "yes"))


def band(confidence: float) -> str:
    """"high" | "review" | "blank" for a final confidence."""
    return "high" if confidence >= HIGH else "review" if confidence >= LOW else "blank"


def norm(text: Any) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", str(text or "")) if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+]", " ", s.replace("\u2019", "'"))).strip()


def _low(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\u2019", "'").replace("\u2018", "'").lower()).strip()


# ------------------------------------------------------------------------------------------------------------ polarity
_DECLINE_RE = re.compile(r"\b(decline|declined|prefer not|rather not|choose not to|wish not to)\b|"
                         r"\b(do not|don't|dont) (wish|want) to (answer|say|disclose|share|specify|identify|self|provide|respond)|"
                         r"\bnot (to )?(say|answer|disclose|specify|share)\b|\bnot disclosed\b")
_NEITHER_RE = re.compile(r"^\s*(n/?a|not applicable|not sure|unsure|maybe|undecided|other|others|it depends|depends)\b|"
                         r"\bdoes not apply\b")
_UNSURE_RE = re.compile(r"\b(not sure|unsure|maybe|undecided|don't know|do not know|it depends)\b")
_LEAD_YES_RE = re.compile(r"^\s*(yes|y|yeah|yep|true|correct|absolutely|definitely|agree|i agree|accept|i accept|consent|"
                          r"acknowledge|confirm)\b")
_LEAD_NO_RE = re.compile(r"^\s*(no|n|nope|false|never|none|not|disagree|i disagree)\b")
_NEG_RE = re.compile(r"\b(not|never|no longer|cannot|unable|without|neither|nor|none)\b|n't\b|\bno\b")
_AFFIRM_RE = re.compile(r"^\s*(i|we)('m|'ve|'ll|'d|\s+(am|do|will|have|can|would|could|require|need|currently|already|possess|hold|"
                        r"agree|accept|consent|confirm|certify|understand|acknowledge|meet|qualify|live|reside|plan|intend|expect|"
                        r"shall|did|was|were))\b|\b(currently|previously|formerly)\b")
_CONTRAST_RE = re.compile(r"\b(but|however|although|though|except)\b")


def polarity(text: Any) -> Optional[str]:
    """"decline" | "yes" | "no" | None (not a yes/no wording, unsure, not applicable, or mixed)."""
    s = _low(text)
    if not s:
        return None
    if _DECLINE_RE.search(s) or is_decline(s):
        return "decline"
    if _NEITHER_RE.search(s):
        return None
    if _LEAD_YES_RE.match(s):
        return "yes"
    if _LEAD_NO_RE.match(s):
        return None if _CONTRAST_RE.search(s) else "no"
    if _UNSURE_RE.search(s):
        return None
    neg, aff = _NEG_RE.search(s) is not None, _AFFIRM_RE.search(s) is not None
    if neg and aff and _CONTRAST_RE.search(s):
        return None
    if neg:
        return "no"
    if aff:
        return "yes"
    return None


_NEG_Q_RE = re.compile(r"\b(do|does|did|will|would|are|is|can|could|have|has)\s+you\s+(not|never)\b|"
                       r"\b(don't|won't|aren't|can't|haven't|didn't|wouldn't)\s+you\b")


def question_negated(label: Any) -> bool:
    """A yes/no question asked the other way round ("Do you not require sponsorship?"): Yes then means the fact is false."""
    return _NEG_Q_RE.search(_low(label)) is not None


_BARE_RE = re.compile(r"yes|y|yeah|yep|true|correct|no|n|nope|false")


def bare_yes_no(options: Sequence[str]) -> bool:
    """Every option that says yes or no is a bare word ("Yes", "No", "True"): its meaning comes from the question as asked."""
    said = [o for o in options if polarity(o) in ("yes", "no")]
    return bool(said) and all(_BARE_RE.fullmatch(norm(o)) for o in said)


def leads_yes_no(text: Any) -> bool:
    """The option starts with a Yes / No word ("Yes, I do not require sponsorship")."""
    s = _low(text)
    return bool(_LEAD_YES_RE.match(s) or _LEAD_NO_RE.match(s))


def pick_bool(value: bool, options: Sequence[str], label: str = "") -> Tuple[Optional[str], float]:
    """The option that says Yes (value True) or No, with its score; decline options are never chosen for a yes/no. An option
    that is a statement without a leading Yes / No ("I will require sponsorship") must share a content word with the question
    when the question is given, so "I will need sponsorship" never answers "Are you authorised to work?"."""
    want = "yes" if value else "no"
    exact = [o for o in options if norm(o) in ((want, "y", "true") if value else (want, "n", "false"))]
    if len(exact) == 1:
        return exact[0], 1.0
    hits = [o for o in options if polarity(o) == want]
    if len(hits) != 1:
        return None, (TIE_CAP if hits else 0.0)
    if (_LEAD_YES_RE if value else _LEAD_NO_RE).match(_low(hits[0])):
        return hits[0], 0.95
    if label and not (concept_tokens(label) - _NEUTRAL) & (concept_tokens(hits[0]) - _NEUTRAL):
        return None, 0.0
    return hits[0], 0.85


# ------------------------------------------------------------------------------------------------------- numeric options
_UNIT_DAYS = {"day": 1.0, "week": 7.0, "month": 30.0, "year": 365.0, "yr": 365.0}
_UNIT_YEARS = {"day": 1 / 365, "week": 7 / 365, "month": 1 / 12, "year": 1.0, "yr": 1.0}
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|months?|years?|yrs?)?", re.I)
_WORD_NUMS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                              "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_WORD_NUM_RE = re.compile(r"\b(" + "|".join(_WORD_NUMS) + r")\b(?=\s*(?:\+|plus\b|to\b|-|or\b|and\b|days?\b|weeks?\b|months?\b|"
                          r"years?\b|yrs?\b))")
INF = float("inf")


def number_range(option: str, unit: Optional[str]) -> Optional[Tuple[float, float, bool, bool]]:
    """Option text -> (lo, hi, lo_inclusive, hi_inclusive) in `unit` ("days" | "years" | None = plain numbers), or None.
    "1-3 years" and "1 to 3 years" (the unit belongs to both numbers), "Within 1 month", "Up to 30 days", "Less than 1 year",
    "More than 2 months", "5+ years", "Three plus years" (number words zero to twenty before a unit or a range word), "Immediately",
    "Fresher" and "No experience" (zero)."""
    s = _WORD_NUM_RE.sub(lambda m: _WORD_NUMS[m.group(1)], str(option).lower().replace("–", "-").replace("—", "-"))
    toks = _NUM_RE.findall(s)
    table = _UNIT_DAYS if unit == "days" else _UNIT_YEARS
    if not toks:
        return (0.0, 0.0, True, True) if re.search(r"\b(immediate|immediately|none|fresher|no experience|zero)\b", s) else None
    units: list = [(u.lower().rstrip("s") if u else None) for _, u in toks]
    carry = None
    for i in range(len(units) - 1, -1, -1):
        if units[i]:
            carry = units[i]
        else:
            units[i] = carry
    nums = [float(n) * (table.get(u or "", 1.0) if unit else 1.0) for (n, _), u in zip(toks, units)]
    if re.search(r"less than|under|below|fewer than|<", s):
        return (0.0, nums[0], True, False)
    if re.search(r"up ?to|within|not more than|\bmax(imum)?\b", s):
        return (0.0, nums[0], True, True)
    if re.search(r"more than|\bover\b|above|exceed|>", s):
        return (nums[0], INF, False, True)
    if "+" in s or re.search(r"at least|or more|and above|minimum|\bmin\b|\bplus\b|greater", s):
        return (nums[0], INF, True, True)
    if len(nums) >= 2:
        lo, hi = sorted(nums[:2])
        return (lo, hi, True, True)
    return (nums[0], nums[0], True, True)


def holds(v: float, r: Tuple[float, float, bool, bool]) -> bool:
    lo, hi, li, hinc = r
    return (v >= lo if li else v > lo) and (v <= hi if hinc else v < hi)


def pick_number(value: float, options: Sequence[str], unit: Optional[str] = None) -> Tuple[Optional[str], float]:
    """The option for a number: the one option that is exactly it, else the one range holding it. When several hold it and they
    are nested the same way, the tightest: all from zero ("Within 1 month", "Within 2 months") -> the smallest top; all open
    upwards ("5+", "8+") -> the largest bottom. Ranges that merely touch ("0-30 days", "30-60 days" for 30) give no option."""
    ranges = [(o, number_range(o, unit)) for o in options]
    points = [o for o, r in ranges if r is not None and r[0] == r[1] == value]
    if len(points) == 1:
        return points[0], 1.0
    hits = [(o, r) for o, r in ranges if r is not None and holds(value, r)]
    if len(hits) == 1:
        return hits[0][0], 1.0
    if len(hits) > 1:
        if all(r[0] == 0 and r[1] != INF for _o, r in hits):
            best = sorted(hits, key=lambda h: h[1][1])
            if best[0][1][1] < best[1][1][1]:
                return best[0][0], 1.0
        if all(r[1] == INF for _o, r in hits):
            best = sorted(hits, key=lambda h: -h[1][0])
            if best[0][1][0] > best[1][1][0]:
                return best[0][0], 1.0
    return None, 0.0


# ---------------------------------------------------------------------------------------------------------- text ladder
def _negated(s: str) -> bool:
    return re.search(r"\b(not|never|without|cannot)\b|n t\b|^\s*(no|non)\b", s) is not None


def _tokens(s: str) -> set:
    return {t for t in s.split() if len(t) >= 2 and t not in _STOP}


def score(candidate: Any, option: Any) -> float:
    """How well one option means `candidate` (see the ladder in the module docstring)."""
    c, o = norm(candidate), norm(option)
    if not c or not o:
        return 0.0
    if c == o:
        return 1.0
    g = group_of(candidate)
    if g is not None and g == group_of(option):
        return 1.0
    if crosses(candidate, option) or _negated(c) != _negated(o) or len(c) < 3:
        return 0.0
    if re.match(re.escape(c) + r"\b", o):
        return 0.9
    if re.search(r"\b" + re.escape(c) + r"\b", o):
        return 0.85
    if len(o) >= 3 and re.search(r"\b" + re.escape(o) + r"\b", c):
        return 0.8
    a, b = _tokens(c), _tokens(o)
    return round(0.8 * len(a & b) / len(a | b), 3) if a and b else 0.0


def pick_text(value: Any, options: Sequence[str]) -> Tuple[Optional[str], float]:
    """The single best option for a text answer and its score; (None, score) when nothing reaches ACCEPT or the best is tied."""
    s = str(value).strip()
    if not s or not options:
        return None, 0.0
    for o in options:
        if norm(o) == norm(s):
            return o, 1.0
    syn = pick_synonym(s, options)
    if syn is not None:
        return syn, 1.0
    scored = [(score(s, o), o) for o in options]
    best = max(sc for sc, _o in scored)
    top = [o for sc, o in scored if sc == best]
    if best < ACCEPT:
        return None, best
    if len(top) > 1:
        return None, TIE_CAP
    return top[0], best
