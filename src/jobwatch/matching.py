"""Fit scoring: show the whole software-engineering market, ranked by how well each job fits the profile.

Tiers: strong > stretch > other > excluded ("excluded" = not an engineering role at all).

How a tier is decided (see `score`):
  * hard mismatch (wrong role family, location outside the profile, far too senior/junior, management, intern when not allowed,
    an excluded word)                                                         -> other
  * soft mismatches are counted per DIMENSION (role, seniority, location). Seniority covers the title level, the years the
    description asks for, and "level not stated"; they point at the same underlying question so they count once.
        0 soft dimensions -> strong, exactly 1 -> stretch, 2 or more -> other.
Score is 0-100 and strictly banded by tier (strong 70-100, stretch 40-69, other 10-39, excluded 0); inside a band it grows with
closeness (family, level, years, recency). Industry domains (domains.py) only matter when profile.domain_mode is prefer/focus
and profile.domains is non-empty: prefer boosts closeness for matching jobs (never demotes); focus also turns a strong job whose
domain signal lies outside the profile's domains into stretch. With profile.stack_words the place inside the band is the share of
those words found in the job text instead, so a list sorted by score and then posting time reads: tier, stack hits, newest.
auto_ok is the Auto gate (strong, stretch when the owner opts in; a description, a stated location, posted at most
AUTO_MAX_AGE_DAYS ago, one stack word found); explain lists the checkable facts behind a match. Standard library only.
"""
from __future__ import annotations

import functools
import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from . import domains as _domains
from . import posting_time
from .models import FAMILIES, Fit, Job, Profile

__all__ = ["score", "job_domain_strengths", "parse_required_yoe", "title_level", "title_families", "is_engineering_title",
           "title_signal", "classify_by_description", "DescriptionVerdict", "WEAK_TECH_HINT_RX", "parse_posted",
           "location_variants", "TIER_RANK", "hard_reason_gate", "has_hard_mismatch", "HARD_FIRST_REASON_LIKES", "stack_hits",
           "explain", "auto_ok", "STACK_WORDS_LIMITS", "AUTO_MAX_AGE_DAYS"]

TIER_RANK = {"excluded": 0, "other": 1, "stretch": 2, "strong": 3}

# ------------------------------------------------------------------------------------------------------ title analysis
_I = re.I
# Role families. A title can hit several (e.g. "ML Platform Engineer" -> ml + backend).
_FAMILY_RX: Dict[str, "re.Pattern[str]"] = {k: re.compile(v, _I) for k, v in {
    "backend": r"back[- ]?end|server[- ]?side|distributed systems?|platform engineer|infrastructure|cloud (?:engineer|developer)|"
               r"\bapis?\b|microservices?|\bjava\b|\bpython\b|\bgolang\b|\bgo (?:engineer|developer|programmer)|\bnode(?:\.?js)?\b|"
               r"(?<!\w)\.net\b|\bc#|\bc\+\+|\bruby\b|\brails\b|\bphp\b|\bscala\b|\brust\b|\bspring\b",
    "fullstack": r"full[- ]?stack|\bjavascript\b|\btypescript\b",
    "frontend": r"front[- ]?end|\bui (?:engineer|developer|software)|\bui/ux (?:engineer|developer)|\bux engineer|"
                r"\bweb (?:engineer|developer)|\breact\b(?! native)|\bangular\b|\bvue\b",
    "fde": r"forward[- ]deployed|\bfde\b|deployment engineer|solutions? engineer|customer engineer|implementation engineer",
    "ml": r"machine learning|\bml\b|\bai\b|\bllm\b|applied scientist|research (?:engineer|scientist)|gen ?ai|generative|data scientist|"
          r"deep learning|\bnlp\b|computer vision|\bmlops\b|\bagentic\b|prompt engineer",
    "data": r"data engineer|analytics engineer|\betl\b|data (?:platform|infrastructure|pipeline)|big data|database|\bdba\b|\bspark\b|"
            r"hadoop|\bbi (?:engineer|developer)",
    "devops": r"devops|devsecops|\bsre\b|site reliability|reliability engineer|release engineer|build engineer|"
              r"infrastructure engineer|observability",
    "mobile": r"android|\bios\b|mobile|flutter|react native|swift(?:ui)?\b",
    "security": r"security engineer|\bappsec\b|application security|product security|security (?:software )?developer|"
                r"cryptograph|penetration|pentest|red team",
    "qa": r"\bsdet\b|\bqa\b|\bqe\b|quality (?:assurance )?engineer|test engineer|test automation|automation engineer|"
          r"engineer in test|engineer - test|software engineer in test",
    "embedded": r"embedded|firmware|\bfpga\b|device driver|\bbsp\b|\bkernel\b|robotics",
}.items()}
# Software-flavoured words: when present, context words like "sales" or "support" do not make the role non-engineering.
_SOFT_CORE_RX = re.compile(r"software|\bsde\b|\bsdet\b|\bswe\b|\bmts\b|developer|programmer|\bdev\b", _I)
_GENERIC_RX = re.compile(r"\bengineers?\b|\bengineering\b", _I)
# Role nouns that mean "not a software job" no matter what else the title says.
_ALWAYS_EXCLUDE_RX = re.compile(
    r"sales engineer|pre-?sales|sales development|account (?:executive|manager)|recruit(?:er|ing|ment)|talent acquisition|"
    r"technical writer|\bwriter\b|designer|product manager|program manager|project manager|customer success|business analyst|"
    r"data analyst|developer (?:advocate|relations|evangelist)|\bdevrel\b|solutions? architect|accountant|\bcounsel\b|paralegal|"
    r"copywriter|scrum master|business development|payroll|\bhr\b|human resources|people partner|office manager|"
    r"executive assistant|help ?desk|\btrainer\b", _I)
# Context words: exclude only when there is no software word and no family hit ("Support Engineer", "Finance Analyst").
_CONTEXT_EXCLUDE_RX = re.compile(r"\b(?:sales|marketing|finance|financial|legal|people|partners?|support|compliance|analyst|"
                                 r"consultant|administrator|specialist|coordinator|talent)\b", _I)
# Engineering, but not software (unless the title also says software/developer).
_NON_SOFTWARE_RX = re.compile(r"mechanical|civil|chemical|electrical|electronics?|manufacturing|industrial|structural|facilit|"
                              r"field service|hvac|biomedical|process engineer|\brtl\b|\basic\b|silicon|hardware|"
                              r"design verification|quality (?:control|inspector)", _I)

_MGMT_RX = re.compile(r"\b(?:manager|director|vp|vice president|head of|chief|president|cto|cio)\b", _I)
_INTERN_RX = re.compile(r"\b(?:intern|interns|internship|apprentice|co-?op|working student|werkstudent)\b", _I)
_STAFF_RX = re.compile(r"\b(?:staff|principal|distinguished|fellow|architect|lead)\b(?!\s*gen)", _I)
_SENIOR_RX = re.compile(r"\b(?:senior|sr|snr)\b", _I)
_ENTRY_RX = re.compile(r"\b(?:junior|jr|associate|graduate|new grad|new graduate|entry[- ]level|entry|early career|early talent|"
                       r"fresher|college hire|campus|university grad|trainee)\b", _I)
