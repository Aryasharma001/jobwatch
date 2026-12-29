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

import datetime
import html
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import options as _opt
from . import location, pay, places, workauth
from .answers import SKIP, VARIANT_KEY, concept_tokens, label_regex, negated, option_key, plain_label, rule_label
from .forms import Question, read_form
from .places import countries_in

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
    confidence: float = 1.0          # field classification x option score (options.band: high / review / blank)
    context: Dict[str, Any] = field(default_factory=dict)   # a city text fill: the profile place (location.target)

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
    review: List[Fill] = field(default_factory=list)           # required fills in the review band (also in missing)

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
def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+]", " ", s.lower())).strip()


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def pick_scored(value: Any, options: Sequence[str], unit: Optional[str] = None, label: str = "") -> Tuple[Optional[str], float]:
    """(option, score) for the option that means `value` (apply/options.py ladder); (None, score) when nothing is a clear match.
    unit: "days" | "years" | None. bool -> the option of that polarity (label: the question, so a statement option must be
    about it); numbers -> exact text or the numeric range that holds them (options.pick_number: "1-3 years", "30+ days",
    "Within 1 month");
    text -> exact, synonym group, then the scored ladder (never a different known name, decline on one side only, or a
    negation on one side only). Scores under options.ACCEPT and ties give no option."""
    options = [o for o in options if o is not None]
    if not options or value is None:
        return None, 0.0
    if isinstance(value, bool):
        return _opt.pick_bool(value, options, label)
    s = str(value).strip()
    if not s:
        return None, 0.0
    for o in options:                                  # exact (case/space/punctuation-insensitive)
        if _norm_text(o) == _norm_text(s):
            return o, 1.0
    num = _to_float(s)
    if num is not None:
        return _opt.pick_number(num, options, unit)
    return _opt.pick_text(s, options)


def pick_option(value: Any, options: Sequence[str], unit: Optional[str] = None) -> Optional[str]:
    """The option that means `value` when it is a confident match (score options.HIGH or more), else None."""
    o, sc = pick_scored(value, options, unit)
    return o if sc >= _opt.HIGH else None


def pick_bool_option(value: bool, options: Sequence[str]) -> Optional[str]:
    """Yes/No style option for a boolean. Long labels work ("I have never been employed by Acme..."); ambiguity -> None."""
    return _opt.pick_bool(value, options)[0]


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
_EEO_RE = re.compile(r"\b(gender|sex|race(?![\s-]+(?:conditions?|detect\w*|windows?|bugs?|free\b(?![\s-]*(?:text|form))))|ethnicity|ethnic|veteran|disabilit\w*|pronouns?|sexual orientation|transgender|lgbtq?\w*|"
                     r"hispanic|latino|latinx|identify as|self[- ]identif\w*|protected class|age range|age group|age bracket|religio\w*|caste|"
                     r"marital status)\b", re.I)
DECLINE_RE = re.compile(r"decline|prefer not|do not wish|don.t wish|not to (say|answer|disclose|specify)|rather not|choose not|"
                        r"do not want to", re.I)
_MARKETING_RE = re.compile(r"marketing|newsletter|promotional|text messages?|\bsms\b|whatsapp|receive (updates|emails?|communications?|news)|"
                           r"future (opportunities|roles|jobs|positions)|keep me (informed|updated|posted)|talent (pool|community|network)|"
                           r"contact me", re.I)
_ADULT_RE = re.compile(r"\b(18|eighteen)\b.*\b(years?|age|older|above)\b|legal age|age of majority|over 18|at least 18|18 or (older|over)", re.I)
_THRESHOLD_RES = (re.compile(r"(?:more than|at least|over|minimum(?: of)?|min\.?|atleast|greater than|exceeding|in excess of)\s*"
                             r"(\d+)\+?\s*(?:years?|yrs?)", re.I),
                  re.compile(r"(\d+)\s*\+\s*(?:years?|yrs?)", re.I),
                  re.compile(r"(\d+)\s*(?:or more|and above|and up)\s*(?:years?|yrs?)", re.I))
_QUESTION_FORM_RE = re.compile(r"^(do|does|did|have|has|are|is|can|could|will|would)\b", re.I)
# A limit or a negation next to a number of years ("no more than 5 years", "under 3 years", "in the last 5 years", "Do you not
# have 5+ years?") is never read as a threshold: the question goes to the person.
_LIMIT_RE = re.compile(r"\b(?:no|not) more than\b|\bat most\b|\bup ?to\b|\bless than\b|\bfewer than\b|\bunder\b|\bbelow\b|"
                       r"\bmax(?:imum)?\b|\bwithin\b|\bin the (?:last|past)\b|\bnot\b|n't\b|\bnever\b|\bexcept\b|\bexcluding\b", re.I)
_THRESHOLD_TOTAL_WORDS = frozenset("do you have possess hold a an the of in with experience exp years year yrs total overall professional "
                                   "work working relevant industry full time paid hands on software engineering development it yes "
                                   "no".split())
_SPECIFIC_EXP_RE = re.compile(r"experience\s+(?:\w+\s+){0,3}?(?:with|in|using|on|of)\s+"
                              r"(?!software\b|engineering\b|development\b|total\b|relevant\b|professional\b|similar\b|related\b|"
                              r"years?\b|the (?:industry|field)\b|this field\b|the role\b|it\b(?!\s*\w))\w", re.I)
_SANCTIONS_RE = re.compile(r"sanction|export control|embargo|politically exposed|restricted part(y|ies)|denied part(y|ies)|"
                           r"specially designated", re.I)
_NOT_ME_RE = re.compile(r"\b(partners?|relatives?|family|household|friends?|spouse|customers?|vendors?|competitors?|clients?)\b", re.I)
_ESSAY_RE = re.compile(r"\b(why|describe|tell us|explain|share|introduce yourself|motivat\w*|cover letter|what makes|in your own words|"
                       r"how would you|walk us through|give an example)\b", re.I)
_ACCOMMODATION_RE = re.compile(r"accommodat", re.I)
_SUBSTANTIVE_CONSENT_RE = re.compile(r"record(ed|ing|s)?\b|\bai\b|artificial intelligence|note[- ]?tak\w*|transcri|background (check|screen)|"
                                     r"credit check|drug|biometric|fingerprint|polygraph|monitor|screen(ed|ing) |genetic|medical|\bhealth\b|illness|"
                                     r"impairment", re.I)
_DETAIL_RE = re.compile(r"\b(explain|details?|describe|elaborate|specify|please provide|if yes|if so|if you (answered|selected)|"
                        r"full name|name of)\b", re.I)
_RESIDENCE_RE = re.compile(r"\b(reside|resides|resident|residing|live|living|located|based)\b", re.I)
# The profile's years of experience answer only a question about work: "how many years" alone may ask how long someone lived
# somewhere, held a visa or citizenship, or was married.
_WORK_YEARS_RE = re.compile(r"\b(?:experience|exp|work|worked|working|professional(?:ly)?|industry|career|employ\w*|software|"
                            r"engineering|development|developer|coding|programming)\b", re.I)
# The total-years rung answers only these whole wordings (after the trailing punctuation): any other "how many years"
# question may ask about part of a career (abroad, remotely, as a lead, part-time) and waits for the person.
_PLAIN_YOE_RE = re.compile(
    r"(?:total |overall )?years of (?:professional |work |relevant |industry )?experience|"
    r"how many years of (?:total |overall )?(?:professional |work |relevant |industry )?experience do you have(?: in total)?|"
    r"(?:total|overall)(?: or (?:total|overall))? (?:work |professional )?(?:experience|exp)"
    r"(?: \((?:in )?(?:years|yrs|months)\))?|years of experience in total|experience in years|"
    r"how many years have you been working(?: professionally)?|work experience(?: \((?:in )?(?:years|yrs|months)\))?")
_NOT_WORK_YEARS_RE = re.compile(r"\b(?:lived?|living|lives|resided?|resides|residing|residen\w*|stay(?:ed|ing)?|citizen\w*|"
                                r"visa|green card|permit|married|marriage|age|old|born|school|studied|study(?:ing)?)\b", re.I)
_REQUIRE_VISA_RE = re.compile(r"\b(require|requires|need|needs)\b[^?]*\b(visa|work permit|permit|right to work|work authori[sz]ation)\b", re.I)
_AUTHORISED_RE = re.compile(r"authori[sz]ed|eligible|legally (able|entitled|permitted)|(have|has) the right to work|"
                            r"(entitled|permitted|allowed) to work", re.I)
_GERUND_EXP_RE = re.compile(r"experience\s+(?:do you have\s+|you have\s+|you've had\s+)?\w+ing\b", re.I)
_EXP_MID_RE = re.compile(r"\byears?\s+of\s+([^?]*?)\s*\bexp(?:erience)?\b")
_TOTAL_EXP_WORDS = frozenset("total overall professional work working relevant industry full time full-time paid hands-on software "
                             "engineering development it".split())
_EMPLOYER_RE = re.compile(r"\b(employer|employers|company|companies|position|title|role|employment history|describe)\b", re.I)
_US_RE = re.compile(r"\bthe us\b(?!-)|\(us\)|\bin us\s*(?:\?|$)|\bus[- ](?:citizen\w*|residen\w*|persons?|based|work\w*|employ\w*|visa|"
                    r"green card|nationals?|government)\b")


def _skills_named(label: str) -> List[str]:
    from . import resume_infer   # here, not at the top: resume_infer imports this module
    return resume_infer.skills_named(label)


def _domain_experience(label: str) -> bool:
    """'Years of professional Data & Analytics experience', 'years of Java experience': a field or a skill between "years of"
    and "experience" is not the person's total experience."""
    m = _EXP_MID_RE.search(label)
    return m is not None and any(w not in _TOTAL_EXP_WORDS for w in re.findall(r"[\w+#&.-]+", m.group(1)))


def _countries_in(label: str) -> set:
    """The countries a lowercased work-authorisation question names; "the US" / "(US)" count, "tell us" does not."""
    return countries_in(label) | ({"us"} if _US_RE.search(label) else set())


_FOREIGN_PAY_RE = re.compile(r"[$€£]|\b(usd|eur|gbp|cad|aud|sgd|dollars?|euros?|pounds?)\b", re.I)
_PAY_PART_RE = re.compile(r"\b(variable|bonus|equity|stock|esop|incentive|fixed|base)\b", re.I)
_FORMAT_RE = re.compile(r"\b(mm|dd|yyyy)\b|\d{1,2}/\d{1,2}", re.I)
_ORIGIN_RE = re.compile(r"citizen|nationality|birth|\bborn\b|origin|passport|\btax\b", re.I)
_REGION_RE = re.compile(r"\bstate\b|province|region|\bzip\b|postal", re.I)
_LOC_RES_RE = re.compile(r"\b(reside|resides|resident|residing|live|living|located|based|present in)\b", re.I)
_OFFICE_BASED_RE = re.compile(r"\b(office|home|remote|site|hybrid|field)[- ]based\b", re.I)
_LOC_NEAR_RE = re.compile(r"commut\w*|\bwithin\s+(\d+)\s*(miles?|mi|km|kilomet\w*)\b|\barea\b|\bregion\b|\bvicinity\b|\bnear(by)?\b|"
                          r"\bclose to\b|\bgreater\b|\bmetro\w*", re.I)
_OFFICE_RE = re.compile(r"\boffices?\b|on-?site|in[- ]person|hybrid|\bdays? (a|per|each|every) week|times (a|per|each) week|"
                        r"in[- ]office", re.I)
_FULL_ONSITE_RE = re.compile(r"full[- ]time (on-?site|in[- ]office|in the office|in[- ]person)|fully (on-?site|in[- ]office|in[- ]person)|"
                             r"\b(5|five) days (a|per|each|every) week|\b(5|five) days ?/ ?(a )?week|on-?site (role|position|job)|100 ?% (on-?site|in[- ]office)", re.I)
_ASKS_YOU_RE = re.compile(r"\b(do|are|can|could|will|would|is|have) you\b", re.I)
_WH_RE = re.compile(r"^\s*(where|which|what|in what|in which|from where|how)\b", re.I)
_OTHER_RE = re.compile(r"^\s*(other|others|elsewhere|something else|none of the above)\b|\bother\s*\)?\s*$|\bnot listed\b", re.I)
_EMPLOYER_OTHER_RE = re.compile(r"affiliat|subsidiar|\bbrands?\b|parent company|group compan|owned by|government|procure|auditor|"
                                r"relationship|\bknow\b|referr|\brelated\b|reseller|\bwithin the (last|past)\b|\bin the (last|past) \d", re.I)
_CO_NAME = r"[A-Z0-9][\w&'\u2019.-]*(?:\s+(?:[A-Z0-9][\w&'\u2019.-]*|&|of|and))*"
_CO_RXS = (re.compile(r"\b(?:by|at|for|with|of)\s+(" + _CO_NAME + ")"),
           re.compile(r"(?i:\b(?:current|previous|former|past))\s+(" + _CO_NAME + r")\s+(?i:employee|contractor|intern|team member)"))
_CO_SUFFIX_RE = re.compile(r"\s+(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|plc|gmbh|ag|sa|pvt|private|pte|llp|lp|"
                           r"bv|nv|oy|ab|srl|spa|kk)$")
_HIRING_CO_RE = re.compile(r"\b(us|here|our (company|organi[sz]ation|team)|this (company|organi[sz]ation)|the company)\b", re.I)
_LANGS = ("english spanish french german portuguese italian dutch mandarin cantonese chinese japanese korean hindi arabic russian "
          "turkish polish swedish norwegian danish finnish hebrew greek czech hungarian romanian ukrainian vietnamese thai indonesian "
          "malay tagalog filipino bengali tamil telugu marathi kannada malayalam gujarati punjabi urdu persian farsi").split()
_SITE_VALUE_RE = re.compile(r"\b(company|official|corporate|employer|careers?)\b.*\b(web ?site|site|page|portal)\b|^careers?$", re.I)
_SITE_OPTION_RE = re.compile(r"\bcareers?\b|\bweb ?site\b|\bjob site\b|\b(company|corporate|official) site\b", re.I)
_NOT_SITE_RE = re.compile(r"\b(boards?|social|agenc\w*|recruit\w*|media|blog|advert\w*|referr\w*|events?|fairs?|expo|other|external|"
                          r"third|google|linkedin|indeed|glassdoor|universit\w*|campus|school|alumni|news|search|day)\b", re.I)
_SOURCE_STOP = {"company", "website", "web", "site", "page", "the", "our", "your", "job", "jobs", "from", "via", "other", "career",
                "careers", "official", "corporate", "employer", "portal"}
_SITE_WORDS = {"company", "our", "the", "official", "corporate", "direct", "directly", "to", "at", "on", "via", "website", "web", "site",
               "career", "careers", "page", "portal", "job", "jobs", "s", "com", "www"}
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")

_NONE_OPTION_RE = re.compile(r"^\s*(none of the above|none|not applicable|n/?a|no[,.]? none)\b", re.I)

