"""Fit scoring (ranking v2): every software job that passes the profile's hard gates gets a relevance of 10-100, best first.

Hard gates (any one -> tier "excluded", score 1-9, the hard reason first in Fit.reasons): an excluded word in the title, a role
family outside the profile's targets, a location outside the profile, a management role, an internship when not allowed, a new
graduate role from NEW_GRAD_MAX_YOE years, and a level or asked years far above or below the person's years (SEN_HARD_*).
Non-engineering titles are "excluded" with score 0.

Relevance of a job that passes (WEIGHTS, each part 0..1): role (family match, related role, generic title, read from the
description for a generic title, plus a small bonus for words shared with the current title), seniority (continuous: the gap
between the person's years and the years the posting asks, else the title level, on a log scale), skills (every resume skill in
Profile.skills plus the core Profile.stack_words, which weigh more; the job's main language counts most; close siblings such as
TypeScript for JavaScript count partly; an unread description is neutral), location (first listed city, other listed city, open
anywhere in a listed city's country, listed country, remote, not stated; Indian city aliases, metro areas and IN/IND codes read
as one place), freshness (posted, else first seen) and industry domains (prefer never demotes). A dream company
adds DREAM_BOOST; the built-in company signal (companysignal.lookup) adds at most SIGNAL_LIMITS and never applies to a dream
company. Tiers come from TIER_FLOORS (strong, stretch, other). domain_mode "focus" keeps a job whose domain signal lies
outside the profile's domains below strong. explain lists the checkable facts behind a match; auto_ok is the old Auto gate,
kept until a cleanup round removes it. Standard library only.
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
           "explain", "auto_ok", "STACK_WORDS_LIMITS", "AUTO_MAX_AGE_DAYS", "SCORE_VERSION", "place_facets", "matched_skills",
           "tier_for_score", "TIER_FLOORS", "REMOTE_INDIA"]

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
    "data": r"data engineer|analytics engineer|\betl\b|data (?:platform|infrastructure|pipeline|architect)|big data|database|"
            r"\bdba\b|\bspark\b|"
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
# A title with a testing word anywhere is a test role, whatever it tests ("SDET, Kafka/Spark", "Agent Developer Test III");
# "data quality" is data work.
_TEST_WORD_RX = re.compile(r"\btest(?:s|er|ers|ing)?\b|\bqa\b|\bqe\b|\bsdet\b|\bquality\b", re.I)
_DATA_QUALITY_RX = re.compile(r"\bdata quality\b", re.I)
# a generic title whose description says the role is a test role ("We are seeking a skilled QA Automation Engineer",
# "Mobile test automation (Mandatory)")
_STATED_TEST_RX = re.compile(
    r"\b(?:seeking|looking for|hiring|hire|join (?:us|our team) as)\s+(?:an?\s+)?(?:[\w/+-]+\s+){0,3}?"
    r"(?:qa|sdet|quality assurance|"
    r"quality|test automation|automation test(?:ing)?|software test(?:ing)?|test|testing)\s+(?:automation\s+)?(?:engineers?|"
    r"analysts?|leads?|specialists?|developers?)\b|\bas an?\s+(?:[\w/+-]+\s+){0,2}?(?:qa|sdet|quality assurance|test automation)"
    r"\s+(?:automation\s+)?(?:engineer|analyst|lead)\b|\btest automation\b[^.\n]{0,30}\(\s*(?:mandatory|must)", re.I)
# Software-flavoured words: when present, context words like "sales" or "support" do not make the role non-engineering.
_SOFT_CORE_RX = re.compile(r"software|\bsde\b|\bsdet\b|\bswe\b|\bmts\b|developer|programmer|\bdev\b", _I)
_GENERIC_RX = re.compile(r"\bengineers?\b|\bengineering\b|\btech(?:nical)?\s+lead\b", _I)
# Role nouns that mean "not a software job" no matter what else the title says.
_ALWAYS_EXCLUDE_RX = re.compile(
    r"sales engineer|pre-?sales|sales development|account (?:executive|manager)|recruit(?:er|ing|ment)|talent acquisition|"
    r"technical writer|\bwriter\b|designer|product manager|program manager|project manager|customer success|business analyst|"
    r"data analyst|developer (?:advocate|relations|evangelist)|\bdevrel\b|solutions? architect|accountant|\bcounsel\b|paralegal|"
    r"copywriter|scrum master|business development|payroll|\bhr\b|human resources|people partner|office manager|"
    r"executive assistant|help ?desk|\btrainer\b|learning (?:and|&) development|\bl&d\b", _I)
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
# a level number, not the years a title asks ("Java Developer - 5+ Years", "Software Engineer 2-4 yrs")
_LEVEL_NUM_RX = re.compile(r"\b(?:sde|sdet|swe|mts|software (?:development )?(?:engineer|developer)|engineer|developer|engineering|"
                           r"programmer)\s*[-–:]?\s*(iv|v|iii|ii|i|[1-6](?!\s*(?:\+|(?:[-–—]|to)\s*\d{1,2}\s*\+?\s*"
                           r"(?:years?|yrs?)\b|(?:years?|yrs?)\b)))\b", _I)
_LEVEL_NUM = {"i": "entry", "1": "entry", "ii": "mid", "2": "mid", "iii": "senior", "3": "senior"}
_SENIOR_ASSOCIATE_RX = re.compile(r"\b(?:senior|sr|snr)\.?\s+associate\b", _I)   # one step above an associate: mid
_MTS_LADDER = (("smts", "senior mts"), ("lmts", "lead mts"), ("pmts", "principal mts"))
_MTS_LADDER_RX = re.compile(r"\b(" + "|".join(a for a, _b in _MTS_LADDER) + r")\b", _I)


def _prep(title: str) -> str:
    t = re.sub(r"member of technical staff|technical staff member", "mts", title or "", flags=_I)
    t = _MTS_LADDER_RX.sub(lambda m: dict(_MTS_LADDER)[m.group(1).lower()], t)
    return re.sub(r"\b(sdet|sde|swe|mts)(?=\d\b)", r"\1 ", t, flags=_I)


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
        lvl = "mid" if _SENIOR_ASSOCIATE_RX.search(t) else "senior"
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
    t_fam = _DATA_QUALITY_RX.sub("data", t)
    hits = [f for f in FAMILIES if f in _FAMILY_RX and _FAMILY_RX[f].search(t_fam)]
    if _ALWAYS_EXCLUDE_RX.search(t):
        return []
    if not soft and _NON_SOFTWARE_RX.search(t):
        return []
    if not soft and not hits and _CONTEXT_EXCLUDE_RX.search(t):
        return []
    if (hits or soft or _GENERIC_RX.search(t)) and _TEST_WORD_RX.search(_DATA_QUALITY_RX.sub(" ", t_fam)):
        return ["qa"]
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
# a label then the years without a unit: "Years of Experience: 3-5", "Experience: 5+", "Experience (Years): 4-6"
_LABEL_YOE_RX = re.compile(
    r"(?:experience|exp)\.?(?:\s+(?:required|range|level|needed))?\s*(\(\s*(?:in\s+)?(?:years?|yrs?)\s*\))?\s*[:\-–]\s*"
    r"(\d{1,2})\s*(\+)?\s*(?:(?:-|–|—|to)\s*(\d{1,2}))?\s*(\+)?(?!\s*(?:\d|%|[.,]\d|months?\b|mos?\b|weeks?\b|days?\b|lpa\b|"
    r"lakhs?\b|lacs?\b|k\b|ctc\b))", _I)
_EXP_START_RX = re.compile(r"\bexp", _I)
_YEARS_OF_RX = re.compile(r"\byears?\s+of\s+$", _I)
# a range or "N+ years" standing alone as a field of the posting's header: "Bengaluru | 2-4 Yrs | Full time"
_FIELD_BEFORE_RX = re.compile(r"[\n|•·;][\s*()\[\]-]*$")
_FIELD_AFTER_RX = re.compile(r"\+?[\s)\].]*(?:$|[\n|•·;])")
_FIELD_NOT_RX = re.compile(r"\b(?:duration|tenure|term|period|age|aged|old|contract\w*|vest\w*|warrant\w*|guarantee\w*)\b", _I)
_TITLE_TERM_RX = re.compile(r"\b(?:contract\w*|term|fixed|tenure|duration|project|old)\b", _I)


def _to_int(s: str) -> int:
    return int(s) if s.isdigit() else _NUMWORDS[s.lower()]


def _label_yoe(text: str) -> Tuple[Optional["re.Match[str]"], Optional[Tuple[int, Optional[int]]]]:
    """The first experience label followed by years ("Experience: 5+"): a plus, a range or a label that names years."""
    for w in _EXP_START_RX.finditer(text):
        m = _LABEL_YOE_RX.match(text, w.start())
        if m is None:
            continue
        lo, hi = int(m.group(2)), int(m.group(4)) if m.group(4) else None
        years = m.group(1) or _YEARS_OF_RX.search(text, max(0, m.start() - 12), m.start())
        if lo <= 25 and (years or m.group(3) or m.group(5) or hi is not None):
            return m, (lo, None if hi is None or hi < lo else hi)
    return None, None


def _is_field(text: str, m: "re.Match[str]") -> bool:
    """A years range or "N+ years" that stands alone between separators (start, a new line, "|", "•", ";")."""
    if not (m.group(2) or m.group(3) or m.group(4) or text[m.end():m.end() + 1] == "+"):
        return False
    before = text[max(0, m.start() - 70):m.start()]
    alone = _FIELD_BEFORE_RX.search(before) or (m.start() <= 70 and not before.strip(" \t*()[]-"))
    return bool(alone and _FIELD_AFTER_RX.match(text, m.end()) and not _FIELD_NOT_RX.search(before[-40:]))


def _yoe_in_title(title: str) -> Optional[Tuple[int, Optional[int]]]:
    """Years a title asks: "Backend Engineer (2-4 yrs)", "Java Developer - 5+ Years"; never a term ("2 Year Contract")."""
    t = title or ""
    for m in _YOE_RX.finditer(t):
        lo = _to_int(m.group(1))
        if lo > 25 or _TITLE_TERM_RX.search(t[max(0, m.start() - 25):m.end() + 25]):
            continue
        hi = _to_int(m.group(3)) if m.group(3) else None
        return (0, lo) if _UPTO_BEFORE_RX.search(t[:m.start()]) else (lo, None if hi is not None and hi < lo else hi)
    lm, found = _label_yoe(t)
    return found if lm is not None and not _TITLE_TERM_RX.search(t) else None


def _required_yoe(title: str, text: str) -> Optional[Tuple[int, Optional[int]]]:
    """Years asked in the title (a headline states them plainly), else in the description."""
    return _yoe_in_title(title) or (parse_required_yoe(text) if text.strip() else None)


def parse_required_yoe(text: str) -> Optional[Tuple[int, Optional[int]]]:
    """Years of experience a posting asks for: (min, max_or_None). '2+ years of experience' -> (2, None), '2-4 years' -> (2, 4),
    'minimum of 5 years' -> (5, None). Ignores optional ('preferred') mentions, company-history phrases and terms such as vesting
    or a warranty. The first mention in a sentence that names experience wins, else the first mention. Also reads a label without
    a unit ('Years of Experience: 3-5', 'Experience: 5+') and a range standing alone as a field ('Bengaluru | 2-4 Yrs')."""
    if not text:
        return None
    first = None
    label, labelled = _label_yoe(text)
    for m in _YOE_RX.finditer(text):
        if label is not None and m.start() > label.start():
            return labelled
        lo = _to_int(m.group(1))
        if lo > 25:
            continue
        hi = _to_int(m.group(3)) if m.group(3) else None
        before = text[max(0, m.start() - 70): m.start()]
        after = text[m.end(): m.end() + 45]
        ctx = text[max(0, m.start() - 100): m.end() + 100]
        field = _is_field(text, m)
        if not (_EXPERIENCE_CTX_RX.search(ctx) or _REQ_AFTER_RX.match(after) or field):
            continue
        clause_before, clause_after = _SENTENCE_END_RX.split(before)[-1], _SENTENCE_END_RX.split(after)[0]
        history = _HISTORY_BEFORE_RX.search(before) and not _SEEKING_RX.search(clause_before)
        if _HISTORY_AFTER_RX.search(after) or history or _OPTIONAL_BEFORE_RX.search(before):
            continue
        names = bool(_NAMES_EXPERIENCE_RX.match(after))
        if not names and (_TERM_RX.search(clause_before[-30:]) or _TERM_RX.search(clause_after[:30])):
            continue
        found = (0, lo) if _UPTO_BEFORE_RX.search(before) else (lo, None if hi is not None and hi < lo else hi)
        if names or field or _EXPERIENCE_CTX_RX.search(clause_before + clause_after):
            return found
        if first is None:
            first = found
    return labelled or first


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
# a location field that names no place: the same as a blank one
_NO_PLACE_RX = re.compile(r"\W*(?:n\s?/\s?a|n\.a\.?|tbd|tba|none|null|not (?:specified|stated|available)|unspecified|unknown|"
                          r"-+)\W*", _I)


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _norm_loc(s: str) -> str:
    s = _fold(s)
    for rx, b in _SYN_RX:
        s = rx.sub(b, s)
    return s


# Metro areas and short codes, read by matching and the place facets only (dedupe keeps _norm_loc's spellings): one city per
# area, so a profile city matches its aliases ("Mumbai" == Thane, "Delhi" == NCR).
_AREA_SYNONYMS = [("bangalore urban", "bangalore"), ("navi mumbai", "mumbai"), ("thane", "mumbai"), ("secunderabad", "hyderabad"),
                  ("greater noida", "noida"), ("mohali", "chandigarh"), ("delhi ncr", "delhi"),
                  ("national capital region", "delhi"), ("ncr", "delhi"), ("blr", "bangalore"), ("ind", "india")]
_AREA_RX = [(re.compile(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])"), b) for a, b in _AREA_SYNONYMS]
_NCR_RX = re.compile(r"(?<![a-z])(?:ncr|national capital region)(?![a-z])")
_NCR_CITIES = ("gurgaon", "noida", "faridabad", "ghaziabad")
_IN_CODE_RX = re.compile(r"(^|[,(/|]|\s[-–]\s)(\s*)in(?=\s*(?:$|[,)/|;]|\s[-–]\s))")
# a posting open anywhere in one country: "Pan India", "Anywhere in India", "Multiple locations (India)"
_WIDE_RX = re.compile(r"\b(?:pan|all|across|anywhere|throughout|multiple|various|any)\b")


def _aliases(city: str) -> List[str]:
    """Spellings of a canonical city that are safe as substring search terms (no two- or three-letter codes)."""
    return [a for a, b in _SYNONYMS + _AREA_SYNONYMS if b == city and len(a) > 3]


def location_variants(text: str) -> List[str]:
    """Lower-case search terms equivalent to a location query (Bengaluru == Bangalore == BLR, Mumbai == Thane; 'India' = India
    + its cities; 'Delhi NCR' = Delhi + Gurugram, Noida, Faridabad and Ghaziabad)."""
    n = _norm_area(text).strip()
    if not n:
        return []
    if n == "india":
        return list(dict.fromkeys(["india"] + _INDIA_CITIES + [a for c in _INDIA_CITIES for a in _aliases(c)]))
    out = [n]
    raw = _fold(text).strip()
    if raw != n:
        out.append(raw)
    out += _aliases(n)
    if _NCR_RX.search(raw):
        out += [v for c in _NCR_CITIES for v in [c] + _aliases(c)]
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


_INDIA_PLACE_RX = _term_rx(_INDIA_CITIES + ["india"])


def _india_code(s: str) -> str:
    """A lone "IN" is India after an Indian place or with no other place ("Remote, IN"), else a US state ("Indianapolis, IN")."""
    def sub(m: "re.Match[str]") -> str:
        seg = _SEGMENT_SPLIT_RX.split(s[:m.start()])[-1]
        rest = re.sub(r"[^a-z]", "", _NOT_A_PLACE_RX.sub(" ", seg))
        return m.group(1) + m.group(2) + "india" if not rest or _INDIA_PLACE_RX.search(seg) else m.group(0)
    return _IN_CODE_RX.sub(sub, s)


@functools.lru_cache(maxsize=4096)
def _norm_area(s: str) -> str:
    """_norm_loc plus metro areas and codes (_AREA_SYNONYMS, "IN"): what matching and the place facets compare."""
    n = _norm_loc(s)
    for rx, b in _AREA_RX:
        n = rx.sub(b, n)
    return _india_code(n)


@functools.lru_cache(maxsize=64)
def _profile_countries(locations: Tuple[str, ...]) -> Tuple[frozenset, frozenset]:
    """(the countries the profile's cities and states lie in, those and the countries it lists), as display names:
    ["Bengaluru"] -> ({"India"}, {"India"})."""
    home, listed = set(), set()
    for loc in locations:
        n = _norm_area(loc).strip()
        n = _COUNTRY_ALIASES.get(n, n)
        if n in _CITY_COUNTRY:
            home.add(_COUNTRIES[_CITY_COUNTRY[n]])
        elif n in _STATE_NAMES:
            home.add("India")
        elif n in _COUNTRIES:
            listed.add(_COUNTRIES[n])
    return frozenset(home), frozenset(home | listed)


def _named_places(seg: str) -> List[str]:
    return [f for f in place_facets(seg) if f not in _REMOTE_FACETS]


def _elsewhere(seg: str, known: frozenset) -> bool:
    """The segment states a country the profile does not name ("Hyderabad, Sindh, Pakistan" for a person in India)."""
    if not known:
        return False
    stated = {f for f in _named_places(seg) if f in _COUNTRY_NAMES}
    return bool(stated) and not stated & known


def _country_wide(loc: str, seg: str, countries: frozenset) -> bool:
    """A segment open anywhere in one of the profile's home countries ("Pan India" for a person in Bengaluru)."""
    if not countries or not _WIDE_RX.search(loc):
        return False
    named = _named_places(seg)
    return len(named) == 1 and named[0] in countries


def _location_status(job: Job, profile: Profile) -> Tuple[str, str]:
    """-> ('ok'|'mismatch'|'unknown', reason). Remote within a home country of the profile (its cities' country: "Remote -
    India" for a person in Bengaluru) counts as remote; a posting open anywhere in that country ("Pan India") as a place."""
    terms, wants_remote = _profile_terms(profile.locations)
    allow_remote = bool(profile.allow_remote or wants_remote)
    if not terms and not wants_remote:
        return "ok", "any location"
    raw = (job.location or "").strip()
    if _NO_PLACE_RX.fullmatch(raw):
        raw = ""
    if not raw:
        if job.remote and allow_remote:
            return "ok", "remote"
        return "unknown", "location not stated"
    rx = _term_rx(terms)
    countries, known = _profile_countries(tuple(str(x or "") for x in profile.locations or []))
    plain_remote_seen = in_country = False
    for seg in _SEGMENT_SPLIT_RX.split(raw):
        loc = _norm_area(seg).strip()
        if not loc:
            continue
        if rx is not None and rx.search(loc) and not _elsewhere(seg, known):
            return "ok", "location ok: " + seg.strip()[:40]
        remote_word = bool(_REMOTE_TRIGGER_RX.search(loc))
        if remote_word and not re.sub(r"[^a-z0-9]", "", _REMOTE_FILLER_RX.sub(" ", loc)):
            plain_remote_seen = True
            continue
        if _country_wide(loc, seg, countries):
            return "ok", "location ok: " + seg.strip()[:40]
        if countries and (remote_word or job.remote) and set(_named_places(seg) or ["-"]) <= countries:
            in_country = True
    if plain_remote_seen or (in_country and allow_remote):
        if allow_remote:
            return "ok", "remote role"
        return "mismatch", "location: remote only (you excluded remote)"
    return "mismatch", "location: " + raw[:40]


# location closeness of a job that passes the location gate; LOC_WIDE: open anywhere in the country of a profile city
LOC_FIRST_CITY, LOC_OTHER_CITY, LOC_COUNTRY, LOC_REMOTE, LOC_UNKNOWN, LOC_WIDE = 1.0, 0.85, 0.7, 0.9, 0.4, 0.85


@functools.lru_cache(maxsize=64)
def _profile_places(locations: Tuple[str, ...]) -> Tuple[Tuple["re.Pattern[str]", float], ...]:
    """(pattern, closeness) per listed place: the first city 1.0, other cities LOC_OTHER_CITY, a country LOC_COUNTRY."""
    out, cities = [], 0
    for loc in locations:
        n = _norm_area(loc).strip()
        if not n or n == "remote":
            continue
        rx = _term_rx(location_variants(loc))
        if rx is None:
            continue
        if n in _COUNTRIES:
            out.append((rx, LOC_COUNTRY))
        else:
            out.append((rx, LOC_FIRST_CITY if cities == 0 else LOC_OTHER_CITY))
            cities += 1
    return tuple(out)


def _location_fit(job: Job, profile: Profile) -> Tuple[str, str, float]:
    """(status, reason, closeness 0..1): _location_status plus how close an accepted place is to the profile's own order."""
    status, reason = _location_status(job, profile)
    if status != "ok":
        return status, reason, LOC_UNKNOWN if status == "unknown" else 0.0
    if reason == "any location":
        return status, reason, 1.0
    if reason in ("remote", "remote role"):
        return status, reason, LOC_REMOTE
    mine = tuple(str(x or "") for x in profile.locations or [])
    places, (countries, known) = _profile_places(mine), _profile_countries(mine)
    allow_remote = bool(profile.allow_remote or "remote" in {_fold(x).strip() for x in profile.locations or []})
    best = 0.0
    for seg in _SEGMENT_SPLIT_RX.split(job.location or ""):
        loc = _norm_area(seg).strip()
        if not loc or _elsewhere(seg, known):
            continue
        if allow_remote and _REMOTE_TRIGGER_RX.search(loc):
            best = max(best, LOC_REMOTE)
        for rx, close in places:
            if close > best and rx.search(loc):
                best = close
        if best < LOC_WIDE and _country_wide(loc, seg, countries):
            best = LOC_WIDE
    return status, reason, best or LOC_COUNTRY


# ------------------------------------------------------------------------------------------------------ place facets
_COUNTRIES = {c: c.title() for c in (
    "india", "united states", "united kingdom", "canada", "germany", "france", "netherlands", "ireland", "spain", "portugal",
    "poland", "italy", "sweden", "switzerland", "denmark", "norway", "finland", "belgium", "austria", "czech republic", "romania",
    "greece", "hungary", "ukraine", "estonia", "lithuania", "latvia", "serbia", "bulgaria", "croatia", "luxembourg", "singapore",
    "australia", "new zealand", "japan", "china", "hong kong", "taiwan", "south korea", "philippines", "indonesia", "malaysia",
    "vietnam", "thailand", "united arab emirates", "saudi arabia", "qatar", "israel", "turkey", "egypt", "south africa",
    "nigeria", "kenya", "brazil", "mexico", "argentina", "colombia", "chile", "peru", "uruguay", "costa rica", "pakistan",
    "bangladesh", "sri lanka", "nepal")}
_COUNTRY_NAMES = frozenset(_COUNTRIES.values())
_COUNTRY_ALIASES = {"us": "united states", "czechia": "czech republic", "korea": "south korea", "england": "united kingdom",
                    "scotland": "united kingdom", "deutschland": "germany", "holland": "netherlands"}
_REGIONS = {"emea": "EMEA", "apac": "APAC", "europe": "Europe", "americas": "Americas", "north america": "North America",
            "latam": "Latin America", "latin america": "Latin America", "asia": "Asia", "asia pacific": "APAC"}
_US_STATES = ("al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or "
              "pa ri sc sd tn tx ut vt va wa wv wi wy dc california texas washington massachusetts illinois colorado "
              "florida georgia virginia oregon arizona utah michigan minnesota pennsylvania ohio tennessee").split()
_CA_PROVINCES = "on bc qc ab mb ns ontario quebec alberta manitoba".split()
_INDIA_STATES_AT = _INDIA_CITIES.index("karnataka")
_CITY_COUNTRY = dict(
    [(c, "india") for c in _INDIA_CITIES[:_INDIA_STATES_AT]] +
    [(c, "united states") for c in ("san francisco", "new york", "new york city", "seattle", "austin", "boston", "chicago",
                                    "los angeles", "denver", "atlanta", "san jose", "mountain view", "palo alto", "sunnyvale",
                                    "menlo park", "redwood city", "san mateo", "miami", "dallas", "houston", "portland",
                                    "salt lake city", "pittsburgh", "philadelphia", "raleigh", "phoenix", "san diego",
                                    "minneapolis", "nashville", "boulder")] +
    [(c, "united kingdom") for c in ("london", "manchester", "edinburgh", "bristol", "belfast")] +
    [(c, "germany") for c in ("berlin", "munich", "hamburg", "frankfurt", "cologne")] +
    [(c, "canada") for c in ("toronto", "vancouver", "montreal", "ottawa", "waterloo", "calgary")] +
    [(c, "australia") for c in ("sydney", "melbourne", "brisbane")] +
    [("paris", "france"), ("amsterdam", "netherlands"), ("dublin", "ireland"), ("madrid", "spain"), ("barcelona", "spain"),
     ("lisbon", "portugal"), ("warsaw", "poland"), ("krakow", "poland"), ("stockholm", "sweden"), ("zurich", "switzerland"),
     ("copenhagen", "denmark"), ("oslo", "norway"), ("helsinki", "finland"), ("tokyo", "japan"), ("seoul", "south korea"),
     ("beijing", "china"), ("shanghai", "china"), ("shenzhen", "china"), ("tel aviv", "israel"),
     ("dubai", "united arab emirates"), ("abu dhabi", "united arab emirates"), ("sao paulo", "brazil"),
     ("mexico city", "mexico"), ("jakarta", "indonesia"),
     ("kuala lumpur", "malaysia"), ("manila", "philippines"), ("bangkok", "thailand"), ("taipei", "taiwan"),
     ("ho chi minh city", "vietnam"), ("cairo", "egypt"), ("nairobi", "kenya"), ("lagos", "nigeria"), ("istanbul", "turkey")])
_CITY_NAMES = {"bangalore": "Bengaluru", "gurgaon": "Gurugram", "delhi": "Delhi NCR", "mysore": "Mysuru",
               "new york city": "New York"}
_STATE_NAMES = set(_INDIA_CITIES[_INDIA_STATES_AT:])
_NOT_A_PLACE_RX = re.compile(r"\b(?:remote(?:ly)?|hybrid|on-?site|in[- ]office|office|offices|hq|headquarters|anywhere|worldwide|"
                             r"global(?:ly)?|work from home|wfh|flexible|multiple|various|locations?|based|first|only|"
                             r"full[- ]?time|part[- ]?time|permanent|contract|home|area|region|metro|city|cities|pan|all|across|"
                             r"throughout|within|any|in(?=\s))\b", _I)
REMOTE_INDIA = "Remote (India)"
_REMOTE_FACETS = ("Remote", REMOTE_INDIA)
_FACET_PARTS_RX = re.compile(r"\s*(?:,|/|\(|\)|\s-\s|\s–\s|:|\s\|\s)\s*")


def _place_of(part: str) -> Tuple[str, str]:
    """('city'|'country'|'region'|'state'|'', display name) for one normalised location part."""
    p = part.strip(" .-")
    if not p:
        return "", ""
    p = _COUNTRY_ALIASES.get(p, p)
    if p in _COUNTRIES:
        return "country", _COUNTRIES[p]
    if p in _REGIONS:
        return "region", _REGIONS[p]
    if p in _STATE_NAMES or p in _US_STATES or p in _CA_PROVINCES:
        return "state", p
    if p in _CITY_COUNTRY:
        return "city", _CITY_NAMES.get(p) or p.title()
    return "", p


def place_facets(location: Any, remote: Any = False) -> List[str]:
    """Normalised places of a job's location for the dashboard's Location filter: cities ("Bengaluru", one per metro area and
    alias: Thane is "Mumbai", NCR is "Delhi NCR"), countries ("India"), regions ("EMEA"), "Remote", and "Remote (India)" for a
    remote job in India, each once, in the order found. A known city or state also names its country; a two-letter US state
    code after a city names the United States ("IN" after an Indian city, or alone, is India)."""
    return list(_facets(str(location or "")[:300], bool(remote)))


@functools.lru_cache(maxsize=8192)
def _facets(raw: str, remote: bool) -> Tuple[str, ...]:
    out: List[str] = []
    if _NO_PLACE_RX.fullmatch(raw.strip()):
        raw = ""
    remote_any = bool(remote or _REMOTE_TRIGGER_RX.search(_fold(raw)))
    if remote_any:
        out.append("Remote")
    countries: Set[str] = set()
    india_remote = False
    for seg in _SEGMENT_SPLIT_RX.split(raw):
        n = _norm_area(seg).strip()
        if not n:
            continue
        parts = [re.sub(r"\s+", " ", _NOT_A_PLACE_RX.sub(" ", p)).strip(" .-") for p in _FACET_PARTS_RX.split(n)]
        kinds = [(p,) + _place_of(p) for p in parts if p]
        # a city named with another country is that country's place of the same name ("Hyderabad, Sindh, Pakistan")
        stated = next((name for _p, kind, name in kinds if kind == "country"), "")
        country, first = "", True
        for part, kind, name in kinds:
            if kind == "city" and stated and stated != _COUNTRIES[_CITY_COUNTRY[part]]:
                kind, name = "", part
            if kind == "country":
                country = name
            elif kind == "region":
                out.append(name)
            elif kind == "state":
                if part in _STATE_NAMES:
                    country = country or "India"
                elif part in _CA_PROVINCES:
                    country = country or "Canada"
                elif not first:
                    country = country or "United States"
            elif kind == "city":
                out.append(name)
                country = country or _COUNTRIES[_CITY_COUNTRY[part]]
            elif first and re.fullmatch(r"[a-z][a-z .'-]{1,29}", name) and len(name.split()) <= 3:
                out.append(name.title())
            first = False
        if country:
            out.append(country)
            countries.add(country)
            india_remote = india_remote or (country == "India" and bool(_REMOTE_TRIGGER_RX.search(n)))
    if remote_any and (india_remote or countries == {"India"}):
        out.insert(1, REMOTE_INDIA)
    return tuple(dict.fromkeys(out))


# ------------------------------------------------------------------------------------------------------------------ score
SCORE_VERSION = 3              # stored scores made by another version are recomputed (engine: one full rescore at startup)
WEIGHTS = (("role", 30.0), ("seniority", 20.0), ("skills", 25.0), ("location", 10.0), ("freshness", 10.0), ("domain", 5.0))
DREAM_BOOST = 8.0              # a job at one of the owner's dream companies
SIGNAL_LIMITS = (-3.0, 5.0)    # the built-in company signal moves a job at most this much (always less than DREAM_BOOST)
TIER_FLOORS = (("strong", 70), ("stretch", 50), ("other", 0))   # relevance bands of jobs that pass the hard gates
PASS_FLOOR = 10                # lowest score of a job that passes the hard gates; a hard-gated job scores 1..9, non-software 0
UNSURE_SCORE = 10              # an unusual title waiting for its description
_BANDS = {"strong": (70, 30), "stretch": (50, 19), "other": (PASS_FLOOR, 39)}   # tier -> (floor, span)
_RELATED = {"fullstack": {"backend", "frontend"}, "backend": {"fullstack", "devops"}, "frontend": {"fullstack"}, "ml": {"data"},
            "data": {"ml"}, "devops": {"backend"}}
# role closeness: the title's family is a target, a generic title whose description reads like a target, a plain software title,
# a related family, a vague title, a generic title whose description reads like other work
ROLE_EXACT, ROLE_FROM_DESC, ROLE_GENERIC, ROLE_RELATED, ROLE_VAGUE, ROLE_OTHER_WORK = 1.0, 0.9, 0.7, 0.5, 0.45, 0.35
ROLE_MIXED = 0.7               # the title is a target, but the description is mostly another kind of work
ROLE_INFERRED = 0.85           # an unusual title whose description reads like engineering: the role is less sure
ROLE_FLOOR, SEN_FLOOR = 0.4, 0.5   # _relevance: the share of the other parts a job keeps when its role / level fits not at all
TITLE_BONUS = 0.1              # share of the current title's own words that the job title repeats
_RESEARCH_RX = re.compile(r"\b(?:research|scientist)\b", _I)
_TITLE_WORD_RX = re.compile(r"[a-z][a-z0-9+#.]*")
_TITLE_STOP = frozenset(("engineer", "engineers", "engineering", "developer", "development", "software", "senior", "sr", "junior",
                         "jr", "lead", "staff", "principal", "associate", "intern", "sde", "swe", "mts", "member", "technical",
                         "of", "the", "and", "an", "in", "for", "at", "ii", "iii", "iv", "to", "with"))
# seniority on a log scale: gap = log2(years + 1) apart; SEN_UP_SCALE (the job asks more) or SEN_DOWN_SCALE (the job is junior)
# costs every seniority point; from SEN_HARD_UP / SEN_HARD_DOWN the job is out of reach (a hard mismatch)
SEN_UP_SCALE, SEN_DOWN_SCALE = 0.8, 0.9
SEN_HARD_UP, SEN_HARD_DOWN = 1.0, 1.0
SEN_HARD_DOWN_ASKED = 1.3      # an asked range ("0-2 years") far below the person: looser than a junior title
SEN_TITLE_FAR = 1.5            # a title this far above the person is out of reach whatever years the posting asks
SEN_YEARS_SHARE = 0.75         # asked years and the title level together: the years count this much
SEN_OPEN_SPAN = 2.0            # "N+ years" reads as N to N + this, for a person with many more years
SEN_UNKNOWN = 0.6              # neither a level nor years stated
_LEVEL_YEARS = {"entry": (0.0, 2.5), "mid": (2.0, 5.0), "senior": (4.5, 9.0), "staff": (8.0, 14.0)}
_PRINCIPAL_RX = re.compile(r"\b(?:principal|distinguished|fellow)\b", _I)
_LEAD_RX = re.compile(r"\blead\b", _I)
_STAFF_WORD_RX = re.compile(r"\b(?:staff|architect)\b", _I)
# a title offering two levels ("Senior/Principal Engineer") is read at the lower one
_TWO_LEVELS_RX = re.compile(r"\b(?:senior|sr)\.?\s*(?:/|or|&)\s*(?:staff|principal|lead)\b|"
                            r"\b(?:staff|principal|lead)\s*(?:/|or|&)\s*(?:senior|sr)\b", _I)
FRESH_FULL_DAYS, FRESH_ZERO_DAYS, FRESH_UNKNOWN = 2.0, 30.0, 0.5
DOMAIN_NEUTRAL = 0.5           # domain part of a job when the profile names no domains or the job matches none
# built-in company signal (companysignal.lookup): pay tier, rating around the middle rating, community view
SIGNAL_TIER = {1: 2.5, 2: 1.0, 3: -1.0}
SIGNAL_RATING_MID, SIGNAL_RATING_STEP, SIGNAL_RATING_CAP = 3.7, 2.5, 2.0
SIGNAL_COMMUNITY = {"positive": 0.5, "negative": -0.5}


def parse_posted(text: str) -> Optional[datetime]:
    """Posted value -> timezone-aware UTC datetime, or None when unknown (see posting_time.normalize)."""
    return posting_time.normalize(text).dt


def _recency(posted: str) -> float:
    return posting_time.recency(posting_time.normalize(posted))


def _fmt(n: float) -> str:
    return f"{n:g}"


COMPANY_PRIOR_WEIGHT = 0.7     # a company's aggregated domains count at this weight for each of its jobs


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


def tier_for_score(value: Any) -> str:
    """The tier of a job that passes the hard gates, from its relevance (TIER_FLOORS)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 0.0
    return next((t for t, floor in TIER_FLOORS if v >= floor), TIER_FLOORS[-1][0])


def _related(fams: List[str], targets: Set[str], title: str) -> List[str]:
    """Families of the job that neighbour a target; a research or scientist role is no neighbour of data engineering."""
    return sorted(f for f in fams if _RELATED.get(f, set()) & targets and not (f == "ml" and _RESEARCH_RX.search(title)))


def _title_words(text: str) -> Set[str]:
    return {w for w in _TITLE_WORD_RX.findall(_fold(text)) if w not in _TITLE_STOP and len(w) > 1}


def _role_fit(title: str, fams: List[str], inferred: Optional[DescriptionVerdict], profile: Profile,
              text: str, off_stack: bool = False) -> Tuple[float, str, str, str]:
    """(closeness 0..1, hard reason, soft reason, good reason) of the job's role against profile.families. A job whose main
    stack is not the person's (`off_stack`) is never read as their kind of work from its description alone, and a test role
    is never read as another kind of work."""
    targets: Set[str] = set(profile.families or [])
    if not targets or "generic" in targets:
        return ROLE_EXACT, "", "", "role: engineer" if fams == ["generic"] else "role: " + "/".join(fams)
    if fams == ["generic"]:
        dfams = list(_desc_families(text)) if text and inferred is None and not off_stack else []
        if dfams:
            inter = sorted(set(dfams) & targets)
            if inter:
                return ROLE_FROM_DESC, "", "", "role: " + "/".join(inter) + " (from the description)"
            rel = _related(dfams, targets, title)
            if rel:
                return ROLE_RELATED, "", "related role: " + "/".join(rel) + " (from the description)", ""
            return ROLE_OTHER_WORK, "", "the description reads like " + "/".join(dfams) + " work", ""
        if targets & {"backend", "fullstack", "frontend"} and (inferred is not None or _SOFT_CORE_RX.search(_prep(title))):
            return ROLE_GENERIC, "", "", "role: software engineer (no specialty in title)"
        if targets & {"backend", "fullstack"}:
            return ROLE_VAGUE, "", "title does not say what kind of engineer", ""
        return ROLE_VAGUE, "", "generic engineer title, your targets are specific", ""
    inter = sorted(set(fams) & targets)
    if inter:
        if text and inferred is None:
            counts = _family_counts(text)
            lead = max(counts, key=lambda f: (counts[f], f in targets))
            if lead not in targets and counts[lead] > max(counts.get(f, 0) for f in inter):
                return ROLE_MIXED, "", "the description reads more like " + lead + " work", "role: " + "/".join(inter)
        return ROLE_EXACT, "", "", "role: " + "/".join(inter)
    rel = _related(fams, targets, title)
    if rel:
        return ROLE_RELATED, "", "related role: " + "/".join(rel), ""
    if text and inferred is None and not off_stack and fams != ["qa"]:
        counts = _desc_families(text)
        mine = sorted(f for f in counts if f in targets and counts[f] >= max(counts.values()))
        if mine:
            return ROLE_RELATED, "", "/".join(fams) + " title, but the description reads like " + "/".join(mine) + " work", ""
    return 0.0, "role family " + "/".join(fams) + " not in your targets (" + ", ".join(sorted(targets)) + ")", "", ""


def _years_log(years: float) -> float:
    return math.log2(max(0.0, float(years)) + 1.0)


def _title_years(title: str, level: Optional[str]) -> Optional[Tuple[float, float]]:
    """The years a title level usually means: principal far above staff, a plain "lead" about senior."""
    if level not in _LEVEL_YEARS:
        return None
    if level == "staff":
        t = _prep(title)
        if _TWO_LEVELS_RX.search(t):
            return _LEVEL_YEARS["senior"]
        if _PRINCIPAL_RX.search(t):
            return 11.0, 20.0
        if _LEAD_RX.search(t) and not _STAFF_WORD_RX.search(t):
            return 5.0, 10.0
    return _LEVEL_YEARS[level]


def _gaps(yoe: float, lo: float, hi: Optional[float]) -> Tuple[float, float]:
    up = max(0.0, _years_log(lo) - _years_log(yoe))
    down = 0.0 if hi is None else max(0.0, _years_log(yoe) - _years_log(hi))
    return up, down


def _closeness(up: float, down: float) -> float:
    return max(0.0, 1.0 - up / SEN_UP_SCALE - down / SEN_DOWN_SCALE)


def _seniority(title: str, level: Optional[str], req: Optional[Tuple[int, Optional[int]]], yoe: float, unread: bool,
               allow_intern: bool) -> Tuple[float, str, str, str]:
    """(closeness 0..1, hard reason, soft reason, good reason): the years the posting asks win over the title level."""
    y = _fmt(yoe)
    if level == "management":
        return 0.0, "management role", "", ""
    if level == "intern":
        if not allow_intern:
            return 0.0, "internship/apprenticeship", "", ""
        if yoe > 2:
            return 0.3, "", "internship, you have " + y + " yrs", ""
        return 1.0, "", "", "internship (you allow interns)"
    if level == "entry" and yoe >= NEW_GRAD_MAX_YOE and _NEW_GRAD_RX.search(title):
        return 0.0, f"too junior: new graduate role for {y} yrs", "", ""
    span = _title_years(title, level)
    t_up, t_down = _gaps(yoe, span[0], span[1]) if span else (0.0, 0.0)
    if req is not None:
        lo, hi = req
        up, down = _gaps(yoe, lo, hi)
        if up >= SEN_HARD_UP - 1e-9:
            return 0.0, f"asks {lo}+ yrs, you have {y}", "", ""
        if hi is not None and down >= SEN_HARD_DOWN_ASKED - 1e-9:
            return 0.0, f"too junior: asks {lo}-{hi} yrs, you have {y}", "", ""
        if span and t_up >= SEN_TITLE_FAR - 1e-9:
            return 0.0, f"too senior: level {level} for {y} yrs", "", ""
        close = _closeness(up, _gaps(yoe, lo, hi if hi is not None else lo + SEN_OPEN_SPAN)[1])
        if span:
            close = SEN_YEARS_SHARE * close + (1.0 - SEN_YEARS_SHARE) * _closeness(t_up, t_down)
        if lo <= yoe + 0.5:
            return close, "", "", f"asks {lo}+ yrs"
        return close, "", f"asks {lo}+ yrs (stretch for {y})", ""
    if not span:
        return SEN_UNKNOWN, "", "level not stated" if unread else "no level or years stated", ""
    if t_up >= SEN_HARD_UP - 1e-9:
        return 0.0, f"too senior: level {level} for {y} yrs", "", ""
    if t_down >= SEN_HARD_DOWN - 1e-9:
        return 0.0, f"too junior: level {level} for {y} yrs", "", ""
    close = _closeness(t_up, t_down)
    if close >= 0.8:
        return close, "", "", f"level {level} fits"
    return close, "", f"level {level} is a stretch for {y} yrs", ""


def _freshness(job: Job, now: Optional[datetime] = None) -> float:
    """1.0 for a job posted (else first seen by jobwatch) in the last FRESH_FULL_DAYS days, falling to 0 at FRESH_ZERO_DAYS."""
    pt = posting_time.normalize(job.posted, now=now)
    age = posting_time.age_days(pt, now)
    if age is None:
        ts = posting_time.sort_key(pt, getattr(job, "first_seen", "") or "")
        if not ts:
            return FRESH_UNKNOWN
        age = max(0.0, ((now or datetime.now(timezone.utc)).timestamp() - ts) / 86400.0)
    if age <= FRESH_FULL_DAYS:
        return 1.0
    return max(0.0, (FRESH_ZERO_DAYS - age) / (FRESH_ZERO_DAYS - FRESH_FULL_DAYS))


def _company_points(signal: Any) -> Tuple[float, str]:
    """(points, reason) from companysignal.lookup's dict: DREAM_BOOST for a dream company (the owner's own signal wins), else
    the built-in pay tier, rating and community view within SIGNAL_LIMITS; an unknown company is neutral."""
    if not isinstance(signal, dict):
        return 0.0, ""
    if signal.get("dream"):
        return DREAM_BOOST, "one of your dream companies"
    pts = SIGNAL_TIER.get(signal.get("tier"), 0.0)
    try:
        rating = float(signal["rating"]) if signal.get("rating") is not None else None
    except (TypeError, ValueError):
        rating = None
    if rating is not None and 1.0 <= rating <= 5.0:
        pts += max(-SIGNAL_RATING_CAP, min(SIGNAL_RATING_CAP, (rating - SIGNAL_RATING_MID) * SIGNAL_RATING_STEP))
    else:
        rating = None
    pts += SIGNAL_COMMUNITY.get(str(signal.get("community") or ""), 0.0)
    pts = max(SIGNAL_LIMITS[0], min(SIGNAL_LIMITS[1], pts))
    return pts, (f"company rated {rating:g} of 5" if rating is not None else "")


def _relevance(parts: Dict[str, float]) -> Tuple[float, float]:
    """(relevance 0..100, fit 0..1). The weighted parts add up, but seniority counts only as much as the role is the right kind
    (ROLE_FLOOR), and skills, location, freshness and domain only as much as role and level both fit (SEN_FLOOR): a job of the
    wrong kind or out of reach is not a good match because its skills or city fit. `fit` scales the company boosts too."""
    c = {k: max(0.0, min(1.0, float(parts.get(k, 0.0)))) for k, _w in WEIGHTS}
    w = dict(WEIGHTS)
    rf = ROLE_FLOOR + (1.0 - ROLE_FLOOR) * c["role"]
    sf = SEN_FLOOR + (1.0 - SEN_FLOOR) * c["seniority"]
    rest = sum(w[k] * c[k] for k in w if k not in ("role", "seniority"))
    return w["role"] * c["role"] + w["seniority"] * c["seniority"] * rf + rest * rf * sf, rf * sf


def score(job: Job, profile: Profile, company_domains: Optional[Dict[str, Dict[str, float]]] = None, *,
          signal: Optional[Dict[str, Any]] = None) -> Fit:
    """Fit of one job (see the module docstring). `company_domains` maps company name -> {domain: strength} (see
    engine.company_domain_map); domains only matter when profile.domain_mode is prefer/focus and profile.domains is non-empty.
    `signal` is companysignal.lookup(...) for the job's company: a dream company, else its pay tier and rating."""
    title = job.title or ""
    tsig = title_signal(title)
    if tsig == "excluded":
        return Fit(tier="excluded", score=0, reasons=["not a software engineering role"])
    desc = job.description
    inferred = None
    if tsig == "family":
        fams = title_families(title)
    elif desc is None:
        return Fit(tier="other", score=UNSURE_SCORE, level=title_level(title), reasons=["unusual title: description needed"],
                   needs_description=True)
    else:
        inferred = classify_by_description(title, desc)
        if inferred is None:
            return Fit(tier="excluded", score=0, reasons=["not a software engineering role"])
        fams = list(inferred.families)
    try:
        yoe = max(0.0, float(profile.yoe))
    except (TypeError, ValueError):
        yoe = 0.0
    level = title_level(title)
    text = _as_text(desc)
    read = bool(text.strip())
    req = _required_yoe(title, text)
    hard: List[str] = []
    soft: List[str] = []
    good: List[str] = []

    tl = title.lower()
    for w in profile.exclude_words or []:
        if w and w.lower() in tl:
            hard.append(f"excluded word '{w}'")

    if inferred is not None:
        good.append("role inferred from the description: " + inferred.evidence)
    if fams == ["generic"] and read and _STATED_TEST_RX.search(text):
        fams = ["qa"]
        good.append("the description says this is a test role")
    skills, hits, note, off = _skill_fit(title, desc, profile)
    role, r_hard, r_soft, r_good = _role_fit(title, fams, inferred, profile, text if read else "", bool(off))
    if inferred is not None:
        role *= ROLE_INFERRED
    cur = _title_words(getattr(profile, "current_title", "") or "")
    if cur and role:
        role = min(1.0, role + TITLE_BONUS * len(cur & _title_words(title)) / len(cur))

    loc_status, loc_reason, loc = _location_fit(job, profile)
    if loc_status == "mismatch":
        hard.append(loc_reason)
    elif loc_status == "unknown":
        soft.append(loc_reason)
    else:
        good.append(loc_reason)
    sen, s_hard, s_soft, s_good = _seniority(title, level, req, yoe, desc is None, bool(profile.allow_intern))
    hard[len(hard):] = [r for r in (r_hard, s_hard) if r]
    soft[len(soft):] = [r for r in (r_soft, s_soft) if r]
    good[len(good):] = [r for r in (r_good, s_good) if r]

    if hits:
        good.append("skills: " + ", ".join(hits[:3]))
    if note:
        soft.append(note)

    dstr = job_domain_strengths(job, company_domains)
    mode = getattr(profile, "domain_mode", "prefer") or "prefer"
    wanted = [d for d in (getattr(profile, "domains", None) or []) if d in _domains.LABELS]
    domain_fit, best_domain = 0.0, None
    if mode != "off" and wanted:
        for d in wanted:
            if dstr.get(d, 0.0) > domain_fit:
                domain_fit, best_domain = dstr[d], d
        if best_domain:
            good.append("matches your background: " + _domains.LABELS[best_domain])
    outside = mode == "focus" and bool(wanted) and bool(dstr) and domain_fit <= 0
    if outside:
        soft.append("outside your domains")

    parts = {"role": role, "seniority": sen, "skills": skills, "location": loc, "freshness": _freshness(job),
             "domain": DOMAIN_NEUTRAL + (1.0 - DOMAIN_NEUTRAL) * min(1.0, domain_fit)}
    relevance, fit = _relevance(parts)
    if hard:
        tier, final = "excluded", 1 + int(round(8 * relevance / 100.0))
    else:
        boost, why = _company_points(signal)
        if why:
            good.append(why)
        final = max(PASS_FLOOR, min(100, int(round(relevance + boost * fit))))
        if outside or (inferred is not None and inferred.strength < STRONG_VERDICT):
            final = min(final, TIER_FLOORS[0][1] - 1)
        tier = tier_for_score(final)
    reasons = list(dict.fromkeys(hard + soft + good))
    return Fit(tier=tier, score=final, level=level, families=list(fams), required_yoe=req[0] if req else None, reasons=reasons,
               needs_description=(desc is None and not hard), domains=_domains.top_domains(dstr, 2))


