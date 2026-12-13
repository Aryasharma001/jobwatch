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
domain signal lies outside the profile's domains into stretch. Standard library only.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional, Set, Tuple

from . import domains as _domains
from .models import FAMILIES, Fit, Job, Profile

__all__ = ["score", "job_domain_strengths", "parse_required_yoe", "title_level", "title_families", "is_engineering_title",
           "parse_posted", "location_variants", "TIER_RANK"]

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


# --------------------------------------------------------------------------------------------------- required years parse
_NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "twelve": 12, "fifteen": 15}
_NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"
_YOE_RX = re.compile(r"(?<![\w.,$/])" + _NUM + r"(?:\s*\(\d{1,2}\))?\s*(\+|plus)?\s*(?:(?:-|–|—|to)\s*" + _NUM +
                     r")?\s*(\+|plus)?\s*(?:(?:or more|and above|and up|and over)\s+)?(?:years?|yrs?)\b", _I)
_EXPERIENCE_CTX_RX = re.compile(r"experience|experienced|\bexp\b|hands[- ]on|background|track record|worked|working", _I)
# company-history phrases: "over 10 years in business", "founded 15 years ago", "we have 20 years of experience serving ..."
_HISTORY_AFTER_RX = re.compile(r"^\W*(?:in business|of history|ago\b|in operation|of operations?|old\b|of (?:innovation|growth|excellence|"
                               r"success|service)|and counting|in the making|of experience (?:serving|delivering|helping))", _I)
_HISTORY_BEFORE_RX = re.compile(r"(?:\bwe(?:'ve| have| are| has)\b|\bcompany has\b|\bour company\b|for over|for more than|for the past|"
                                r"for nearly|\bfounded\b|\bestablished\b|\bincorporated\b|\bsince\b)\W[^.;]{0,50}$", _I)
_OPTIONAL_BEFORE_RX = re.compile(r"(?:preferred|nice to have|bonus|\bplus\b|ideally|desired|good to have)\W[^.;\n]{0,40}$", _I)
_UPTO_BEFORE_RX = re.compile(r"(?:up ?to|less than|under|fewer than|max(?:imum)?(?: of)?)\s*$", _I)


def _to_int(s: str) -> int:
    return int(s) if s.isdigit() else _NUMWORDS[s.lower()]


def parse_required_yoe(text: str) -> Optional[Tuple[int, Optional[int]]]:
    """Years of experience a posting asks for: (min, max_or_None). '2+ years of experience' -> (2, None), '2-4 years' -> (2, 4),
    'minimum of 5 years' -> (5, None). Ignores optional ('preferred') mentions and company-history phrases."""
    if not text:
        return None
    for m in _YOE_RX.finditer(text):
        lo = _to_int(m.group(1))
        if lo > 25:
            continue
        hi = _to_int(m.group(3)) if m.group(3) else None
        before = text[max(0, m.start() - 70): m.start()]
        after = text[m.end(): m.end() + 45]
        ctx = text[max(0, m.start() - 100): m.end() + 100]
        if not _EXPERIENCE_CTX_RX.search(ctx):
            continue
        if _HISTORY_AFTER_RX.search(after) or _HISTORY_BEFORE_RX.search(before) or _OPTIONAL_BEFORE_RX.search(before):
            continue
        if _UPTO_BEFORE_RX.search(before):
            return 0, lo
        if hi is not None and hi < lo:
            hi = None
        return lo, hi
    return None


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
    """Best-effort posted-date parse (ISO, epoch seconds/ms, RFC 2822). Returns a naive datetime or None."""
    s = (text or "").strip()
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    try:
        if m:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if s.isdigit() and len(s) in (10, 13):
            return datetime.fromtimestamp(int(s) / (1000 if len(s) == 13 else 1), tz=timezone.utc).replace(tzinfo=None)
        d = parsedate_to_datetime(s)
        return d.replace(tzinfo=None) if d else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _recency(posted: str) -> float:
    d = parse_posted(posted)
    if d is None:
        return 0.3
    days = (datetime.now() - d).days
    return 1.0 if days <= 0 else max(0.0, 1.0 - min(days, 60) / 60.0)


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


def score(job: Job, profile: Profile, company_domains: Optional[Dict[str, Dict[str, float]]] = None) -> Fit:
    """Fit of one job. `company_domains` maps company name -> {domain: strength} (see engine.company_domain_map); domains only
    change the result when profile.domain_mode is prefer/focus and profile.domains is non-empty."""
    title = job.title or ""
    fams = title_families(title)
    if not fams:
        return Fit(tier="excluded", score=0, reasons=["not a software engineering role"])
    yoe = float(profile.yoe)
    level = title_level(title)
    desc = job.description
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
        if s_lo <= yoe <= s_hi:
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
    floor, span = _BANDS[tier]
    final = floor + int(round(max(0.0, min(1.0, closeness)) * span))

    reasons = list(dict.fromkeys(hard + list(soft.values()) + good))
    return Fit(tier=tier, score=final, level=level, families=list(fams), required_yoe=req_lo, reasons=reasons,
               needs_description=(desc is None and not hard), domains=_domains.top_domains(dstr, 2))
