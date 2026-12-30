"""Jobs found on the web: a search result that links to one posting on a job site jobwatch never reads (LinkedIn, Naukri,
Indeed, Glassdoor, Instahyre, Wellfound, Cutshort; _common.OFF_LIMITS).

Pure, no I/O. The job is built only from the text the person's own browser showed on the results page: title, company and place
are read from the result's title (and the place from its snippet when the title has none). Its link is the result's link, which
the person opens on that site. Search pages, profiles, company pages and every other link of those sites are not jobs (None).
"""
from __future__ import annotations

import re
from typing import Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from jobwatch import matching
from jobwatch.models import Job
from jobwatch.sources._common import off_limits_site

SOURCE = "web"
MAX_TEXT = 300
MAX_TITLE = 200
MAX_NAME = 120

_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
_SITE_WORD = r"(?:linkedin|naukri(?:\.com)?|indeed(?:\.com)?|glassdoor|instahyre|wellfound|angellist|cutshort(?:\.io)?)"
_SITE_PART = re.compile(r"^(?:(?:jobs?\s+(?:on|at|via)\s+)?%s(?:\s+jobs?)?)$" % _SITE_WORD, re.I)
_SEP = re.compile(r"\s+[-\u2013\u2014|\u00b7\u2022]\s+|\s*\|\s*")
_ELLIPSIS = re.compile(r"\s*(?:\.{3}|\u2026)\s*$")
_PREFIX = re.compile(r"^(?:(?:job details|jobs?)\s*:\s*|(?:(?:we(?:'re|\u2019re| are)|now)\s+hiring(?:\s+for)?\s*:?|"
                     r"hiring\s*:)\s*(?:an?\s+)?)", re.I)
_EXPERIENCE = re.compile(r"^(?:exp(?:erience)?\s*:?\s*)?\d+(?:\.\d+)?\s*(?:\+|(?:-|\u2013|to)\s*\d+(?:\.\d+)?)?\s*"
                         r"(?:yrs?|years?)\b.*$|^fresher\b.*$", re.I)
_NOISE = re.compile(r"^(?:full[- ]?time|part[- ]?time|permanent|contract(?:ual)?|internship|hybrid|on[- ]?site|in[- ]office|"
                    r"work from office|apply(?: now)?|easy apply|actively hiring|urgent(?:ly)? hiring|new|promoted|"
                    r"\d+\+? (?:applicants?|openings?)|(?:posted )?\d+\+? (?:hours?|days?|weeks?|months?) ago)$", re.I)
_PAY = re.compile(r"\u20b9|\$|\u20ac|\u00a3|\b(?:lpa|lacs?|lakhs?|ctc|salary|per (?:annum|month)|p\.a\.)\b", re.I)
_JUNK_TITLE = re.compile(r"^(?:jobs?|job details|careers?|log ?in|sign ?up|join(?: now)?|apply(?: now)?|home|search|"
                         r"page not found|%s)$" % _SITE_WORD, re.I)
_HIRING = re.compile(r"^(?P<company>.+?)\s+(?:is\s+)?(?:now\s+)?hiring(?:\s+for)?\s*:?\s+(?:an?\s+)?(?P<rest>.+)$", re.I)
_IN_AT = re.compile(r"^(?P<title>.+?)\s+jobs?\s+in\s+(?P<a>.+?)\s+at\s+(?P<b>.+)$", re.I)
_AT = re.compile(r"^(?P<title>.+?)\s+(?:(?:job|role|position|opening|vacancy)\s+)?(?:at|@)\s+(?P<rest>.+)$", re.I)
_IN = re.compile(r"^(?P<title>.+?)\s+jobs?\s+in\s+(?P<place>.+)$", re.I)
_LOCATION = re.compile(r"\blocations?\s*[:\-]\s*([^.|\u00b7\u2022;]{2,80})", re.I)
_SNIPPET_SPLIT = re.compile(r"\s+[\u00b7\u2022|]\s+|\.\s+|\s+-\s+")


def _text(v, cap: int = MAX_TEXT) -> str:
    return re.sub(r"\s+", " ", _CTRL.sub(" ", str(v or "")[:cap * 2])).strip()[:cap]


def _countries() -> frozenset:
    names = set(getattr(matching, "_COUNTRIES", {}).values()) | set(getattr(matching, "_REGIONS", {}).values())
    return frozenset(names)


def known_place(text: str) -> bool:
    """True when `text` names a place matching knows: a city, state, country, region or Remote."""
    facets = matching.place_facets(text)
    places = _countries()
    return any(f.startswith("Remote") or f in places for f in facets) or (not places and len(facets) > 1)


# --------------------------------------------------------------------------------------------------------- links
def _seg(path: str):
    return [s for s in unquote(path).split("/") if s]