# ------------------------------------------------------------------------------------- stack words, the Auto gate, facts
STACK_WORDS_LIMITS = (3, 8)      # how many stack words Setup asks for (Profile.stack_words)
EXPLAIN_SKILLS = 6               # skills listed by explain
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


# ---------------------------------------------------------------------------------------------------------------- skills
SKILL_UNREAD = 0.5             # skills part of a job whose description is not read yet: neutral
SKILL_THIN = 0.45              # a read description that names none of the known skills
SKILL_PARTS = (0.4, 0.3, 0.3)  # core words found, share of the job's skills the person has, the job's main language
CORE_SATURATION = 1.5          # core credit -> 1 - exp(-credit / CORE_SATURATION): three core words found is nearly full
_LANGUAGES = frozenset(("python", "java", "javascript", "typescript", "go", "rust", "c", "c++", "c#", "ruby", "php", "kotlin",
                        "swift", "scala", "r", "perl", "elixir", "haskell", "dart", "objective-c", "lua", "matlab"))
_COMMON_SKILLS = frozenset(("git", "linux", "bash", "docker", "jenkins", "html", "sql", "nginx", "github actions", "circleci"))
# (a skill the job names) -> {a skill the person has: share of credit}: close siblings, and a framework of a language you know
_SIBLINGS: Dict[str, Dict[str, float]] = {
    "javascript": {"typescript": 1.0, "node.js": 0.8, "react": 0.7, "next.js": 0.7, "angular": 0.7, "vue": 0.7},
    "typescript": {"javascript": 0.7}, "java": {"kotlin": 0.7, "scala": 0.6}, "kotlin": {"java": 0.6}, "scala": {"java": 0.5},
    "c": {"c++": 0.8}, "c++": {"c": 0.6}, "c#": {".net": 0.8, "java": 0.4}, ".net": {"c#": 0.8},
    "react": {"next.js": 0.9}, "next.js": {"react": 0.7}, "vue": {"react": 0.5, "angular": 0.5},
    "angular": {"react": 0.5, "vue": 0.5},
    "svelte": {"react": 0.5, "vue": 0.5}, "redux": {"react": 0.6}, "express": {"node.js": 0.8},
    "node.js": {"javascript": 0.6, "typescript": 0.6}, "spring": {"java": 0.6, "kotlin": 0.5}, "django": {"python": 0.6},
    "flask": {"python": 0.7}, "fastapi": {"python": 0.7}, "celery": {"python": 0.6}, "pandas": {"python": 0.6},
    "rails": {"ruby": 0.6}, "laravel": {"php": 0.6},
    "postgresql": {"mysql": 0.7, "mariadb": 0.7, "sql server": 0.6, "oracle": 0.6, "sql": 0.5},
    "mysql": {"mariadb": 1.0, "postgresql": 0.7, "sql server": 0.6, "sql": 0.5}, "mariadb": {"mysql": 1.0, "postgresql": 0.7},
    "sql server": {"postgresql": 0.6, "mysql": 0.6, "sql": 0.5}, "oracle": {"postgresql": 0.6, "mysql": 0.6, "sql": 0.5},
    "sql": {"postgresql": 1.0, "mysql": 1.0, "mariadb": 1.0, "sql server": 1.0, "oracle": 1.0, "sqlite": 1.0, "snowflake": 0.8,
            "bigquery": 0.8},
    "mongodb": {"dynamodb": 0.5, "cassandra": 0.5}, "dynamodb": {"mongodb": 0.5, "cassandra": 0.5},
    "cassandra": {"dynamodb": 0.5, "mongodb": 0.5}, "aws": {"gcp": 0.7, "azure": 0.7}, "gcp": {"aws": 0.7, "azure": 0.7},
    "azure": {"aws": 0.7, "gcp": 0.7}, "kafka": {"rabbitmq": 0.5}, "rabbitmq": {"kafka": 0.6},
    "snowflake": {"bigquery": 0.8}, "bigquery": {"snowflake": 0.8}, "spark": {"hadoop": 0.5}, "hadoop": {"spark": 0.7},
    "pytorch": {"tensorflow": 0.7, "keras": 0.6}, "tensorflow": {"pytorch": 0.7, "keras": 0.8}, "keras": {"tensorflow": 0.8},
    "kubernetes": {"docker": 0.4}, "terraform": {"ansible": 0.4}, "ansible": {"terraform": 0.4},
    "jenkins": {"github actions": 0.7, "circleci": 0.7}, "github actions": {"jenkins": 0.7, "circleci": 0.7},
    "circleci": {"jenkins": 0.7, "github actions": 0.7}, "react native": {"react": 0.6, "flutter": 0.4},
    "flutter": {"dart": 0.8, "react native": 0.4}, "cypress": {"selenium": 0.6}, "selenium": {"cypress": 0.6},
    "prometheus": {"grafana": 0.6}, "grafana": {"prometheus": 0.6},
}
# A job's main stack: what its text names most, among languages (a framework counts for its language), data engines and
# vendor platforms. Cloud, containers, queues, databases and tools are secondary: they never make a stack yours.
_STACK_OF = {"node.js": "javascript", "react": "javascript", "next.js": "javascript", "express": "javascript",
             "angular": "javascript", "vue": "javascript", "svelte": "javascript", "redux": "javascript",
             "react native": "javascript", "mern": "javascript", "django": "python", "flask": "python", "fastapi": "python",
             "celery": "python", "pandas": "python", "numpy": "python", "spring": "java", "rails": "ruby", "laravel": "php",
             ".net": "c#", "flutter": "dart"}
