"""Rules-based question answering and form planning. No AI, no guessing.

`resolve(question, answers)` returns a Fill when the answers bank (or a deterministic rule) gives a confident answer, else None.
`build_plan(job, answers)` reads the form and sorts every question into fills / missing (required but unanswered) / skipped.

Principles
* Demographic/EEO questions are only ever answered by choosing a "decline to self-identify" option (never by profile data, never by a
  saved rule other than "__skip__").
* A required question without a confident answer goes to plan.missing so a human answers it. Optional ones are simply left blank.
* Consent/privacy checkboxes are ticked only when answers["consent"] is true; marketing opt-ins are never ticked automatically.
* Ambiguous option matches (two options fit equally well) are treated as "no answer", not resolved by picking the first.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .answers import SKIP, option_key
from .forms import Question, read_form
from .synonyms import crosses, pick_synonym

# --------------------------------------------------------------------------------------------------------------- dataclasses


@dataclass
class Fill:
    label: str
    kind: str
    name: str
    value: Any                       # text -> str, bool/checkbox -> bool, select -> option label, multiselect -> list, file -> path
    option: Optional[str] = None     # the option label to choose (select/multiselect: first one chosen)
    how: str = ""                    # human-readable provenance shown in the UI ("profile: yoe", "saved rule", ...)
    required: bool = False
    options: List[str] = field(default_factory=list)   # multiselect: every option to choose
    skip: bool = False               # only ever returned by resolve() for `__skip__` rules; build_plan drops these
    widget: str = ""                 # how the runner finds the control (forms.WIDGETS), copied from the Question

    def asdict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Plan:
    fills: List[Fill] = field(default_factory=list)
    missing: List[Question] = field(default_factory=list)      # required questions nobody could answer confidently
    questions: List[Question] = field(default_factory=list)    # every question read from the form
    skipped: List[Question] = field(default_factory=list)      # dropped by a `__skip__` rule
    why: Dict[str, str] = field(default_factory=dict)          # missing question label -> category (see missing_reason)
    captcha: str = ""                                          # forms.captcha_from_html() verdict for the page, when known

    def categories(self) -> Dict[str, List[str]]:
        """Missing questions grouped by why they could not be answered (category -> labels)."""
        out: Dict[str, List[str]] = {}
        for q in self.missing:
            out.setdefault(self.why.get(q.label, "unknown question"), []).append(q.label)
        return out

    @property
    def ready(self) -> bool:
        return not self.missing

    def asdict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------------------------------------- option picking
_UNIT_DAYS = {"day": 1.0, "week": 7.0, "month": 30.0, "year": 365.0, "yr": 365.0}
_UNIT_YEARS = {"day": 1 / 365, "week": 7 / 365, "month": 1 / 12, "year": 1.0, "yr": 1.0}
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|months?|years?|yrs?)?", re.I)
_INF = float("inf")


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+]", " ", s.lower())).strip()


def _range(opt: str, unit: Optional[str]) -> Optional[Tuple[float, float, bool, bool]]:
    """Option text -> (lo, hi, lo_inclusive, hi_inclusive) in `unit` ("days" | "years" | None = plain numbers), or None."""
    s = opt.lower().replace("–", "-").replace("—", "-")
    toks = _NUM_RE.findall(s)
    table = _UNIT_DAYS if unit == "days" else _UNIT_YEARS
    if not toks:
        return (0.0, 0.0, True, True) if re.search(r"\b(immediate|immediately|none|fresher|no experience|zero)\b", s) else None
    units: List[Optional[str]] = [(u.lower().rstrip("s") if u else None) for _, u in toks]
    carry = None
    for i in range(len(units) - 1, -1, -1):          # "1-3 years": the unit belongs to both numbers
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
        return (nums[0], _INF, False, True)
    if "+" in s or re.search(r"at least|or more|and above|minimum|\bmin\b|\bplus\b|greater", s):
        return (nums[0], _INF, True, True)
    if len(nums) >= 2:
        lo, hi = sorted(nums[:2])
        return (lo, hi, True, True)
    return (nums[0], nums[0], True, True)


def _in(v: float, r: Tuple[float, float, bool, bool]) -> bool:
    lo, hi, li, hinc = r
    return (v >= lo if li else v > lo) and (v <= hi if hinc else v < hi)


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def pick_option(value: Any, options: Sequence[str], unit: Optional[str] = None) -> Optional[str]:
    """Choose the option that means `value`, or None when nothing (or more than one thing) fits. unit: "days" | "years" | None.

    bool -> Yes/No style options; numbers -> exact text or the single numeric range that contains them ("1-3 years", "30+ days",
    "Less than 30 days"); text -> exact, then synonym group, then prefix, then whole-word containment (each stage must be unambiguous;
    prefix and containment never reach a different known name or cross between decline and non-decline wording).
    """
    options = [o for o in options if o is not None]
    if not options or value is None:
        return None
    if isinstance(value, bool):
        return pick_bool_option(value, options)
    s = str(value).strip()
    if not s:
        return None
    for o in options:                                  # exact (case/space/punctuation-insensitive)
        if _norm_text(o) == _norm_text(s):
            return o
    num = _to_float(s)
    if num is not None:
        ranges = [(o, _range(o, unit)) for o in options]
        pts = [o for o, r in ranges if r is not None and r[0] == r[1] == num]
        if len(pts) == 1:
            return pts[0]
        cont = [o for o, r in ranges if r is not None and _in(num, r)]
        return cont[0] if len(cont) == 1 else None
    syn = pick_synonym(s, options)
    if syn is not None:
        return syn
    ns = _norm_text(s)
    if len(ns) < 3:
        return None
    for stage in (lambda no: no.startswith(ns) or (len(no) >= 3 and ns.startswith(no)),
                  lambda no: re.search(r"\b" + re.escape(ns) + r"\b", no) is not None or
                  (len(no) >= 3 and re.search(r"\b" + re.escape(no) + r"\b", ns) is not None)):
        hits = [o for o in options if stage(_norm_text(o)) and not crosses(s, o)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None
    return None


_YES_RX = re.compile(r"^\s*(yes|y|true|i do|i am|i will|i have|i can|i agree|i accept|i consent|i acknowledge|i confirm|i certify|i understand|i have read|agree|accept|consent|acknowledge|confirm)\b", re.I)
_NO_RX = re.compile(r"^\s*(no|n|false|i do not|i am not|i don.t|i will not|i have not|i have never|i never|never|not|none)\b", re.I)


def pick_bool_option(value: bool, options: Sequence[str]) -> Optional[str]:
    """Yes/No style option for a boolean. Long labels work ("I have never been employed by Acme..."); ambiguity -> None."""
    word = "yes" if value else "no"
    exact = [o for o in options if _norm_text(o) == word]
    if len(exact) == 1:
        return exact[0]
    no = [o for o in options if _NO_RX.search(o)]
    if value:
        hits = [o for o in options if o not in no and not re.search(r"\bnever\b|\bnot\b", o, re.I)
                and (_YES_RX.search(o) or re.search(r"\b(currently|previously|formerly)\b", o, re.I))]
    else:
        hits = no or [o for o in options if re.search(r"\bnever\b|\bnot\b", o, re.I)]
    return hits[0] if len(hits) == 1 else None


def _bool_of(raw: Any) -> Optional[bool]:
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("y", "yes", "true", "1"):
        return True
    if s in ("n", "no", "false", "0"):
        return False
    return None


def _fmt_num(x: Any) -> str:
    f = _to_float(x)
    if f is None:
        return str(x)
    return str(int(f)) if f == int(f) else str(f)


# ------------------------------------------------------------------------------------------------------------- label rules
_EEO_RE = re.compile(r"\b(gender|sex|race|ethnicity|ethnic|veteran|disabilit\w*|pronouns?|sexual orientation|transgender|lgbtq?\w*|"
                     r"hispanic|latino|latinx|identify as|self[- ]identif\w*|protected class|age range|age group|age bracket|religio\w*|caste|"
                     r"marital status)\b", re.I)
DECLINE_RE = re.compile(r"decline|prefer not|do not wish|don.t wish|not to (say|answer|disclose|specify)|rather not|choose not|"
                        r"do not want to", re.I)
_MARKETING_RE = re.compile(r"marketing|newsletter|promotional|text messages?|\bsms\b|whatsapp|receive (updates|emails?|communications?|news)|"
                           r"future (opportunities|roles|jobs|positions)|keep me (informed|updated|posted)|talent (pool|community|network)|"
                           r"contact me", re.I)
_ADULT_RE = re.compile(r"\b(18|eighteen)\b.*\b(years?|age|older|above)\b|legal age|age of majority|over 18|at least 18|18 or (older|over)", re.I)
_THRESHOLD_RES = (re.compile(r"(?:more than|at least|over|minimum(?: of)?|min\.?|atleast|greater than)\s*(\d+)\+?\s*(?:years?|yrs?)", re.I),
                  re.compile(r"(\d+)\s*\+\s*(?:years?|yrs?)", re.I),
                  re.compile(r"(\d+)\s*(?:or more|and above|and up)\s*(?:years?|yrs?)", re.I))
_QUESTION_FORM_RE = re.compile(r"^(do|does|did|have|has|are|is|can|could|will|would)\b", re.I)
_SPECIFIC_EXP_RE = re.compile(r"experience\s+(?:\w+\s+){0,3}?(?:with|in|using|on|of)\s+"
                              r"(?!software\b|engineering\b|development\b|total\b|relevant\b|professional\b|similar\b|related\b|"
                              r"years?\b|the (?:industry|field)\b|this field\b|the role\b)\w", re.I)
_SANCTIONS_RE = re.compile(r"sanction|export control|embargo|politically exposed|restricted part(y|ies)|denied part(y|ies)|"
                           r"specially designated", re.I)
_NOT_ME_RE = re.compile(r"\b(partners?|relatives?|family|household|friends?|spouse|customers?|vendors?|competitors?|clients?)\b", re.I)
_ESSAY_RE = re.compile(r"\b(why|describe|tell us|explain|share|introduce yourself|motivat\w*|cover letter|what makes|in your own words|"
                       r"how would you|walk us through|give an example)\b", re.I)
_ACCOMMODATION_RE = re.compile(r"accommodat", re.I)
_SUBSTANTIVE_CONSENT_RE = re.compile(r"record(ed|ing|s)?\b|\bai\b|artificial intelligence|note[- ]?tak\w*|transcri|background (check|screen)|"
                                     r"credit check|drug|biometric|fingerprint|polygraph|monitor|screen(ed|ing) |genetic|medical", re.I)
_DETAIL_RE = re.compile(r"\b(explain|details?|describe|elaborate|specify|please provide|if yes|if so|if you (answered|selected)|"
                        r"full name|name of)\b", re.I)
_RESIDENCE_RE = re.compile(r"\b(reside|resides|resident|residing|live|living|located|based)\b", re.I)
_REQUIRE_VISA_RE = re.compile(r"\b(require|requires|need|needs)\b[^?]*\b(visa|work permit|permit|right to work|work authori[sz]ation)\b", re.I)
_AUTHORISED_RE = re.compile(r"authori[sz]ed|eligible|legally (able|entitled|permitted)", re.I)
_GERUND_EXP_RE = re.compile(r"experience\s+(?:do you have\s+|you have\s+|you've had\s+)?\w+ing\b", re.I)
_EMPLOYER_RE = re.compile(r"\b(employer|employers|company|companies|position|title|role|employment history|describe)\b", re.I)
_FOREIGN_PAY_RE = re.compile(r"[$€£]|\b(usd|eur|gbp|cad|aud|sgd|dollars?|euros?|pounds?)\b", re.I)
_PAY_PART_RE = re.compile(r"\b(variable|bonus|equity|stock|esop|incentive|fixed|base)\b", re.I)
_FORMAT_RE = re.compile(r"\b(mm|dd|yyyy)\b|\d{1,2}/\d{1,2}", re.I)
_ORIGIN_RE = re.compile(r"citizen|nationality|birth|\bborn\b|origin|passport|\btax\b", re.I)
_REGION_RE = re.compile(r"\bstate\b|province|region|\bzip\b|postal", re.I)

_COUNTRIES = {
    "us": r"united states|u\.s\.a?\.?|usa|america", "uk": r"united kingdom|great britain|britain|england|\buk\b|u\.k\.",
    "india": r"india", "canada": r"canada", "germany": r"germany", "france": r"france", "spain": r"spain", "italy": r"italy",
    "netherlands": r"netherlands|holland", "ireland": r"ireland", "poland": r"poland", "portugal": r"portugal", "sweden": r"sweden",
    "switzerland": r"switzerland", "australia": r"australia", "new zealand": r"new zealand", "singapore": r"singapore",
    "japan": r"japan", "korea": r"korea", "china": r"china", "hong kong": r"hong kong", "israel": r"israel",
    "uae": r"united arab emirates|\buae\b|dubai", "saudi arabia": r"saudi", "brazil": r"brazil", "mexico": r"mexico",
    "argentina": r"argentina", "colombia": r"colombia", "costa rica": r"costa rica", "chile": r"chile", "philippines": r"philippines",
    "indonesia": r"indonesia", "malaysia": r"malaysia", "vietnam": r"vietnam", "thailand": r"thailand", "taiwan": r"taiwan",
    "turkey": r"turkey|t\u00fcrkiye", "romania": r"romania", "ukraine": r"ukraine", "egypt": r"egypt", "nigeria": r"nigeria",
    "south africa": r"south africa", "kenya": r"kenya", "pakistan": r"pakistan", "bangladesh": r"bangladesh", "sri lanka": r"sri lanka",
    "eu": r"european union|\beu\b|\bemea\b|\beea\b",
}
_COUNTRY_RXS = [(k, re.compile(r"\b(?:" + v + r")(?!\w)", re.I)) for k, v in _COUNTRIES.items()]


def _countries_in(text: str) -> set:
    return {k for k, rx in _COUNTRY_RXS if rx.search(text)}


_NONE_OPTION_RE = re.compile(r"^\s*(none of the above|none|not applicable|n/?a|no[,.]? none)\b", re.I)

# Plain profile-backed rules: (regex on the normalised label, answers key). Order matters: first match wins.
# Boolean keys carry a yes/no; the others carry text.
_STD: List[Tuple[str, str]] = [
    (r"years? of .*experience|how many years|total experience|experience in years|years? of (work|professional|relevant|industry)|"
     r"work experience", "yoe"),
    (r"preferred (first )?name", "first_name"), (r"first name|given name|forename", "first_name"),
    (r"last name|surname|family name", "last_name"), (r"^(full |legal |your )?name$|^full name|^legal name", "full_name"),
    (r"e-?mail", "email"), (r"\bphone\b|mobile|contact number|telephone", "phone"),
    (r"linkedin", "linkedin"), (r"github", "github"), (r"portfolio|personal (web)?site|website|\bblog\b", "website"),
    (r"resume|\bcv\b|curriculum vitae", "__resume"), (r"cover letter", "__cover"),
    (r"graduat\w* (year|date)|year of graduation|passing year|year of passing|when (did|will) you graduate", "graduation_year"),
    (r"universit|college|institut(e|ion)\b|alma mater", "university"),
    (r"^(your )?(highest )?degree\b|highest (level of )?(education|degree|qualification)|level of education|education level|"
     r"^(your )?(highest )?qualification\b", "degree"),
    (r"current (company|employer)|present (company|employer)", "current_company"),
    (r"current (job )?(title|role|position|designation)", "current_title"),
    (r"(expected|desired|target|expecting).*(ctc|salary|compensation|pay\b)|salary expectation|compensation expectation|"
     r"expectation.*(ctc|salary)|ctc expectation|(salary|compensation|pay) (requirements?|expectations?)", "expected_ctc"),
    (r"(current|present|last drawn|existing).*(ctc|salary|compensation|pay\b)|\bctc\b|annual (salary|compensation)", "current_ctc"),
    (r"notice period|period of notice|notice (time|duration)|serving (your )?notice|how (soon|early|quickly).*(join|start)|"
     r"available to (join|start)|joining time|when can you (join|start)", "notice_days"),
    (r"sponsor", "needs_sponsorship"),
    (r"authori[sz]ed to work|legally (authori[sz]ed|eligible|able)|right to work|eligible to work|work authori[sz]ation|work permit",
     "authorized_to_work"),
    (r"relocat", "willing_to_relocate"),
    (r"on-?site|in[- ]office|from (our|the) .*office|hybrid|in-person|days a week|days per week", "willing_onsite"),
    (r"(worked|employed|work) (for|at|with) .*(before|previously|currently)|previously (worked|employed)|"
     r"(currently|presently) (an )?employ\w* (by|at|with)|former (employee|contractor)|(current|former) (employee|contractor)|"
     r"ever (worked|been employed)", "worked_here_before"),
    (r"how did you (hear|find|learn)|where did you (hear|find|learn|see)|referral source|source of (application|referral)",
     "how_heard"),
    (r"\bcity\b|current location|where are you (currently )?(based|located)|^location|location \(|"
     r"where do you (currently )?live\b|place of residence", "city"),
    (r"\bcountry\b", "country"),
    (r"\bconsent\b|\bagree\b|\backnowledg|\bcertify\b|privacy|terms (and|&) conditions|terms of (use|service)|\baccurate\b|\btruthful\b|"
     r"gdpr|data (processing|protection)|i have read|i understand|i hereby|\bconfirm\b.*\b(true|correct|complete)\b|"
     r"true and (correct|complete|your own)", "consent"),
]
_STD_RX = [(re.compile(rx, re.I), k) for rx, k in _STD]
_BOOL_KEYS = ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite", "worked_here_before", "adult", "consent")
_UNITS = {"notice_days": "days", "yoe": "years", "graduation_year": None}
_DEGREE_LEVELS = [(r"\b(b\.?\s?tech|b\.?\s?e\b|b\.?\s?sc|bca|b\.?\s?s\b|bachelor\w*|undergrad\w*)", "bachelor"),
                  (r"\b(m\.?\s?tech|m\.?\s?e\b|m\.?\s?sc|mca|m\.?\s?s\b|mba|master\w*|postgrad\w*)", "master"),
                  (r"\b(ph\.?\s?d|doctorate|doctoral)", "doctor"), (r"\b(diploma)", "diploma"), (r"\bassociate", "associate")]


def _norm_label(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*:]", "", label.lower())).strip()


def _as_question(q: Any) -> Question:
    if isinstance(q, Question):
        return q
    return Question(label=str(q.get("label", "")), required=bool(q.get("required")), kind=str(q.get("kind", "other")),
                    name=str(q.get("name", "")), options=list(q.get("options") or []), ftype=str(q.get("ftype", "") or ""),
                    widget=str(q.get("widget", "") or ""))


def _fill(q: Question, value: Any, how: str, option: Optional[str] = None, options: Optional[List[str]] = None) -> Fill:
    return Fill(label=q.label, kind=q.kind, name=q.name, value=value, option=option, how=how, required=q.required, options=options or [],
                widget=q.widget)


def _file_fill(q: Question, raw: Any, how: str) -> Optional[Fill]:
    return _fill(q, str(raw), how) if raw and os.path.exists(str(raw)) else None


def _choose(q: Question, raw: Any, how: str, unit: Optional[str] = None, key: str = "") -> Optional[Fill]:
    """Turn an answer value into a Fill for this question's kind, or None when it does not fit."""
    kind, opts = q.kind, q.options
    if kind == "multiselect":
        raws = raw if isinstance(raw, (list, tuple)) else [raw]
        chosen = [pick_option(r, opts, unit) for r in raws]
        if not chosen or any(c is None for c in chosen):
            return None
        return _fill(q, list(chosen), how, option=chosen[0], options=list(chosen))
    if kind == "select":
        if key in ("expected_ctc", "current_ctc") and any(_LPA_RE.search(x) for x in opts):
            o = _pick_lpa(raw, opts)                 # rupees must never be compared with lakh bands ("> 25 LPA")
        else:
            o = pick_option(raw, opts, unit)
        if o is None and key == "degree":
            for rx, level in _DEGREE_LEVELS:
                if re.search(rx, str(raw), re.I):
                    o = pick_option(level, opts)
                    break
        return _fill(q, o, how, option=o) if o is not None else None
    if kind in ("bool", "checkbox"):
        b = _bool_of(raw)
        return _fill(q, b, how) if b is not None else None
    if kind in ("text", "textarea"):
        if isinstance(raw, bool):
            return _fill(q, "Yes" if raw else "No", how)
        return _fill(q, str(raw), how)
    return None