def job_ref(url: str) -> Optional[Tuple[str, str, str]]:
    """(site name, token, posting id) when `url` is one posting on a site jobwatch never reads, else None (its search and
    listing pages, profiles, company pages, short links, and every link of other sites)."""
    try:
        p = urlsplit(str(url or "").strip())
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not host:
        return None
    site = off_limits_site(host)
    if not site:
        return None
    seg, qs = _seg(p.path), parse_qs(p.query)
    path = "/" + "/".join(seg)
    ident = ""
    if site == "LinkedIn":
        m = re.search(r"/jobs/view/(?:[^/]*?-)?(\d{6,})$", path)
        ident = m.group(1) if m else ""
    elif site == "Naukri":
        m = re.fullmatch(r"/job-listings-[^/]*?(\d{6,})", path)
        ident = m.group(1) if m else ""
    elif site == "Indeed":
        jk = qs.get("jk", [""])[0]
        m = re.search(r"/cmp/[^/]+/jobs/[^/]*?([0-9a-f]{16})$", path)
        ident = jk if re.fullmatch(r"[0-9A-Za-z]{4,32}", jk) else (m.group(1) if m else "")
    elif site == "Glassdoor":
        if seg[:1] == ["job-listing"] and len(seg) >= 2:
            jl = qs.get("jl", [""])[0]
            ident = jl if jl.isdigit() else re.sub(r"\.html?$", "", seg[-1])
    elif site == "Instahyre":
        m = re.fullmatch(r"/job-(\d+)-[^/]+", path)
        ident = m.group(1) if m else ""
    elif site == "Wellfound":
        m = re.search(r"/jobs/(\d+)(?:-[^/]*)?$", path)
        ident = m.group(1) if m else ""
    elif site == "Cutshort":
        m = re.fullmatch(r"/job/([\w-]+)", path)
        ident = m.group(1).rsplit("-", 1)[-1] if m else ""
    ident = ident[:80]
    return (site, site.lower(), ident) if ident else None


# --------------------------------------------------------------------------------------------------------- text
def _split_in(text: str, trust: bool = False) -> Tuple[str, str]:
    """'Backend Engineer in Bengaluru, Karnataka' -> ('Backend Engineer', 'Bengaluru, Karnataka'), at the last ' in ' that is
    followed by a known place (any place when `trust`)."""
    parts = re.split(r"\s+in\s+", text, flags=re.I)
    for i in range(len(parts) - 1, 0, -1):
        place = " in ".join(parts[i:])
        if trust or known_place(place):
            return " in ".join(parts[:i]), place
    return text, ""


def _clean_parts(title: str):
    t = _PREFIX.sub("", _ELLIPSIS.sub("", _text(title)))
    parts = [x.strip(" ,:;") for x in _SEP.split(t)]
    return [x for x in parts if x and not _SITE_PART.match(x) and not _EXPERIENCE.match(x) and not _NOISE.match(x)
            and not _PAY.search(x)]


def _snippet_place(snippet: str) -> str:
    s = _text(snippet)
    m = _LOCATION.search(s)
    if m and known_place(m.group(1)):
        return m.group(1).strip()
    for chunk in _SNIPPET_SPLIT.split(s)[:4]:
        chunk = chunk.strip(" ,.;:")
        if 2 <= len(chunk) <= 60 and len(chunk.split()) <= 6 and not re.search(r"\d", chunk) and known_place(chunk):
            return chunk
    return ""


def parse_result(title: str, snippet: str = "") -> Tuple[str, str, str]:
    """(job title, company, place) read from a search result's title and snippet; '' for what it does not say."""
    parts = _clean_parts(title)
    if not parts:
        return "", "", ""
    head, rest = parts[0], parts[1:]
    company = place = ""
    m = _HIRING.match(head)
    if m:
        company = m.group("company")
        head, place = _split_in(m.group("rest"), trust=True)
    elif _IN_AT.match(head):
        m = _IN_AT.match(head)
        a, b = m.group("a"), m.group("b")
        head = m.group("title")
        place, company = (a, b) if known_place(a) and not known_place(b) else (b, a)
    elif _AT.match(head):
        m = _AT.match(head)
        head = m.group("title")
        company, place = _split_in(m.group("rest"))
    elif _IN.match(head) and known_place(_IN.match(head).group("place")):
        m = _IN.match(head)
        head, place = m.group("title"), m.group("place")
    elif rest and (len(rest) >= 2 or not known_place(rest[0])):
        while len(rest) > 2 and known_place(rest[-1]):      # "Software Engineer - Backend - Acme Corp - Pune"
            head = f"{head} - {rest.pop(0)}"
        company = rest.pop(0)
    if not place and rest:
        place = next((x for x in rest if known_place(x)), "")
        if not place and not re.search(r"\d", rest[-1]) and len(rest[-1]) <= 60:
            place = rest[-1]
    if not place:
        place = _snippet_place(snippet)
    head = re.sub(r"\s+jobs?$", "", head, flags=re.I).strip(" ,-")
    if len(re.findall(r"[^\W\d_]", head)) < 2 or _JUNK_TITLE.match(head):
        return "", "", ""
    return head[:MAX_TITLE], company.strip(" ,-")[:MAX_NAME], place.strip(" ,-")[:MAX_NAME]


def to_job(url: str, title: str, snippet: str = "") -> Optional[Job]:
    """The stored job of one search result on a site jobwatch never reads, or None when it is not one posting there or its
    title names no job. Nothing else is read: no description (it is never fetched), no date."""
    ref = job_ref(url)
    if ref is None:
        return None
    _site, token, ident = ref
    name, company, place = parse_result(title, snippet)
    if not name:
        return None
    link = str(url).strip().split("#", 1)[0]
    remote = bool(re.search(r"\bremote\b", f"{name} {place}", re.I))
    return Job(source=SOURCE, company=company, token=token, id=ident, title=name, location=place, url=link, apply_url=link,
               description=None, remote=remote)


def site_name(job_or_token) -> str:
    """The display name of a web find's site ('LinkedIn') from the job or its token."""
    token = getattr(job_or_token, "token", job_or_token)
    return off_limits_site(f"{token}.com") or str(token or "")