_DATA_STACK = frozenset(("spark", "hadoop", "airflow", "snowflake", "bigquery"))
_PLATFORM_WORDS = {"mulesoft": "mulesoft", "salesforce": "salesforce", "apex": "salesforce", "servicenow": "servicenow",
                   "abap": "sap", "sap": "sap", "pega": "pega", "boomi": "boomi", "tibco": "tibco", "sharepoint": "sharepoint",
                   "guidewire": "guidewire", "biztalk": "biztalk", "mern": "mern"}
_PLATFORM_PHRASES = {"logic apps": "azure integration", "azure integration services": "azure integration",
                     "dynamics 365": "dynamics 365", "power apps": "power platform", "power platform": "power platform"}
OFF_STACK_SKILLS = 0.2         # skills part of a job whose main stack shares nothing with the person's core words
_SKILL_TOKEN_RX = re.compile(r"(?<![\w.])\.[Nn][Ee][Tt]\b|[A-Za-z0-9][A-Za-z0-9+#]*(?:[.\-][A-Za-z0-9+#]+)*")
_NOT_SKILL_NEXT = frozenset(("to", "live", "beyond", "ahead", "further", "above", "back", "out", "get"))
_LIST_PREV = frozenset(("and", "or", "in", "with", "of"))
_LIST_NEXT = frozenset(("and", "or", "programming", "language", "code"))