# Plain profile-backed rules: (regex on the normalised label, answers key). Order matters: first match wins.
# Boolean keys carry a yes/no; the others carry text.
_STD: List[Tuple[str, str]] = [
    (r"years? of .*experience|how many years|total experience|experience in years|years? of (work|professional|relevant|industry)|"
     r"work experience|\b(total|overall)( or (total|overall))? exp(erience)?\b", "yoe"),
    (r"preferred (first )?name", "first_name"), (r"first name|given name|forename", "first_name"),
    (r"last name|surname|family name", "last_name"),
    (r"^(full |legal |your )?name$|^full name|^legal name|^full legal name|^(please )?(enter|provide) your (full |legal )+name$",
     "full_name"),
    (r"e-?mail|이메일", "email"), (r"\bphone\b|mobile|contact number|telephone|전화", "phone"),
    (r"linkedin", "linkedin"), (r"github", "github"), (r"portfolio|personal (web)?site|website|\bblog\b", "website"),
    (r"resume|\bcv\b|curriculum vitae", "__resume"), (r"cover letter", "__cover"),
    (r"sponsor|petition\b.*\bimmigration|immigration (status|support|sponsorship|petition)|employment[- ]based immigration",
     "needs_sponsorship"),
    (r"authori[sz]ed to work|legally (authori[sz]ed|eligible|able)|right to work|eligible to work|work authori[sz]ation|work permit|"
     r"(entitled|permitted|allowed) to work", "authorized_to_work"),
    (r"graduat\w* month|month of graduation", "graduation_month"),
    (r"graduat\w* (year|date)|year of graduation|passing year|year of passing|when (did|will) you graduate", "graduation_year"),
    (r"universit|college|institut(e|ion)\b|alma mater|^school( name)?$", "university"),
    (r"^(your )?(highest )?degree\b|highest (level of )?(education|degree|qualification)|level of education|education level|"
     r"^(your )?(highest )?qualification\b", "degree"),
    (r"(field|area|course|subject) of study|^(your )?((college|university|academic) )?major\b|\bmajor (field|subject|department|area)|"
     r"what (is|was) your major|academic discipline|^discipline$|^speciali[sz]ation$", "field_of_study"),
    (r"(current|present|most recent|latest)( ?/ ?previous)? (company|employer|organi[sz]ation)\b"
     r"(?![^?]*\b(notice|ctc|salary|compensation|comp|pay|location|address|city|website|size|industry)\b)", "current_company"),
    (r"current (job )?(title|role|position|designation)(?![^?]*\b(notice|ctc|salary|compensation|comp|pay)\b)", "current_title"),
    (r"\b(minimum|lowest|least)\b[^?]*\b(salary|ctc|compensation|pay)\b[^?]*\b(accept\w*|consider\w*|expect\w*|work for|join)|"
     r"\b(minimum|lowest) (acceptable|expected) (annual |yearly )?(salary|ctc|compensation|pay)\b|"
     r"\b(salary|ctc|compensation|pay) floor\b", "min_pay"),
    (r"(expected|desired|target|expecting).*(ctc|salary|compensation|comp\b|pay\b)|salary expectation|compensation expectation|"
     r"\b(ctc|salary|compensation|pay)\b[^?]*\b(seeking|looking for)\b|"
     r"expectation.*(ctc|salary)|ctc expectation|(salary|compensation|pay) (requirements?|expectations?)|"
     r"(salary|compensation|pay) (bracket|range|band)\b.*\b(consider\w*|looking|seek\w*|target\w*)", "expected_ctc"),
    (r"(current|present|last drawn|existing).*(ctc|salary|compensation|comp\b|pay\b)|\bctc\b|annual (salary|compensation)",
     "current_ctc"),
    (r"\b(earliest|desired|expected|possible|preferred|proposed|anticipated|potential) (start|starting|joining) date|"
     r"\bdate\b[^?]*\bavailab\w*|\bavailab\w*\b[^?]*\bdate\b", "available_from"),
    (r"notice period|period of notice|notice (time|duration)|serving (your )?notice|how (soon|early|quickly).*(join|start)|"
     r"available to (join|start)|availability to (join|start)|joining time|when can you (join|start)", "notice_days"),
    (r"relocat", "willing_to_relocate"),
    (r"on-?site|in[- ]office|from (our|the) .*office|hybrid|in-person|days (a|per|each|every) week|times (a|per|each) week|"
     r"days in (the|our) office|\bwfo\b|work(ing)? from (the )?office", "willing_onsite"),
    (r"(worked|employed|work) (for|at|with) .*(before|previously|currently)|previously (worked|employed)|"
     r"(currently|presently) (an )?employ\w* (by|at|with)|former (employee|contractor)|(current|former) (employee|contractor)|"
     r"ever (worked|been employed)|employed by .*\b(before|previously|in the past)|previously been employed|"
     r"previous (\S+ ){0,3}(employee|contractor)|ever been an? (employee|contractor)|current (\S+ ){1,3}employee\b",
     "worked_here_before"),
    (r"how did you (first )?(hear|find|learn|come across|get to know|come to know)|how you (heard|found|learned|learnt)|"
     r"where did you (first )?(hear|find|learn|see)|referral source|source of (application|referral)", "how_heard"),
    (r"\blanguages?\b|\bfluen\w*|\bspeak\b|\bbilingual\b", "languages"),
    (r"\bzip\b|zip ?code|postal ?code|post ?code|\bpin ?code\b|\bpincode\b", "postal_code"),
    (r"\b(state|province)\b[^?]*\b(reside|residence|live|living|located|based)\b|"
     r"\b(reside|live|living|located|based)\b[^?]*\b(state|province)\b|^(u\.?s\.? )?state$|^state ?/ ?(province|region)$|"
     r"^state or province$|^province$|^region$", "region"),
    (r"\bcity\b|current location|where are you (currently )?(based|located)|^location|location \(|^(home|your) location$|"
     r"where do you (currently )?live\b|place of residence|^위치|도시", "city"),
    (r"\bcountry\b|국가", "country"),
    (r"\bconsent\b|\bagree\b|\backnowledg|\bcertify\b|privacy|terms (and|&) conditions|terms of (use|service)|\baccurate\b|\btruthful\b|"
     r"gdpr|data (processing|protection)|i have read|i understand|i hereby|\bconfirm\b.*\b(true|correct|complete)\b|"
     r"true and (correct|complete|your own)", "consent"),
]
_STD_RX = [(re.compile(rx, re.I), k) for rx, k in _STD]
_NOTICE_RX = next(rx for rx, k in _STD_RX if k == "notice_days")
_NOT_A_NAME_RE = re.compile(r"\b(reason|leav\w*|left|how long|since|tenure|duration|years?|months?|joined|started|headcount|"
                            r"employees|size|manager|supervisor|aware|contact|reference|phone|e-?mail|number|address|notice|"
                            r"how much)\b", re.I)
_SOMEONE_ELSE_RE = re.compile(r"\b(employer|company|organi[sz]ation|manager|supervisor|reference|referee|referrer|recruiter|"
                              r"emergency|hr)\b", re.I)
_NOT_A_PERIOD_RE = re.compile(r"\blast (working )?(day|date)\b|\blwd\b|reliev\w*", re.I)
_NOT_THE_PACKAGE_RE = re.compile(r"take[- ]?home|in[- ]?hand|\bnet\b|after tax", re.I)
_NOTICE_VALUE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|wks?|months?|mos?)?")


def notice_days(raw: Any) -> Optional[float]:
    """A notice period as the owner wrote it ("60", "60 days", "8 weeks", "2 months", "immediate") in days, a month being 30 days
    and a week 7; None for anything else ("30-60 days", "negotiable")."""
    s = re.sub(r"\s+", " ", str(raw if raw is not None else "")).strip().lower()
    if re.fullmatch(r"immediate(ly)?( joiner)?", s):
        return 0.0
    m = _NOTICE_VALUE_RE.fullmatch(s)
    if not m:
        return None
    return float(m.group(1)) * {"d": 1, "w": 7, "m": 30}[(m.group(2) or "d")[0]]


_BOOL_KEYS = ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite", "worked_here_before", "adult", "consent")
_UNITS = {"notice_days": "days", "yoe": "years", "graduation_year": None}
# Degree names that mean the same qualification: (level, kind, pattern). A kind of None is the level in general ("Bachelor's").
_DEGREES = [("bachelor", "tech", r"\bb\.?\s?tech\b|\bb\.\s?e\b\.?|(?-i:\bBE\b)|\bb\.?\s?eng\b|bachelor\w* (of|in) (technology|engineering)"),
            ("bachelor", "science", r"\bb\.?\s?sc\b\.?|\bb\.\s?s\b\.?|(?-i:\bBS\b)|bachelor\w* (of|in) science"),
            ("bachelor", "arts", r"\bb\.\s?a\b\.?|(?-i:\bBA\b)|bachelor\w* (of|in) arts"),
            ("bachelor", "bca", r"\bbca\b|bachelor\w* (of|in) computer applications"),
            ("bachelor", "commerce", r"\bb\.?\s?com\b|bachelor\w* (of|in) commerce"),
            ("master", "tech", r"\bm\.?\s?tech\b|\bm\.\s?e\b\.?|(?-i:\bME\b)|\bm\.?\s?eng\b|master\w* (of|in) (technology|engineering)"),
            ("master", "science", r"\bm\.?\s?sc\b\.?|\bm\.\s?s\b\.?|(?-i:\bMS\b)|master\w* (of|in) science"),
            ("master", "arts", r"\bm\.\s?a\b\.?|(?-i:\bMA\b)|master\w* (of|in) arts"),
            ("master", "mba", r"\bmba\b|master\w* (of|in) business administration"),
            ("master", "mca", r"\bmca\b|master\w* (of|in) computer applications"),
            ("doctor", "phd", r"\bph\.?\s?d\b\.?|doctor\w* (of|in) philosophy"),
            ("bachelor", None, r"\bbachelor\w*|\bundergrad\w*"), ("master", None, r"\bmaster\w*|\bpost ?grad\w*"),
            ("doctor", None, r"\bdoctor\w*|\bdoctoral\b"), ("associate", None, r"\bassociate\w*"), ("diploma", None, r"\bdiploma\b")]
_DEGREE_RXS = [(level, kind, re.compile(rx, re.I)) for level, kind, rx in _DEGREES]


def _degree_kinds(text: str) -> Tuple[Optional[str], set]:
    """'B.Tech Computer Science' -> ('bachelor', {'tech'}); "Bachelor's degree" -> ('bachelor', set()); two levels -> (None, ...)."""
    levels, kinds = set(), set()
    for level, kind, rx in _DEGREE_RXS:
        if rx.search(text):
            levels.add(level)
            if kind:
                kinds.add(kind)
    return (levels.pop() if len(levels) == 1 else None), kinds


def _pick_degree(raw: Any, options: Sequence[str]) -> Optional[str]:
    """The option naming the user's degree, else the one naming its level in general; a different degree of the same level
    ("Master of Science" for an MBA) is never chosen."""
    level, kinds = _degree_kinds(str(raw))
    if level is None or len(kinds) > 1:
        return None
    for want_specific in (True, False):
        hits = []
        for o in options:
            ol, ok = _degree_kinds(o)
            if ol == level and ((kinds and kinds <= ok) if want_specific else not ok):
                hits.append(o)
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    return None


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
        picks = [pick_scored(r, opts, unit, q.label) for r in raws]
        if not picks or any(c is None for c, _sc in picks):
            return None
        chosen = [c for c, _sc in picks]
        f = _fill(q, list(chosen), how, option=chosen[0], options=list(chosen))
        f.confidence = min(sc for _c, sc in picks)
        return f
    if kind == "select":
        if key in ("expected_ctc", "current_ctc") and any(_LPA_RE.search(x) for x in opts):
            o = _pick_lpa(raw, opts)                 # rupees must never be compared with lakh bands ("> 25 LPA")
            sc = 1.0
        else:
            o, sc = pick_scored(raw, opts, unit, q.label)
        if o is None and key == "degree":
            o, sc = _pick_degree(raw, opts), 1.0
        if o is not None and key in ("country", "city") and _DEMOGRAPHIC_LIST_RE.search(" | ".join(opts)):
            o = None                                 # a country answer never lands in a list of ethnicities or nationalities
        if o is None:
            return None
        f = _fill(q, o, how, option=o)
        f.confidence = sc
        return f
    if kind in ("bool", "checkbox"):
        b = _bool_of(raw)
        return _fill(q, b, how) if b is not None else None
    if kind in ("text", "textarea"):
        if isinstance(raw, bool):
            return _fill(q, "Yes" if raw else "No", how)
        return _fill(q, str(raw), how)
    return None


_LPA_RE = re.compile(r"\b(lpa|lakhs?|lacs?)\b", re.I)
_DEMOGRAPHIC_LIST_RE = re.compile(r"\b(asian|black|white|hispanic|latin[oax]|caucasian|ethnic\w*|races?|indigenous|pacific islander|"
                                  r"african american|native american|alaska native|multiracial|two or more)\b|"
                                  r"(?:^|\|)\s*(indian|american|british|canadian|german|french|chinese|australian|irish|mexican|"
                                  r"filipino|japanese|korean|brazilian|nigerian|pakistani)\s*(?:\||$)", re.I)
REVIEW_CATEGORY = "check the closest match"
CLEAR_MATCH_CATEGORY = "no option is a clear match"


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


def _yes_no_shape(label: str, q: Question) -> bool:
    yes_no_options = any(re.match(r"\s*(yes|no)\b", o, re.I) for o in q.options)
    return q.kind in ("bool", "checkbox") or (q.kind == "select" and yes_no_options) or \
        (q.kind in ("text", "textarea") and _QUESTION_FORM_RE.match(label) is not None)


_MORE_THAN_RE = re.compile(r"\b(?:more than|over|greater than|exceeding|in excess of)\s*\d+\s*(?:years?|yrs?)\b", re.I)


def _passes(years: float, n: int, label: str) -> bool:
    """A number of years against a threshold: "more than / over / greater than / exceeding N" is strict, "N+" and "at least
    N" are not."""
    return years > n if _MORE_THAN_RE.search(label) else years >= n


def _vs(n: int, label: str) -> str:
    return f"more than {n}" if _MORE_THAN_RE.search(label) else f"{n}+"


def _threshold(label: str, q: Question) -> Optional[int]:
    """'Do you have more than 3+ years of experience?' -> 3, only for yes/no style questions without a limit (_LIMIT_RE)."""
    if not _yes_no_shape(label, q) or _LIMIT_RE.search(label):
        return None
    for rx in _THRESHOLD_RES:
        m = rx.search(label)
        if m:
            return int(m.group(1))
    return None


def _limited_years(label: str, q: Question) -> bool:
    """A yes/no question about a number of years with a limit or a negation in it (_LIMIT_RE)."""
    return _LIMIT_RE.search(label) is not None and re.search(r"\d+\s*\+?\s*(?:years?|yrs?)\b", label) is not None and \
        _yes_no_shape(label, q)


def _total_threshold(label: str) -> bool:
    """A threshold question about the person's total experience and nothing else ("Do you have 5+ years of professional
    experience?"): every word but the threshold itself is in _THRESHOLD_TOTAL_WORDS."""
    rest = label
    for rx in _THRESHOLD_RES:
        rest = rx.sub(" ", rest)
    words = re.findall(r"[a-z0-9]+", rest)
    return bool(words) and set(words) <= _THRESHOLD_TOTAL_WORDS and bool({"experience", "exp"} & set(words))


def _in_box_unit(years: float, label: str) -> Optional[str]:
    """Years as a box wants them: the years, or whole months (x12) for a box that asks for months only; None for a box asking
    for weeks or days, or for both years and months."""
    months = re.search(r"\bmonths?\b", label) is not None
    if re.search(r"\b(?:weeks?|days?)\b", label) or (months and re.search(r"\b(?:years?|yrs?)\b", label)):
        return None
    if not months:
        return _fmt_num(years)
    v = years * 12
    return _fmt_num(round(v)) if abs(v - round(v)) < 1e-9 else None


_YEARS_ASKED_RE = re.compile(r"\b(years?|yrs?|how (many|long)|number of)\b", re.I)
_SKILL_EXP_WORD_RE = re.compile(r"\b(experience|exp|worked|used|using)\b", re.I)


def _skill_years_rule(q: Question, label: str, answers: Dict[str, Any]) -> Tuple[bool, Optional[Fill]]:
    """(decided, fill) for a question about years of experience with one skill, from the person's declared `skill_years`
    (resume_infer.parse_skill_years). Decided only when the question names exactly one skill and the person declared it: the
    years in a text box or the one range holding them, or a threshold ("3+ years with Python?") compared with them. Another skill
    named too, an undeclared skill, an essay or a details box are not decided here (a count then goes to the person)."""
    from . import resume_infer   # here, not at the top: resume_infer imports this module
    declared = resume_infer.parse_skill_years(answers.get("skill_years"))[0]
    if not declared or q.kind not in ("text", "select", "bool", "checkbox") or _ESSAY_RE.search(label) or _DETAIL_RE.search(label) \
            or not _SKILL_EXP_WORD_RE.search(label):
        return False, None
    named = resume_infer.skills_named(label, list(declared))
    if len(named) != 1 or named[0] not in declared:
        return False, None
    if _limited_years(label, q):
        return True, None
    n = _threshold(label, q)
    if n is None and (not _YEARS_ASKED_RE.search(label) or q.kind not in ("text", "select")):
        return False, None
    years = _stated_skill_years(label, named[0], declared, answers, n is not None)
    if years is None:
        return True, None        # years of part of the work with it, another technology of the same alias, or none stated
    how = f"profile: your years with {named[0]} ({_fmt_num(years)})"
    if n is not None:
        return True, _choose(q, _passes(years, n, label), f"{how} vs {_vs(n, label)}", key="threshold")
    if q.kind == "text" and _QUESTION_FORM_RE.match(label):
        return True, None        # a yes/no question in a text box is not a number of years
    if q.kind == "select":
        return True, None if re.search(r"\b(?:months?|weeks?|days?)\b", label) else _choose(q, _fmt_num(years), how, unit="years")
    written = _in_box_unit(years, label)
    return True, None if written is None else _fill(q, written, how + (" in months" if written != _fmt_num(years) else ""))


def _stated_skill_years(label: str, name: str, declared: Dict[str, float], answers: Dict[str, Any],
                        threshold: bool) -> Optional[float]:
    """The owner's stated years for a plain years (or threshold) wording about `name`: a known technology through
    ai.answer.stated_years (its own name, so AngularJS is not Angular; above 0 and at most the total experience + 1), a
    name the owner declared themselves (resume_infer.skills_named) by the same rules; None otherwise."""
    from . import resume_infer   # here, not at the top: resume_infer imports this module
    if name in resume_infer.SKILLS:
        try:
            from ..ai.answer import stated_years
        except Exception:
            return None
        hit = stated_years(label, answers, threshold)
        return hit[1] if hit else None
    years, yoe = declared.get(name), _to_float(answers.get("yoe"))
    if not years or years <= 0 or (yoe is not None and years > yoe + 1) or not _plain_skill(label, name, threshold):
        return None
    return years


def _plain_skill(label: str, skill: str, threshold: bool = False) -> bool:
    """The whole label is a plain years-with-one-technology wording about `skill` (ai.answer.plain_skill_question); False
    when that cannot be read."""
    try:
        from ..ai.answer import plain_skill_question
        return plain_skill_question(label, skill, threshold)
    except Exception:
        return False


def _skill_rule_skill(rule: Dict[str, Any]) -> str:
    """The skill a rule accepted from the resume suggestions is for (its match is resume_infer.skill_rule_regex), else ""."""
    hit = _SKILL_RULES.get("map")
    if hit is None:
        from . import resume_infer   # here, not at the top: resume_infer imports this module
        hit = _SKILL_RULES["map"] = {resume_infer.skill_rule_regex(c): c for c in resume_infer.SKILLS}
    return hit.get(str(rule.get("match") or ""), "")


_SKILL_RULES: Dict[str, Any] = {}
_FAMILY = {"textarea": "text", "bool": "choice", "checkbox": "choice", "select": "choice"}
_YES_NO_RE = re.compile(r"^\s*(yes|no)\b", re.I)


def _kind_fits(rule_kind: Any, kind: str) -> bool:
    """A remembered answer fits the same kind of control: a yes/no saved from a checkbox-style question answers a radio-style one."""
    return not rule_kind or rule_kind == kind or _FAMILY.get(str(rule_kind), rule_kind) == _FAMILY.get(kind, kind)


def _yes_no(options: Sequence[str]) -> bool:
    opts = [o for o in options if not DECLINE_RE.search(o)]
    return len(opts) == 2 and {m.group(1).lower() for m in (_YES_NO_RE.match(o) for o in opts) if m} == {"yes", "no"}


def _options_fit(rule: Dict[str, Any], options: Sequence[str], wanted: List[str]) -> bool:
    """A rule learned with its question's choices fits the same choices, any yes/no wording of a yes/no question, or the same
    choices with some left out or with only decline / other / none options added, as long as its answer is still one of them."""
    saved = list(rule.get("options") or [])
    if not saved or saved == wanted:
        return True
    if _yes_no(saved) and _yes_no(options):
        return True
    raw = rule.get("answer")
    picked = option_key(raw if isinstance(raw, list) else [raw])
    extra = [o for o in options if option_key([o]) and option_key([o])[0] not in saved]
    return bool(picked) and set(picked) <= set(wanted) and all(
        DECLINE_RE.search(o) or _OTHER_RE.search(o) or _NONE_OPTION_RE.search(o) for o in extra)