_NEW_GRAD_RX = re.compile(r"\b(?:new grad(?:uate)?s?|graduates?|freshers?|campus)\b", _I)
NEW_GRAD_MAX_YOE = 2.0     # a new-graduate title is too junior from this many years of experience
_LEVEL_NUM_RX = re.compile(r"\b(?:sde|sdet|swe|mts|software (?:development )?(?:engineer|developer)|engineer|developer|engineering|"
                           r"programmer)\s*[-–:]?\s*(iv|v|iii|ii|i|[1-6])\b", _I)
_LEVEL_NUM = {"i": "entry", "1": "entry", "ii": "mid", "2": "mid", "iii": "senior", "3": "senior"}


def _prep(title: str) -> str:
    return re.sub(r"member of technical staff|technical staff member", "mts", title or "", flags=_I)


def title_level(title: str) -> Optional[str]:
    """One of models.LEVELS, or None when the title states no level. 'Member of Technical Staff' is NOT staff."""
    t = _prep(title)
    if _MGMT_RX.search(t):
        return "management"
    if _INTERN_RX.search(t):
        return "intern"
    if _STAFF_RX.search(t):
        return "staff"
    lvl = None
    m = _LEVEL_NUM_RX.search(t)
    if m:
        lvl = _LEVEL_NUM.get(m.group(1).lower(), "staff")  # IV, V, 4+ -> staff
    if _SENIOR_RX.search(t) and lvl in (None, "entry", "mid"):
        lvl = "senior"
    if lvl is None and _ENTRY_RX.search(t):
        lvl = "entry"
    return lvl


def title_families(title: str) -> List[str]:
    """Role families found in the title (models.FAMILIES order). ['generic'] = a plain engineer/developer title; [] = not an
    engineering role."""
    t = _prep(title)
    if not t.strip():
        return []
    soft = bool(_SOFT_CORE_RX.search(t))
    hits = [f for f in FAMILIES if f in _FAMILY_RX and _FAMILY_RX[f].search(t)]
    if _ALWAYS_EXCLUDE_RX.search(t):
        return []
    if not soft and _NON_SOFTWARE_RX.search(t):
        return []
    if not soft and not hits and _CONTEXT_EXCLUDE_RX.search(t):
        return []
    if hits:
        return hits
    if soft or _GENERIC_RX.search(t):
        return ["generic"]
    return []


def is_engineering_title(title: str) -> bool:
    return bool(title_families(title))


WEAK_TECH_HINT_RX = re.compile(
    r"\b(?:tech|techie|technical|technolog\w*|systems?|code|coder|coders|coding|hackers?|wranglers?|ninjas?|wizards?|data|"
    r"digital|cyber\w*|cloud|automation|network(?:s|ing)?|integrations?|platforms?|architect\w*|builders?|scientists?|"
    r"programmers?|analyst programmer|solutions?|devtools|dev tools|mts|member of technical staff|technical staff|"
    r"developers?|computing|compute)\b", _I)
# without an engineer word these stay excluded even with a weak hint ("Digital Marketing Lead")
_BUSINESS_RX = re.compile(r"\b(?:sales|marketing|finance|financial|legal|people|partners?|compliance|talent|accounting|accounts|"
                          r"procurement|purchasing|merchandis\w*|retail|nurse|nursing|teacher|tutor|driver|warehouse)\b", _I)


def title_signal(title: str) -> str:
    t = _prep(title)
    if not t.strip():
        return "excluded"
    if title_families(title):
        return "family"
    soft = bool(_SOFT_CORE_RX.search(t))
    if _ALWAYS_EXCLUDE_RX.search(t) or (not soft and _NON_SOFTWARE_RX.search(t)):
        return "excluded"
    generic = bool(_GENERIC_RX.search(t))
    if _BUSINESS_RX.search(t) and not generic:
        return "excluded"
    return "unknown" if generic or WEAK_TECH_HINT_RX.search(t) else "excluded"


DESC_SCAN_CHARS = 20000
MIN_EVIDENCE = 4.0
MIN_DISTINCT_TERMS = 3
STRONG_VERDICT = 15.0
ANTI_WEIGHT = 1.5
LEN_BASE_WORDS = 250
LEN_DAMPING = 0.5
FAMILY_MIN_HITS = 2
FAMILY_KEEP_RATIO = 0.5
MAX_FAMILIES = 3