@functools.lru_cache(maxsize=1)
def _vocab() -> Tuple[Dict[str, str], Dict[str, List[Tuple[Tuple[str, ...], str]]], Dict[str, str], Dict[str, str],
                      Dict[str, str]]:
    """The resume skill vocabulary (apply.resume_infer.SKILLS) as lookup tables for a single pass over a job's words: one-word
    lower-case aliases, multi-word aliases by first word (longest first), case-sensitive aliases, one-letter list-only names, and
    every spelling (lower case, no spaces) -> canonical name."""
    from .apply.resume_infer import SKILLS
    lower, multi, exact, letters, names = {}, {}, {}, {}, {}
    for canon, (loose, strict) in SKILLS.items():
        for a in (canon,) + tuple(loose) + tuple(strict):
            names[a.lower().replace(" ", "")] = canon
        for a in loose:
            toks = tuple(t.lower() for t in _SKILL_TOKEN_RX.findall(a))
            if len(toks) > 1:
                multi.setdefault(toks[0], []).append((toks, canon))
            elif a != a.lower():
                exact[a] = canon
            else:
                lower[a] = canon
        for a in strict:
            (letters if len(a) == 1 else exact)[a] = canon
    for v in multi.values():
        v.sort(key=lambda e: -len(e[0]))
    return lower, multi, exact, letters, names