_LPA_RE = re.compile(r"\b(lpa|lakhs?|lacs?)\b", re.I)


def _pick_lpa(raw: Any, options: Sequence[str]) -> Optional[str]:
    """Indian pay options are often bands in lakhs per annum ("20 - 25 LPA"); an answer in rupees (2400000) is converted."""
    if not any(_LPA_RE.search(o) for o in options):
        return None
    m = re.fullmatch(r"\s*([\d,]+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?)?\s*", str(raw), re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    lakhs = n if m.group(2) or n < 1000 else n / 100000.0
    return pick_option(_fmt_num(lakhs), options)


def _threshold(label: str, q: Question) -> Optional[int]:
    """'Do you have more than 3+ years of experience?' -> 3, only for yes/no style questions."""
    yes_no_options = any(re.match(r"\s*(yes|no)\b", o, re.I) for o in q.options)
    yes_no = q.kind in ("bool", "checkbox") or (q.kind == "select" and yes_no_options) or \
        (q.kind in ("text", "textarea") and _QUESTION_FORM_RE.match(label) is not None)
    if not yes_no:
        return None
    for rx in _THRESHOLD_RES:
        m = rx.search(label)
        if m:
            return int(m.group(1))
    return None


def _rule_for(rules: Sequence[Dict[str, Any]], label: str, kind: str, options: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    wanted = option_key(options)
    for r in rules or []:
        if r.get("kind") and r.get("kind") != kind:
            continue
        if r.get("options") and list(r["options"]) != wanted:
            continue          # learned for a question offering other choices
        try:
            if re.search(str(r.get("match", "")), label, re.I):
                return r
        except re.error:
            continue
    return None


def resolve(question: Any, answers: Dict[str, Any]) -> Optional[Fill]:
    """Question (+ answers bank) -> Fill, or None when no confident answer exists. Never guesses."""
    q = _as_question(question)
    label = _norm_label(q.label)
    kind, opts = q.kind, q.options
    rule = _rule_for(answers.get("rules") or [], label, kind, opts)

    # 1. Demographic / EEO: only ever "decline to self-identify".
    if _EEO_RE.search(label):
        if rule and rule.get("answer") == SKIP:
            return Fill(q.label, kind, q.name, None, None, "you chose to skip (conditional question)", q.required, skip=True)
        if kind in ("select", "multiselect"):
            o = next((o for o in opts if DECLINE_RE.search(o)), None)
            if o:
                return _fill(q, [o] if kind == "multiselect" else o, "declined to self-identify", option=o,
                             options=[o] if kind == "multiselect" else None)
        return None

    # 2. Saved rules (the user's own answers; "__skip__" = conditional question to leave alone).
    if rule is not None:
        if rule.get("answer") == SKIP:
            return Fill(q.label, kind, q.name, None, None, "you chose to skip (conditional question)", q.required, skip=True)
        if kind == "file":
            return _file_fill(q, rule.get("answer"), "saved rule")
        return _choose(q, rule.get("answer"), "saved rule")

    # 3. Never auto-opt-in to marketing / future-contact / SMS, and never answer an accommodation (disability-adjacent) question.
    if _MARKETING_RE.search(label) or _ACCOMMODATION_RE.search(label):
        return None

    yoe = answers.get("yoe")
    has_yoe = yoe not in (None, "")

    # 4. Age gate (must run before the years-threshold rule: "at least 18 years").
    if _ADULT_RE.search(label) and kind != "file":
        return _bool_answer(q, answers.get("adult"), "profile: adult", "adult")

    # 5. "Do you have more than 3+ years of experience?" -> profile yoe.
    n = _threshold(label, q)
    if n is not None:
        if not has_yoe or _to_float(yoe) is None:
            return None
        return _choose(q, _to_float(yoe) >= n, f"profile: {_fmt_num(yoe)} yrs vs {n}+", key="threshold")

    # 6. Sanctions / export-control declarations: the only multi-select with a safe default ("None of the above").
    if kind == "multiselect" and _SANCTIONS_RE.search(label):
        o = next((o for o in opts if _NONE_OPTION_RE.search(o)), None)
        return _fill(q, [o], "declaration: none of the above", option=o, options=[o]) if o else None

    # 7. Profile-backed label rules.
    key = next((k for rx, k in _STD_RX if rx.search(label)), None)
    decided, hinted = _hint_rule(q, label, key, answers)
    if decided:
        return hinted
    if key is None:
        return None
    if key in ("authorized_to_work", "needs_sponsorship"):
        named = _countries_in(label)
        if named and named != _countries_in(str(answers.get("country") or "")):
            return None          # authorisation is per country; the profile answers for its own country only
        if kind in ("bool", "checkbox") and "?" not in label and not _QUESTION_FORM_RE.match(label):
            return None          # a notice about the right to work is an acknowledgement, not the yes/no question
        if _REQUIRE_VISA_RE.search(label):
            if _AUTHORISED_RE.search(label):
                return _combined_work_auth(q, label, answers)
            key = "needs_sponsorship"
    if key == "authorized_to_work" and re.search(r"sponsor", label):
        return _combined_work_auth(q, label, answers)
    if key == "needs_sponsorship" and _AUTHORISED_RE.search(label):
        return _combined_work_auth(q, label, answers)
    if key == "worked_here_before" and _NOT_ME_RE.search(label):
        return None              # "employed by a partner / do relatives work here": not about you and this company
    if key == "__resume":
        return _file_fill(q, answers.get("resume_path"), "resume file") if kind == "file" else None
    if key == "__cover":
        return _file_fill(q, answers.get("cover_letter_path"), "cover letter file") if kind == "file" else None
    if kind == "file":
        return None
    if key == "full_name":
        raw = f"{answers.get('first_name', '')} {answers.get('last_name', '')}".strip()
        return _choose(q, raw, "profile: name") if raw and kind in ("text", "textarea") else None
    if key in _BOOL_KEYS:
        if kind in ("text", "textarea") and key != "consent" and (_DETAIL_RE.search(label) or not _QUESTION_FORM_RE.match(label)):
            return None          # a yes/no answer does not belong in a details or name box
        if key == "willing_onsite" and _RESIDENCE_RE.search(label):
            return None          # "do you reside in X" is not "can you work on site"
        if key == "consent":
            if not answers.get("consent") or kind == "text" or kind == "textarea" or _SUBSTANTIVE_CONSENT_RE.search(label):
                return None
            return _choose(q, True, "consent: you allowed ticking consent boxes", key="consent")
        return _bool_answer(q, answers.get(key), f"profile: {key}", key)
    if key == "yoe":
        if not has_yoe or kind in ("bool", "checkbox") or _SPECIFIC_EXP_RE.search(label) or _GERUND_EXP_RE.search(label) \
                or _EMPLOYER_RE.search(label):
            return None
        raw = _fmt_num(yoe)
        return _choose(q, raw, f"profile: yoe {raw}", unit="years", key=key)
    raw = answers.get(key)
    if raw is None or raw == "" or kind in ("bool", "checkbox"):
        return None
    if key in ("expected_ctc", "current_ctc") and _FOREIGN_PAY_RE.search(q.label):
        return None              # the profile amount is in the user's own currency
    if key == "current_ctc" and _PAY_PART_RE.search(label):
        return None              # a part of the pay (variable, bonus, equity) is not the whole package
    if key == "graduation_year" and _FORMAT_RE.search(q.label):
        return None
    if key in ("city", "country") and (_ORIGIN_RE.search(label) or (key == "city" and _REGION_RE.search(label))):
        return None
    if key == "website" and (_ESSAY_RE.search(label) or re.search(r"what you|you built", label)):
        return None
    if key == "notice_days":
        s = str(raw).strip()
        if kind in ("text", "textarea") and _to_float(s) is not None:
            raw = _fmt_num(s) if re.search(r"\bin days\b|\(days\)|number of days", label) else f"{_fmt_num(s)} days"
        return _choose(q, raw, "profile: notice period", unit="days", key=key)
    if key == "how_heard":
        if kind in ("select", "multiselect"):
            f = _choose(q, raw, "profile: how you heard", key=key)
            if f:
                return f
            other = next((o for o in opts if _norm_text(o) == "other"), None)
            return _fill(q, [other] if kind == "multiselect" else other, "profile: how you heard (Other)", option=other,
                         options=[other] if kind == "multiselect" else None) if other else None
        return _choose(q, raw, "profile: how you heard", key=key)
    if key in ("city", "country") and kind in ("select", "multiselect"):
        return _choose(q, raw, f"profile: {key}", key=key)
    return _choose(q, raw, f"profile: {key}", unit=_UNITS.get(key), key=key)


def _bool_answer(q: Question, raw: Any, how: str, key: str) -> Optional[Fill]:
    if raw is None or raw == "":
        return None
    b = _bool_of(raw)
    if b is None:
        return None
    return _choose(q, b, how, key=key)


def _combined_work_auth(q: Question, label: str, answers: Dict[str, Any]) -> Optional[Fill]:
    """'Authorized to work here without requiring sponsorship?' -> yes only when authorized and no sponsorship is needed.
    Any other mix of the two questions in one label is ambiguous, so it is left for the human."""
    if not re.search(r"without|not (?:\w+ )?(?:require|need)|no (?:visa )?sponsor", label):
        return None
    auth, spons = _bool_of(answers.get("authorized_to_work")), _bool_of(answers.get("needs_sponsorship"))
    if auth is None or spons is None:
        return None
    return _choose(q, auth and not spons, "profile: authorized and sponsorship", key="authorized_to_work")


# HTML Standard autofill field names (form-control-infrastructure.html#autofill) whose meaning is a profile key.
_AUTOFILL_KEYS = {"name": "full_name", "given-name": "first_name", "family-name": "last_name", "email": "email", "tel": "phone",
                  "tel-national": "phone", "organization": "current_company", "organization-title": "current_title",
                  "address-level2": "city", "country": "country", "country-name": "country", "url": "website"}
_AUTOFILL_CONTACT = ("email", "tel", "tel-national")
# data-qa ids on the public Lever apply page (tests/apply/fixtures/html/lever_form.html).
_AUTOMATION_KEYS = {"name-input": "full_name", "email-input": "email", "phone-input": "phone", "org-input": "current_company"}


def _hint_rule(q: Question, label: str, label_key: Optional[str], answers: Dict[str, Any]) -> Tuple[bool, Optional[Fill]]:
    """The page's own autocomplete / automation id as a second opinion on the label: (decided, fill). Not decided when there is no
    usable hint or it agrees with the label ("url" fits any web address label); a hint that disagrees with the label, or with the
    other hint, decides "no answer". Only a bare "Name" label gives way to a hint asking for the first or last name."""
    toks = [t for t in re.split(r"[\t\n\f\r ]+", q.hints.get("autocomplete", "").lower()) if t]
    if toks and toks[-1] == "webauthn":
        toks.pop()
    field_name = toks.pop() if toks else ""
    if toks and toks[0].startswith("section-"):
        toks.pop(0)
    if toks and toks[0] in ("home", "mobile") and field_name in _AUTOFILL_CONTACT:
        toks.pop(0)
    auto = _AUTOFILL_KEYS.get(field_name) if not toks else None
    keys = {k for k in (auto, _AUTOMATION_KEYS.get(q.hints.get("automation", ""))) if k}
    if not keys:
        return False, None
    key = keys.pop()
    if keys:
        return True, None
    if key == label_key or (key == "website" and label_key in ("linkedin", "github")):
        return False, None
    if label_key is not None and not (label_key == "full_name" and key in ("first_name", "last_name")
                                      and re.fullmatch(r"(your )?name", label)):
        return True, None
    if _ORIGIN_RE.search(label) or _TRUTH_RE.search(label) or _IDENTITY_RE.search(label) or _PAY_RE.search(label):
        return True, None
    raw = f"{answers.get('first_name', '')} {answers.get('last_name', '')}".strip() if key == "full_name" else answers.get(key)
    if raw is None or raw == "" or q.kind not in ("text", "select") or (key == "full_name" and q.kind != "text") \
            or (field_name == "country" and q.kind != "select") or (field_name == "tel-national" and str(raw).startswith("+")):
        return True, None
    how = f"autocomplete {field_name}" if auto == key else f"field id {q.hints.get('automation')}"
    return True, _choose(q, raw, f"profile: {key} (page {how})", key=key)


# ------------------------------------------------------------------------------------------------------------------ planning
def build_plan(job: Any, answers: Dict[str, Any], questions: Optional[List[Question]] = None) -> Plan:
    """Read the form (read-only network) and plan it. `questions` lets callers/tests supply an already-read form."""
    form = questions if questions is not None else read_form(job)
    qs = list(form)
    plan = Plan(questions=qs, captcha=str((getattr(form, "meta", None) or {}).get("captcha", "")))
    facts: List[Any] = []
    for q in qs:
        if re.fullmatch(r"\s*(latitude|longitude)\s*", q.label, re.I):
            continue   # hidden fields the Location picker fills in by itself
        f = resolve(q, answers)
        if f is None and q.required and not _profile_has(q, answers):
            from . import resume_infer   # here, not at the top: resume_infer imports this module
            if not facts:
                facts.append(resume_infer.facts_for_answers(answers))
            f = resume_infer.resolve_from_resume(q, facts[0])
        if f is not None and f.skip:
            plan.skipped.append(q)
        elif f is None:
            if q.required:
                plan.missing.append(q)
                plan.why[q.label] = missing_reason(q, answers, facts=facts[0] if facts else None)
        else:
            plan.fills.append(f)
    return plan


def _profile_has(q: Question, answers: Dict[str, Any]) -> bool:
    # The user's own degree / school / year never loses to a resume inference, even when it fits none of the options.
    key = next((k for rx, k in _STD_RX if rx.search(_norm_label(q.label))), None)
    return key in ("degree", "graduation_year", "university") and answers.get(key) not in (None, "")


def missing_reason(question: Any, answers: Dict[str, Any], facts: Any = None) -> str:
    """Why a required question has no confident answer: one short category for the UI / preflight / reports.
    facts: resume_infer.ResumeFacts; a weaker resume suggestion for the question is then reported for confirmation."""
    q = _as_question(question)
    label = _norm_label(q.label)
    if facts is not None:
        from . import resume_infer
        s = resume_infer.suggestion_for(q, answers, facts)
        if s is not None:
            return f"confirm resume suggestion: {s.key}"
    if _EEO_RE.search(label):
        return "demographic question without a decline option"
    if q.kind == "file":
        return "file upload (set the resume / cover-letter path)" if re.search(r"resume|\bcv\b|cover", label) else "file upload"
    if q.kind == "other":
        return "unsupported field type (" + (q.ftype or "unknown") + ")"
    if q.kind == "textarea" or (q.kind == "text" and _ESSAY_RE.search(label)):
        return "essay / free text (never invented)"
    if _MARKETING_RE.search(label):
        return "marketing opt-in (never ticked)"
    key = next((k for rx, k in _STD_RX if rx.search(label)), None)
    if key == "consent":
        return "consent box (turn on consent in your answers)" if not answers.get("consent") else "consent wording not recognised"
    if _SPECIFIC_EXP_RE.search(label) or _threshold(label, q) is not None:
        return "skill-specific experience"
    if key in ("authorized_to_work", "needs_sponsorship") and re.search(r"sponsor", label) and re.search(r"authori|eligible", label):
        return "combined work-authorisation question"
    if key:
        raw = answers.get(key.lstrip("_")) if key != "full_name" else answers.get("first_name")
        if key == "yoe":
            raw = answers.get("yoe")
        if raw in (None, ""):
            return f"profile answer missing: {key.lstrip('_')}"
        return "no option matches your answer"
    return "unknown question"


_TRUTH_RE = re.compile(r"authori[sz]ed|sponsor|\bvisa\b|work permit|right to work|citizen|nationality|immigration|legally|criminal|convict|"
                       r"felony|arrest|misdemeanou?r|security clearance", re.I)
_IDENTITY_RE = re.compile(r"date of birth|\bdob\b|birth|\bssn\b|social security|national id|passport|aadhaar|\bpan\b|tax id|password|"
                          r"bank|account number|driver.?s licen[sc]e number", re.I)
_PAY_RE = re.compile(r"salary|compensation|\bctc\b|\bpay\b|hourly|\brate\b|\bbonus\b|equity", re.I)
_RELATION_RE = re.compile(r"\bworked (for|at|with)|\bemployed|\bemployees?\b|\brelatives?\b|\brelated to|\bfamily|\breferred|\breferral|\bfriend", re.I)
_SELF_RATING_RE = re.compile(r"years?\b.*experience|experience.*\byears?|how (many|much)\b.*\b(years?|months?)", re.I)


def learn_block(question: Any, company: str = "") -> str:
    """Why a question's answer is never learned from the user's typing ("" when it may be). The user's own answer to these stays
    with the user: sensitive or legal wording, consents, pay, identity numbers, anything about relationships with the employer,
    essays, self-ratings, and questions that name the company (they would not carry to another employer)."""
    q = _as_question(question)
    label = _norm_label(q.label)
    everything = label + " " + " ".join(q.options)
    if q.kind not in ("text", "select", "multiselect"):
        return "this kind of field is not learned"
    if not label or len(label) > 200:
        return "no usable question text"
    if _EEO_RE.search(everything) or DECLINE_RE.search(" ".join(q.options)) and _EEO_RE.search(label):
        return "demographic question"
    if _TRUTH_RE.search(everything) or _IDENTITY_RE.search(label):
        return "legal, work authorisation or identity question"
    if _MARKETING_RE.search(everything) or _ACCOMMODATION_RE.search(everything) or _SUBSTANTIVE_CONSENT_RE.search(label) \
            or _SANCTIONS_RE.search(label) or next((k for rx, k in _STD_RX if rx.search(label)), None) == "consent":
        return "consent or declaration"
    if _PAY_RE.search(label):
        return "pay question"
    if _RELATION_RE.search(label) or _NOT_ME_RE.search(label):
        return "question about relationships with the employer"
    if _ESSAY_RE.search(label) or _SELF_RATING_RE.search(label):
        return "essay or self-rating"
    name = re.sub(r"[^a-z0-9 ]+", " ", str(company).lower()).strip()
    if len(name) >= 3 and re.search(r"\b" + re.escape(name) + r"\b", re.sub(r"[^a-z0-9 ]+", " ", label)):
        return "names the employer"
    return ""