_ENG_TERMS: Tuple[Tuple[str, str, float], ...] = (
    ("writing code", r"\b(?:writ(?:e|es|ing)|ship(?:s|ping)?|own(?:s|ing)?) (?:clean |production |high[- ]quality |quality |"
                     r"maintainable |well[- ]tested )*code\b", 3.0),
    ("code review", r"\bcode reviews?\b|\breview(?:ing)? (?:each other'?s |pull requests|code)", 3.0),
    ("codebase", r"\bcode ?bases?\b", 3.0),
    ("pull requests", r"\bpull requests?\b|\bmerge requests?\b", 3.0),
    ("design and build", r"\b(?:design(?:ing)?|architect(?:ing)?),? (?:and|&) (?:implement|build|develop|ship)\w*", 2.0),
    ("build services", r"\b(?:build|develop|implement|maintain)\w* (?:\w+ ){0,3}(?:services|backends?|apis|systems|libraries|sdks)\b",
     2.0),
    ("APIs", r"\b(?:rest(?:ful)?|graphql|grpc|public|internal|web) apis?\b", 2.0),
    ("microservices", r"\bmicro-?services?\b", 2.5),
    ("CI/CD", r"\bci ?/ ?cd\b|\bcontinuous (?:integration|delivery|deployment)\b", 2.0),
    ("automated tests", r"\b(?:unit|integration|end[- ]to[- ]end|automated) tests?\b|\btest[- ]driven\b|\btdd\b", 2.5),
    ("git", r"\bgit\b|\bgithub\b|\bgitlab\b|\bversion control\b", 1.5),
    ("algorithms", r"\balgorithms?\b", 1.5),
    ("data structures", r"\bdata structures\b", 2.5),
    ("distributed systems", r"\bdistributed systems?\b", 2.5),
    ("SQL", r"\bsql\b|\bpostgres(?:ql)?\b|\bmysql\b", 1.0),
    ("NoSQL", r"\bnosql\b|\bmongodb\b|\bredis\b|\bcassandra\b|\bdynamodb\b", 1.5),
    ("cloud", r"\baws\b|\bgcp\b|\bgoogle cloud\b|\bazure\b", 1.0),
    ("Kubernetes", r"\bkubernetes\b|\bk8s\b", 2.0),
    ("Docker", r"\bdocker\b|\bcontainers?\b", 1.5),
    ("Terraform", r"\bterraform\b|\binfrastructure as code\b", 2.0),
    ("Python", r"\bpython\b", 1.5),
    ("Java", r"\bjava\b(?!script)", 1.5),
    ("Go", r"\bgolang\b|\bgo (?:and|or|,)|\bin go\b", 2.0),
    ("TypeScript", r"\btypescript\b", 2.0),
    ("JavaScript", r"\bjavascript\b|\bnode\.?js\b", 1.5),
    ("C/C++", r"\bc\+\+|\bc/c\+\+|\bembedded c\b", 2.0),
    ("C#/.NET", r"\bc#|(?<!\w)\.net\b", 1.5),
    ("Rust", r"\brust\b", 1.5),
    ("Ruby/Rails", r"\bruby on rails\b|\brails\b", 2.0),
    ("Kotlin/Swift", r"\bkotlin\b|\bswiftui\b|\bobjective-c\b|\bswift and\b", 2.0),
    ("React", r"\breact(?:\.?js)?\b(?!\s+(?:to|quickly|fast|promptly|calmly))", 1.5),
    ("web frameworks", r"\bdjango\b|\bflask\b|\bfastapi\b|\bspring boot\b|\bexpress\.?js\b|\bnext\.?js\b|\bvue\b|"
                       r"\bangular\b", 2.0),
    ("Kafka", r"\bkafka\b|\brabbitmq\b", 2.0),
    ("ML frameworks", r"\bpytorch\b|\btensorflow\b|\bscikit-learn\b|\bjax\b", 2.0),
    ("software engineering", r"\bsoftware (?:engineering|development|design)\b|\bsdlc\b", 2.0),
    ("programming", r"\bprogramming\b|\bobject[- ]oriented\b", 1.5),
    ("debugging", r"\bdebug(?:ging)?\b|\brefactor\w*\b", 2.0),
    ("system design", r"\bsystem design\b|\btechnical design\b|\bdesign docs?\b|\bscalab(?:le|ility)\b", 1.5),
    ("concurrency", r"\bconcurrency\b|\bmulti-?threading\b|\blow[- ]latency\b", 2.0),
    ("Linux", r"\blinux\b|\bbash\b|\bshell scripting\b", 1.0),
    ("production systems", r"\bproduction (?:systems?|services|code|environments?)\b|\bdeploy\w* to production\b|\bon-call\b",
     1.5),
    ("firmware", r"\bfirmware\b|\brtos\b|\bmicrocontrollers?\b|\bdevice drivers?\b", 2.0),
    ("test automation", r"\btest automation\b|\bselenium\b|\bcypress\b|\bplaywright\b|\bappium\b", 2.0),
    ("open source", r"\bopen[- ]source\b", 1.0),
)
_ANTI_TERMS: Tuple[Tuple[str, str, float], ...] = (
    ("quota", r"\bquotas?\b|\bsales targets?\b|\brevenue targets?\b|\bclos(?:e|ing) deals\b|\bcommissions?\b", 3.0),
    ("cold calling", r"\bcold[- ]call\w*|\boutbound calls\b|\bprospect(?:ing|s)\b", 3.0),
    ("lead pipeline", r"\bpipeline of (?:leads|prospects)\b|\blead generation\b|\bgenerat\w* leads\b|\bbuild (?:a |your )?pipeline\b",
     3.0),
    ("CRM", r"\bcrm\b|\bhubspot\b", 2.0),
    ("payroll", r"\bpayroll\b|\bbenefits administration\b|\bhris\b|\bemployee relations\b|\bonboarding new hires\b", 3.0),
    ("recruiting", r"\brecruit(?:ing|ment|ers?)\b|\bsourcing candidates\b|\btalent acquisition\b|\bhiring managers\b", 3.0),
    ("campaigns", r"\bcampaigns?\b|\bsocial media\b|\bseo\b|\bcontent calendar\b", 2.0),
    ("brand", r"\bbrand(?:ing| awareness| guidelines| strategy| voice| identity)\b", 2.0),
    ("copywriting", r"\bcopy ?writ\w*|\bpress releases?\b", 3.0),
    ("patient care", r"\bpatients?\b|\bpatient care\b|\bnursing\b|\bbedside\b|\bclinical care\b|\bmedication\b", 3.0),
    ("customer success", r"\bcustomer success\b|\baccount management\b|\bupsell\w*|\brenewals\b|\bchurn\b", 2.5),
    ("support tickets", r"\btickets?\b|\bticket queue\b|\bzendesk\b|\bfreshdesk\b|\bcustomer inquiries\b|\bhelp ?desk\b|"
                        r"\bresolve customer issues\b", 2.0),
    ("bookkeeping", r"\bbookkeeping\b|\baccounts (?:payable|receivable)\b|\binvoic\w*|\breconciliation\b", 2.5),
    ("warehouse", r"\bwarehouse\b|\bforklift\b|\bpick(?:ing)? and pack\w*|\blift (?:up to )?\d+ ?(?:lbs|pounds|kg)\b|"
                  r"\bshifts?\b", 2.5),
    ("teaching", r"\bclassroom\b|\blesson plans?\b|\bstudents\b|\bcurriculum\b", 2.0),
    ("retail", r"\bstore (?:manager|associates?)\b|\bpoint of sale\b|\bcash register\b|\bmerchandis\w*", 2.5),
)
_FAMILY_TERMS: Dict[str, Tuple[str, ...]] = {
    "backend": (r"\bmicro-?services?\b", r"\b(?:rest(?:ful)?|graphql|grpc) apis?\b|\bapis?\b", r"\bback[- ]?end\b",
                r"\bserver[- ]side\b", r"\bdistributed systems?\b", r"\bpostgres(?:ql)?\b|\bmysql\b", r"\bjava\b(?!script)",
                r"\bgolang\b", r"\bspring boot\b|\bdjango\b|\bflask\b|\bfastapi\b|\brails\b", r"\bkafka\b|\brabbitmq\b",
                r"\bredis\b|\bdatabases?\b"),
    "frontend": (r"\bfront[- ]?end\b", r"\breact(?:\.?js)?\b(?!\s+(?:to|quickly|fast|promptly|calmly))", r"\bvue\b|\bangular\b",
                 r"\btypescript\b", r"\bcss\b|\bhtml\b", r"\bnext\.?js\b", r"\bweb performance\b|\baccessibility\b",
                 r"\bui components?\b|\bdesign system\b"),
    "fullstack": (r"\bfull[- ]?stack\b", r"\bend[- ]to[- ]end features\b", r"\bfront[- ]?end and back[- ]?end\b"),
    "ml": (r"\bmachine learning\b", r"\bdeep learning\b", r"\bpytorch\b|\btensorflow\b|\bjax\b", r"\bllms?\b",
           r"\bnlp\b|\bcomputer vision\b", r"\bmodel (?:training|serving|evaluation)\b|\bfine-?tun\w*", r"\bmlops\b",
           r"\bneural networks?\b|\btransformers\b", r"\bscikit-learn\b"),
    "data": (r"\bdata pipelines?\b", r"\betl\b|\belt\b", r"\bairflow\b|\bdbt\b", r"\bspark\b|\bpyspark\b",
             r"\bdata warehouses?\b|\bsnowflake\b|\bbigquery\b|\bredshift\b", r"\bdata model(?:l)?ing\b", r"\bdatabricks\b",
             r"\bhadoop\b|\bkafka\b"),
    "devops": (r"\bkubernetes\b|\bk8s\b", r"\bterraform\b|\binfrastructure as code\b", r"\bci ?/ ?cd\b|\bjenkins\b",
               r"\bansible\b|\bhelm\b", r"\bobservability\b|\bprometheus\b|\bgrafana\b", r"\bsite reliability\b|\bsre\b",
               r"\bon-call\b|\bincident response\b", r"\bdocker\b"),
    "mobile": (r"\bios\b", r"\bandroid\b", r"\bswift(?:ui)?\b", r"\bkotlin\b", r"\breact native\b|\bflutter\b",
               r"\bmobile apps?\b", r"\bxcode\b|\bobjective-c\b"),
    "security": (r"\bapplication security\b|\bappsec\b", r"\bpenetration test\w*|\bpentest\w*", r"\bthreat model\w*",
                 r"\bvulnerabilit\w*", r"\bowasp\b", r"\bsiem\b", r"\bsecure (?:code|coding)\b", r"\bcryptograph\w*"),
    "qa": (r"\btest automation\b", r"\bselenium\b|\bcypress\b|\bplaywright\b|\bappium\b", r"\btest (?:plans?|cases)\b",
           r"\bregression test\w*", r"\bquality assurance\b|\bqa\b", r"\btest frameworks?\b"),
    "embedded": (r"\bfirmware\b", r"\bembedded\b", r"\brtos\b", r"\bmicrocontrollers?\b", r"\bdevice drivers?\b",
                 r"\blinux kernel\b", r"\bfpga\b", r"\bi2c\b|\buart\b|\bspi\b"),
}
_ENG_RXS = [(label, re.compile(p, _I), w) for label, p, w in _ENG_TERMS]
_ANTI_RXS = [(label, re.compile(p, _I), w) for label, p, w in _ANTI_TERMS]
_FAMILY_RXS = {f: [re.compile(p, _I) for p in ps] for f, ps in _FAMILY_TERMS.items()}