def _in_list(text: str, toks: List[Tuple[str, int, int]], i: int) -> bool:
    """A one-letter name ("C", "R") counts only as a list item: after a separator or "and/or/in/with/of", before a separator,
    the end, or "and/or/programming/language/code"."""
    _w, start, end = toks[i]
    before = text[max(0, start - 2):start].rstrip(" ")
    after = text[end:end + 2].lstrip(" ")
    prev_ok = not before or before[-1] in ",/(|;:" or (i > 0 and toks[i - 1][0].lower() in _LIST_PREV
                                                        and toks[i - 1][2] >= start - 1)
    nxt = text[end:end + 1]
    next_ok = (not after or after[0] in ",/)|;" or (after[0] == "." and text[end + 1:end + 2] in ("", " ", "\n"))
               or (nxt == " " and i + 1 < len(toks) and toks[i + 1][0].lower() in _LIST_NEXT))
    return bool(prev_ok and next_ok and nxt not in "+#&-")


def _job_skills(text: str) -> Set[str]:
    return set(_scan(text)[0])


@functools.lru_cache(maxsize=16)
def _scan(text: str) -> Tuple[frozenset, frozenset, Dict[str, int]]:
    """(canonical names of the known skills a text names, its lower-case words, mentions per known skill and per vendor
    platform of _PLATFORM_WORDS), in one pass over its words. The counts dict is shared: do not change it."""
    lower, multi, exact, letters, _names = _vocab()
    toks = [(m.group(0), m.start(), m.end()) for m in _SKILL_TOKEN_RX.finditer(text)]
    words = frozenset(t[0].lower() for t in toks)
    out: Set[str] = set()
    counts: Dict[str, int] = {}
    i, n = 0, len(toks)
    while i < n:
        tok = toks[i][0]
        low = tok.lower()
        found, used = None, 1
        for seq, canon in multi.get(low, ()):
            k = len(seq)
            if i + k <= n and all(toks[i + j][0].lower() == seq[j] for j in range(1, k)):
                found, used = canon, k
                break
        if found is None:
            found = lower.get(low)
        if found is None and tok in exact:
            if not (i + 1 < n and toks[i + 1][0].lower() in _NOT_SKILL_NEXT and toks[i + 1][1] <= toks[i][2] + 1):
                found = exact[tok]
        if found is None and tok in letters and _in_list(text, toks, i):
            found = letters[tok]
        if found is None:
            found = _PLATFORM_WORDS.get(low)
        else:
            out.add(found)
        if found is not None:
            counts[found] = counts.get(found, 0) + 1
        i += used
    low_text = text.lower()
    for phrase, name in _PLATFORM_PHRASES.items():
        n = low_text.count(phrase)
        if n:
            counts[name] = counts.get(name, 0) + n
    return frozenset(out), words, counts