def _guarded_yes_no(q: Question, said: bool, how: str) -> Tuple[bool, Optional[Fill]]:
    """(decided, fill) for a saved Yes / No on a question whose options are not a bare Yes / No and none of them is the saved
    word itself. A wording with a negation in it never maps it onto a statement. A work-authorisation, sponsorship or legal
    question maps it only onto the one option leading with that word whose statement does not say otherwise (_tail_conflict)."""
    low = _norm_label(html.unescape(q.label)).replace("\u2019", "'")
    if _NEGLIKE_RE.search(low) or _opt.question_negated(low):
        return True, None
    if _work_auth_q(low):
        read = _wa_read(q.label)
        if read is None or read[0] not in ("plain", "combined"):
            return True, None
        key = read[1] or "combined"
    elif _LEGAL_RE.search(low):
        key = ""
    else:
        return False, None
    led = [o for o in q.options if _opt.leads_yes_no(o) and _opt.polarity(o) == ("yes" if said else "no")]
    if len(led) != 1 or _tail_conflict(led[0], key, low):
        return True, None
    return True, _fill(q, led[0], how, option=led[0])


def _rule_fill(q: Question, rule: Dict[str, Any], how: str, weight: Optional[float] = None) -> Optional[Fill]:
    """A remembered answer as a Fill; weight: how sure the question is the one it was saved for (x the option score)."""
    raw = rule.get("answer")
    if q.kind == "file":
        return _file_fill(q, raw, how)
    said = _bool_of(raw) if isinstance(raw, (bool, str)) else None
    if q.kind in ("select", "multiselect") and said is not None and not _opt.bare_yes_no(q.options) \
            and not any(_opt.norm(o) == ("yes" if said else "no") or _opt.norm(o) == _opt.norm(raw) for o in q.options):
        decided, f = _guarded_yes_no(q, said, how)
        if decided:
            if f is not None:
                f.confidence = round(0.95 * (RULE_WEIGHT if weight is None else weight), 4)
            return f
    f = _choose(q, raw, how)
    if f is None and q.kind == "select" and isinstance(raw, str) and _bool_of(raw) is not None \
            and (_opt.bare_yes_no(q.options) or not _opt.question_negated(q.label)):
        o, sc = _opt.pick_bool(bool(_bool_of(raw)), q.options, q.label)
        f = _fill(q, o, how, option=o) if o else None
        if f is not None:
            f.confidence = sc
    if f is not None:
        f.confidence = round(f.confidence * (RULE_WEIGHT if weight is None else weight), 4)
    return f


RULE_WEIGHT = 0.95
_SIMILAR_WEIGHT = {3: 0.95, 2: 0.95, 1: 0.9}


def _learned(rule: Dict[str, Any]) -> bool:
    """A rule taken from the person's typing (it keeps the question's label), not one the person saved (Needs you, approval)."""
    return bool(rule.get("learned") or (rule.get("label") and not rule.get("exact")))


_CUT_WORDING = 150     # ext.questions.CUT_LABEL: a saved or asked wording this long may have been cut where it was stored


def _whole_label(rule: Dict[str, Any]) -> bool:
    """A rule saved for one question's wording: marked `exact`, or an older unmarked `label_regex` pattern of several words."""
    m = str(rule.get("match") or "")
    return bool(rule.get("exact")) or ("\\ " in m and bool(rule_label(rule)) and label_regex(rule_label(rule)) == m)


def _saved_wording(rule: Dict[str, Any]) -> str:
    return rule_label(rule) or re.sub(r"\\(.)", r"\1", str(rule.get("match") or ""))


def _rule_for(rules: Sequence[Dict[str, Any]], label: str, kind: str, options: Sequence[str] = (), q: Optional[Question] = None,
              company: str = "") -> Optional[Dict[str, Any]]:
    """The first saved rule for this question, the rules the person saved before the learned ones. A rule learned from typing
    answers only its own wording (after normalising) and only a plain question (_reuse_class); other wordings go through
    _similar_rule and its guards. A rule saved for a label (_whole_label) answers only that whole label (answers.plain_label:
    case, punctuation, `*`, "(optional)" aside); a hand-written pattern ("pets") still matches inside a longer question."""
    wanted = option_key(options)
    for learned_pass in (False, True):
        for r in rules or []:
            if not isinstance(r, dict) or _learned(r) != learned_pass:
                continue
            if not _kind_fits(r.get("kind"), kind):
                continue
            if not _options_fit(r, options, wanted):
                continue          # learned for a question offering other choices
            if learned_pass:
                if q is not None and plain_label(rule_label(r)) == plain_label(label) and _reuse_class(q, label, company) == "plain":
                    return r
                continue
            if _whole_label(r):
                saved, asked_plain = plain_label(_saved_wording(r)), plain_label(label)
                if saved == asked_plain or (len(_saved_wording(r)) >= _CUT_WORDING and asked_plain.startswith(saved)) \
                        or (len(label) >= _CUT_WORDING and saved.startswith(asked_plain)):
                    return r                # a long wording stored cut (record.MAX_LABEL) is the question it begins
                continue
            try:
                if re.search(str(r.get("match", "")), label, re.I):
                    skill = _skill_rule_skill(r)
                    if skill and not _plain_skill(label, skill):
                        continue  # a resume suggestion's years answer only a plain years-with-that-skill question
                    return r
            except re.error:
                continue
    return None


def resolve(question: Any, answers: Dict[str, Any], company: str = "", posting_pay: str = "", job_country: str = "") -> Optional[Fill]:
    """Question (+ answers bank) -> Fill, or None when no confident answer exists. Never guesses.
    company: the hiring company, when known (answers "have you worked for us before?" from the employers the user listed).
    posting_pay: the posting's own pay text; a range that tops out under the user's minimum pay leaves pay questions to the human.
    job_country: the country key of the job's own location (places.country_of), when it is one country; it answers "the country
    where this job is located" in a work-authorisation question.
    Last of all, a remembered answer to the same plain question in other words (see _similar_rule).
    Only a confident answer (options.HIGH or more) is returned; build_plan also sees the ones a person should check."""
    f = resolve_scored(question, answers, company, posting_pay, job_country)
    return f if f is None or f.skip or f.confidence >= _opt.HIGH else None


def resolve_scored(question: Any, answers: Dict[str, Any], company: str = "", posting_pay: str = "",
                   job_country: str = "") -> Optional[Fill]:
    """resolve() with every answer that reached options.ACCEPT, whatever its band (Fill.confidence)."""
    q = _as_question(question)
    rules = answers.get("rules") or []
    if any(isinstance(r, dict) and "ai" in r for r in rules):
        answers = dict(answers, rules=_ai_allowed(q, rules, company, answers))
    f = _resolve(q, answers, company, posting_pay, job_country)
    return f if f is not None else _similar_rule(q, answers.get("rules") or [], company)


def _ai_allowed(q: Question, rules: Sequence[Any], company: str, answers: Any = None) -> List[Any]:
    """`rules` with an AI rule (rule["ai"]) kept only when ai.answer.usable says it may answer this question now (the same
    gate as when it was made, checked again against the owner's data in `answers`); none when that cannot be read."""
    try:
        from ..ai.answer import usable
    except Exception:
        return [r for r in rules if not (isinstance(r, dict) and "ai" in r)]
    question = {"label": q.label, "kind": q.kind, "options": [str(o) for o in q.options]}
    return [r for r in rules if not (isinstance(r, dict) and "ai" in r) or usable(question, r, company, answers)]


def _ai_barred(q: Question, company: str) -> bool:
    """No AI rule may answer this question (ai.answer.eligible says no, or it cannot be read)."""
    try:
        from ..ai.answer import eligible
        return not eligible({"label": q.label, "kind": q.kind, "options": [str(o) for o in q.options]}, company)
    except Exception:
        return True


_LEGAL_RE = re.compile(r"non-?compete|non-?solicit|restrictive covenant|litigation|lawsuit|\bsued\b|terminat|dismiss|debar|disciplin|"
                       r"attest|declar|signature|\bswear\b|penalty|licen[cs]e (number|no)|clearance|\bsign(ed|ing)?\b|\be-?sign|"
                       r"conflicts? of interest|garden leave|notice (period )?restriction|\bunions?\b|collective bargaining|"
                       r"(government|public|state) (official|officer|servant)|civil servant|public office|\bpep\b|military|"
                       r"armed (forces|services)|national service|\bservice ?(wo)?m[ae]n\b|\bprobation|\bparole|prison|\bjail|"
                       r"incarcerat|correctional|cannabis|marijuana|firearms?|weapons?|\bguns?\b|explosives?|politic|communis",
                       re.I)
_ABOUT_EMPLOYER_RE = re.compile(r"\b(here|our (company|organi[sz]ation|team|mission|products?|values|culture)|this (company|"
                                r"organi[sz]ation|role|position|job|team|opportunity)|the (company|role|position)|join(ing)? us|"
                                r"with us|for us)\b", re.I)
_NO_REUSE_KEYS = ("consent", "authorized_to_work", "needs_sponsorship", "expected_ctc", "current_ctc", "min_pay",
                  "worked_here_before", "adult")
# The only questions whose answer is learned from typing and reused for other wordings: the person's own non-sensitive facts that
# stay the same from one employer to the next (docs/AUTOFILL.md, section 7). A concept is added here on purpose, with a row in
# that table and in tests/apply/test_reuse_allowlist.py; anything not listed is answered only from its exact wording.
# Each pattern must consume the WHOLE question (re.fullmatch) once it is lowercased, its punctuation dropped and _PLAIN_FILLER
# words removed; "or" / "and" appear only between the concept's own words.
_PLAIN_FILLER = frozenset("please kindly your the a an what which is are do does did you have has can will would for this our "
                          "about to of in at on with as if any enter provide select choose state tell us me my i".split())
_WILL = r"(?:(?:be )?(?:willing|open|able|prepared|comfortable|happy|ready|interested|looking|seeking) )?"
_LINK = (r"(?:linkedin|github|gitlab|stack overflow|stackoverflow|dribbble|behance|kaggle|twitter|twitter or x|mastodon|"
         r"(?:design |online )?portfolio(?: website| site)?|(?:personal )?(?:website|web site|blog|homepage))(?: (?:profile|url|link|handle|username|page))*")
_ARR = r"(?:remote(?:ly)?|hybrid|onsite|from home|from office)"
_JOB_KIND = r"(?:fulltime|parttime|contract|freelance|permanent|temporary|fixedterm)"
_HEARD_OBJ = r"(?:position|job|role|opening|vacancy|opportunity|company|posting|ad|advert|it)\b"
_PLAIN_CONCEPTS = (
    ("profile link", rf"(?:link |personal )?{_LINK}(?: (?:or|and) {_LINK})*|x (?:handle|profile|url)"),
    ("name", r"(?:preferred |first |given |last |family |middle |full |legal |full legal |preferred first )?name|first and last name|"
             r"nickname|nick name|pseudonyme?|(?:preferred )?(?:name )?pronunciation(?: name)?(?: (?:link|url))?|"
             r"personal pronunciation (?:link|url)|"
             r"name (?:go by|prefer)|known as"),
    ("current employer", r"(?:name |who )?(?:current|present|most recent|latest) (?:company|employer|organization|organisation)"
                         r"(?: name)?"),
    ("current job title", r"(?:current|present|most recent|latest) (?:job )?(?:title|role|position|designation)|job title"),
    ("current location", r"(?:current )?(?:location|city)(?: (?:and|or) country)?|location city(?: and country)?|city and country|"
                         r"where (?:currently )?(?:based|located|living)|where live(?: currently)?|time ?zones?(?: overlap)?|timezones?"),
    ("availability", r"notice period(?: days| weeks| months| length| duration)?|(?:earliest |preferred |desired |expected |possible |"
                     r"proposed )?(?:start|starting|joining) date|(?:when|how soon)(?: be able)? (?:start|join)|"
                     r"(?:availability|available) (?:start|join)(?: date)?"),
    ("work arrangement", rf"{_WILL}(?:relocate|relocating|relocation)|(?:preferred )?work(?:ing)? (?:arrangement|mode|model|setup|style)"
                         rf"(?: preference)?|{_WILL}(?:start )?(?:work(?:ing)? )?{_ARR}(?: (?:or |and )?{_ARR})*"
                         rf"(?: (?:work|working|role|roles|position|basis|setup|environment|job|jobs))?|{_WILL}work(?:ing)? (?:from )?office|"
                         rf"{_WILL}travel(?:ling|ing)?(?: internationally| domestically| frequently| regularly)?(?: up)?(?: \d{{1,3}} ?%)?"
                         rf"(?: time)?|{_WILL}(?:work(?:ing)? )?(?:(?:night|day|evening|morning|rotating|rotational|weekend|late|early|"
                         rf"split|overnight) )?(?:shifts?|weekends?|nights?|overtime)|(?:preferred )?shift(?: preference)?|night work"),
    ("how you heard", rf"(?:how|where) (?:first )?(?:hear|heard|find out|found out|learn|learned|learnt|come across|came across|see|saw|"
                      rf"find|found|discover|discovered)(?:(?: or)? {_HEARD_OBJ})*(?: or)?"),
    ("languages", r"languages?|spoken languages?|languages? (?:spoken|known|know|speak|proficiency)(?: fluently)?"),
    ("driving licence", r"(?:hold |possess |own )?(?:(?:valid|current|full|clean|uk|us|eu) )*(?:driving|driver|drivers) "
                        r"(?:licence|license)(?: (?:class|category|type))?|(?:hold |possess )?(?:valid )?(?:class (?:[b-e] )?)?cdl"
                        r"(?: [b-e]| class [b-e])?|(?:licence|license) (?:class|category)"),
    ("education", r"highest (?:level )?(?:education|degree|qualification)(?: level| completed| attained| obtained)?|"
                  r"education(?: level)?|level education|(?:highest )?degree(?: obtained| completed)?|"
                  r"(?:university|college|alma mater|university or college|college or university)(?: attended| attend| name)?|"
                  r"graduation (?:year|date)|year graduation|(?:field|area) study|major"),
    ("total experience", r"(?:total|overall)(?: work| professional| industry)? (?:years )?experience(?: years)?|"
                         r"(?:total|overall) years(?: work| professional)? experience|years(?: total| overall| professional| work)? "
                         r"experience"),
    ("contact preference", r"(?:preferred )?(?:method|mode|way|means) (?:contact|communication)|(?:preferred )?contact "
                           r"(?:method|preference|mode)|(?:how )?prefer(?: be)? contacted(?: (?:by|via))?(?: (?:email|phone|text|call|"
                           r"mobile)(?: or (?:email|phone|text|call|mobile))*)?"),
    ("employment type", rf"(?:preferred )?(?:employment|job|contract|work) type(?: preferred| preference| sought)?|type (?:employment|"
                        rf"contract)(?: preferred| sought)?|{_WILL}{_JOB_KIND}(?: (?:or|and) {_JOB_KIND})*(?: (?:role|roles|position|"
                        rf"positions|work|employment|basis|opportunity|opportunities|job|jobs))?"),
    ("skill experience", r"(?:(?:experience|familiar|familiarity|proficient|proficiency|expertise|knowledge)(?: using)?|used) "
                         r"(?P<tool>[a-z0-9]+(?: [a-z0-9]+){0,3})|"
                         r"(?:tools|technologies|frameworks|software|platforms|programming languages) (?:use|used|know)"),
)
_PLAIN_RXS = tuple((concept, re.compile(rx)) for concept, rx in _PLAIN_CONCEPTS)
_MAX_PLAIN_CHARS = 160
_MAX_PLAIN_WORDS = 16
# Tools and skills a "skill experience" question may name, besides apply/resume_infer.SKILLS (its names and aliases). Spoken
# languages are not here: they are the "languages" concept only.
_TOOLS_EXTRA = (
    "julia fortran cobol groovy clojure erlang ocaml solidity powershell shell vba html css sass scss less json yaml xml nuxt nestjs "
    "symfony aspnet blazor jquery bootstrap xamarin ionic electron qt unity unreal scipy jax pyspark hive dbt databricks redshift "
    "tableau powerbi looker excel opencv nltk spacy huggingface langchain mlflow xgboost lightgbm matplotlib couchbase firebase "
    "supabase puppet chef travis datadog splunk unix windows macos ios android serverless lambda cloudformation openshift vagrant "
    "playwright puppeteer mocha junit testng postman jmeter cucumber figma sketch photoshop illustrator indesign invision zeplin "
    "canva blender autocad solidworks agile scrum kanban lean devops tdd bdd cicd microservices rest restful soap oop salesforce "
    "sap servicenow hubspot shopify wordpress webflow zapier vite babel npm yarn maven gradle s3 ec2 rds ecs eks").split() + [
    "machine learning", "deep learning", "data analysis", "data science", "computer vision", "natural language processing",
    "power bi", "google analytics", "unit testing", "test automation", "ci cd", "version control", "object oriented programming",
    "rest apis", "microsoft excel", "microsoft office", "adobe photoshop", "adobe illustrator", "adobe xd", "amazon web services"]
_TOOLS: Optional[frozenset] = None


def _plain_words(s: str) -> str:
    return " ".join(w for w in plain_label(s).split() if w not in _PLAIN_FILLER)


def _tools() -> frozenset:
    global _TOOLS
    if _TOOLS is None:
        from .resume_infer import SKILLS
        names = [n for canon, (loose, strict) in SKILLS.items() for n in (canon,) + tuple(loose) + tuple(strict)]
        _TOOLS = frozenset(w for w in (_plain_words(n.lower()) for n in names + _TOOLS_EXTRA) if w)
    return _TOOLS


def _known_tool(tool: str, text: str) -> bool:
    """A known tool or skill (_tools), a known tool with a version (python3, vue3), a short code of letters and digits (S3, EC2,
    ES6), or a C++ / C# style name that the question wrote with its + or #."""
    if tool in _tools():
        return True
    if " " in tool or not re.search(r"[a-z]", tool):
        return False
    if re.search(r"\d", tool):
        return len(tool) <= 4 or re.sub(r"\d+$", "", tool) in _tools()
    return (bool(re.fullmatch(r"[a-z]{1,3}plusplus", tool)) and "+" in text) or \
        (bool(re.fullmatch(r"[a-z]{1,3}sharp", tool)) and "#" in text)