_ROLE_HEAD = (r"about (?:the|this) (?:role|job|position|team|opportunity)|the role|role overview|(?:key )?responsibilities|"
              r"what you(?:'|’)?ll do|what you will do|your (?:role|impact|responsibilities)|requirements|(?:minimum |preferred )?"
              r"qualifications|what we(?:'|’)?re looking for|who you are|(?:required )?skills|must[- ]haves?|nice to haves?|"
              r"job description|in this role|day to day")
_BOILER_HEAD = (r"about (?:us|[\w&.' -]{1,40})|who we are|our (?:story|mission|values|culture)|(?:our |the )?benefits|perks"
                r"(?: (?:and|&) benefits)?|what we offer|why join us|why work (?:with|for) us|compensation(?: (?:and|&) benefits)?|"
                r"equal (?:employment )?opportunit\w*|eeo\b|diversity(?:,? equity)?(?: (?:and|&) inclusion)?|privacy (?:notice|policy)|"
                r"life at [\w&.' -]{1,30}")
_HEAD_SPLIT_RX = re.compile(r"(?<=[.!?])\s+(?=(?:" + _ROLE_HEAD + "|" + _BOILER_HEAD + r")\s*:)", _I)
_ROLE_LINE_RX = re.compile(r"^\W*(?:" + _ROLE_HEAD + r")\b\W*(?::|$)", _I)
_BOILER_LINE_RX = re.compile(r"^\W*(?:" + _BOILER_HEAD + r")\W*(?::|$)", _I)
_EEO_RX = re.compile(r"equal opportunity employer|regardless of (?:race|gender|age)|without regard to (?:race|gender)|"
                     r"reasonable accommodations?", _I)


class DescriptionVerdict(NamedTuple):
    families: List[str]
    strength: float
    evidence: str


def _as_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v[:DESC_SCAN_CHARS * 4]).decode("utf-8", "ignore")
    return str(v)[:DESC_SCAN_CHARS]


def _role_text(text: str) -> str:
    text = _HEAD_SPLIT_RX.sub("\n", text)
    keep, skip = [], False
    for line in text.splitlines():
        head = line.strip()
        if _ROLE_LINE_RX.match(head):
            skip = False
        elif _BOILER_LINE_RX.match(head):
            skip = True
        if not skip and not _EEO_RX.search(line):
            keep.append(line)
    return "\n".join(keep)


def classify_by_description(title: Any, description: Any) -> Optional[DescriptionVerdict]:
    try:
        text = _role_text(_as_text(description))
    except Exception:
        return None
    if not text.strip():
        return None
    hits = [(label, w) for label, rx, w in _ENG_RXS if rx.search(text)]
    if len(hits) < MIN_DISTINCT_TERMS:
        return None
    anti = sum(w for _, rx, w in _ANTI_RXS if rx.search(text))
    words = max(len(text.split()), LEN_BASE_WORDS)
    strength = (sum(w for _, w in hits) - ANTI_WEIGHT * anti) / (1.0 + LEN_DAMPING * math.log2(words / LEN_BASE_WORDS))
    if strength < MIN_EVIDENCE:
        return None
    scan = _as_text(title) + "\n" + text
    counts = {f: sum(1 for rx in rxs if rx.search(scan)) for f, rxs in _FAMILY_RXS.items()}
    top = max(counts.values()) if counts else 0
    fams = [f for f in FAMILIES if counts.get(f, 0) >= max(FAMILY_MIN_HITS, top * FAMILY_KEEP_RATIO)]
    fams = sorted(fams, key=lambda f: -counts[f])[:MAX_FAMILIES]
    fams = [f for f in FAMILIES if f in fams] or ["generic"]
    evidence = ", ".join(label for label, _ in sorted(hits, key=lambda h: -h[1])[:3])
    return DescriptionVerdict(fams, round(strength, 2), evidence)


# --------------------------------------------------------------------------------------------------- required years parse
_NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "twelve": 12, "fifteen": 15}
_NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"
_YOE_RX = re.compile(r"(?<![\w.,$/])" + _NUM + r"(?:\s*\(\d{1,2}\))?\s*(\+|plus)?\s*(?:(?:-|–|—|to)\s*" + _NUM +
                     r")?\s*(\+|plus)?\s*(?:(?:or more|and above|and up|and over)\s+)?(?:years?|yrs?)\b", _I)
_EXPERIENCE_CTX_RX = re.compile(r"experience|experienced|\bexp\b|hands[- ]on|background|track record|worked|working", _I)
# company-history phrases: "over 10 years in business", "founded 15 years ago", "we have 20 years of experience serving ..."
_HISTORY_AFTER_RX = re.compile(r"^\W*(?:in business|of history|ago\b|in operation|of operations?|old\b|"
                               r"of (?:innovation|growth|excellence|"
                               r"success|service)|and counting|in the making|in a row|"
                               r"of experience (?:serving|delivering|helping))", _I)
_HISTORY_BEFORE_RX = re.compile(r"(?:\bwe(?:'ve| have| are| has)\b|\bcompany has\b|\bour company\b|for over|"
                                r"for more than|for the past|"
                                r"for nearly|\bfounded\b|\bestablished\b|\bincorporated\b|\bsince\b|"
                                r"\bin business\b|\bbeen around\b)"
                                r"\W[^.;]{0,50}$", _I)