# what a description reads like, cheaply (the kept classify_by_description decides whether an unusual title is engineering at
# all): per family, (known skills, single words, phrases); a family needs FAMILY_MIN_HITS distinct cues
_FAMILY_CUES: Dict[str, Tuple[frozenset, frozenset, Tuple[str, ...]]] = {f: (frozenset(a), frozenset(b), c) for f, (a, b, c) in {
    "backend": (("java", "go", "spring", "django", "flask", "fastapi", "rails", "postgresql", "mysql", "kafka", "rabbitmq",
                 "redis", "grpc"), ("backend", "back-end", "microservice", "microservices", "server-side", "api", "apis"),
                ("back end", "distributed system", "rest api", "restful")),
    "frontend": (("react", "angular", "vue", "svelte", "next.js", "redux", "css", "html", "sass", "tailwind", "webpack"),
                 ("frontend", "front-end", "accessibility"),
                 ("front end", "user interface", "design system", "ui component", "web performance")),
    "fullstack": ((), ("fullstack", "full-stack"), ("full stack", "end-to-end features", "front-end and back-end",
                                                    "frontend and backend")),
    "data": (("spark", "hadoop", "airflow", "snowflake", "bigquery", "kafka"),
             ("etl", "elt", "dbt", "databricks", "pyspark", "redshift", "ingestion", "lakehouse"),
             ("data pipeline", "data warehouse", "data lake", "data model", "data platform", "data engineering",
              "data infrastructure", "streaming data", "batch processing")),
    "ml": (("pytorch", "tensorflow", "keras", "scikit-learn"), ("llm", "llms", "nlp", "mlops"),
           ("machine learning", "deep learning", "model training", "model serving", "computer vision", "neural network",
            "fine-tun")),
    "devops": (("kubernetes", "terraform", "ansible", "helm", "prometheus", "grafana", "jenkins", "github actions", "circleci"),
               ("sre", "devops", "observability", "on-call"),
               ("site reliability", "infrastructure as code", "ci/cd", "incident response")),
    "mobile": (("swift", "kotlin", "flutter", "dart", "react native", "objective-c"), ("ios", "android", "xcode"),
               ("mobile app",)),
    "security": ((), ("appsec", "owasp", "siem", "pentest", "pentesting"),
                 ("application security", "penetration test", "threat model", "vulnerabilit", "secure coding", "cryptograph")),
    "qa": (("selenium", "cypress"), ("qa", "sdet"),
           ("test automation", "quality assurance", "test plan", "test case", "regression test", "test framework")),
    "embedded": ((), ("firmware", "rtos", "fpga", "microcontroller", "microcontrollers", "i2c", "uart"),
                 ("embedded c", "embedded systems", "embedded software", "device driver", "linux kernel")),
}.items()}


