"""Plain question wordings the resolver answers from the owner's own data, and the gate for the owner's own texts.

`stated_years`: the years the owner stated in "Years with each skill" for a plain years-with-one-technology wording (resolver
rung 4b). `plain_skill_question`: the whole label is such a wording about one skill. `sensitive`: the wording or a choice
touches pay, work authorisation, residence, age, demographics, health, family, criminal or legal matters, identity numbers,
contact details, relationships with the employer, consents or declarations (resolver._own_text never fills those). Every
function is pure code over the question and the answers bank and never raises.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Optional, Sequence, Tuple

from .. import record
from . import places, resolver
from .forms import Question


_CHOICE = ("select", "multiselect", "bool")
# resolver.learn_block reasons that make a question sensitive.
_SENSITIVE = ("demographic question", "legal, work authorisation or identity question", "consent or declaration",
              "pay question", "question about relationships with the employer", "legal question, attestation or signature")
_LABEL_RES = ("_EEO_RE", "_TRUTH_RE", "_IDENTITY_RE", "_PAY_RE", "_FOREIGN_PAY_RE", "_ADULT_RE", "_RELATION_RE", "_NOT_ME_RE",
              "_LEGAL_RE", "_SUBSTANTIVE_CONSENT_RE", "_SANCTIONS_RE", "_STATUS_Q_RE")
_ALL_RES = ("_EEO_RE", "_TRUTH_RE", "_MARKETING_RE", "_ACCOMMODATION_RE")
# Never asked, whatever else the wording says (label and every option): pay, work authorisation, age and demographics,
# health and family, criminal and legal matters, identity numbers, contact details and places, relationships with an
# employer, consents and declarations, notice and start dates.
_DENY_RE = re.compile("|".join((
    r"\b(?:ctc|lpa|lakhs?|lacs?|crores?|salar\w*|stipends?|earnings?|income|wages?|remuneration|compensation|comp|pay|paid|"
    r"hikes?|increments?|bonus\w*|equity|stocks?|esops?|rsus?|incentives?|in[- ]hand|take[- ]home|packages?|offers?|offered|"
    r"per (?:annum|month|hour|year|day)|hourly|day rate|daily rate|billing rate|rate per|reimburs\w*|allowances?|benefits?|"
    r"assistance|rupees?|inr|usd|eur|gbp|dollars?|euros?|pounds?|cost to company)\b|[\u20b9$\u20ac\u00a3\u00a5]|\brs\.?\s*\d|"
    r"\d\s*k\b|\bfixed\s*(?:\+|and|&|pay|component|salary|part)|\bvariable\s*(?:pay|component|part)",
    r"\b(?:visas?|sponsor\w*|citizen\w*|nationalit\w*|green ?cards?|h-?1b|h1-?b|l-?1[ab]?|opt|cpt|ead|o-?1|e-?3|f-?1|j-?1|"
    r"immigra\w*|permanent residen\w*|residen\w*|work permits?|permits?|authori[sz]\w*|eligib\w*|right to work|"
    r"u\.?s\.? persons?|export\w*|itar|clearances?|passports?|restrict\w*)\b",
    r"\b(?:age|aged|how old|years old|birth\w*|born|dob|d\.o\.b|gender|sex|sexual\w*|pronouns?|ethnic\w*|racial|religio\w*|"
    r"caste|tribes?|disab\w*|handicap\w*|veterans?|military|armed forces|pregnan\w*|maternity|paternity|marital|married|"
    r"marriage|spouse|husband|wife|children|child|kids|famil(?:y|ies)|parents?|father\w*|mother\w*|maiden|health|medical|"
    r"medication|illness|disease|smok\w*|tobacco|alcohol|drink\w*|drugs?|allerg\w*|vaccin\w*|covid|blood|weight|height|"
    r"lgbt\w*|transgender|orientation|minorit\w*|underrepresented|diversity|eeo\w*|equal opportunity|accommodat\w*)\b",
    r"\b(?:criminal|crimes?|convict\w*|felon\w*|misdemeanou?rs?|arrest\w*|offen[cs]es?|police|courts?|jail|prison|parole|"
    r"probation|lawsuits?|litigation|sued|bankrupt\w*|credit (?:check|score|history)|background (?:check|verification|"
    r"screening|investigation)|non-?compete|non-?solicit|terminat\w*|dismiss\w*|fired|resign\w*|political|politics|"
    r"party member|unions?|government official|public official|sanction\w*|debar\w*)\b",
    r"\b(?:pan|aadhaa?r|ssn|social security|national id|uan|voter|tax|taxes|tin|gst|licen[cs]es?|ids?|identification|"
    r"identity)\b",
    r"\b(?:names?|address\w*|pin ?codes?|zip|postal|postcode|phone|mobile|telephone|whatsapp|telegram|skype|wechat|e-?mails?|"
    r"contacts?|emergency|linkedin|github|gitlab|twitter|instagram|facebook|social media|urls?|websites?|portfolio|links?|"
    r"handles?|locations?|cit(?:y|ies)|countr(?:y|ies)|located|live in|live near|living in|hometown|native place|domicile|"
    r"nearest)\b",
    r"\b(?:employ\w*|interview\w*|applied (?:to|with|for|before|here|previously)|previously applied|referr\w*|referral\w*|"
    r"recruiters?|relatives?|friends?|related to|relationship\w*|know anyone|know someone|know any|acquaint\w*|connections?|"
    r"former|previous employer|current employer|current company|rehire|alumn\w*)\b",
    r"\b(?:consent\w*|agree\w*|acknowledg\w*|attest\w*|certif\w*|declar\w*|signatures?|sign|signed|signing|confirm\w*|"
    r"understand that|i understand|i have read|privacy|terms|polic(?:y|ies)|accurate|truthful|true|correct|permission\w*|"
    r"waive\w*)\b",
    r"\b(?:notice|start date|starting date|joining date|join(?:ing)? (?:time|period)|when can you (?:join|start)|how soon|"
    r"available from|availability date|last working|serving|relieving|buy-?out|leaving|left|gaps?|vehicle|own a car)\b")), re.I)
_KNOWS_RE = re.compile(r"\b(?:anyone|anybody|someone|somebody|people|person)\b[^?]*\b(?:works?|working|employed)\b", re.I)
_EMPLOYER_REL_RE = re.compile(r"\b(?:worked|working|employed|been|interned|contracted)\b[^?]{0,30}\b(?:here|for us|with us|"
                              r"at us|(?:our|the|this) (?:company|organi[sz]ation|team|firm|group|business))\b|"
                              r"\bdo you (?:currently )?work (?:here|for us|with us)\b|"
                              r"\b(?:intern\w*|payroll|part of) (?:with us|for us|at us|our|this|the company)\b", re.I)
_LIVES_RE = re.compile(r"\b(?:reside\w*|resident|residing|residence)\b|"
                       r"\b(?:live|living|located|based)\s+(?:in|at|near|within|out of)\b|"
                       r"\bwhere\s+(?:do|are)\s+you\s+(?:currently\s+)?(?:live|living|located|based)\b", re.I)
# More sensitive families, in the wordings the safety reviews found: pay in any words, work
# authorisation and residence, origin and home language, age and its proxies, disability and care, social background,
# religion, race, pronouns and orientation, veterans, criminal and legal terms, how a job ended or a gap in work.
_FAMILY_RE = re.compile("|".join((
    r"\b(?:ectc|cctc|ote|base|figure|numbers?|range|gross|net (?:pay|salary|income)|annual\w*|yearly|monthly|total rewards|"
    r"total cash|cash|remunera\w*|sueldo|salario|gehalt|lohn|verdienst|how much|expect\w*|fixed|budget)\b",
    r"\d\s*l\b|\d{1,3}(?:,\d{2,3})+|\d{5,}",
    r"\b(?:work(?:ing)? rights|work pass|blue card|tn|ep|s pass|e-?verify|settled|pre-settled|euss|ilr|indefinite leave|oci|"
    r"pr (?:holder|status|card)|(?:australian|canadian|nz|uk|us) pr|are you (?:a |an )?pr|tss|482|dependent|stamp|"
    r"petition\w*|paperwork|lived|neighbou?rhood|grew up|originally|where are you from|native (?:language|speaker|place|of)|"
    r"first language|mother tongue|at home|home language|gov|govcloud|us-gov|government|federal|public sector)\b",
    r"\b(?:where|area|place of)\b[^?]{0,30}\bstay|\bstay(?:ing)? (?:in|at)\b",
    r"\b(?:over|under|above|below|older than|younger than)\s+\d{2}\b|\b(?:attain\w*|age of) majority\b|\bare you a minor\b|"
    r"\b(?:what|which) year\b|\byear of (?:graduat\w*|passing|birth|completion|study)|\b(?:graduation|passing) year\b|"
    r"\bpassed out\b|\b(?:10th|12th|tenth|twelfth|hsc|ssc|matric\w*|schools?|schooling)\b",
    r"\b(?:challenged|abled|divyang|pwd|neurodiverg\w*|neurodivers\w*|autis\w*|adhd|dyslex\w*|carers?|care ?givers?|"
    r"caring for|dependants?|first[- ]generation|meals|socio\w*|low[- ]income|(?:social|economic|middle|working) class|"
    r"economic\w*|deprived|privilege\w*|describes? you|identify as|how do you identify|self[- ]identif\w*)\b",
    r"\b(?:hindu\w*|muslim\w*|islam\w*|christian\w*|catholic\w*|protestant\w*|sikh\w*|jain\w*|buddhis\w*|jew\w*|parsi|"
    r"zoroastrian\w*|atheis\w*|agnostic|church\w*|mosque\w*|temples?|gurdwara\w*|synagogue\w*|asian|black|white|hispanic|"
    r"latin[oax]\w*|races?|caucasian|african|indigenous|aboriginal|first nations|pacific islander|two or more|he/him|"
    r"she/her|they/them|straight|gay|lesbian|bisexual|queer|heterosexual|homosexual|asexual|pansexual|vets?|"
    r"ex-servicem\w*|servicem\w*)\b",
    r"\b(?:guilty|plead\w*|charged|charges|charge ?sheet|fir|oath|sworn|swear|perjury|penalty|bond|bonded|lock-?in|clause|"
    r"commitment|service agreement|non[- ]?compete|date of joining|doj|unemploy\w*|out of work|career break|break in|"
    r"breaks?|sabbatical|let go|laid off|lay-?offs?|redundan\w*|last job|since your last|between jobs|currently working|"
    r"currently employed|are you working)\b")),
    re.I)
_COUNTRY_CODE_RE = re.compile(r"(?<![\w.])(?:US|U\.S\.(?:A\.)?|USA|UK|U\.K\.|UAE|EU)(?![\w])")    # as written: "us" is a word
_RANGE_RE = re.compile(r"(\d{1,3})\s*(?:-|to|\u2013|\u2014)\s*(\d{1,3})")
_AGE_OPT_RE = re.compile(r"\b(?:under|below|over|above|less than|more than)\s*1[6-9]\b|\b1[6-9]\s*(?:\+|or (?:older|over|more))",
                         re.I)


def _initials(text: str) -> str:
    """"C.T.C", "E.C.T.C", "C-T-C" as one word."""
    return re.sub(r"(?<![a-z])((?:[a-z][.\-]){1,5}[a-z])(?![a-z])", lambda m: re.sub(r"[.\-]", "", m.group(1)), text)


def _age_options(options: Sequence[str]) -> bool:
    """The choices are age bands or calendar years: two or more number ranges all from 16 up, an under / over 18 choice,
    or a year."""
    lows = [int(m.group(1)) for m in (_RANGE_RE.search(o) for o in options) if m]
    return (len(lows) >= 2 and min(lows) >= 16) or any(_AGE_OPT_RE.search(o) or re.search(r"\b(?:19|20)\d{2}\b", o)
                                                       for o in options)


def _names_company(label: str, company: str) -> bool:
    """The wording names the asking company (its name, or its first word of three letters or more)."""
    words = norm(resolver._COMPANY_SUFFIX_RE.sub(" ", norm(company))).split()
    if not words:
        return False
    low = " %s " % norm(label)
    return " %s " % " ".join(words) in low or (len(words[0]) >= 3 and " %s " % words[0] in low)


def _as_dict(question: Any) -> Dict[str, Any]:
    if isinstance(question, dict):
        return {"label": question.get("label"), "kind": question.get("kind"), "options": question.get("options")}
    return {"label": getattr(question, "label", ""), "kind": getattr(question, "kind", ""),
            "options": getattr(question, "options", None)}


# ------------------------------------------------------------------------------------------------------------- shapes
# The plain wordings the owner's skill years answer, each a whole wording with one known technology {X}
# (resume_infer.SKILLS, canon or alias). A level in one is recognised only to be left alone.
_X = r"(?P<x>[a-z0-9+#./ -]{1,40}?)"
_OF = r"(?: (?:professional|hands-on|relevant|work|working|commercial|industry|practical))?"


def _shapes(*pats: str) -> Tuple["re.Pattern[str]", ...]:
    return tuple(re.compile(p.replace("{X}", _X).replace("{OF}", _OF)) for p in pats)


_YEARS_SHAPES = _shapes(
    r"(?:how many |number of |total )?(?:years|yrs|months)(?: of)?{OF} (?:experience|exp)(?: do you have| have you got)? "
    r"(?:with|in|using|on) {X}(?: do you have)?",
    r"how many (?:years|yrs|months)(?: of{OF} experience)? (?:do you have|have you had|have you worked|have you used|"
    r"have you been working|have you been using)(?: (?:with|in|using|on))? {X}",
    r"(?:how many )?(?:years|yrs|months) (?:of )?{X}(?: experience)?(?: do you have)?",
    r"(?:years of )?experience (?:with|in|using) {X} \((?:in )?(?:years|yrs|months)\)",
    r"{X}(?: experience)? \((?:in )?(?:years|yrs|months)\)",
    r"(?:total )?(?:years of )?experience (?:with|in) {X} in (?:years|months)",
    r"how long have you (?:used|worked with|worked in|been using|been working with|programmed in|coded in) {X}")
# "Do you have 3+ years of experience with X?": the only threshold wordings the owner's skill years answer (resolver rung 4b).
_THRESHOLD_SHAPES = _shapes(
    r"(?:do you have |have you got )?(?:at least |more than |over |greater than |exceeding |in excess of |a minimum of )?"
    r"\d{1,2}\+? (?:years?|yrs?)(?: of)?{OF}(?: experience)? (?:with|in|using) {X}",
    r"(?:do you have |have you got )?(?:at least |more than |over |greater than |exceeding |in excess of |a minimum of )?"
    r"\d{1,2}\+? (?:years?|yrs?) of {X}(?: experience)?")
_YESNO_SHAPES = _shapes(
    r"(?:do you have|have you had|have you got|do you possess)(?: any)?(?: (?:professional|hands-on|prior|previous|commercial|"
    r"practical|working|production))? (?:experience|exp|knowledge|expertise) (?:with|in|of|using|on|working with) {X}",
    r"have you (?:ever )?(?:used|worked with|worked on|worked in|built with|developed with|developed in|programmed in|"
    r"coded in) {X}",
    r"are you (?:familiar|comfortable) (?:with|in|using) {X}",
    r"(?:(?:hands-on|prior|professional|production|any) )?experience (?:with|in|using) {X}",
    r"{X} experience",
    r"do you (?:know|use) {X}")
_LEVEL_SHAPES = _shapes(
    r"(?:how would you )?(?:rate|rating|level|proficiency|skill level|expertise|experience level|level of (?:experience|"
    r"expertise|proficiency|knowledge|skill|familiarity))(?: of)?(?: your(?:self)?)?(?: (?:proficiency|expertise|experience|"
    r"skill|skills|knowledge|level|familiarity))?(?: (?:with|in|of|on|using|for|at))? {X}",
    r"{X} (?:proficiency|skill level|level|expertise|experience level|knowledge)(?: level)?",
    r"how (?:proficient|experienced|comfortable|familiar|skilled|strong) are you (?:with|in|using|at) {X}",
    r"(?:your )?(?:proficiency|expertise|skill level|level) (?:in|with) {X}")
_LEVEL_WORDS = frozenset(("none", "no experience", "no knowledge", "beginner", "basic", "novice", "elementary", "entry",
                          "entry level", "junior", "intermediate", "mid", "mid level", "middle", "competent", "proficient",
                          "advanced", "expert", "master", "working knowledge", "familiar", "some experience", "limited",
                          "limited experience", "good", "very good", "excellent", "strong", "aware", "fundamental awareness"))


def _label(text: Any) -> str:
    s = resolver._norm_label(str(text or "")).replace("\u2019", "'").replace("\u2018", "'")
    s = re.sub(r"\((?:optional|required)\)", " ", s)
    return re.sub(r"\s+", " ", re.sub(r"[\s?.!]+$", "", s)).strip()


# Names resume_infer.SKILLS files under one technology that answers keep apart: AngularJS is not Angular, Spring Boot not
# Spring, PySpark not Spark, ASP.NET not .NET (a stated "Angular: 4" never answers an AngularJS question, and the other way).
_DISTINCT = {"angularjs": "angularjs", "spring boot": "spring boot", "pyspark": "pyspark", "asp.net": "asp.net"}


def _tech(x: Any) -> str:
    """The known technology (resume_infer.SKILLS canon, or a _DISTINCT name) `x` names, as a whole name; "" for anything
    else."""
    from . import resume_infer
    x = re.sub(r"^(?:the|a|an)\s+", "", re.sub(r"\s+", " ", str(x or "").strip().lower()))
    if x in _DISTINCT:
        return _DISTINCT[x]
    hit = resume_infer._SKILL_NAMES.get(x, "")
    if not hit:
        m = re.fullmatch(r"(.+?)\s*\((.+)\)", x)
        if m and resume_infer._SKILL_NAMES.get(m.group(1).strip()) == resume_infer._SKILL_NAMES.get(m.group(2).strip()):
            hit = resume_infer._SKILL_NAMES.get(m.group(1).strip(), "")
    return hit


def _opt(o: Any) -> str:
    return re.sub(r"\s+", " ", str(o or "").strip().lower()).rstrip(".")


def stated_years(label: Any, answers: Any, threshold: bool = False) -> Optional[Tuple[str, float]]:
    """(technology, years) for a plain years-with-one-technology wording (_YEARS_SHAPES, or with `threshold`
    _THRESHOLD_SHAPES) whose technology the owner stated in skill_years (above 0, at most the total experience + 1, _DISTINCT
    names apart: skill_years); None for anything else (resolver rung 4b). Never raises."""
    try:
        s = _label(label)
        for rx in _THRESHOLD_SHAPES if threshold else _YEARS_SHAPES:
            m = rx.fullmatch(s)
            tech = _tech(m.group("x")) if m else ""
            if tech:
                years = skill_years(answers).get(tech)
                return (tech, years) if years else None
        return None
    except Exception:
        return None


def plain_skill_question(label: Any, skill: str, threshold: bool = False) -> bool:
    """The whole label is a plain years-with-one-technology wording (_YEARS_SHAPES; with `threshold`, "Do you have 3+ years
    of experience with X?", _THRESHOLD_SHAPES) about `skill` (a SKILLS canon or a name the owner declared). Never raises."""
    try:
        s = _label(label)
        for rx in _THRESHOLD_SHAPES if threshold else _YEARS_SHAPES:
            m = rx.fullmatch(s)
            if m:
                x = re.sub(r"\s+", " ", m.group("x")).strip()
                if _tech(x) == skill or x == skill:
                    return True
        return False
    except Exception:
        return False


def _level_opt(o: str) -> bool:
    o = _opt(o)
    if o in _LEVEL_WORDS:
        return True
    m = re.fullmatch(r"(\d{1,2})(?:\s*/\s*(?:5|10))?(?:\s*[-\u2013:(]\s*([a-z ]+?)\)?)?", o)
    return bool(m) and int(m.group(1)) <= 10 and (not m.group(2) or m.group(2).strip() in _LEVEL_WORDS)


def _named(shapes: Sequence["re.Pattern[str]"], s: str) -> str:
    for rx in shapes:
        m = rx.fullmatch(s)
        if m and _tech(m.group("x")):
            return _tech(m.group("x"))
    return ""


def _money(text: str) -> bool:
    found, dollar = places.currencies_in(text)
    return bool(found or dollar or resolver._LPA_RE.search(text) or resolver._PAY_RE.search(text)
                or resolver._FOREIGN_PAY_RE.search(text))


def sensitive(question: Any, company: str = "") -> bool:
    """The wording or a choice touches a sensitive family (_DENY_RE; money in any currency; what the application log hides as
    sensitive) or anything the resolver treats as sensitive (learn_block's sensitive reasons, the classifiers behind
    _reuse_class "", declines, residence, knowing someone). Also the gate for the owner's own texts (resolver._own_text).
    Never raises: anything unexpected is sensitive."""
    try:
        q = _as_dict(question)
        label = q["label"] if isinstance(q["label"], str) else ""
        options = [str(o) for o in q["options"] or []]
        kind = str(q["kind"] or "text")
        low = _initials(resolver._norm_label(label))
        s = _label(label)
        if options and all(_level_opt(o) for o in options) and (_named(_LEVEL_SHAPES, s) or _one_tech(label)) \
                and not re.search(r"\b(?:hour\w*|daily|day|per|salary|pay|ctc|charge)\b", low):
            label = low = re.sub(r"\b(?:rate|rating)\b", "level", low)     # "rate your Python": a level, not a pay rate
        tech_q = bool(_named(_YESNO_SHAPES, s) or _named(_YEARS_SHAPES, s))   # "worked with Rust": no employer
        if _DENY_RE.search(low) or _FAMILY_RE.search(low) or _money(low) or record.sensitive_category(label) \
                or _place_in(label) or _COUNTRY_CODE_RE.search(label):
            return True
        if any(_DENY_RE.search(o) or _FAMILY_RE.search(_initials(o.lower())) or _money(o) or record.sensitive_category(o)
               or _place_in(o) or _COUNTRY_CODE_RE.search(o) for o in options) or _age_options(options):
            return True
        if _names_company(label, company) and (kind in _CHOICE or re.search(
                r"\b(?:worked|working|employed|intern\w*|been|years|before|past|previous\w*|ever|currently)\b", low)):
            return True         # "Are you currently working at Acme?" asked by Acme Corp; "Why Acme?" is no relationship
        if kind in _CHOICE and re.search(r"\b(?:us|our|we)\b", low):
            return True
        everything = low + " " + " ".join(options).lower()
        reason = resolver.learn_block(Question(label=label, required=True, kind="text", options=options), company)
        if reason in _SENSITIVE and not (tech_q and reason == "question about relationships with the employer"):
            return True
        if any(getattr(resolver, n).search(low) for n in _LABEL_RES if not (tech_q and n == "_RELATION_RE")) \
                or any(getattr(resolver, n).search(everything) for n in _ALL_RES):
            return True
        return bool(resolver.DECLINE_RE.search(" ".join(options)) or resolver._work_auth_q(low) or _LIVES_RE.search(low)
                    or _KNOWS_RE.search(low) or _EMPLOYER_REL_RE.search(low))
    except Exception:
        return True


def _one_tech(label: Any) -> str:
    """The one known technology a question names (_tech; a _DISTINCT name stays apart), else ""."""
    from . import resume_infer
    s = _label(label)
    for d in _DISTINCT:
        if re.search(r"(?<![\w.])%s(?![\w+#])" % re.escape(d), s):
            return _DISTINCT[d]
    found = resume_infer._skills_in_label(s)
    return found[0] if len(found) == 1 else ""


_STATES = ("karnataka|maharashtra|kerala|tamil nadu|telangana|andhra pradesh|gujarat|rajasthan|punjab|haryana|uttar pradesh|"
           "west bengal|madhya pradesh|bihar|odisha|goa|assam|california|texas|washington|new york|massachusetts|ontario|"
           "british columbia|new south wales|victoria|bavaria")


def _place_in(text: str) -> bool:
    from . import resume_infer
    return bool(resume_infer._PLACE_RX.search(text) or re.search(r"\b(?:%s)\b" % _STATES, text, re.I))


def _declared(text: Any) -> Dict[str, Tuple[float, str]]:
    """The owner's skill_years lines for known technologies -> {technology (_tech, so _DISTINCT names stay apart): (years,
    the name as the owner wrote it)}; only lines resume_infer.parse_skill_years accepts or rejects as the same technology."""
    from . import resume_infer as R
    out: Dict[str, Tuple[float, str]] = {}
    years = R.parse_skill_years(text)[0]
    for line in re.split(r"[\n;]", str(text or ""))[:200]:
        m = R._SKILL_YEARS_LINE.fullmatch(line.strip())
        if not m:
            continue
        written = " ".join(m.group(1).split())
        tech = _tech(written)
        if tech and R._SKILL_NAMES.get(written.lower(), "") in years and tech not in out and float(m.group(2)) <= 60:
            out[tech] = (float(m.group(2)), written)
    return out


def _yoe(answers: Any) -> Optional[float]:
    v = answers.get("yoe") if isinstance(answers, dict) else None
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def skill_years(answers: Any) -> Dict[str, float]:
    """The owner's "Years with each skill" for known technologies -> years, in their order: above 0 and at most the total
    experience + 1 (others are dropped). Never raises (empty)."""
    try:
        a = answers if isinstance(answers, dict) else {}
        yoe = _yoe(a)
        return {c: y for c, (y, _w) in _declared(a.get("skill_years")).items() if y > 0 and (yoe is None or y <= yoe + 1)}
    except Exception:
        return {}


def norm(text: Any) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", str(text or "")) if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()