# a requirement without the word experience names a role or skill: "5+ years of backend development", "3+ years of Go"
_TECH_NOUN = (r"development|engineering|programming|coding|software|code|back[- ]?end|front[- ]?end|full[- ]?stack|systems?|"
              r"services?|apis?|applications?|platforms?|infrastructure|micro-?services?|databases?|distributed|cloud|web|mobile|"
              r"devops|testing|automation|engineers?|developers?|production|python|java|golang|go|c\+\+|c#|rust|ruby|rails|php|"
              r"scala|kotlin|swift|node(?:\.?js)?|react|typescript|javascript|sql|postgres\w*|mysql|mongodb|redis|kafka|aws|gcp|"
              r"azure|kubernetes|docker|linux|spring|django|fastapi|flask|\.net|terraform|spark")
_REQ_AFTER_RX = re.compile(r"^\s*['’]?\s*(?:of|in|with|building|developing|designing|writing|working|shipping|"
                           r"programming|coding|"
                           r"using|as an?|professional|relevant|hands)\b[^.;!?\n]{0,40}?(?<![\w+#.])(?:"
                           + _TECH_NOUN + r")(?![\w+#])",
                           _I)
# a "we ..." sentence that asks for someone ("We are looking for an engineer with 2+ years") is a requirement, not history
_SEEKING_RX = re.compile(r"\b(?:looking for|seeking|hiring|opening|needs?|wants?|someone|ideal|requires?|required|must)\b", _I)
# years that are a benefit or a term, not experience: "vests over 4 years", "2 years of paid tuition", "a 2 years warranty"
_TERM_RX = re.compile(r"\b(?:vest\w*|cliff|leave|tuition|contract\w*|warrant\w*|guarantee\w*|sabbatical)\b", _I)
_NAMES_EXPERIENCE_RX = re.compile(r"^\W*(?:of\s+)?(?:\w+\s+){0,2}?(?:experience|exp)\b", _I)
_SENTENCE_END_RX = re.compile(r"[.;!?\n]")
_OPTIONAL_BEFORE_RX = re.compile(r"(?:preferred|nice to have|bonus|\bplus\b|ideally|desired|good to have)\W[^.;\n]{0,40}$", _I)
_UPTO_BEFORE_RX = re.compile(r"(?:up ?to|less than|under|fewer than|max(?:imum)?(?: of)?)\s*$", _I)


def _to_int(s: str) -> int:
    return int(s) if s.isdigit() else _NUMWORDS[s.lower()]


def parse_required_yoe(text: str) -> Optional[Tuple[int, Optional[int]]]:
    """Years of experience a posting asks for: (min, max_or_None). '2+ years of experience' -> (2, None), '2-4 years' -> (2, 4),
    'minimum of 5 years' -> (5, None). Ignores optional ('preferred') mentions, company-history phrases and terms such as vesting
    or a warranty. The first mention in a sentence that names experience wins, else the first mention."""
    if not text:
        return None
    first = None
    for m in _YOE_RX.finditer(text):
        lo = _to_int(m.group(1))
        if lo > 25:
            continue
        hi = _to_int(m.group(3)) if m.group(3) else None
        before = text[max(0, m.start() - 70): m.start()]
        after = text[m.end(): m.end() + 45]
        ctx = text[max(0, m.start() - 100): m.end() + 100]
        if not (_EXPERIENCE_CTX_RX.search(ctx) or _REQ_AFTER_RX.match(after)):
            continue
        clause_before, clause_after = _SENTENCE_END_RX.split(before)[-1], _SENTENCE_END_RX.split(after)[0]
        history = _HISTORY_BEFORE_RX.search(before) and not _SEEKING_RX.search(clause_before)
        if _HISTORY_AFTER_RX.search(after) or history or _OPTIONAL_BEFORE_RX.search(before):
            continue
        names = bool(_NAMES_EXPERIENCE_RX.match(after))
        if not names and (_TERM_RX.search(clause_before[-30:]) or _TERM_RX.search(clause_after[:30])):
            continue
        found = (0, lo) if _UPTO_BEFORE_RX.search(before) else (lo, None if hi is not None and hi < lo else hi)
        if names or _EXPERIENCE_CTX_RX.search(clause_before + clause_after):
            return found
        if first is None:
            first = found
    return first


# ------------------------------------------------------------------------------------------------------------- location
_SYNONYMS = [("bengaluru", "bangalore"), ("gurugram", "gurgaon"), ("bombay", "mumbai"), ("new delhi", "delhi"),
             ("calcutta", "kolkata"), ("madras", "chennai"), ("trivandrum", "thiruvananthapuram"), ("cochin", "kochi"),
             ("baroda", "vadodara"), ("poona", "pune"), ("mysuru", "mysore"), ("vizag", "visakhapatnam"),
             ("united states of america", "united states"), ("u.s.", "united states"), ("usa", "united states"),
             ("u.k.", "united kingdom"), ("uk", "united kingdom"), ("uae", "united arab emirates")]
_INDIA_CITIES = ["bangalore", "hyderabad", "pune", "mumbai", "delhi", "gurgaon", "noida", "greater noida", "chennai", "kolkata",
                 "ahmedabad", "kochi", "jaipur", "chandigarh", "indore", "thiruvananthapuram", "coimbatore", "vadodara", "nagpur",
                 "lucknow", "bhubaneswar", "mysore", "visakhapatnam", "mohali", "faridabad", "ghaziabad", "surat", "nashik",
                 "vijayawada", "patna", "bhopal", "karnataka", "maharashtra", "telangana", "tamil nadu", "haryana",
                 "uttar pradesh", "kerala", "gujarat", "andhra pradesh", "west bengal", "rajasthan", "madhya pradesh"]
_SYN_RX = [(re.compile(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])"), b) for a, b in _SYNONYMS]
_REMOTE_TRIGGER_RX = re.compile(r"remote|work from home|\bwfh\b|anywhere|worldwide|distributed|telecommut|home[- ]based", _I)
_REMOTE_FILLER_RX = re.compile(r"remote(?:ly)?|hybrid|anywhere|worldwide|global(?:ly)?|work from home|\bwfh\b|distributed|flexible|"
                               r"full[- ]?time|home[- ]based|telecommut\w*|\bwork\b|\bfrom\b|\bhome\b|\bpermanent\b|\bonly\b", _I)
_SEGMENT_SPLIT_RX = re.compile(r"\s*(?:;|\||\n|\s/\s|\sor\s)\s*", _I)


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _norm_loc(s: str) -> str:
    s = _fold(s)
    for rx, b in _SYN_RX:
        s = rx.sub(b, s)
    return s


def location_variants(text: str) -> List[str]:
    """Lower-case search terms equivalent to a location query (Bengaluru == Bangalore; 'India' = India + its cities)."""
    n = _norm_loc(text).strip()
    if not n:
        return []
    if n == "india":
        return ["india"] + _INDIA_CITIES + [a for a, b in _SYNONYMS if b in _INDIA_CITIES]
    out = [n]
    raw = _fold(text).strip()
    if raw != n:
        out.append(raw)
    out += [a for a, b in _SYNONYMS if b == n]
    return list(dict.fromkeys(out))


def _profile_terms(locations: List[str]) -> Tuple[List[str], bool]:
    terms: List[str] = []
    wants_remote = False
    for loc in locations or []:
        if not (loc or "").strip():
            continue
        if _fold(loc).strip() == "remote":
            wants_remote = True
            continue
        terms += location_variants(loc)
    return list(dict.fromkeys(terms)), wants_remote


def _term_rx(terms: List[str]) -> Optional["re.Pattern[str]"]:
    if not terms:
        return None
    return re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True)) + r")(?![a-z])")