def _family_counts(text: str) -> Dict[str, int]:
    """family -> distinct cues of that kind of work found in a text."""
    skills, words, _counts = _scan(text)
    low = text.lower()
    return {f: len(s & skills) + len(w & words) + sum(1 for p in ph if p in low) for f, (s, w, ph) in _FAMILY_CUES.items()}


def _desc_families(text: str) -> Dict[str, int]:
    """family -> distinct cues found, for the families that the description reads like (classify_by_description's rule: at
    least FAMILY_MIN_HITS cues and FAMILY_KEEP_RATIO of the strongest, at most MAX_FAMILIES)."""
    if not text.strip():
        return {}
    counts = _family_counts(text)
    top = max(counts.values())
    keep = sorted((f for f, n in counts.items() if n >= max(FAMILY_MIN_HITS, top * FAMILY_KEEP_RATIO)), key=lambda f: -counts[f])
    return {f: counts[f] for f in keep[:MAX_FAMILIES]}


def _canon(word: str) -> str:
    return _vocab()[4].get(word.lower().replace(" ", ""), word.lower().strip())


@functools.lru_cache(maxsize=64)
def _skill_sets(core: Tuple[str, ...], extra: Tuple[str, ...]) -> Tuple[Tuple[Tuple[str, str], ...], Tuple[Tuple[str, str], ...],
                                                                         frozenset, Tuple[str, ...]]:
    """(core (word, canon) pairs, other (word, canon) pairs, every canon the person has, words outside the vocabulary)."""
    known = set(_vocab()[4].values())
    core_pairs = tuple((w, _canon(w)) for w in core)
    seen = {c for _w, c in core_pairs}
    extra_pairs = []
    for w in extra:
        c = _canon(w)
        if c not in seen:
            seen.add(c)
            extra_pairs.append((w, c))
    free = tuple(dict.fromkeys(c for _w, c in core_pairs + tuple(extra_pairs) if c not in known))
    return core_pairs, tuple(extra_pairs), frozenset(seen), free