def _plain_concept(text: str) -> str:
    """The one allowlisted concept the whole question is, or "" when a content word is left over or it asks a second thing (a
    '?', ';', ':' or '!' inside it, 'e.g.', or any word no single concept pattern takes). A "skill experience" question must
    name a known tool or skill (_known_tool). More than _MAX_PLAIN_CHARS / _MAX_PLAIN_WORDS is never plain."""
    if not isinstance(text, str) or len(text) > 4 * _MAX_PLAIN_CHARS:
        return ""
    s = html.unescape(text).lower().replace("\u2019", "'").replace("\u2018", "'")
    s = re.sub(r"\((?:optional|required)\)", " ", s.replace("(s)", "s"))
    s = re.sub(r"[\s*?.!:]+$", "", s)
    if re.search(r"[?;:!]|\b(?:e\.?g|i\.?e|etc)\b", s):
        return ""
    s = re.sub(r"(?<!\b[a-z])#", " number ", s).replace("&", " and ").replace("/", " or ")
    s = re.sub(r"'s\b", "", plain_label(s)).replace("'", "")
    for rx, to in ((r"\bon site\b", "onsite"), (r"\bfull time\b", "fulltime"), (r"\bpart time\b", "parttime"),
                   (r"\bfixed term\b", "fixedterm")):
        s = re.sub(rx, to, s)
    words = " ".join(w for w in s.split() if w not in _PLAIN_FILLER)
    if len(words) > _MAX_PLAIN_CHARS or words.count(" ") >= _MAX_PLAIN_WORDS:
        return ""
    for concept, rx in _PLAIN_RXS:
        m = rx.fullmatch(words)
        if m and (m.re.groupindex.get("tool") is None or m.group("tool") is None or _known_tool(m.group("tool"), text)):
            return concept
    return ""


_MAX_REUSE_CHARS = 160
_FOLLOW_UP_WORDS = frozenset("if yes no so not other others applicable please kindly explain explanation specify elaborate describe "
                             "provide give share add list enter detail details further more additional information info comment "
                             "comments remark remarks note notes anything else here below above briefly the a an any your you "
                             "answered selected chose checked is there would like us to know we should that or and why how what of "
                             "in on for with this it".split())
_FOLLOW_UP_HEADS = frozenset("explain explanation specify elaborate describe detail details information info comment comments remark "
                             "remarks note notes else other others".split())


def follow_up(label: Any) -> bool:
    """A generic follow-up whose meaning comes from the question before it ("If yes, please explain", "Other (please specify)",
    "Additional information", "Comments"): never grouped across jobs, never remembered or learned, never reused."""
    if not isinstance(label, str) or len(label) > _MAX_REUSE_CHARS:
        return False
    words = plain_label(label).replace("'", " ").split()
    return bool(words) and all(w in _FOLLOW_UP_WORDS for w in words) and (words[0] == "if" or any(w in _FOLLOW_UP_HEADS
                                                                                                 for w in words))


def _reuse_class(q: Question, label: str, company: str = "") -> str:
    """How far a remembered answer may travel to this question: "plain" (same concept in other words: an allowlisted concept,
    _PLAIN_CONCEPTS), "essay" (same concept words only: essays, self-ratings, follow-up details) or "" (only its exact wording,
    through the saved pattern: every question not on the allowlist, and whatever a sensitive classifier flags even when it is on
    it: demographics, legal, work authorisation, pay, consent and declarations, identity, relationships with the employer, a
    question naming the employer, single checkboxes and files)."""
    if q.kind not in ("text", "textarea", "select", "multiselect", "bool") or not isinstance(label, str) \
            or not isinstance(q.label, str) or len(label) > _MAX_REUSE_CHARS or follow_up(q.label):
        return ""
    everything = label + " " + " ".join(str(o) for o in q.options)[:2000]
    concept = _plain_concept(q.label)
    if (_EEO_RE.search(everything) or _TRUTH_RE.search(everything) or _IDENTITY_RE.search(label) or _MARKETING_RE.search(everything)
            or _ACCOMMODATION_RE.search(everything) or _SUBSTANTIVE_CONSENT_RE.search(label) or _SANCTIONS_RE.search(label)
            or _PAY_RE.search(label) or _FOREIGN_PAY_RE.search(label) or _RELATION_RE.search(label) or _NOT_ME_RE.search(label)
            or _LEGAL_RE.search(label) or _ADULT_RE.search(label) or (_ABOUT_EMPLOYER_RE.search(label) and concept != "how you heard")
            or next((k for rx, k in _STD_RX if rx.search(label)), None) in _NO_REUSE_KEYS):
        return ""
    name = re.sub(r"[^a-z0-9 ]+", " ", str(company).lower()).strip()
    if len(name) >= 3 and re.search(r"\b" + re.escape(name) + r"\b", re.sub(r"[^a-z0-9 ]+", " ", label)):
        return ""
    if concept and q.kind != "textarea":
        return "plain"
    if q.kind == "textarea" or _ESSAY_RE.search(label) or _SELF_RATING_RE.search(label) \
            or (q.kind == "text" and _DETAIL_RE.search(label)) or _threshold(label, q) is not None:
        return "essay"
    return ""


def _close(a: frozenset, b: frozenset, text_a: str, text_b: str) -> bool:
    """Long plain questions that differ by one minor word ("... night shifts in the warehouse"); never across a conjunction."""
    small = min(len(a), len(b))
    if small < 4 or re.search(r"\b(and|or)\b", plain_label(text_a) + " " + plain_label(text_b)):
        return False
    return len(a & b) / len(a | b) >= 0.8 and {t for t in a if t.isdigit()} == {t for t in b if t.isdigit()} \
        and negated(a) == negated(b)


def _similar_rule(q: Question, rules: Sequence[Any], company: str = "") -> Optional[Fill]:
    """A remembered answer for the same question asked in other words. Plain questions match on the same wording after
    normalising, on the same concept words, or (long ones) on all but one of them; essays and self-ratings only on the same concept
    words; everything else never (see _reuse_class). A skip rule never travels, the answer must fit this question's kind and
    choices, and two remembered answers that disagree give no answer."""
    label = _norm_label(q.label)
    cls = _reuse_class(q, label, company)
    tokens = concept_tokens(q.label)
    if not cls or not tokens:
        return None
    plain, wanted = plain_label(q.label), option_key(q.options)
    found: Dict[bool, Dict[int, List[Fill]]] = {True: {}, False: {}}
    for r in rules:
        if not isinstance(r, dict) or r.get("answer") == SKIP or not _kind_fits(r.get("kind"), q.kind) \
                or not _options_fit(r, q.options, wanted) or (_learned(r) and cls != "plain"):
            continue
        text = rule_label(r)
        if not text or not _reuse_class(_as_question({"label": text, "kind": q.kind, "options": q.options}), _norm_label(text),
                                        company):
            continue
        theirs = concept_tokens(text)
        if plain_label(text) == plain:
            score = 3
        elif theirs == tokens:
            score = 2
        else:
            score = 1 if cls == "plain" and _close(theirs, tokens, text, q.label) else 0
        f = _rule_fill(q, r, "saved rule for the same question: " + text[:80], _SIMILAR_WEIGHT[score]) if score else None
        if f is not None:
            found[not _learned(r)].setdefault(score, []).append(f)
    tier = found[True] or found[False]          # what the person saved comes before anything learned
    if not tier:
        return None
    best = tier[max(tier)]
    return best[0] if len({repr((f.option, f.value, f.options)) for f in best}) == 1 else None


def _resolve(q: Question, answers: Dict[str, Any], company: str = "", posting_pay: str = "", job_country: str = "") -> Optional[Fill]:
    label = _norm_label(q.label)
    kind, opts = q.kind, q.options
    rule = _rule_for(answers.get("rules") or [], label, kind, opts, q, company)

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
        if not _whole_label(rule) and _work_auth_q(label) and (_wa_read(q.label) or ("",))[0] != "plain":
            return None          # a pattern rule's Yes / No cannot tell which way a negated wording asks
        return _rule_fill(q, rule, "saved rule")

    # 3. Never auto-opt-in to marketing / future-contact / SMS, and never answer an accommodation (disability-adjacent) question.
    if _MARKETING_RE.search(label) or _ACCOMMODATION_RE.search(label):
        return None

    yoe = answers.get("yoe")
    has_yoe = yoe not in (None, "")

    # 4. Age gate (must run before the years-threshold rule: "at least 18 years").
    if _ADULT_RE.search(label) and kind != "file":
        return _bool_answer(q, answers.get("adult"), "profile: adult", "adult")

    # 4b. Years with one skill the person declared ("How many years of experience do you have with Python?").
    decided, skilled = _skill_years_rule(q, label, answers)
    if decided:
        return skilled

    # 5. "Do you have more than 3+ years of experience?" -> profile yoe; never a skill, a field or anything else ("5+ years
    #    with Kubernetes?" is not the total), never a limit or a negation ("no more than 5 years").
    if _limited_years(label, q):
        return None
    n = _threshold(label, q)
    if n is not None:
        if not has_yoe or _to_float(yoe) is None or not _total_threshold(label):
            return None
        return _choose(q, _passes(_to_float(yoe), n, label), f"profile: {_fmt_num(yoe)} yrs vs {_vs(n, label)}", key="threshold")

    # 6. Sanctions / export-control declarations: the only multi-select with a safe default ("None of the above").
    if kind == "multiselect" and _SANCTIONS_RE.search(label):
        o = next((o for o in opts if _NONE_OPTION_RE.search(o)), None)
        return _fill(q, [o], "declaration: none of the above", option=o, options=[o]) if o else None

    # 7. Profile-backed label rules ("country code" next to a phone number is the dialling code, not the country).
    if _DIAL_RE.search(label) and kind in ("text", "select"):
        return _dial_answer(q, answers)
    decided, own = _own_text(q, label, answers, company)
    if decided:
        return own
    key = next((k for rx, k in _STD_RX if rx.search(label)), None)
    if q.ftype.lower() == "url":
        return _link_answer(q, label, key, answers)
    if key in _WA_KEYS or _STATUS_Q_RE.search(label):
        return _work_auth_answer(q, label, answers, job_country)
    decided, hinted = _hint_rule(q, label, key, answers)
    if decided:
        return hinted
    decided, placed = _location_rule(q, label, answers)
    if decided:
        return placed
    if key is None:
        return None
    if key == "available_from" and kind == "text" and _NOTICE_RX.search(label) and answers.get("notice_days") not in (None, ""):
        key = "notice_days"      # "Possible start date / Notice period": the notice period answers it
    if key in ("current_company", "current_title") and (_ESSAY_RE.search(label) or _NOT_A_NAME_RE.search(label)
                                                         or _QUESTION_FORM_RE.match(label)):
        return None              # "Reason for leaving your current company", "Can we contact your current employer?"
    if key in ("phone", "email") and _SOMEONE_ELSE_RE.search(label):
        return None              # "Most recent employer phone number" is not the person's own
    if key == "worked_here_before" and (_NOT_ME_RE.search(label) or _EMPLOYER_OTHER_RE.search(label)):
        return None              # "employed by a partner / affiliate, do relatives work here": not about you and this company
    if key == "__resume":
        variant = answers.get(VARIANT_KEY)
        how = f"resume file ({variant})" if isinstance(variant, str) and variant else "resume file"
        return _file_fill(q, answers.get("resume_path"), how) if kind == "file" else None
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
        if key == "willing_onsite":
            if _RESIDENCE_RE.search(_OFFICE_BASED_RE.sub(" ", label)):
                return None      # "do you reside in X" is not "can you work on site"
            return _bool_answer(q, _onsite_value(label, answers), "profile: willing_onsite", key)
        if key == "consent":
            return _consent_answer(q, label, answers)
        if key == "worked_here_before":
            return _bool_answer(q, _employment_value(q, label, answers, company), "profile: employers you listed", key)
        return _bool_answer(q, answers.get(key), f"profile: {key}", key)
    if key == "yoe":
        if not has_yoe or kind not in ("text", "select") or _SPECIFIC_EXP_RE.search(label) or _GERUND_EXP_RE.search(label) \
                or _EMPLOYER_RE.search(label) or _domain_experience(label) or _QUESTION_FORM_RE.match(label) \
                or _skills_named(label) or _to_float(yoe) is None \
                or not _WORK_YEARS_RE.search(label) or _NOT_WORK_YEARS_RE.search(label) \
                or not _PLAIN_YOE_RE.fullmatch(re.sub(r"[\s?.!]+$", "", label)):
            return None
        raw = _fmt_num(yoe)
        if kind != "text":
            return None if re.search(r"\b(?:months?|weeks?|days?)\b", label) else _choose(q, raw, f"profile: yoe {raw}", unit="years",
                                                                                         key=key)
        written = _in_box_unit(_to_float(yoe), label)
        return None if written is None else _fill(q, written, f"profile: yoe {raw}" + (" in months" if written != raw else ""))
    if key == "languages":
        return _languages_answer(q, label, answers)
    if kind in ("bool", "checkbox"):
        return None
    if key == "min_pay" and (_QUESTION_FORM_RE.match(label) or _yes_no(opts)):
        return None              # "Is a minimum of 10 LPA acceptable?" asks for a yes or no, not your number
    if key in ("expected_ctc", "current_ctc", "min_pay"):
        return _pay_answer(q, label, key, answers, posting_pay)
    if key in ("region", "city") and re.search(r"\bcity\b", label) and re.search(r"\b(state|province|region)\b", label):
        return _city_and_region(q, label, answers)
    raw = answers.get(key)
    if key == "graduation_year" and _FORMAT_RE.search(q.label):
        return _graduation_date(q, answers)
    if raw is None or raw == "":
        return None
    if key in ("city", "country") and (_ORIGIN_RE.search(label) or (key == "city" and _REGION_RE.search(label))):
        return None
    if key == "website" and (_ESSAY_RE.search(label) or re.search(r"what you|you built", label)):
        return None
    if key == "notice_days":
        days = notice_days(raw)
        units = {u[0] for u in re.findall(r"\b(months?|weeks?)\b", label)}
        if kind in ("text", "textarea") and units and not re.search(r"\bdays?\b", label) and not _NOT_A_PERIOD_RE.search(label):
            per = 30 if units == {"m"} else 7 if units == {"w"} else 0
            if not per or days is None or days % per:
                return None      # only a whole number of months (30 days) or weeks (7 days) is written, never rounded
            return _fill(q, _fmt_num(days / per), f"profile: notice period {_fmt_num(days)} days")
        if kind in ("text", "textarea") and _NOT_A_PERIOD_RE.search(label):
            return None          # "last working day" is a date
        s = str(raw).strip()
        if kind in ("text", "textarea") and _to_float(s) is not None:
            raw = _fmt_num(s) if re.search(r"\bin days\b|\(days\)|number of days", label) else f"{_fmt_num(s)} days"
        elif kind not in ("text", "textarea") and _to_float(s) is None and days is not None:
            raw = _fmt_num(days)     # "2 months" as typed picks the same option as 60
        return _choose(q, raw, "profile: notice period", unit="days", key=key)
    if key == "how_heard":
        if kind in ("select", "multiselect"):
            return _source_answer(q, str(raw), company)
        return None if _DETAIL_RE.search(label) else _choose(q, raw, "profile: how you heard", key=key)
    if key == "available_from":
        return _start_date(q, raw)
    if key == "graduation_month":
        return _month_answer(q, raw)
    if key == "field_of_study" and re.search(r"\bc?gpa\b|grade|percentage|score|marks", label):
        return None
    if key == "postal_code" and (kind != "text" or re.search(r"\b(city|state|address|country)\b", label)):
        return None
    if key == "region" and kind == "select":
        ck = places.country_key(str(answers.get("country") or ""))
        rid = places.region_id(raw, ck)
        o = pick_option(places.REGIONS[rid].name, opts) if rid else None
        return _fill(q, o, "profile: region", option=o) if o else _choose(q, raw, "profile: region", key=key)
    if key in ("city", "country") and kind in ("select", "multiselect"):
        return _choose(q, raw, f"profile: {key}", key=key) or (_place_option(q, key, answers) if kind == "select" else None)
    f = _choose(q, raw, f"profile: {key}", unit=_UNITS.get(key), key=key)
    if f is not None and key == "city" and kind == "text":
        f.context = location.target(answers) or {}
    return f


# The owner's own texts in Facts about me answer only these whole wordings ("please" before, punctuation after, a length
# limit at the end allowed); a company in the wording must be the asking company.
_ABOUT_ME_RE = re.compile(r"(?:please )?(?:tell (?:us|me) (?:a bit |a little )?about yourself|describe yourself|"
                          r"introduce yourself|about you|about yourself|a bit about yourself)")
_PROJECTS_RE = re.compile(r"(?:please )?describe (?:a|one|your) (?:(?:recent|favourite|favorite|best|proudest|key|technical|side|"
                          r"personal|significant|interesting|challenging) )?projects?(?: you are proud of| you (?:built|led|"
                          r"worked on|delivered|shipped))?")
_TEXT_LIMIT_RE = re.compile(r"\s*[,(]?\s*(?:in|within|under|using|in under|in no more than|in at most|max(?:imum)?|up to)\s+"
                            r"(\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten|a few|a couple of|few)\s+"
                            r"(words?|characters?|chars?|sentences?|lines?)\s*\)?$")
_SMALL_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_LEGAL_SUFFIX_RE = re.compile(r"(?:\s+(?:inc|incorporated|ltd|limited|llc|llp|plc|corp|corporation|co|company|gmbh|pvt|private|"
                              r"labs|technologies|group))+$")
_COMPANY_SUFFIX_RE = re.compile(r"\b(?:corp|corporation|inc|incorporated|ltd|limited|llc|llp|plc|gmbh|pvt|private limited|labs|"
                                r"technologies|industries)\b", re.I)
# Suffixes that are also plain words count only after a capitalised name ("Northwind Holdings", not "payment systems").
_NAME_SUFFIX_RE = re.compile(r"\b[A-Z][\w&'-]*\s+(?:co|group|ag|sa|bv|systems|solutions|software|holdings|partners)\b\.?",
                             re.I)


def _company_key(name: Any) -> str:
    s = re.sub(r"[^a-z0-9&]+", " ", str(name or "").lower()).strip()
    return _LEGAL_SUFFIX_RE.sub("", s).strip()


_WHY_MEMO: Dict[str, "re.Pattern[str]"] = {}