def _location_status(job: Job, profile: Profile) -> Tuple[str, str]:
    """-> ('ok'|'mismatch'|'unknown', reason)."""
    terms, wants_remote = _profile_terms(profile.locations)
    allow_remote = bool(profile.allow_remote or wants_remote)
    if not terms and not wants_remote:
        return "ok", "any location"
    raw = (job.location or "").strip()
    if not raw:
        if job.remote and allow_remote:
            return "ok", "remote"
        return "unknown", "location not stated"
    rx = _term_rx(terms)
    plain_remote_seen = False
    for seg in _SEGMENT_SPLIT_RX.split(raw):
        loc = _norm_loc(seg).strip()
        if not loc:
            continue
        if rx is not None and rx.search(loc):
            return "ok", "location ok: " + seg.strip()[:40]
        if _REMOTE_TRIGGER_RX.search(loc):
            leftover = re.sub(r"[^a-z0-9]", "", _REMOTE_FILLER_RX.sub(" ", loc))
            if not leftover:
                plain_remote_seen = True
    if plain_remote_seen:
        if allow_remote:
            return "ok", "remote role"
        return "mismatch", "location: remote only (you excluded remote)"
    return "mismatch", "location: " + raw[:40]


# ------------------------------------------------------------------------------------------------------------------ score
# level -> (strong_lo, strong_hi, stretch_lo, stretch_hi) in years of experience
_LEVEL_FIT = {"entry": (0, 3.5, 0, 5), "mid": (3, 6, 1.5, 7), "senior": (5.5, 10, 3.5, 12), "staff": (10, 99, 8, 99)}
_LEVEL_CENTER = {"entry": 1.0, "mid": 4.5, "senior": 7.5, "staff": 12.0, "intern": 0.0, "management": 12.0}
_RELATED = {"fullstack": {"backend", "frontend"}, "backend": {"fullstack"}, "frontend": {"fullstack"}, "ml": {"data"},
            "data": {"ml"}}
_BANDS = {"strong": (70, 30), "stretch": (40, 29), "other": (10, 29)}  # tier -> (floor, span)


def parse_posted(text: str) -> Optional[datetime]:
    """Posted value -> timezone-aware UTC datetime, or None when unknown (see posting_time.normalize)."""
    return posting_time.normalize(text).dt


def _recency(posted: str) -> float:
    return posting_time.recency(posting_time.normalize(posted))


def _fmt(n: float) -> str:
    return f"{n:g}"


COMPANY_PRIOR_WEIGHT = 0.7     # a company's aggregated domains count at this weight for each of its jobs
DOMAIN_BOOST = 0.15            # prefer/focus: closeness gain for a job in one of the profile's domains


def job_domain_strengths(job: Job, company_domains: Optional[Dict[str, Dict[str, float]]] = None) -> Dict[str, float]:
    """max(job's own domains, COMPANY_PRIOR_WEIGHT * the company's aggregated domains)."""
    out = dict(_domains.job_domains(job))
    prior = (company_domains or {}).get(job.company or "") or {}
    for k, v in prior.items():
        try:
            pv = COMPANY_PRIOR_WEIGHT * float(v)
        except (TypeError, ValueError):
            continue
        if k in _domains.LABELS and pv > out.get(k, 0.0):
            out[k] = round(pv, 3)
    return out


# The reasons score() gives for a HARD mismatch: (gate they name, LIKE pattern, % = any text), exactly as score() words them. The
# soft lookalikes ("asks N+ yrs (stretch for X)", "internship, you have X yrs", "location not stated", "location ok: ...") are not
# in it. Hard reasons come first in Fit.reasons, so a job breaks one of the user's own filters exactly when its FIRST reason is
# one of these (has_hard_mismatch); Store._scope_where asks the same of the stored JSON text (HARD_FIRST_REASON_LIKES).
_HARD_REASONS = (("excluded", "excluded word '%"), ("role", "role family %"), ("location", "location: %"),
                 ("seniority", "management role"), ("seniority", "internship/apprenticeship"), ("seniority", "too senior: %"),
                 ("seniority", "too junior: %"), ("seniority", "asks %+ yrs, you have %"))
_HARD_RX = tuple((gate, re.compile("".join(".*" if c == "%" else re.escape(c) for c in pat), re.I | re.S))
                 for gate, pat in _HARD_REASONS)
HARD_FIRST_REASON_LIKES = tuple('["' + pat + ("" if pat.endswith("%") else '"%') for _g, pat in _HARD_REASONS)


def hard_reason_gate(reason: Any) -> str:
    """"excluded", "role", "location" or "seniority" when `reason` is the text of a hard mismatch, else ""."""
    text = str(reason or "")
    return next((gate for gate, rx in _HARD_RX if rx.fullmatch(text)), "")


def has_hard_mismatch(reasons: Any) -> bool:
    """True when the job's reasons (Fit.reasons, hard ones first) start with a hard mismatch: it breaks the user's own location,
    level, role or excluded-word filter, whatever tier it has."""
    return isinstance(reasons, (list, tuple)) and bool(reasons) and bool(hard_reason_gate(reasons[0]))