def _found(text: str, free: Tuple[str, ...]) -> Set[str]:
    out = _job_skills(text)
    for w in free:
        if _stack_rx(w).search(text):
            out.add(w)
    return out


def _credit(skill: str, have: frozenset) -> float:
    if skill in have:
        return 1.0
    return max((v for k, v in _SIBLINGS.get(skill, {}).items() if k in have), default=0.0)


def _closeness_of_skills(found: Set[str], title_found: Set[str], core: Tuple[Tuple[str, str], ...], have: frozenset) -> float:
    core_credit = sum(max([1.0 if c in found else 0.0] + [_SIBLINGS.get(s, {}).get(c, 0.0) for s in found]) for _w, c in core)
    cc = 1.0 - math.exp(-core_credit / CORE_SATURATION) if core else 0.0
    known = [s for s in found if s in _vocab()[4].values() or s in have]
    weight = {s: 2.0 if s in _LANGUAGES else 0.5 if s in _COMMON_SKILLS else 1.0 for s in known}
    total = sum(weight.values())
    jc = sum(w * _credit(s, have) for s, w in weight.items()) / total if total else 0.5
    langs = (title_found & _LANGUAGES) or (found & _LANGUAGES)
    lm = max(_credit(s, have) for s in langs) if langs else 0.5
    a, b, c = SKILL_PARTS
    if not core:
        return (b * jc + c * lm) / (b + c)
    return a * cc + b * jc + c * lm


def _stack_key(skill: str) -> str:
    """The main-stack key of a skill: a language (a framework counts for its language), a data engine or a vendor platform;
    "" for a secondary skill."""
    if skill in _LANGUAGES or skill in _DATA_STACK or skill in _PLATFORM_WORDS.values() or skill in _PLATFORM_PHRASES.values():
        return _STACK_OF.get(skill, skill)
    return _STACK_OF.get(skill, "")


def _main_stack(title: str, text: str) -> Set[str]:
    """The stack a job leads with: what its title names, else what its text names most (at least twice, and at least half as
    often as the most named); empty when nothing stands out."""
    tally: Dict[str, int] = {}
    for skill, n in _scan(title)[2].items():
        key = _stack_key(skill)
        if key:
            tally[key] = tally.get(key, 0) + n
    if tally:
        return set(tally)
    for skill, n in (_scan(text)[2].items() if text.strip() else ()):
        key = _stack_key(skill)
        if key:
            tally[key] = tally.get(key, 0) + n
    top = max(tally.values(), default=0)
    return {k for k, n in tally.items() if n >= top / 2.0} if top >= 2 else set()


def _off_stack(title: str, text: str, core: Tuple[Tuple[str, str], ...], have: frozenset) -> str:
    """The job's main stack (names joined by "/") when none of it is, or is a close sibling of, one of the person's core words
    (all their skills when they have no core words); else ""."""
    main = _main_stack(title, text)
    mine = {c for _w, c in core} or set(have)
    mine |= {_STACK_OF[c] for c in mine if c in _STACK_OF}
    if not main or not mine:
        return ""
    if max(_credit(m, frozenset(mine)) for m in main) >= 0.5:
        return ""
    return "/".join(sorted(main))


def _skill_fit(title: str, desc: Any, profile: Any) -> Tuple[float, List[str], str, str]:
    """(closeness 0..1, the person's skills the job names (core words first, as the person wrote them), note, the job's main
    stack when it is not one of the person's (_off_stack), else ""). Uses every resume skill (profile.skills) and the core words
    (profile.stack_words), which count more; no words at all is neutral. A job whose main stack is not yours keeps a low skills
    part (OFF_STACK_SKILLS) even when secondary words such as Kafka or Docker match."""
    core_words = _stack_words(profile)
    extra = _clean_words(getattr(profile, "skills", None))
    text = _as_text(desc)
    read = bool(text.strip())
    unread = "description not read yet" if desc is None else ""
    if not core_words and not extra:
        return SKILL_UNREAD, [], unread, ""
    core, others, have, free = _skill_sets(tuple(core_words), tuple(extra))
    title_found = _found(title, free)
    found = title_found | _found(text, free) if read else title_found
    hits = [w for w, c in core + others if c in found]
    off = _off_stack(title, text if read else "", core, have)
    if not read:
        close = SKILL_UNREAD
        if title_found:
            close = 0.5 * SKILL_UNREAD + 0.5 * _closeness_of_skills(title_found, title_found, core, have)
    elif not found:
        close, hits = SKILL_THIN, []
    else:
        close = _closeness_of_skills(found, title_found, core, have)
    if off:
        return min(close, OFF_STACK_SKILLS), hits, "main stack " + off + ", not one of your core skills", off
    if read and not found:
        return close, hits, "none of your skills named in the description", ""
    return close, hits, unread if not read else ("" if hits else "none of your skills named"), ""


def matched_skills(job: Any, profile: Any) -> List[str]:
    """The person's skills (core words first, then the other resume skills) that a job (a models.Job or a stored row) names."""
    return _skill_fit(str(_field(job, "title") or ""), _field(job, "description"), profile)[1]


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
    "asks 3-5 years, you have 4", "Bengaluru", "posted 2 days ago"]; the skills line (core words first, then other resume skills,
    at most EXPLAIN_SKILLS) only when the profile has skills, "description not read yet" instead when it is missing, and the
    title level only when the title states one."""
    out: List[str] = []
    title, desc = str(_field(job, "title") or ""), _as_text(_field(job, "description"))
    if _stack_words(profile) or _clean_words(getattr(profile, "skills", None)):
        hits = matched_skills(job, profile)[:EXPLAIN_SKILLS]
        if _field(job, "description") is None and not hits:
            out.append("description not read yet")
        else:
            out.append("found: " + ", ".join(hits) if hits else "none of your skills found")
    req = _required_yoe(title, desc)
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