def _why_re(company: str) -> "re.Pattern[str]":
    hit = _WHY_MEMO.get(company)
    if hit is not None:
        return hit
    names = {n for n in (re.sub(r"[\s?.!]+$", "", _norm_label(str(company or ""))), _company_key(company)) if n}
    c = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) or r"(?!)"
    rx = re.compile(r"(?:please )?(?:why are you interested in (?:this|the) (?:role|position|job|opportunity)|"
                    r"why do you want to (?:work|join) (?:here|us|at (?:%s))|why (?:this|our) (?:role|company|position|job)|"
                    r"why (?:%s))" % (c, c))
    if len(_WHY_MEMO) > 500:
        _WHY_MEMO.clear()
    _WHY_MEMO[company] = rx
    return rx


def _fits(text: str, n: int, unit: str) -> bool:
    if unit.startswith("word"):
        return len(text.split()) <= n
    if unit.startswith("char"):
        return len(text) <= n
    if unit.startswith("sentence"):
        return len([x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]) <= n
    return sum(max(1, -(-len(x.strip()) // 100)) for x in text.splitlines() if x.strip()) <= n


def _other_company(text: str, answers: Dict[str, Any], company: str) -> bool:
    """The owner's text names a company that is not the asking one: one of the owner's employers (current, former), a company
    of the job store (answers[STORE_COMPANIES] when a caller gives them, else answers.store_companies; a two-letter name
    only as written), a name before Corp, Inc, Ltd, LLC, GmbH, Pvt, Labs, Technologies, Industries and the like in any case,
    or a capitalised name before Co, Group, AG, SA, BV, Systems, Solutions, Software, Holdings or Partners; unless the
    words before the suffix are the asking company's."""
    from .answers import STORE_COMPANIES, store_companies
    asking = _company_key(company)
    low = " " + re.sub(r"[^a-z0-9&]+", " ", text.lower()) + " "
    employers = [answers.get("current_company")] + re.split(r"[,;\n]", str(answers.get("former_employers") or "")) + \
        list(answers.get(STORE_COMPANIES) or store_companies())
    for e in employers:
        k = _company_key(e)
        if not k or k == asking:
            continue
        if len(k) >= 3 and " %s " % k in low:
            return True
        name = str(e or "").strip()
        if len(k) < 3 and name and re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(name), text):
            return True
    hits = [m.start() for m in _COMPANY_SUFFIX_RE.finditer(text)]
    hits += [m.end() - len(m.group(0).split()[-1]) for m in _NAME_SUFFIX_RE.finditer(text) if m.group(0)[0].isupper()]
    for at in hits:
        before = re.sub(r"[^a-z0-9&]+", " ", text[:at].lower()).split()
        if not asking or not any(" ".join(before[-n:]) == asking for n in range(1, 5)):
            return True
    return False


def _own_text(q: Question, label: str, answers: Dict[str, Any], company: str) -> Tuple[bool, Optional[Fill]]:
    """(decided, fill) for the owner's About me, Why I am looking and Projects texts: decided when the whole label is one of
    their plain wordings (_ABOUT_ME_RE, _why_re, _PROJECTS_RE); filled only when the text exists (at most 2000 characters),
    fits a length limit the label sets, names no company but the asking one, and the label passes every sensitive check of
    ai.answer.sensitive."""
    s = re.sub(r"[\s?.!]+$", "", label)
    m = _TEXT_LIMIT_RE.search(s)
    if m:
        s = s[:m.start()].rstrip(" ,")
    key = "about_me" if _ABOUT_ME_RE.fullmatch(s) else "why_looking" if _why_re(company).fullmatch(s) else \
        "projects" if _PROJECTS_RE.fullmatch(s) else None
    if key is None:
        return False, None
    text = str(answers.get(key) or "").strip()
    if q.kind not in ("text", "textarea") or not text or len(text) > 2000 or _other_company(text, answers, company):
        return True, None
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _SMALL_NUMBERS.get(m.group(1))
        if n is None or not _fits(text, n, m.group(2)):
            return True, None
    try:
        from ..ai.answer import sensitive
        if sensitive({"label": q.label, "kind": q.kind, "options": [str(o) for o in q.options]}, company):
            return True, None
    except Exception:
        return True, None
    return True, _fill(q, text, f"profile: {key}")


_LINK_KEYS = ("linkedin", "github", "website")
_NOT_OWN_LINK_RE = re.compile(r"\b(company|employer|organi[sz]ation|project|demo|sample|article|publication|paper|video|product|"
                              r"app|referr\w*|reference)\b", re.I)


def _link_answer(q: Question, label: str, key: Optional[str], answers: Dict[str, Any]) -> Optional[Fill]:
    """A web-address box (Ashby "Url", an <input type=url>) takes only the person's own LinkedIn, GitHub or website address,
    chosen by its label; any other label is left for the person."""
    if key not in _LINK_KEYS or q.kind != "text" or _NOT_OWN_LINK_RE.search(label) or _ESSAY_RE.search(label):
        return None
    raw = str(answers.get(key) or "").strip()
    if not raw or re.search(r"\s", raw):
        return None
    return _fill(q, raw if re.match(r"https?://", raw, re.I) else "https://" + raw, f"profile: {key}")


# Never ticked, whatever the person allowed, even inside an understood consent wording: recording, AI and automated decisions,
# arbitration, waivers and releases, statements under penalty, certifications and declarations, criminal history, citizenship,
# residence and work authorisation, pay, checks and screening, conditions of an offer, relocation and on-site work, sharing or
# selling data, marketing and future contact.
NEVER_TICK_RE = re.compile(
    r"record(?:ed|ing|ings|s)?\b|\bai\b|artificial intelligence|machine learning|automated|algorithm\w*|profiling|note[- ]?tak\w*|"
    r"transcri\w*|arbitrat\w*|class[- ]action|\bjury\b|\bwaiv\w*|penalt\w*|perjur\w*|\boath\b|represent\w*|warrant\w*|indemn\w*|"
    r"hold harmless|\bliab\w*|non-?compete|non-?solicit\w*|intellectual property|\binventions?\b|confidential\w*|certif\w*|attest\w*|"
    r"declar\w*|\bswear\b|\bsworn\b|signature|\bsign(?:ed|ing)?\b|convict\w*|felon\w*|criminal|arrest\w*|offen[cs]es?\b|misdemean\w*|"
    r"citizen\w*|nationalit\w*|residen\w*|immigra\w*|\bvisas?\b|sponsor\w*|authori[sz]\w*|eligib\w*|right to work|permit\w*|"
    r"\bpay\b|salary|compensation|\bwages?\b|\bctc\b|\bbonus\b|equity|[$\u20b9\u20ac\u00a3]|\brates?\b|releas\w*|discharg\w*|\bclaims?\b|"
    r"contingent|conditional\w*|\bcondition (?:of|that)\b|conditions of (?:employment|hire|the offer|an offer)|subject to|depend\w*|background|credit|drug|medical|\bhealth\b|biometric|fingerprint|polygraph|genetic|"
    r"consumer report|investigat\w*|reference|verif\w*|identity|social media|monitor\w*|relocat\w*|on-?site|in[- ]person|travel\w*|"
    r"licen[cs]e|\b18\b|\bage\b|third[- ]part\w*|\bsell\b|\bsold\b|\bsale\b|\bshar(?:e|ed|ing)\b|transfer\w*|outside|international|"
    r"abroad|\byears?\b|marketing|newsletter|promotional|future|opportunit\w*|vacanc\w*|talent|\bcontact\w*|\bsms\b|text messages?|"
    r"whatsapp|terminat\w*|dismiss\w*|disqualif\w*|withdraw\w*|misrepresent\w*|\bfalse\b|exclusiv\w*|sole employment|\boffers?\b|"
    r"\bhir(?:e|ed|ing)\b|employment|\bfees?\b", re.I)
_MAX_CONSENT_CHARS = 250
# Understood consent wordings, matched against the WHOLE label once it is lowercased, its punctuation dropped and "'s" removed
# (_consent_words). _CO is a company name of up to three words that are not function words.
_CO_WORD = (r"(?!(?:to|with|for|and|or|of|under|by|from|in|on|at|as|my|your|their|our|the|this|these|those|a|an|that|which|be|is|"
            r"are|will|may|all|any|each|every|other|others|also|only|i|you|it|we|us|they|them|please|view|see|read|review|click|here|"
            r"link|missing|not|no|never|dont|do|does|did|have|has|had|agree|accept|consent|confirm|acknowledge|understand|share|sell|"
            r"use|using|process|processing|store|storing|keep|retain|send|give|provide|partners?|affiliates?|subsidiar\w*|vendors?|"
            r"clients?|customers?)\b)[a-z0-9]+")
_CO = rf"(?:{_CO_WORD} ){{1,3}}"
_DOC_NAME = (r"(?:(?:applicant|candidate|job applicant|recruitment|recruiting|careers?|global|data|employee|website|site) )*"
             r"(?:privacy|data protection|data privacy|gdpr|personal data protection)(?: (?:policy|notice|statement|information))+")
_TERMS = r"(?:(?:website|site) )?terms (?:of (?:use|service)|and conditions)"
_DOC1 = rf"(?:(?:the|our|this) )?(?:{_CO})?(?:{_DOC_NAME}|{_TERMS})"
_DOC = rf"{_DOC1}(?: (?:and|or) {_DOC1})?"
_ACKV = r"(?:read|reviewed|understood|understand|accept|accepted|acknowledge|acknowledged|agree to|agreed to|consent to)"
_READ = rf"(?:have )?{_ACKV}(?: (?:and )?{_ACKV})*"
_ME = r"(?:i|you)"
_DATA = r"(?:(?:my|your) )?(?:personal )?(?:data|information|application data|personal information)"
_PURPOSE = (r"(?: (?:for|as part of) (?:the purposes? of )?(?:this|my|your|the) (?:job )?(?:application|recruitment(?: process)?|"
            r"recruiting process|hiring process|selection process)| for (?:recruitment|recruiting) purposes)?")
_AS_IN = rf"(?: (?:in accordance with|as described in|under|according to|pursuant to) (?:it|{_DOC}))?"
_CONSENT_SHAPES = (
    rf"{_ME} (?:hereby )?(?:confirm (?:that )?{_ME} |acknowledge (?:that )?{_ME} )?{_READ} {_DOC}",
    rf"(?:do|have|did) you {_READ} {_DOC}",
    rf"please (?:confirm|acknowledge) (?:that )?you {_READ} {_DOC}",
    rf"(?:{_ME}|do you) (?:hereby )?(?:consent|agree) to (?:the )?(?:processing|storage|storing|use) of {_DATA}{_PURPOSE}{_AS_IN}{_PURPOSE}",
    rf"(?:{_ME}|do you) (?:hereby )?(?:consent|agree) to (?:us |{_CO})(?:processing|storing|using) {_DATA}{_PURPOSE}{_AS_IN}{_PURPOSE}",
    rf"{_ME} (?:hereby )?(?:give|provide) (?:my )?consent (?:to {_CO})?(?:to|for) (?:the )?(?:process|processing|store|storing|retain|"
    rf"retaining|use)(?: of)? {_DATA}(?: for (?:up to )?\d{{1,3}} (?:days|months))?{_PURPOSE}",
    rf"{_ME} understand that {_CO}(?:will|may) process {_DATA}{_AS_IN}",
    rf"(?:{_ME}|can you|do you|please) (?:hereby )?(?:confirm|acknowledge|agree)(?: that)? (?:the |all )?(?:(?:the )?information|"
    rf"details|answers|everything)(?: {_ME} (?:have )?(?:provided|given|submitted|entered)| (?:provided|given|submitted))?"
    rf"(?: (?:in|on|with) (?:this|my|your|the) (?:application|form))? (?:is|are) (?:true|accurate|correct|complete)"
    rf"(?: (?:and )?(?:true|accurate|correct|complete|your own|my own))*(?: to the best of (?:my|your) knowledge)?",
)
_CONSENT_STMT = "(?:" + "|".join(_CONSENT_SHAPES) + ")"
# A notice sentence in front of the consent itself ("We value your privacy. The personal data that you provide for your
# application will be processed in accordance with our privacy policy and retained for 90 days."), not counted in the length.
_CONSENT_PREAMBLE_RE = re.compile(rf"(?:we value your privacy )?(?:the personal data (?:that )?you provide (?:for|with|in) (?:your|this) "
                                  rf"application will be processed in accordance with {_DOC}(?: and retained for (?:up to )?\d{{1,3}} "
                                  rf"(?:days|months))? )?")
_CONSENT_RE = re.compile(rf"(?:yes )?(?:by (?:checking|ticking|selecting|clicking) this box |by submitting (?:this|my) application )?"
                         rf"{_CONSENT_STMT}(?: and {_CONSENT_STMT})?")
_DOC_LABEL_RE = re.compile(rf"{_DOC}(?: (?:acknowledge?ment|consent|confirmation|agreement))?|"
                           rf"(?:(?:the|our) )?(?:{_CO})?(?:privacy|data protection|data privacy|gdpr) (?:acknowledge?ment|consent|confirmation)")
_ACK_OPTION_RE = re.compile(rf"(?:yes )?(?:i )?(?:{_READ}|acknowledge|confirm|agree|accept|consent|i do)"
                            rf"(?: (?:and |or )?(?:{_ACKV}|acknowledge|confirm|agree|accept|consent))*"
                            rf"(?: (?:to )?(?:it|this|the above|(?:the )?(?:terms|notice|policy|statement)(?: above)?|{_DOC}))?")
# "I understand that a background check will be performed if I receive an offer": the one check acknowledged, nothing more.
_BACKGROUND_ACK_RE = re.compile(
    rf"i (?:understand|acknowledge|am aware)(?: that)?(?: (?:if|once|when) i (?:receive|accept) an offer(?: of employment)?"
    rf"(?: from {_CO_WORD}(?: {_CO_WORD}){{0,2}})?)? (?:a |an )?background (?:check|screening|verification) (?:will|may) be (?:performed|conducted|"
    rf"completed|done|run)(?: (?:if|once|when|before) i (?:receive|accept|start)(?: an offer(?: of employment)?| work| the job))?")
_BACKGROUND_NEVER_RE = re.compile(r"releas|waiv|claim|contingent|condition|depend|liab|authori[sz]|consent|agree|permi|allow|"
                                  r"consumer report|obtain|third|fcra|credit|drug|criminal|social media|record|reference|identity|"
                                  r"polygraph|medical|health|biometric|fingerprint|investig|indemn|harmless|discharg|arbitrat|"
                                  r"penalt|perjur|certif|attest|represent|warrant|declar", re.I)


def _consent_words(text: Any) -> str:
    s = html.unescape(str(text or "")).lower().replace("\u2019", "'").replace("\u2018", "'")
    s = re.sub(r"\((?:required|optional)\)", " ", s).replace("&", " and ")
    s = re.sub(r"'s\b", "", s).replace("'", "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _consent_option(option: str) -> bool:
    """An option that only says yes to the consent: a bare Yes, a short acknowledgement ("I have read and agree to the terms
    above.", "Acknowledge/ Confirm") or an understood consent wording."""
    if NEVER_TICK_RE.search(option) or _opt.polarity(option) != "yes":
        return False
    w = _consent_words(option)
    return w == "yes" or bool(_ACK_OPTION_RE.fullmatch(w) or _CONSENT_RE.fullmatch(w))


def _consent_answer(q: Question, label: str, answers: Dict[str, Any]) -> Optional[Fill]:
    """A consent box, ticked only when the person allowed it and the WHOLE label is one understood wording (an allow-list,
    _CONSENT_SHAPES): having read or agreeing to a privacy policy / notice / statement, a data protection notice or terms of use,
    the processing of one's personal data for the application, that the information given is true, or only the name of such a
    notice. A label over _MAX_CONSENT_CHARS, a word in NEVER_TICK_RE anywhere, a text box or an unrecognised wording stays for
    the person. A short acknowledgement that a background check will be done (_BACKGROUND_ACK_RE) is the one check accepted.
    A chosen option must itself only say yes (_consent_option)."""
    raw = " ".join(html.unescape(str(q.label)).split())
    if not answers.get("consent") or q.kind in ("text", "textarea") or len(raw) > 2 * _MAX_CONSENT_CHARS:
        return None
    full = _consent_words(raw)
    words = full[_CONSENT_PREAMBLE_RE.match(full).end():]
    if len(words) > _MAX_CONSENT_CHARS or (len(raw) > _MAX_CONSENT_CHARS and words == full):
        return None
    how = "consent: you allowed ticking consent boxes"
    if _BACKGROUND_ACK_RE.fullmatch(words) and not _BACKGROUND_NEVER_RE.search(raw):
        how += " (a background check acknowledgement)"
    elif NEVER_TICK_RE.search(raw) or not (_CONSENT_RE.fullmatch(words) or _DOC_LABEL_RE.fullmatch(words)):
        return None
    if q.kind in ("select", "multiselect") and len(q.options) == 1 and _DOC_LABEL_RE.fullmatch(words):
        o = q.options[0]
        multi = q.kind == "multiselect"
        return _fill(q, [o] if multi else o, how, option=o, options=[o] if multi else None) if _consent_option(o) else None
    f = _choose(q, True, how, key="consent")
    if f is not None and q.kind in ("select", "multiselect") and not all(_consent_option(o) for o in (f.options or [f.option])):
        return None
    return f


_DIAL_RE = re.compile(r"\bcountry (calling |dial(l?ing)? |phone )?code\b|\bdial(l?ing)? code\b|\bcalling code\b|"
                      r"\bphone (country )?(code|prefix)\b|\bisd code\b", re.I)


def _dial_answer(q: Question, answers: Dict[str, Any]) -> Optional[Fill]:
    """The profile country's dialling code: "+91" in a text box, or the one option showing it (several countries sharing a
    code, such as +1, are told apart by the country name)."""
    ck = places.country_key(str(answers.get("country") or ""))
    code = places.DIAL_CODES.get(ck or "")
    if not code:
        return None
    how = "profile: dialling code of your country"
    if q.kind == "text":
        return _fill(q, "+" + code, how)
    rx = re.compile(r"(?:\+\s?|\(\s*)" + code + r"(?![\d-])")
    hits = [o for o in q.options if rx.search(o)]
    if len(hits) > 1:
        hits = [o for o in hits if places.country_key(re.sub(r"\(.*?\)|\+\d+", " ", o)) == ck]
    return _fill(q, hits[0], how, option=hits[0]) if len(hits) == 1 else None


def _bool_answer(q: Question, raw: Any, how: str, key: str) -> Optional[Fill]:
    if raw is None or raw == "":
        return None
    b = _bool_of(raw)
    if b is None:
        return None
    b = _asked_value(q, b, key=key)
    return None if b is None else _choose(q, b, how, key=key)


_WA_KEYS = ("authorized_to_work", "needs_sponsorship")
_NEGLIKE_RE = re.compile(
    r"\b(?:not|no|never|none|nor|neither|nobody|nothing|cannot|unable|inability|ineligible|incapable|lack|lacks|lacking|lacked|"
    r"without|absent|absence|unless|except|excepting|excluding|exempt\w*|free (?:of|from)|other than|restrict\w*|prohibit\w*|"
    r"barred|deny|denied|refuse|refused|non|unauthori[sz]ed|unsponsored|longer|yet|dont|wont|cant|isnt|arent|doesnt|didnt|"
    r"wouldnt|couldnt|havent|hasnt|shouldnt)\b|n't\b|\bnon-|\bun(?:able|authori|eligib|sponsor|permit)\w*|\bin(?:eligib|capab)\w*")
_SPONSOR_TOPIC_RE = re.compile(r"sponsor|visa|\bpermits?\b|petition|immigration", re.I)
_AUTH_TOPIC_RE = re.compile(r"authori[sz]|eligib|right to work|legally|(?:entitled|permitted|allowed) to work", re.I)
_WA_MAX = 300
_WA_FILLER = frozenset("do does will would can could shall should are is am be you your yourself the a an to in for at here now "
                       "or and future currently presently any time".split())
_WA_NEG_AUX = frozenset("do does will would are is can could have has".split())
_WA_NEG_SHORT = frozenset("don't won't aren't can't haven't wouldn't doesn't isn't".split())
_WA_US_RE = re.compile(r"\bthe us\b(?!-)|\(us\)|\bin us\b(?=\s*(?:[?(]|$))")
_WA_VISA_TYPE = r"(?:(?:h-?1b|tn|opt|cpt|l-?1[ab]?|e-?3|f-?1|j-?1|o-?1)(?: visa)?(?: status)?|(?:work|employment) visa(?: status)?|visa transfer)"
_WA_VISA_PAREN_RE = re.compile(rf"\((?:(?:e\.g\.?|i\.e\.?|eg|ie|for example|such as),? )?(?:{_WA_VISA_TYPE}|visa status)"
                               rf"(?:(?:, ?| ?/ ?| )(?:or |and )?{_WA_VISA_TYPE})*\)")
_WA_US_VISA_RE = re.compile(r"h-?1b|\b(?:tn|opt|cpt|l-?1[ab]?|e-?3|f-?1|j-?1|o-?1)\b")
_WA_US_COUNTRY_RE = re.compile(r"(?:\b(?:in|the|for)|\() *$")
_WA_HINT_RE = re.compile(r"\((?:(?:yes|y) ?(?:/|or) ?(?:no|n)|answer yes or no|required|optional)\)$|(?:^|\s)(?:yes ?/ ?no|yes or no)$")
_WA_WITHOUT = r"without (?:requiring |needing |need )?(?:(?:visa|immigration|employer|employment|company|work) )*(?:sponsorship|visa)"
_WA_AUTH_RE = re.compile(r"(?:(?:legally|lawfully) )?(?:authori[sz]ed|eligible|permitted|allowed|entitled) work|legally able work|"
                         r"(?:authori[sz]ed|eligible|permitted|allowed|entitled) work (?:legally|lawfully)|"
                         r"(?:have|hold) (?:current )?(?:legal )?right work|have work authori[sz]ation")
_WA_SPONSOR_RE = re.compile(r"(?:require|need) (?:(?:visa|immigration|employer|employment|work|company) )*sponsorship"
                            r"(?: (?:employment |work )?visa(?: status)?| work permit| employment)?"
                            r"(?: work| (?:maintain|obtain) (?:lawful |legal )?employment)?|(?:require|need) (?:work permit|visa)(?: work)?|"
                            r"require (?:company |employer |us )?sponsor (?:work )?visa|require us sponsor|(?:visa )?sponsorship required")
_WA_COMBINED_RE = re.compile(rf"(?:(?:legally|lawfully) )?(?:authori[sz]ed|eligible|permitted|allowed|entitled|able) work {_WA_WITHOUT}|"
                             r"(?:(?:legally|lawfully) )?(?:authori[sz]ed|eligible|permitted|allowed|entitled) work anyemployer|"
                             rf"have (?:legal )?right work {_WA_WITHOUT}|"
                             rf"{_WA_WITHOUT} (?:legally )?(?:authori[sz]ed|eligible|permitted|allowed|entitled) work")
_WA_STATUS_RE = re.compile(r"(?:what )?(?:current )?(?:work authori[sz]ation(?: status)?|"
                           r"(?:work|visa|immigration|residency|residence|employment eligibility) status)")


def _one_country(meanings: Sequence[places.Place]) -> bool:
    """A place that is one country (a city-state's city counts as the country)."""
    cs = {p.id for p in meanings if p.kind == "country"}
    return len(cs) == 1 and all(p.kind == "country" or (p.kind == "city" and places.CITIES[p.id].country in cs) for p in meanings)


def _only_countries(s: str, low: str) -> bool:
    """Every place `s` names is one country ("the US" too); low: s lowercased, the same length."""
    blank = _WA_US_RE.sub(lambda m: " " * len(m.group()), low)
    found = places.mentions("".join(" " if b == " " else c for b, c in zip(blank, s)))
    return found is not None and all(_one_country(meanings) for meanings in found)


def _wa_read(label: str) -> Optional[Tuple[str, str, str, frozenset]]:
    """(shape, fact, text, also) when the WHOLE question is one wording this grammar knows, else None (the person decides). See
    docs/AUTOFILL.md for the grammar. shape: "plain", "negated" ("Do you not ...", "Don't you ..."), "combined" (authorised
    AND no sponsorship, one "without ..." phrase), "unrestricted" ("authorized to work in X without restriction") or "status"
    ("What is your visa status?"); fact: the profile key a plain or negated wording asks; text: the label lowercased and normalised, for the country lookup; also: countries the question is
    about without naming them (a US visa type, an upper-case "US")."""
    s = unicodedata.normalize("NFKC", html.unescape(str(label))).replace("\u2019", "'").replace("\u2018", "'")
    if len(s) > _WA_MAX or any(c.isalpha() and not c.isascii() and not unicodedata.name(c, "").startswith("LATIN") for c in s):
        return None
    s = re.sub(r"\bthe states\b", "the United States", places.short_country_names(" ".join(s.split())), flags=re.I)
    s = re.sub(r"\bat any point in the future\b", "in the future", s, flags=re.I)
    low = s.lower()
    if len(low) != len(s):
        return None
    if not _only_countries(s, low):
        return None              # a city, a region, or a place the table does not know
    ups = [m.start() for m in re.finditer(r"\bUS\b", s)]
    if ups and (not re.search(r"[a-z]", s) or not all(_WA_US_COUNTRY_RE.search(s[:i]) for i in ups)):
        return None              # "US" in capitals where it may be the pronoun ("require US to sponsor"), or a label in capitals
    us_visa = any(_WA_US_VISA_RE.search(m.group()) for m in _WA_VISA_PAREN_RE.finditer(low))
    text = _WA_VISA_PAREN_RE.sub(" ", low)
    also = frozenset({"us"}) if ups or us_visa else frozenset()
    rest = _WA_US_RE.sub(" ", places.strip_countries(text))
    for _ in range(4):
        rest = _WA_HINT_RE.sub("", rest.rstrip(" ?.!:*"))
    rest = re.sub(r"\bfor us\b", " ", re.sub(r"\bfor any employer\b", " anyemployer ", rest.rstrip(" ?.!:*")))
    if re.search(r"[?!;:.]", rest):
        return None              # more than one sentence
    if re.search(r"[()]", re.sub(r"\(\s*\)", " ", rest)):
        return None              # a parenthetical that says more than a visa type or the country
    words = re.findall(r"[a-z0-9']+", rest)
    shape = "plain"
    if len(words) > 2 and words[0] in _WA_NEG_AUX and words[1:3] == ["you", "not"]:
        shape, words = "negated", words[3:]
    elif len(words) > 1 and words[0] in _WA_NEG_SHORT and words[1] == "you":
        shape, words = "negated", words[2:]
    core = " ".join(w for w in words if w not in _WA_FILLER)
    if _WA_AUTH_RE.fullmatch(core):
        return shape, "authorized_to_work", text, also
    m = re.fullmatch(r"(.+) without restrictions?", core)
    if shape == "plain" and m and _WA_AUTH_RE.fullmatch(m.group(1)):
        return "unrestricted", "authorized_to_work", text, also
    if _WA_SPONSOR_RE.fullmatch(core):
        return shape, "needs_sponsorship", text, also
    able = "able " if words[:2] == ["can", "you"] else ""
    if shape == "plain" and "would" not in words and _WA_COMBINED_RE.fullmatch(able + core):
        return "combined", "", text, also
    if shape == "plain" and _WA_STATUS_RE.fullmatch(core):
        return "status", "", text, also
    return None


def _work_auth_q(label: str) -> bool:
    key = next((k for rx, k in _STD_RX if rx.search(label)), None)
    return key in _WA_KEYS or _STATUS_Q_RE.search(label) is not None


_JOB_PLACE_RE = re.compile(r"\bin (?:this country|the country (?:(?:where|in which|which|to which|that) )?(?:you are|you're) applying"
                           r"(?: (?:for|to|in))?|the country (?:(?:where|in which|which|that) )?(?:this|the) (?:job|role|position|"
                           r"opening) is (?:located|based)(?: in)?|the country of (?:this|the) (?:job|role|position|opening))(?=\W|$)",
                           re.I)


def _work_auth_answer(q: Question, label: str, answers: Dict[str, Any], job_country: str = "") -> Optional[Fill]:
    """A work-authorisation, sponsorship or work-status question, answered only when _wa_read knows the whole wording. "The
    country where this job is located" (and "this country", "the country you are applying to", _JOB_PLACE_RE) is the job's own
    country when its location names one (job_country); without it the job wordings are left for the person. A question naming
    no country is about the job's country too: it is answered only when that is known and is the profile country."""
    s = " ".join(unicodedata.normalize("NFKC", html.unescape(str(q.label))).replace("\u2019", "'").split())
    if _JOB_PLACE_RE.search(s) and not job_country:
        return None
    moved = _JOB_PLACE_RE.sub("in " + places.country_name(job_country), s) if job_country else s
    if moved != s:
        f = _work_auth_answer(Question(moved, q.required, q.kind, q.name, list(q.options), q.ftype, q.widget, dict(q.hints)),
                              _norm_label(moved), answers)
        if f is not None:
            f.label = q.label
            f.how += f" (the job is in {places.country_name(job_country)})"
        return f
    read = _wa_read(q.label)
    if read is None or q.kind in ("file", "other"):
        return None
    shape, fact, text, also = read
    if not (_countries_in(text) or also) and (not job_country or job_country != places.country_key(str(answers.get("country") or ""))):
        return None              # no country named: only for a job known to be in the profile country
    if q.kind in ("select", "multiselect") and not _options_in_country(q.options, text, answers):
        return None
    if shape == "status":
        return _status_option(q, text, fact, answers)[1] if q.kind == "select" else None
    if q.kind in ("select", "multiselect") and any(_STATUS_WORD_RE.search(o) for o in q.options):
        return None              # a status after a Yes / No is not the yes / no fact
    if q.kind in ("select", "multiselect") and not all(_known_statement(o) for o in q.options):
        return None
    if q.kind in ("bool", "checkbox") and "?" not in label and not _QUESTION_FORM_RE.match(label):
        return None              # a notice about the right to work is an acknowledgement, not the yes/no question
    if shape == "unrestricted":
        return _unrestricted_answer(q, text, answers, also)
    auth, basis, _ = _auth_detail(text, answers, also)
    if shape == "combined":
        return _combined_work_auth(q, auth, basis)
    if q.kind in ("text", "textarea") and (_DETAIL_RE.search(label) or not _QUESTION_FORM_RE.match(label)):
        return None
    return _bool_answer(q, auth[0] if fact == "authorized_to_work" else auth[1], f"profile: {basis or fact}", fact)


def _unrestricted_answer(q: Question, text: str, answers: Dict[str, Any], also: frozenset) -> Optional[Fill]:
    """'Are you authorized to work in India without restriction?': Yes only for a declared citizen of that one country, No only
    for a declared "no right to work yet"; any other status (a work visa may be tied to one employer), no declared status, a
    disagreement with the other answers, or options other than a bare Yes / No go to the person."""
    if also or (q.kind == "select" and not _opt.bare_yes_no(q.options)) or q.kind not in ("select", "bool", "checkbox"):
        return None
    country = _status_country(text, answers)
    status = workauth.parse_lines(answers.get("work_status"))[0].get(country or "")
    value = True if status == workauth.CITIZEN else False if status == workauth.NO_RIGHT else None
    (authorised, _spons), _basis, conflict = _auth_detail(text, answers)
    if value is None or conflict or authorised is not value:
        return None
    return _choose(q, value, f"profile: your declared status in {places.country_name(country or '')}: {status}")


_STATUS_WORD_RE = re.compile(r"\b(?:citizen\w*|nationals?|nationality|green card|permanent residen\w*|residents?|residency|"
                             r"visa holders?|h-?1b|tn|opt|ead|refugees?|asylum|dependents?|spouses?)\b", re.I)


_STATEMENT_WORDS = frozenset("i am is are do does will would not no never don't won't need needs require requires required "
                             "sponsorship visa authorized authorised authorization authorisation work working legally legal "
                             "right have has in the a an to this country now currently employment".split())


def _known_statement(option: str) -> bool:
    """An option that is a bare Yes / No, or whose statement (after any leading Yes / No) uses only words this grammar knows
    (and country names, and a "(please explain ...)" note)."""
    if _opt.polarity(option) not in ("yes", "no") or _opt.bare_yes_no([option]):
        return True
    s = " ".join(str(option).replace("\u2019", "'").lower().split())
    m = _LEAD_RE.match(s)
    tail = re.sub(r"\(please [^()]*\)", " ", s[m.end():] if m else s)
    words = re.findall(r"[a-z0-9']+", _WA_US_RE.sub(" ", places.strip_countries(tail)))
    return all(w in _STATEMENT_WORDS for w in words)


def _options_in_country(options: Sequence[str], text: str, answers: Dict[str, Any]) -> bool:
    """Every country an option names is the one the fact is for (the question's countries, else the profile country); an
    option naming a city, a region or an unknown place never fits."""
    want = _countries_in(text) or countries_in(str(answers.get("country") or ""))
    for o in options:
        o = places.short_country_names(" ".join(str(o).split()))
        if len(o.lower()) != len(o) or not _only_countries(o, o.lower()) or not _countries_in(o.lower()) <= want:
            return False
    return True


def _topic_fits(key: str, options: Sequence[str]) -> bool:
    """Options worded as statements must be about the fact asked: a sponsorship or permit fact never picks an option about
    being authorised (and the other way round)."""
    own, other = (_SPONSOR_TOPIC_RE, _AUTH_TOPIC_RE) if key == "needs_sponsorship" else (_AUTH_TOPIC_RE, _SPONSOR_TOPIC_RE)
    for o in options:
        if _opt.polarity(o) not in ("yes", "no") or _opt.bare_yes_no([o]):
            continue
        if other.search(o) or (not _opt.leads_yes_no(o) and not own.search(o)):
            return False
    return True


_LEAD_RE = re.compile(r"(yes|y|yeah|yep|true|correct|no|n|nope|false)\b[\s,.;:()/\-\u2013\u2014]*")
_TAIL_NEG_RE = re.compile(r"\b(?:not|never|no|none|cannot|unable|without|neither|nor)\b|n't\b")
_TAIL_OWN = {"needs_sponsorship": re.compile(r"sponsor|visa|\bpermits?\b|petition|immigration|\bneed|\brequir", re.I),
             "authorized_to_work": re.compile(r"authori[sz]|eligib|right|legal|entitled|permitted|allowed|citizen|resident", re.I)}


def _tail_conflict(option: str, key: str, label: str = "") -> bool:
    """The statement after an option's leading Yes / No says otherwise ("Yes, I do not need it", "No, I need it") or is about
    another fact. key: a work-authorisation fact, "combined" (any statement about either fact conflicts), or "" (the question's
    own words, from label)."""
    s = " ".join(str(option).replace("\u2019", "'").lower().split())
    m = _LEAD_RE.match(s)
    tail = s[m.end():].strip() if m else ""
    if not tail:
        return False
    if key == "combined":
        return bool(_SPONSOR_TOPIC_RE.search(tail) or _TAIL_OWN["authorized_to_work"].search(tail))
    if key in _WA_KEYS:
        other = _AUTH_TOPIC_RE if key == "needs_sponsorship" else _SPONSOR_TOPIC_RE
        if other.search(tail):
            return True
        own = _TAIL_OWN[key].search(tail) is not None
    else:
        own = bool((concept_tokens(label) - {"yes", "no", "not"}) & concept_tokens(tail))
    neg = _TAIL_NEG_RE.search(tail) is not None
    return neg if m.group(1) in ("yes", "y", "yeah", "yep", "true", "correct") else (own and not neg)


def _asked_value(q: Question, fact: bool, statements: bool = True, key: str = "") -> Optional[bool]:
    """The value to match against this question's options, or None when the person decides. A bare Yes / No (and a checkbox or
    a text box) answers the question as asked, so one asked the other way round ("Are you not willing to relocate?") flips the
    fact. A statement option ("I do not require sponsorship") says the fact itself and is matched unflipped. A Yes / No with a
    statement after it, to a question asked the other way round, can be read either way. statements=False: statement options
    never decide (a question about two facts). key: a work-authorisation key answers only a "plain" or "negated" wording
    (_wa_read); a negated one only through statement options; statement options must be about its fact (_topic_fits) and a
    leading Yes / No must agree with the statement after it (_tail_conflict)."""
    negated = _opt.question_negated(q.label)
    bare = q.kind not in ("select", "multiselect") or _opt.bare_yes_no(q.options)
    if key in _WA_KEYS:
        read = _wa_read(q.label)
        if read is None or read[0] not in ("plain", "negated"):
            return None
        negated = read[0] == "negated"
        if negated and bare:
            return None
        if not bare and (not _topic_fits(key, q.options) or any(_tail_conflict(o, key) for o in q.options)):
            return None
    if bare:
        return not fact if negated else fact
    led = [_opt.leads_yes_no(o) for o in q.options if _opt.polarity(o) in ("yes", "no")]
    if negated:
        return fact if statements and not any(led) else None
    return fact if statements or all(led) else None


def _combined_work_auth(q: Question, auth: Tuple[Optional[bool], Optional[bool]], basis: str = "") -> Optional[Fill]:
    """'Authorized to work here without requiring sponsorship?' -> yes only when authorized and no sponsorship is needed.
    Statement options ("I am authorized to work without sponsorship") cannot be read as one yes or no, and a Yes / No with a
    statement about either fact after it can contradict itself, so both are left for the human."""
    authorised, spons = auth
    if authorised is None or spons is None:
        return None
    if q.kind in ("select", "multiselect") and not _opt.bare_yes_no(q.options) and (
            not _topic_fits("authorized_to_work", q.options) or any(_tail_conflict(o, "combined") for o in q.options)):
        return None
    value = _asked_value(q, authorised and not spons, statements=False)
    if value is None:
        return None
    return _choose(q, value, f"profile: {basis}" if basis else "profile: authorized and sponsorship", key="authorized_to_work")


def _agree(a: Optional[bool], b: Optional[bool]) -> Optional[bool]:
    return b if a is None else a if b is None or a == b else None


def _the_one(values: Sequence[Optional[bool]]) -> Optional[bool]:
    return values[0] if values and all(v == values[0] for v in values) else None


def _merge(a: Optional[bool], b: Optional[bool]) -> Tuple[Optional[bool], bool]:
    """(the fact both sources agree on, whether they contradict each other)."""
    if a is None or b is None or a == b:
        return (b if a is None else a), False
    return None, True


def _auth_detail(label: str, answers: Dict[str, Any],
                 also: frozenset = frozenset()) -> Tuple[Tuple[Optional[bool], Optional[bool]], str, bool]:
    """((authorised to work, needs sponsorship), basis, conflict) for the country the question names. The user's declared status
    (`work_status`, through the fixed table) and the lists they typed answer per country; the profile's yes/no answers cover the
    profile country (or a question naming none). Disagreement, or a country the user said nothing about, gives None (conflict is
    True for a disagreement). basis names the declared status an answer rests on. also: countries the question is about as
    well as the ones it names (or the profile country); every one must give the same answer."""
    named = _countries_in(label)
    home = countries_in(str(answers.get("country") or ""))
    if also:
        named = (named or home) | set(also)
    allowed = set(places.country_list(answers.get("work_authorised_in")))
    sponsor = set(places.country_list(answers.get("needs_sponsorship_in")))
    statuses = workauth.parse_lines(answers.get("work_status"))[0]
    ba, bs = _bool_of(answers.get("authorized_to_work")), _bool_of(answers.get("needs_sponsorship"))
    auths, sponss = [], []
    conflict = False
    countries = sorted(named or home or {""})
    for c in countries:
        status = statuses.get(c)
        if status is None:
            la = True if c in allowed else False if c in sponsor else None
            ls = True if c in sponsor else False if c in allowed else None
        else:
            sa, ss = workauth.TABLE[status]
            la, bad_a = _merge(sa, True if c in allowed else None)
            ls, bad_s = _merge(ss, True if c in sponsor else False if c in allowed else None)
            if bad_a or bad_s:
                la = ls = None
                conflict = True
        if not named or c in home:
            la, ls = _agree(la, ba), _agree(ls, bs)
            if (c in allowed or c in sponsor or c in statuses) and ((ba is not None and la is None) or (bs is not None and ls is None)):
                la = ls = None
                conflict = conflict or c in statuses
        auths.append(la)
        sponss.append(ls)
    auth = (_the_one(auths), _the_one(sponss))
    basis = ""
    status = statuses.get(countries[0]) if len(countries) == 1 else None
    if status is not None and not conflict and (auth[0] is not None or auth[1] is not None):
        c = countries[0]
        basis = f"your declared status in {places.country_name(c)}: {status}"
        if c in sponsor:
            basis += ", and you listed it as needing sponsorship"
        elif c in allowed:
            basis += ", and you listed it as a country you may work in"
    return auth, basis, conflict


_STATUS_Q_RE = re.compile(r"\b(?:work|visa|immigration|residency|residence|employment eligibility) status\b|\bwork authori[sz]ation\b|"
                          r"\bstatus\b[^?]{0,120}?\b(?:visa|right to work)\b", re.I)


def _status_country(label: str, answers: Dict[str, Any]) -> Optional[str]:
    """The one country a work-status question is about: the one it names, else the profile country."""
    found = _countries_in(label)
    if found & places.GROUPS_OF_COUNTRIES or len(found) > 1:
        return None
    return next(iter(found)) if found else places.country_key(str(answers.get("country") or ""))


def _status_option(q: Question, label: str, key: Optional[str], answers: Dict[str, Any]) -> Tuple[bool, Optional[Fill]]:
    """(engaged, fill) for an option list worded as work statuses ("I am a citizen", "Permanent resident", "I require sponsorship").
    Engaged only when the user declared a status for the country; then the one option naming exactly that status is the answer and
    anything else is left for the human. A Yes / No in front of an option must match the table's answer to the question."""
    if not workauth.engaged(q.options):
        return False, None
    country = _status_country(label, answers)
    status = workauth.parse_lines(answers.get("work_status"))[0].get(country or "")
    if status is None:
        return False, None
    (authorised, spons), _basis, conflict = _auth_detail(label, answers)
    if conflict:
        return True, None
    both = _REQUIRE_VISA_RE.search(label) is not None and _AUTHORISED_RE.search(label) is not None
    answer = None if both else authorised if key == "authorized_to_work" else spons if key == "needs_sponsorship" else None
    option = workauth.pick_option(q.options, country or "", status, answer)
    if option is None:      # a plain yes / no list ("No, I do not require sponsorship") is answered as a yes / no question
        return not all(_YES_NO_RE.match(o) or _opt.polarity(o) == "decline" for o in q.options), None
    return True, _fill(q, option, f"profile: your declared status in {places.country_name(country or '')}: {status}", option=option)


# ----------------------------------------------------------------------------------------------------------- location rules
def _question_part(label: str) -> str:
    """The sentence that asks ("Our office is in X. Do you live in Y?" -> the second), whitespace folded."""
    parts = [p for p in re.split(r"(?<=[.?!])\s+|\n+", label) if p.strip()]
    asks = [p for p in parts if "?" in p]
    return " ".join((asks[-1] if asks else label).split())


def _home(answers: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Optional[places.City]]:
    """(country key, region id, listed city) of the profile; nothing without a recognised profile country."""
    ck = places.country_key(str(answers.get("country") or ""))
    if ck is None:
        return None, None, None
    rid = places.region_id(answers.get("region"), ck)
    cid = places.city_id(answers.get("city"), ck)
    city = places.CITIES.get(cid) if cid else None
    if city is not None and rid is not None and city.region not in (None, rid):
        city = None              # the profile's state disagrees with the listed city of that name
    return ck, rid or (city.region if city else None), city


def _here_one(p: places.Place, home: Tuple[Optional[str], Optional[str], Optional[places.City]], near: bool,
              km: Optional[float]) -> Optional[bool]:
    ck, rid, city = home
    if ck is None or p.id in places.GROUPS_OF_COUNTRIES:
        return None
    if p.kind == "country":
        return p.id == ck
    if p.kind == "region":
        r = places.REGIONS[p.id]
        if r.country != ck:
            return False
        if rid is None:
            return None
        return True if rid == p.id else None if near else False
    if p.kind == "area":
        if ck != "us" or (rid is not None and rid != "us-ca"):
            return False
        if city is None:
            return None
        if city.id in places.BAY_AREA:
            return True
        return False if places.distance_km(city, places.CITIES["san francisco"]) > 250 else None
    c = places.CITIES[p.id]
    if c.country != ck:
        return False
    if city is None:
        return None
    if city.id == c.id:
        return True
    d = places.distance_km(city, c)
    if km:
        return True if d <= 0.8 * km else False if d > 1.25 * km + 20 else None
    if near:
        return True if d <= 30 else False if d > 150 else None
    return False if d > 100 else None


def _location_rule(q: Question, label: str, answers: Dict[str, Any]) -> Tuple[bool, Optional[Fill]]:
    """Yes/no questions about where the user lives ("Are you based in X?", "within 50 miles of X?", "live in the X area?") and
    office questions naming a place, answered from the profile city, region and country: (decided, fill). A place this module
    does not know, several places, or a profile without a country leave the question for the human."""
    text = _question_part(q.label)
    low = text.lower()
    res = _LOC_RES_RE.search(_OFFICE_BASED_RE.sub(" ", low))
    office = _OFFICE_RE.search(low)
    if not (res or office) or _work_auth_q(label) or _TRUTH_RE.search(label) or _ORIGIN_RE.search(label) or re.search(r"relocat", low) and not res:
        return False, None
    asks = _ASKS_YOU_RE.search(low) is not None and not _WH_RE.match(low)
    situations = [_situation(o) for o in q.options] if q.kind == "select" else []
    yes_no = q.kind in ("bool", "checkbox", "text") and asks and ("?" in text or q.kind != "checkbox") or \
        (q.kind == "select" and asks and pick_bool_option(True, q.options) is not None and pick_bool_option(False, q.options) is not None)
    situated = q.kind == "select" and situations and "?" not in situations and any(s in ("local", "move", "stay") for s in situations)
    if not (yes_no or situated) or (q.kind == "text" and _DETAIL_RE.search(label)):
        return False, None
    found = places.mentions(text)
    if found is None or len(found) > 1:
        return True, None
    if not found:
        return (True, None) if res else (False, None)
    near = _LOC_NEAR_RE.search(low)
    km = float(near.group(1)) * (1.609 if near.group(2).lower().startswith("mi") else 1.0) if near and near.group(1) else None
    home = _home(answers)
    if not res:
        on = _onsite_value(low, answers)
        here = _the_one([_here_one(p, home, True, None) for p in found[0]])
        moves = _bool_of(answers.get("willing_to_relocate"))
        ans = False if on is False else True if on and (here or (moves and home[0] is not None)) else None
    else:
        ans = _the_one([_here_one(p, home, near is not None, km) for p in found[0]])
        after = low[res.end():]
        if ans and re.search(r"\band\b", after) and _OFFICE_RE.search(after):
            ans = _onsite_value(after, answers)
        elif re.search(r"\bor\b[^?]*relocat", after):
            ans = True if ans else _bool_of(answers.get("willing_to_relocate")) if ans is False else None
        elif re.search(r"relocat", low):
            ans = None
    if ans is None:
        return True, None
    how = "profile: location"
    if situated and not yes_no:
        return True, _situation_fill(q, situations, ans, answers, how)
    if q.kind == "select" and any(s not in ("local", "no") for s in situations):
        return True, _situation_fill(q, situations, ans, answers, how)
    return True, _choose(q, ans, how)


_OPT_STAY_RE = re.compile(r"not (willing|able|open|looking|planning) to relocate|prefer not to relocate|(cannot|can't|can not|unable to|won't|"
                          r"will not|don't want to|do not want to) relocate|different city|not relocat", re.I)
_OPT_LOCAL_RE = re.compile(r"^\s*yes\b|\b(currently|already) (in|based|living|located|live|reside)\b|\blive locally\b|\bi live in\b|"
                           r"\bi(?: am|'m|’m) (based|located) in\b", re.I)


def _situation(option: str) -> str:
    """One location option as local | move | stay | commute | remote | no | ?."""
    if _OPT_STAY_RE.search(option):
        return "stay"
    if re.search(r"commut", option, re.I):
        return "commute"
    if re.search(r"relocat", option, re.I):
        return "move"
    if re.search(r"\bremote\b", option, re.I):
        return "remote"
    if _OPT_LOCAL_RE.search(option):
        return "local"
    if re.fullmatch(r"\s*no\s*[.!]?\s*", option, re.I):
        return "no"
    return "?"


def _situation_fill(q: Question, situations: Sequence[str], here: bool, answers: Dict[str, Any], how: str) -> Optional[Fill]:
    moves = _bool_of(answers.get("willing_to_relocate"))
    if here:
        wanted = ["local"]
    elif moves is True:
        wanted = ["move"]
    elif moves is False:
        wanted = ["stay", "no"]
    else:
        wanted = [] if any(s in ("move", "stay") for s in situations) else ["no"]
    for w in wanted:
        hits = [o for o, s in zip(q.options, situations) if s == w]
        if len(hits) == 1:
            return _fill(q, hits[0], how, option=hits[0])
        if hits:
            return None
    return None


def _work_modes(answers: Dict[str, Any]) -> set:
    raw = answers.get("preferred_work_mode")
    items = raw if isinstance(raw, (list, tuple)) else re.split(r"[,;]", str(raw or ""))
    return {re.sub(r"[^a-z]", "", str(m).lower()) for m in items} & {"remote", "hybrid", "onsite"}


def _onsite_value(text: str, answers: Dict[str, Any]) -> Optional[bool]:
    """Can the user work from the office as asked: from willing_onsite and the ways of working they accept (they must agree)."""
    said = answers.get("willing_onsite")
    v1 = None if said in (None, "") else _bool_of(said)
    modes = _work_modes(answers)
    v2 = None
    if modes:
        v2 = "onsite" in modes if _FULL_ONSITE_RE.search(text) else bool(modes & {"hybrid", "onsite"})
    return _agree(v1, v2) if v1 is not None and v2 is not None else v1 if v1 is not None else v2


def _place_option(q: Question, key: str, answers: Dict[str, Any]) -> Optional[Fill]:
    """A list of countries (or of listed cities) without the profile's own: its "Other" option; the profile's own under another
    name ("Bangalore" for "Bengaluru") is chosen."""
    ck = places.country_key(str(answers.get("country") or ""))
    if ck is None:
        return None
    other = [o for o in q.options if _OTHER_RE.search(o)]
    rest = [o for o in q.options if o not in other]
    if not rest:
        return None
    okeys = [places.country_key(o) for o in rest]
    if all(okeys):
        hits = [o for o, k in zip(rest, okeys) if k == ck]
        if len(hits) == 1:
            return _fill(q, hits[0], "profile: country", option=hits[0])
        return _fill(q, other[0], "profile: country (Other)", option=other[0]) if not hits and len(other) == 1 else None
    cids = [places.city_id(o) for o in rest]
    if key != "city" or not all(cids):
        return None
    mine = places.city_id(answers.get("city"), ck)
    hits = [o for o, c in zip(rest, cids) if c == mine] if mine else []
    if len(hits) == 1:
        return _fill(q, hits[0], "profile: city", option=hits[0])
    far = all(places.CITIES[c].country != ck for c in cids)
    if not hits and len(other) == 1 and (mine or far) and str(answers.get("city") or "").strip():
        return _fill(q, other[0], "profile: city (Other)", option=other[0])
    return None


def _city_and_region(q: Question, label: str, answers: Dict[str, Any]) -> Optional[Fill]:
    """'City and state' -> "Seattle, WA" (the state code when the label's example uses one)."""
    city, region = str(answers.get("city") or "").strip(), str(answers.get("region") or "").strip()
    if q.kind != "text" or not city or not region or re.search(r"\b(zip|postal|address|country)\b", label) or _ORIGIN_RE.search(label):
        return None
    rid = places.region_id(region, places.country_key(str(answers.get("country") or "")))
    if rid:
        r = places.REGIONS[rid]
        region = r.code if r.country in ("us", "canada", "australia") and re.search(r",\s*[A-Z]{2}\b", q.label) else r.name
    return _fill(q, f"{city}, {region}", "profile: city and region")


# ------------------------------------------------------------------------------------------------------ employers, languages
def _co(name: Any) -> str:
    s = re.sub(r"^the\s+", "", places.fold(str(name or "").replace("&", " and ")))
    while _CO_SUFFIX_RE.search(s):
        s = _CO_SUFFIX_RE.sub("", s)
    return s.strip()


def _companies_named(label: str) -> List[str]:
    out: List[str] = []
    for rx in _CO_RXS:
        for m in rx.finditer(label):
            name = _co(re.sub(r"(?:\s+(?:&|of|and))+$", "", m.group(1)).replace("’s", "").replace("'s", ""))
            if name and name not in ("us", "our", "this", "any", "a", "an") and name not in out:
                out.append(name)
    return out


def _resume_employers(answers: Dict[str, Any]) -> Tuple[List[Tuple[str, bool]], bool]:
    """([(employer, current)] from the resume, whether every role there has a clearly read employer); ([], False) unless the
    person turned on answers["resume_auto"]: the resume answers nothing by itself."""
    if answers.get("resume_auto") is not True:
        return [], False
    from . import resume_infer   # here, not at the top: resume_infer imports this module
    facts = resume_infer.facts_for_answers(answers)
    roles = list(getattr(facts, "roles", None) or [])
    good = [(_co(r.company), r.end is None) for r in roles if r.company and r.confidence >= 0.8]
    return good, bool(roles) and len(good) == len(roles)


def _employment_value(q: Question, label: str, answers: Dict[str, Any], company: str) -> Optional[bool]:
    """Has the user worked for the company the question names (or the hiring company for "worked here / for us")? Yes only for a
    company in the employers the user listed (or, with resume_auto on, the resume's); No only when the user's own list is not
    empty and the company is not in it, never from the resume.
    The yes/no profile answer for "worked here before" still answers a question that names no company, and must agree."""
    said = answers.get("worked_here_before")
    wb = None if said in (None, "") else _bool_of(said)
    names = [n.replace(" ", "") for n in _companies_named(q.label)]
    hiring = _co(company).replace(" ", "")
    if not names and hiring and _HIRING_CO_RE.search(label):
        names = [hiring]
    if not names:
        return wb
    if len(names) != 1:
        return None
    target = names[0]
    now = re.search(r"\b(current|currently|presently)\b", label) and not re.search(
        r"\b(previous|previously|former|formerly|ever|past|before)\b", label)
    resume = _resume_employers(answers)[0]
    resume = [(c.replace(" ", ""), cur) for c, cur in resume]
    listed = [_co(x).replace(" ", "") for x in re.split(r"[,;\n]", str(answers.get("former_employers") or "")) if _co(x)]
    current = [_co(answers.get("current_company")).replace(" ", "")] if _co(answers.get("current_company")) else []
    if now:
        pool = current + [c for c, cur in resume if cur]
        known = bool(current)
    else:
        pool = listed + current + [c for c, _cur in resume]
        known = bool(listed)
    if target in pool:
        v: Optional[bool] = True
    elif any(target.startswith(p) or p.startswith(target) for p in pool):
        return None              # "Acme" listed, "Acme Labs" asked: maybe the same company, maybe not
    else:
        v = False if known else None
    if not hiring or target == hiring:
        return _agree(v, wb) if v is not None and wb is not None else v if v is not None else wb
    return v


def _languages_answer(q: Question, label: str, answers: Dict[str, Any]) -> Optional[Fill]:
    """Languages the user listed (business fluent or better): which of the offered languages, or "do you speak X"."""
    if re.search(r"programming|coding|scripting|query|markup|framework|tech stack", label):
        return None
    mine = [x.strip() for x in re.split(r"[,;\n]", str(answers.get("languages") or "")) if x.strip()]
    words = {w for x in mine for w in places.fold(x).split()}
    if not mine:
        return None
    how = "profile: languages"
    if q.kind == "multiselect":
        chosen: List[str] = []
        for lang in mine:
            o = pick_option(lang, q.options) if places.fold(lang) != "chinese" else None
            if o is not None and o not in chosen:
                chosen.append(o)
        return _fill(q, chosen, how, option=chosen[0], options=chosen) if chosen else None
    named = [lang for lang in _LANGS if re.search(r"\b" + lang + r"\b", label)]
    yes_no = q.kind in ("bool", "checkbox") or (q.kind == "select" and any(re.match(r"\s*(yes|no)\b", o, re.I) for o in q.options)) \
        or (q.kind == "text" and _QUESTION_FORM_RE.match(label) is not None)
    if yes_no:
        if len(named) != 1 or re.search(r"native|mother tongue|first language|basic|conversational|beginner|intermediate|"
                                         r"\blevel of\b|(what|which) level|\brate\b", label) or (q.kind == "text" and _DETAIL_RE.search(label)):
            return None
        lang = named[0]
        if lang in words:
            return _choose(q, True, how)
        if lang == "chinese" and words & {"mandarin", "cantonese"} or lang in ("mandarin", "cantonese") and "chinese" in words:
            return None
        if re.search(r"business|professional|fluent|fluently|fluency|proficien\w*|working", label):
            return _choose(q, False, how)
        return None
    if q.kind == "text" and re.search(r"\blanguages\b", label) and not _DETAIL_RE.search(label):
        return _fill(q, ", ".join(mine), how)
    return None


# ---------------------------------------------------------------------------------------------- pay, sources, dates, months
PAY_BELOW_MINIMUM = "your pay answer is below your minimum pay"
POSTING_BELOW_MINIMUM = "posting maximum is below your minimum pay"
PAY_CURRENCY = "pay currency not in your answers"
PAY_NOT_A_NUMBER = "your pay answer is not a plain number"


def _pay_answer(q: Question, label: str, key: str, answers: Dict[str, Any], posting_pay: str = "") -> Optional[Fill]:
    return _pay_outcome(q, label, key, answers, posting_pay)[0]


def _pay_outcome(q: Question, label: str, key: str, answers: Dict[str, Any], posting_pay: str = "") -> Tuple[Optional[Fill], str]:
    """(Fill, "") or (None, why not). Pay only in a currency the user gave: the profile amount for the profile country's currency,
    the "other currencies" lines for the rest. A bare "$" (which dollar?) or two currencies leave it for the human.
    Expected pay is the user's own number, or the one band of an option list that holds it, never under their minimum pay:
    a number below the minimum, or a posting whose range tops out under it, leaves the question to the human. The fixed or base
    part of the current pay comes only from `current_fixed_ctc`; any other part (variable, bonus, equity) goes to the human. A
    text box asking for lakhs or thousands gets the amount in that scale (pay.in_label_scale); a monthly or hourly one does not."""
    if _NOT_THE_PACKAGE_RE.search(label):
        return None, ""          # take-home or in-hand pay is not the yearly package
    parts = {p.lower() for p in _PAY_PART_RE.findall(label)}
    if key == "min_pay" and parts:
        return None, ""          # your minimum is the whole yearly pay, not one part of it
    if key == "current_ctc" and parts:
        if not parts <= {"fixed", "base"}:
            return None, ""      # a part of the pay (variable, bonus, equity) is not the whole package
        key = "current_fixed_ctc"
    codes, bare = places.currencies_in(q.label + " \n " + " \n ".join(q.options))
    if bare and len(codes) == 1 and next(iter(codes)) in places.DOLLAR_CURRENCIES:
        bare = False             # "Expected salary (USD)" over "$80,000 - $100,000"
    raw: Any = answers.get(key)
    how = f"profile: {key}"
    home = places.HOME_CURRENCY.get(places.country_key(str(answers.get("country") or "")) or "")
    cur = home
    if codes or bare:
        if bare or len(codes) != 1:
            return None, PAY_CURRENCY
        cur = next(iter(codes))
        if cur != home and key != "min_pay":
            if key != "expected_ctc":
                return None, PAY_CURRENCY
            raw = places.pay_lines(answers.get("expected_pay_other"))[0].get(cur)
            if raw is None:
                return None, PAY_CURRENCY
    elif _FOREIGN_PAY_RE.search(q.label):
        return None, PAY_CURRENCY
    if key == "min_pay":         # one "CODE amount" line per currency: the line in the question's (or your country's) currency
        lines = places.pay_lines(answers.get("min_pay"))[0]
        raw = lines.get(cur) if cur else None
        if raw is None:
            return None, PAY_CURRENCY if lines else ""
    if raw is None or raw == "":
        return None, ""
    choice = q.kind in ("select", "multiselect")
    written = raw
    if not choice and pay.label_scale(q.label) != 1.0:
        written = pay.in_label_scale(q.label, pay.parse_number(raw, cur), cur)
    if not choice and (pay.units_in(q.label) - {pay.UNIT_ANNUAL} or written is None):
        return None, pay.UNIT_REASON      # a yearly amount does not answer an hourly or monthly box
    if key != "expected_ctc":
        return _pay_choice(q, written, pay.parse_number(raw, cur), how, how, key)
    minimums = places.pay_lines(answers.get("min_pay"))[0]
    floor = float(minimums[cur]) if cur in minimums else None
    if minimums and pay.posting_below_minimum(posting_pay, minimums):
        return None, POSTING_BELOW_MINIMUM
    if minimums and cur is None:
        return None, PAY_CURRENCY
    number = pay.parse_number(raw, cur)
    if floor is not None:
        if number is None:
            return None, PAY_NOT_A_NUMBER
        if number < floor:
            return None, PAY_BELOW_MINIMUM
    mine = f"{pay.fmt(number)} {cur or ''}".strip() if number is not None else str(raw)
    how = f"profile: your pay {mine}" + (f", minimum {pay.fmt(floor)} {cur}" if floor is not None else "")
    return _pay_choice(q, written, number, how, f"profile: your pay {mine}", key)


def _pay_choice(q: Question, written: Any, number: Optional[float], how: str, band_how: str,
                key: str) -> Tuple[Optional[Fill], str]:
    """A pay answer for this control: the one band holding the yearly number (pay.pick_band) for a list of bands, chosen once
    even in a multi-select; otherwise the answer as written. A multi-select that is not a list of bands gets nothing."""
    if q.kind in ("select", "multiselect") and number is not None:
        handled, option, why = pay.pick_band(q.label, q.options, number)
        if handled:
            if option is None:
                return None, why
            multi = q.kind == "multiselect"
            return _fill(q, [option] if multi else option, f"{band_how} in band {option[:40]}", option=option,
                         options=[option] if multi else None), ""
    if q.kind == "multiselect":
        return None, pay.OPTIONS_REASON
    return _choose(q, written, how, key=key), ""


def _own_site(option: str, company: str) -> bool:
    """A careers-site option that names nobody but the hiring company ("Acme Careers Page", "Career Site"), not another body's."""
    if not _SITE_OPTION_RE.search(option) or _NOT_SITE_RE.search(option):
        return False
    words = places.fold(option.replace("\u2019s", "").replace("'s", "")).split()
    squashed = _co(company).replace(" ", "")
    runs = [(i, j) for i in range(len(words)) for j in range(i + 1, len(words) + 1) if squashed and "".join(words[i:j]) == squashed]
    gone = {k for i, j in runs for k in range(i, j)}
    return all(w in _SITE_WORDS for k, w in enumerate(words) if k not in gone)


def _source_answer(q: Question, raw: str, company: str = "") -> Optional[Fill]:
    """How the user heard: their saved source, the company's own careers site for "company website", else "Other" when no option
    is about that source at all."""
    multi = q.kind == "multiselect"
    f = _choose(q, raw, "profile: how you heard", key="how_heard")
    if f:
        return f
    related: List[str] = []
    if _SITE_VALUE_RE.search(raw):
        related = [o for o in q.options if _SITE_OPTION_RE.search(o) and not _NOT_SITE_RE.search(o)]
        own = [o for o in related if _own_site(o, company)]
        if company:
            related = own
        if len(own) == 1 and len(related) == 1:
            o = own[0]
            return _fill(q, [o] if multi else o, "profile: how you heard (company site)", option=o, options=[o] if multi else None)
    words = {w for w in places.fold(raw).split() if len(w) >= 3 and w not in _SOURCE_STOP}
    if related or any(words & set(places.fold(o).split()) for o in q.options):
        return None              # an option names this source, just not clearly enough
    other = [o for o in q.options if _OTHER_RE.search(o)]
    if len(other) != 1:
        return None
    return _fill(q, [other[0]] if multi else other[0], "profile: how you heard (Other)", option=other[0],
                 options=[other[0]] if multi else None)


def _date_text(q: Question, y: int, m: int, d: Optional[int]) -> Optional[str]:
    """A date in the label's own format ("MM/YYYY", "DD-MM-YYYY"); ISO without one; None for a format this cannot write."""
    fmt = re.search(r"\b(mm|dd|yyyy|yy)\b(\s*[/.-]\s*\b(mm|dd|yyyy|yy)\b){1,2}", q.label, re.I)
    if not fmt:
        if _FORMAT_RE.search(q.label):
            return None
        return f"{y:04d}-{m:02d}-{d:02d}" if d else f"{y:04d}-{m:02d}"
    sep = re.search(r"[/.-]", fmt.group(0)).group(0)
    parts = []
    for tok in re.findall(r"mm|dd|yyyy|yy", fmt.group(0), re.I):
        tok = tok.lower()
        if tok == "dd" and d is None:
            return None
        parts.append({"mm": f"{m:02d}", "dd": f"{d or 0:02d}", "yyyy": f"{y:04d}", "yy": f"{y % 100:02d}"}[tok])
    return sep.join(parts)


def _month_of(raw: Any) -> Optional[int]:
    s = str(raw or "").strip().lower()
    if s.isdigit() and 1 <= int(s) <= 12:
        return int(s)
    return next((i + 1 for i, name in enumerate(_MONTHS) if len(s) >= 3 and name.startswith(s)), None)


def _graduation_date(q: Question, answers: Dict[str, Any]) -> Optional[Fill]:
    y, m = _to_float(answers.get("graduation_year")), _month_of(answers.get("graduation_month"))
    if q.kind != "text" or y is None or m is None:
        return None
    text = _date_text(q, int(y), m, None)
    return _fill(q, text, "profile: graduation month and year") if text else None


def _month_answer(q: Question, raw: Any) -> Optional[Fill]:
    m = _month_of(raw)
    if m is None:
        return None
    name = _MONTHS[m - 1].capitalize()
    if q.kind == "select":
        o = pick_option(name, q.options) or pick_option(str(m), q.options) or pick_option(f"{m:02d}", q.options)
        return _fill(q, o, "profile: graduation month", option=o) if o else None
    return _fill(q, name, "profile: graduation month") if q.kind == "text" else None


def _start_date(q: Question, raw: Any) -> Optional[Fill]:
    """The earliest start date the user gave, in the label's format; never a date already past."""
    try:
        d = datetime.date.fromisoformat(str(raw).strip())
    except ValueError:
        return None
    if q.kind != "text" or d < datetime.date.today():
        return None
    text = _date_text(q, d.year, d.month, d.day)
    return _fill(q, text, "profile: earliest start date") if text else None


# HTML Standard autofill field names (form-control-infrastructure.html#autofill) whose meaning is a profile key.
_AUTOFILL_KEYS = {"name": "full_name", "given-name": "first_name", "family-name": "last_name", "email": "email", "tel": "phone",
                  "tel-national": "phone", "organization": "current_company", "organization-title": "current_title",
                  "address-level2": "city", "address-level1": "region", "postal-code": "postal_code", "country": "country",
                  "country-name": "country", "url": "website"}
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
    company = str((job.get("company") if isinstance(job, dict) else getattr(job, "company", "")) or "")
    posting_pay = str((job.get("salary") if isinstance(job, dict) else getattr(job, "salary", "")) or "")
    job_country = places.country_of(str((job.get("location") if isinstance(job, dict) else getattr(job, "location", "")) or "")) or ""
    facts: List[Any] = []
    for q in qs:
        if re.fullmatch(r"\s*(latitude|longitude)\s*", q.label, re.I):
            continue   # hidden fields the Location picker fills in by itself
        f = resolve_scored(q, answers, company, posting_pay, job_country)
        if f is None and q.required and not _profile_has(q, answers):
            from . import resume_infer   # here, not at the top: resume_infer imports this module
            if not facts:
                facts.append(resume_infer.facts_for_answers(answers))
            f = resume_infer.resolve_from_resume(q, facts[0]) if answers.get("resume_auto") is True else None
            if f is not None:
                f.confidence = round(f.confidence * resume_infer.FILL_CONFIDENCE, 4)
        b = _opt.band(f.confidence) if f is not None and not f.skip else "high"
        if b != "high" and (b == "blank" or not q.required):
            f = None             # an optional field is left blank rather than guessed; a weak match is no answer
            if q.required:
                plan.missing.append(q)
                plan.why[q.label] = CLEAR_MATCH_CATEGORY
            continue
        if b == "review":
            plan.fills.append(f)
            plan.review.append(f)
            plan.missing.append(q)
            plan.why[q.label] = f"{REVIEW_CATEGORY} ({str(f.option or f.value)[:60]})"
            continue
        if f is not None and f.skip:
            plan.skipped.append(q)
        elif f is None:
            if q.required:
                plan.missing.append(q)
                plan.why[q.label] = missing_reason(q, answers, facts=facts[0] if facts else None, posting_pay=posting_pay)
        else:
            plan.fills.append(f)
    return plan


def _profile_has(q: Question, answers: Dict[str, Any]) -> bool:
    # The user's own degree / school / year never loses to a resume inference, even when it fits none of the options.
    key = next((k for rx, k in _STD_RX if rx.search(_norm_label(q.label))), None)
    return key in ("degree", "graduation_year", "university") and answers.get(key) not in (None, "")


def missing_reason(question: Any, answers: Dict[str, Any], facts: Any = None, posting_pay: str = "") -> str:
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
    if key in ("expected_ctc", "current_ctc", "min_pay"):
        why = _pay_outcome(q, label, key, answers, posting_pay)[1]
        if why:
            return why
    if key in ("authorized_to_work", "needs_sponsorship"):
        _, _, conflict = _auth_detail(label, answers)
        if conflict:
            return "your work authorisation answers disagree"
        country = _status_country(label, answers)
        if country and country in workauth.parse_lines(answers.get("work_status"))[0]:
            return "no option matches your answer" if q.kind == "select" else "your declared work status does not answer this"
    if key:
        raw = answers.get(key.lstrip("_")) if key != "full_name" else answers.get("first_name")
        if key == "yoe":
            raw = answers.get("yoe")
        if raw in (None, ""):
            return f"profile answer missing: {key.lstrip('_')}"
        return "no option matches your answer"
    return "unknown question"


_TRUTH_RE = re.compile(r"authori[sz]ed|sponsor|\bvisa\b|work permit|right to work|eligib|work authori[sz]ation|"
                       r"(?:permitted|allowed|entitled) to work|citizen|nationality|immigration|legally|criminal|convict|"
                       r"felony|arrest|misdemeanou?r|security clearance|\bcharges? (pending|against)|\b(pending|criminal) charges?|"
                       r"\bcharged (with|for)\b", re.I)
_IDENTITY_RE = re.compile(r"date of birth|\bdob\b|birth|\bssn\b|social security|national id|passport|aadhaar|\bpan\b|tax id|password|"
                          r"bank|account number|driver.?s licen[sc]e number|"
                          r"\b(licen[cs]es?|passports?|permits?|ssn|national id|aadhaa?r|pan|tax id|dl)\b.*(#|\b(id|nr|num|number)\b|"
                          r"(?<!yes)(?<!yes )(?<!yes/)(?<!yes or )\bno\b)|(#|\b(id|no|number)\b).*\b(licen[cs]es?|passports?|permits?)\b",
                          re.I)
_PAY_RE = re.compile(r"salary|compensation|\bcomp\b|\bctc\b|\bpay\b|hourly|\brate\b|\bbonus\b|equity", re.I)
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
    if follow_up(q.label):
        return "follow-up to another question"
    if (_ESSAY_RE.search(label) or _SELF_RATING_RE.search(label)) and _reuse_class(q, label, company) != "plain":
        return "essay or self-rating"
    name = re.sub(r"[^a-z0-9 ]+", " ", str(company).lower()).strip()
    if len(name) >= 3 and re.search(r"\b" + re.escape(name) + r"\b", re.sub(r"[^a-z0-9 ]+", " ", label)):
        return "names the employer"
    if _LEGAL_RE.search(label):
        return "legal question, attestation or signature"
    if _reuse_class(q, label, company) != "plain":
        return "answered only with its exact wording"
    return ""