def score(job: Job, profile: Profile, company_domains: Optional[Dict[str, Dict[str, float]]] = None) -> Fit:
    """Fit of one job. `company_domains` maps company name -> {domain: strength} (see engine.company_domain_map); domains only
    change the result when profile.domain_mode is prefer/focus and profile.domains is non-empty."""
    title = job.title or ""
    signal = title_signal(title)
    if signal == "excluded":
        return Fit(tier="excluded", score=0, reasons=["not a software engineering role"])
    desc = job.description
    inferred = None
    if signal == "family":
        fams = title_families(title)
    elif desc is None:
        return Fit(tier="other", score=_BANDS["other"][0], level=title_level(title), reasons=["unusual title: description needed"],
                   needs_description=True)
    else:
        inferred = classify_by_description(title, desc)
        if inferred is None:
            return Fit(tier="excluded", score=0, reasons=["not a software engineering role"])
        fams = list(inferred.families)
    yoe = float(profile.yoe)
    level = title_level(title)
    req = parse_required_yoe(desc) if desc else None
    req_lo = req[0] if req else None
    hard: List[str] = []
    soft: Dict[str, str] = {}
    good: List[str] = []
    fam_close = 0.0

    # --- excluded words ---
    tl = title.lower()
    for w in profile.exclude_words or []:
        if w and w.lower() in tl:
            hard.append(f"excluded word '{w}'")

    # --- role family ---
    if inferred is not None:
        good.append("role inferred from the description: " + inferred.evidence)
    targets: Set[str] = set(profile.families or [])
    if not targets or "generic" in targets:
        good.append("role: engineer" if fams == ["generic"] else "role: " + "/".join(fams))
        fam_close = 1.0
    elif fams == ["generic"]:
        if targets & {"backend", "fullstack"} and _SOFT_CORE_RX.search(_prep(title)):
            good.append("role: software engineer (no specialty in title)")
            fam_close = 0.7
        elif targets & {"backend", "fullstack"}:
            soft["role"] = "title does not say what kind of engineer"
            fam_close = 0.4
        else:
            soft["role"] = "generic engineer title, your targets are specific"
            fam_close = 0.4
    else:
        inter = sorted(set(fams) & targets)
        related = sorted(f for f in fams if _RELATED.get(f, set()) & targets)
        if inter:
            good.append("role: " + "/".join(inter))
            fam_close = 1.0
        elif related:
            soft["role"] = "related role: " + "/".join(related)
            fam_close = 0.5
        else:
            hard.append("role family " + "/".join(fams) + " not in your targets (" + ", ".join(sorted(targets)) + ")")

    # --- location ---
    loc_status, loc_reason = _location_status(job, profile)
    if loc_status == "ok":
        good.append(loc_reason)
    elif loc_status == "unknown":
        soft["location"] = loc_reason
    else:
        hard.append(loc_reason)

    # --- seniority: title level ---
    if level == "management":
        hard.append("management role")
    elif level == "intern":
        if not profile.allow_intern:
            hard.append("internship/apprenticeship")
        elif yoe > 2:
            soft["seniority"] = "internship, you have " + _fmt(yoe) + " yrs"
        else:
            good.append("internship (you allow interns)")
    elif level in _LEVEL_FIT:
        s_lo, s_hi, l_lo, l_hi = _LEVEL_FIT[level]
        if level == "entry" and yoe >= NEW_GRAD_MAX_YOE and _NEW_GRAD_RX.search(title):
            hard.append(f"too junior: new graduate role for {_fmt(yoe)} yrs")
        elif s_lo <= yoe <= s_hi:
            good.append(f"level {level} fits")
        elif l_lo <= yoe <= l_hi:
            soft["seniority"] = f"level {level} is a stretch for {_fmt(yoe)} yrs"
        elif yoe < l_lo:
            hard.append(f"too senior: level {level} for {_fmt(yoe)} yrs")
        else:
            hard.append(f"too junior: level {level} for {_fmt(yoe)} yrs")

    # --- seniority: years the description asks for ---
    if req_lo is not None:
        if req_lo <= yoe + 0.5:
            good.append(f"asks {req_lo}+ yrs")
        elif req_lo <= yoe + 1.5:
            soft.setdefault("seniority", f"asks {req_lo}+ yrs (stretch for {_fmt(yoe)})")
        else:
            hard.append(f"asks {req_lo}+ yrs, you have {_fmt(yoe)}")
    elif level is None:
        soft.setdefault("seniority", "level not stated" if desc is None else "no level or years stated")

    # --- tier ---
    if hard:
        tier = "other"
    elif len(soft) >= 2:
        tier = "other"
    elif soft:
        tier = "stretch"
    else:
        tier = "strong"
    if inferred is not None and tier == "strong" and inferred.strength < STRONG_VERDICT:
        tier = "stretch"

    # --- industry domains (never demote in prefer; focus: a strong job with a domain signal outside yours -> stretch) ---
    dstr = job_domain_strengths(job, company_domains)
    mode = getattr(profile, "domain_mode", "prefer") or "prefer"
    wanted = [d for d in (getattr(profile, "domains", None) or []) if d in _domains.LABELS]
    domain_fit, best_domain = 0.0, None
    if mode != "off" and wanted:
        for d in wanted:
            if dstr.get(d, 0.0) > domain_fit:
                domain_fit, best_domain = dstr[d], d
        if mode == "focus" and tier == "strong" and dstr and domain_fit <= 0:
            tier = "stretch"
            soft["domain"] = "outside your domains"
        if best_domain:
            good.append("matches your background: " + _domains.LABELS[best_domain])

    # --- closeness (0..1) -> score inside the tier band ---
    lvl_close = 0.5 if level is None else max(0.0, 1.0 - abs(yoe - _LEVEL_CENTER.get(level, 4.5)) / 8.0)
    yrs_close = 0.5 if req_lo is None else max(0.0, 1.0 - abs(yoe - req_lo) / 6.0)
    closeness = 0.35 * fam_close + 0.25 * lvl_close + 0.20 * yrs_close + 0.20 * _recency(job.posted)
    if domain_fit > 0:
        closeness = min(1.0, closeness + DOMAIN_BOOST * domain_fit)
    words = _stack_words(profile)
    if words:
        closeness = len(stack_hits(title + "\n" + _as_text(desc), words)) / len(words)
    floor, span = _BANDS[tier]
    final = floor + int(round(max(0.0, min(1.0, closeness)) * span))

    reasons = list(dict.fromkeys(hard + list(soft.values()) + good))
    return Fit(tier=tier, score=final, level=level, families=list(fams), required_yoe=req_lo, reasons=reasons,
               needs_description=(desc is None and not hard), domains=_domains.top_domains(dstr, 2))


# ------------------------------------------------------------------------------------- stack words, the Auto gate, facts
STACK_WORDS_LIMITS = (3, 8)      # how many stack words Setup asks for (Profile.stack_words)
AUTO_MAX_AGE_DAYS = 21           # Auto takes postings at most this many days old
# capitalised skill names that are also English words: "Go to market", "Go beyond", "Spring ahead"
_NOT_A_SKILL_AFTER = r"(?!\s+(?:to|live|beyond|ahead|further|above|back|out|get)\b)"
# one-letter names ("C", "R") count only in a list or after "in"/"with"/"of": not "Series C", "C-level", "R&D"
_ONE_LETTER_BEFORE = ("^", "[,/(|;:]", r"[,/(|;:]\s", r"\band\s", r"\bor\s", r"\bin\s", r"\bwith\s", r"\bof\s")
_ONE_LETTER_AFTER = r"(?![\w+#&-])(?=\s*(?:[,/)|;]|$|\.(?:\s|$)|\s+(?:and|or|programming|language|code)\b))"


def _alias_pattern(alias: str, strict: bool) -> str:
    body = re.escape(alias).replace("\\ ", r"\s*") + (r"(?!\s*(?i:native))" if alias.lower() == "react" else "")
    if strict and len(alias) == 1:
        return body + "(?:" + "|".join("(?<=" + b + body + ")" for b in _ONE_LETTER_BEFORE) + ")" + _ONE_LETTER_AFTER
    head = r"(?<![\w+#.])"
    if strict:
        return head + body + r"(?![\w+#-]|\.\w)" + _NOT_A_SKILL_AFTER
    tail = r"(?![\w+#])" if alias[-1] in "+#" else r"(?![\w+#]|\.\w)"
    if alias != alias.lower():
        return head + body + tail + _NOT_A_SKILL_AFTER
    return head + "(?i:" + body + ")" + tail


@functools.lru_cache(maxsize=256)
def _stack_rx(word: str) -> "re.Pattern[str]":
    """One stack word (lower case) -> its pattern: every alias of the resume skill it names (apply.resume_infer.SKILLS: lower-case
    aliases anywhere, capitalised and list-only ones case-sensitively), else the word itself as a whole word, plural allowed."""
    from .apply.resume_infer import SKILLS
    for canon, (loose, strict) in SKILLS.items():
        if word.replace(" ", "") in {a.lower().replace(" ", "") for a in (canon,) + loose + strict}:
            pats = [_alias_pattern(a, False) for a in loose] + [_alias_pattern(a, True) for a in strict]
            return re.compile("|".join(pats), re.M)
    plural = "(?:s|es)?" if word[-1].isalpha() and len(word) > 2 else ""
    return re.compile(r"(?<![\w+#.])(?i:" + re.escape(word).replace("\\ ", r"\s*") + plural + r")(?![\w+#]|\.\w)", re.M)


def _clean_words(words: Any, cap: Optional[int] = None) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for w in words or []:
        w = w.strip() if isinstance(w, str) else ""
        if w and w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return out[:cap] if cap else out


def _stack_words(profile: Any) -> List[str]:
    return _clean_words(getattr(profile, "stack_words", None), STACK_WORDS_LIMITS[1])


def stack_hits(text: Any, words: Any) -> List[str]:
    """The words (as given, in their order) found in `text`, alias-aware: "Go" is found in "Golang", "Postgres" in
    "PostgreSQL"."""
    t = _as_text(text)
    if not t.strip():
        return []
    return [w for w in _clean_words(words) if _stack_rx(w.lower()).search(t)]


def _field(job: Any, name: str) -> Any:
    return job.get(name) if isinstance(job, dict) else getattr(job, name, None)


def _as_job(job: Any) -> Job:
    if isinstance(job, Job):
        return job
    g = lambda k: _field(job, k)  # noqa: E731
    return Job(source=str(g("source") or ""), company=str(g("company") or ""), token=str(g("token") or ""),
               id=str(g("job_id") or g("id") or ""), title=str(g("title") or ""), location=str(g("location") or ""),
               posted=str(g("posted_ts") or g("posted") or ""), description=g("description"), remote=bool(g("remote")))


def _job_text(job: Any) -> str:
    return str(_field(job, "title") or "") + "\n" + _as_text(_field(job, "description"))


def _age(job: Any, now: Optional[datetime]) -> Tuple[Optional[int], str]:
    """(whole days since the posting, "posted"), else for a stored row (days since jobwatch first saw it, "first seen"), else
    (None, "")."""
    pt = posting_time.normalize(_field(job, "posted_ts") or _field(job, "posted") or "", now=now)
    age = posting_time.age_days(pt, now)
    if age is not None:
        return int(math.floor(age)), "posted"
    ts = posting_time.sort_key(pt, _field(job, "first_seen") or "")
    if not ts:
        return None, ""
    return int(math.floor(max(0.0, ((now or datetime.now(timezone.utc)).timestamp() - ts) / 86400.0))), "first seen"


def _tier_reasons(job: Any, profile: Profile, fit: Optional[Fit]) -> Tuple[str, List[str]]:
    """A given fit, else a stored row's own tier and reasons, else the job scored now."""
    if fit is None and not isinstance(job, Job) and _field(job, "tier"):
        reasons = _field(job, "reasons")
        return str(_field(job, "tier")), [str(r) for r in reasons] if isinstance(reasons, (list, tuple)) else []
    f = fit if fit is not None else score(_as_job(job), profile)
    return f.tier, list(f.reasons)


def auto_ok(job: Any, profile: Profile, *, fit: Optional[Fit] = None, now: Optional[datetime] = None) -> Tuple[bool, str]:
    """May Auto apply to this job (a models.Job or a stored row)? (True, "found: Go, Postgres") or (False, the first reason it
    may not): a strong match (stretch too when profile.auto_scope is "stretch"; the default "all" counts as strong only), a
    description, a stated location, posted at most AUTO_MAX_AGE_DAYS ago, and one of profile.stack_words in the job text. The
    engine's own checks (score floor, excluded words, posting-age limit, company rules) still apply on top."""
    tier, reasons = _tier_reasons(job, profile, fit)
    first = reasons[0] if reasons else "not a software engineering role"
    if tier == "excluded" or (tier == "other" and has_hard_mismatch(reasons)):
        return False, "not a match: " + first
    if not _as_text(_field(job, "description")).strip():
        return False, "description not read yet"
    if tier != "strong" and not (tier == "stretch" and getattr(profile, "auto_scope", "") == "stretch"):
        return False, "stretch match (Auto takes strong matches only)" if tier == "stretch" else "weak match: " + first
    if not (str(_field(job, "location") or "").strip() or _field(job, "remote")):
        return False, "location not stated"
    age, word = _age(job, now)
    if age is None:
        return False, "posting date unknown"
    if age > AUTO_MAX_AGE_DAYS:
        return False, f"{word} {age} days ago (Auto takes jobs up to {AUTO_MAX_AGE_DAYS} days old)"
    words = _stack_words(profile)
    if not words:
        return False, "add your stack words in Setup"
    hits = stack_hits(_job_text(job), words)
    if not hits:
        return False, "none of your stack words in the job text"
    return True, "found: " + ", ".join(hits)


def explain(job: Any, profile: Profile, *, now: Optional[datetime] = None) -> List[str]:
    """Checkable facts about one job (a models.Job or a stored row) for the owner's profile, for example ["found: Go, Postgres",
    "asks 3-5 years, you have 4", "Bengaluru", "posted 2 days ago"]; the stack line only when the profile has stack words and
    the title level only when the title states one."""
    out: List[str] = []
    title, desc = str(_field(job, "title") or ""), _as_text(_field(job, "description"))
    words = _stack_words(profile)
    if words:
        hits = stack_hits(title + "\n" + desc, words)
        out.append("found: " + ", ".join(hits) if hits else "none of your stack words found")
    req = parse_required_yoe(desc) if desc.strip() else None
    try:
        you = _fmt(float(getattr(profile, "yoe", 0) or 0))
    except (TypeError, ValueError):
        you = "0"
    if req:
        out.append(f"asks {req[0]}-{req[1]} years, you have {you}" if req[1] is not None
                   else f"asks {req[0]}+ years, you have {you}")
    else:
        out.append("years not stated")
    level = title_level(title)
    if level:
        out.append("title level: " + level)
    loc = str(_field(job, "location") or "").strip()
    out.append(loc[:60] if loc else ("Remote" if _field(job, "remote") else "location not stated"))
    age, word = _age(job, now)
    if age is None:
        out.append("posting date unknown")
    elif age == 0:
        out.append(word + " today")
    else:
        out.append(f"{word} {age} day{'' if age == 1 else 's'} ago")
    return out
