"""Site search on the signed-in boards (docs/SESSIONS.md, Search, binding): the addresses jobwatch opens for the owner's own
searches, which links on a result page are job pages of that site, and when a page is a block or a sign-in wall.

Nothing here makes a request or presses anything. The lane opens every address in the owner's signed-in window and hands the
page to collect(), which reads it with one page.evaluate. The one control the lane may press is an adapter's `more_button`
(Glassdoor's "Show more jobs", which loads more results into the same list), at most MORE_PRESSES times per result page: it is
a site control, never an application.

`verified` means the public result page was seen (signed out, guarded headless browser, 2026-12-28): Glassdoor, Instahyre,
Wellfound and Cutshort. LinkedIn (status 429 and a redirect to its guest home), Naukri (403 "Access Denied") and Indeed (403
"Request Blocked") blocked that browser before any result showed. Their address rules come from this repo (apply/linkedin.py,
discovery/boards.py, test data) and are deliberately narrow; they are in UNVERIFIED, and when a page of theirs holds no link
the rule knows, the lane logs LAYOUT_NOTE and never tries another rule.

A job link is recognised by its address alone (`job_link_re`, a named group `id`), so a changed page layout loses only the
card fields (title, company, location, posted), never the job.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Pattern, Tuple
from urllib.parse import quote, urlsplit

from .. import posting_time
from ..discovery.boards import ROLE_TERMS, clean, slug
from ..models import Job
from . import linkedin as _li
from . import runner

MAX_QUERIES = 4          # searches per run per site
MAX_PAGES = 3            # result pages per search, where a page address is known
MAX_PER_PAGE = 50        # jobs kept from one result page
MORE_PRESSES = 2         # presses of an adapter's more_button per result page
MIN_GAP_S = 20           # seconds between two page loads on one site
RUNS_PER_DAY = 4         # search runs per site per day
LAYOUT_NOTE = ("{label} search layout not recognised: the page holds no job link jobwatch knows, so jobwatch stopped searching "
               "{label} for this run")
_ANCHORS_MAX = 3000
_CARDS_MAX = 200
_LD_MAX = 12
_FIELD_MAX = 200


class Found(NamedTuple):
    url: str          # the job page's canonical address
    site_id: str
    title: str
    company: str
    location: str
    posted: str       # as the card says it ("8d", "5 days ago", "Posted 25 Dec 2026"); found_to_job normalises it


def _text(value: Any, limit: int = _FIELD_MAX) -> str:
    s = "".join(ch for ch in str(value or "") if ch.isprintable() or ch.isspace())
    return " ".join(s.split())[:limit].strip()


def _title(value: Any) -> str:
    """A card title on one line; a title a site repeats for screen readers ("Engineer Engineer") is kept once."""
    words = _text(value).split()
    half = len(words) // 2
    if half and len(words) % 2 == 0 and words[:half] == words[half:]:
        words = words[:half]
    return " ".join(words)


def _address(url: Any) -> str:
    """https://<host><path>[?query] with the host lowercased and the fragment dropped, or "" for anything else (http, a port,
    user names, whitespace, backslashes or control characters, no host)."""
    s = str(url or "").strip()
    if not s or len(s) > 2000 or any(c == "\\" or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in s):
        return ""
    try:
        p = urlsplit(s)
        host, port = (p.hostname or ""), p.port
    except ValueError:
        return ""
    if p.scheme.lower() != "https" or "@" in p.netloc or port not in (None, 443) or not host or host.endswith("."):
        return ""
    return "https://" + host.lower() + (p.path or "/") + ("?" + p.query if p.query else "")


def _q(**pairs: str) -> str:
    return "&".join("%s=%s" % (k, quote(v, safe="")) for k, v in pairs.items() if v)


def _is_remote(place: str) -> bool:
    return place.strip().lower() == "remote"


# ------------------------------------------------------------------------------------------------------- the adapters
@dataclass(frozen=True)
class Adapter:
    key: str
    label: str
    verified: bool                        # the recon saw the public result page and its job links
    job_link_re: Pattern[str]             # a job page address of this site; group `id` is the site's job id
    build: Callable[[str, str, int], str]  # (search words, place, page) -> address or "" (see each builder's docstring)
    canon: Callable[[str, str], str]      # (normalised job address, id) -> the canonical job page address
    max_pages: int = MAX_PAGES
    from_id: Optional[Callable[[str], str]] = None   # the job page from its id alone, where the address needs nothing else
    card: Dict[str, Any] = field(default_factory=dict)   # selectors for collect()'s page.evaluate (the recon's)
    refine: Optional[Callable[[Dict[str, str]], Dict[str, str]]] = None
    more_button: str = ""                 # a "show more results" control the lane may press (MORE_PRESSES at most)
    signed_out_css: Tuple[str, ...] = ()  # Playwright selectors seen only on signed-out pages
    signed_out_re: Optional[Pattern[str]] = None
    block_re: Optional[Pattern[str]] = None
    home_redirect_blocks: bool = False    # a search that lands on the site's home page was blocked (LinkedIn, status 429)
    ld_name_at: bool = False              # JSON-LD list names read "<title> at <company>"
    recency: str = ""                     # which recency filter the search address carries, and why

    def search_url(self, query: str, location: str = "", page: int = 1) -> str:
        """The result page for the owner's words, or "" when this site cannot be searched that way (see the builder)."""
        words, place = clean(query), clean(location)
        if not words or not isinstance(page, int) or not 1 <= page <= self.max_pages:
            return ""
        url = self.build(words, place, page)
        return url if url and _address(url) == url else ""

    def site_id(self, url: Any) -> str:
        """The job id when `url` is a job page of this site, else ""."""
        addr = _address(url)
        m = self.job_link_re.match(addr) if addr else None
        if not m:
            return ""
        sid = m.group("id")
        if self.key == "linkedin":
            link = _li.parse_job_link(addr)
            return sid if link.ok and link.job_id == sid else ""
        return sid

    def job_page_url(self, site_id: Any, url: Any = "") -> str:
        """The canonical job page: from `url` (a job page of this site with this id), else from the id alone where the address
        needs nothing else (LinkedIn, Indeed), else ""."""
        sid = str(site_id or "").strip()
        if not sid:
            return ""
        if url:
            return self.canon(_address(url), sid) if self.site_id(url) == sid else ""
        if self.from_id is None:
            return ""
        out = self.from_id(sid)
        return out if self.site_id(out) == sid else ""

    def challenge(self, url: Any, title: Any, text: Any, requested: Any = "", status: int = 0) -> bool:
        """A block, bot check or rate limit: status 403/429, a block page title ("Just a moment...", "Access Denied", "Blocked -
        ..."), block wording in `text` (the page's title, headings and alert regions, never the result list) or a challenge
        address. `requested`: the address the lane loaded (LinkedIn answers a blocked search with its guest home page)."""
        if status in (403, 429):
            return True
        t, x = _text(title, 300), str(text or "")
        if _BLOCK_TITLE_RE.match(t) or _BLOCK_TEXT_RE.search(x) or _BLOCK_TEXT_RE.search(t) or runner.CHALLENGE_RE.search(x):
            return True
        if self.block_re is not None and (self.block_re.search(x) or self.block_re.search(t)):
            return True
        addr = _address(url)
        path = urlsplit(addr).path if addr else ""
        if path and _BLOCK_PATH_RE.search(path):
            return True
        if self.home_redirect_blocks and requested and addr:
            asked = _address(requested)
            if asked and urlsplit(asked).path not in ("", "/") and path in ("", "/") \
                    and urlsplit(asked).hostname == urlsplit(addr).hostname:
                return True
        return False

    def signed_out(self, url: Any, text: Any, password_fields: int = 0, sign_in_buttons: int = 0) -> bool:
        """A sign-in wall: a password field, a "Sign in"/"Log in" control, a sign-in address or sign-in wording. Ask challenge()
        first: Indeed's block page also shows "Sign in"."""
        if password_fields or sign_in_buttons:
            return True
        addr = _address(url)
        if addr and _SIGNIN_PATH_RE.search(urlsplit(addr).path):
            return True
        x = str(text or "")
        if _SIGNIN_TEXT_RE.search(x) or runner.LOGIN_RE.search(x):
            return True
        return bool(self.signed_out_re is not None and self.signed_out_re.search(x))

    def card_fields(self, page) -> Dict[str, Dict[str, str]]:
        """site_id -> {title, company, location, posted} from the result cards and the page's JSON-LD (best effort)."""
        return _fields(self, _snapshot(page, self))

    def js_config(self) -> Dict[str, Any]:
        c = dict(self.card)
        c.setdefault("prefix", "")
        c.setdefault("key_param", "")
        c.update(max_anchors=_ANCHORS_MAX, max_cards=_CARDS_MAX)
        return c


_SEG = r"(?=[/?#]|$)"
_BLOCK_TITLE_RE = re.compile(r"\s*(just a moment\b.*|access denied|attention required.*|blocked\b.*|request blocked|forbidden|"
                             r"(error\s*)?(403|429)\b.*|too many requests|are you a (human|robot)\??|"
                             r"verify(ing)? (that )?you are (a )?human.*|.*captcha.*|security check)\s*$", re.I)
_BLOCK_TEXT_RE = re.compile(r"\bhumans only\b|\brequest blocked\b|\byou have been blocked\b|\baccess denied\b|"
                            r"you don.t have permission to access|\bverify (that )?you are (a )?human\b|\bare you a robot\b|"
                            r"\bunusual traffic\b|\btoo many requests\b|\bpress (and|&) hold\b|let.s do a quick security check",
                            re.I)
_BLOCK_PATH_RE = re.compile(r"/(checkpoint|captcha|challenge|cdn-cgi/challenge-platform)" + _SEG, re.I)
_SIGNIN_PATH_RE = re.compile(r"/(login|log-in|signin|sign-in|sign_in|nlogin|authwall|account/login|uas/login|signup|"
                             r"reg/join|start/join)" + _SEG, re.I)
_SIGNIN_TEXT_RE = re.compile(r"(sign|log) ?in to (view|see|apply|continue)|please (sign|log) ?in|you.re signed out|"
                             r"you are signed out|session (has )?expired|join (now )?to (see|view|apply)", re.I)


# ------------------------------------------------------------------------------------------------------- per site
def _linkedin_search(words: str, place: str, page: int) -> str:
    """Repo form (discovery/boards.py). f_TPR=r86400: the past 24 hours, a value boards.py records as confirmed by LinkedIn's
    own filter (no 3-day value is confirmed). No page address is known, so one page per search."""
    return "https://www.linkedin.com/jobs/search/?" + _q(keywords=words, location=place, f_TPR="r86400")


def _naukri_search(words: str, place: str, page: int) -> str:
    """Repo form (discovery/boards.py): /<words>-jobs-in-<place>, /<words>-remote-jobs for Remote. No recency filter (jobAge
    is unconfirmed there), no page address known."""
    if _is_remote(place):
        path = slug(words + " remote") + "-jobs"
    else:
        path = slug(words) + ("-jobs-in-" + slug(place) if slug(place) else "-jobs")
    return "https://www.naukri.com/" + path if slug(words) else ""


def _indeed_search(words: str, place: str, page: int) -> str:
    """Repo form (discovery/boards.py), newest first. No recency filter (fromage is unconfirmed there), no page address known.
    Remote goes into the search words, as boards.py does."""
    if _is_remote(place):
        words, place = clean(words + " remote"), ""
    return "https://in.indeed.com/jobs?" + _q(q=words, l=place, sort="date")


# Glassdoor's place ids cannot be built from a place name: only the id seen in the recon is known.
_GLASSDOOR_PLACES = {"bengaluru": ("bengaluru", "2940587"), "bangalore": ("bengaluru", "2940587")}


def _glassdoor_search(words: str, place: str, page: int) -> str:
    """The address form seen 2026-12-28: /Job/<city>-<words>-jobs-SRCH_IL.0,<a>_IC<place id>_KO<b>,<c>.htm (the numbers are
    the slices of the slug). Only places whose id was seen (Bengaluru); any other place gives "". No recency filter ("Date
    posted" is a button, its address value was not seen). More results need the "Show more jobs" button: one page."""
    known = _GLASSDOOR_PLACES.get(place.strip().lower())
    kw = slug(words)
    if not known or not kw:
        return ""
    city, pid = known
    a = len(city)
    return "https://www.glassdoor.co.in/Job/%s-%s-jobs-SRCH_IL.0,%d_IC%s_KO%d,%d.htm" % (city, kw, a, pid, a + 1, a + 1 + len(kw))


def _instahyre_search(words: str, place: str, page: int) -> str:
    """The form seen 2026-12-28: /search-jobs/?skills=<words>&location=<place>&page=<n> (`q` is ignored by the site; page 1
    has no page value). No recency filter on the site. A Remote search is not built (the site's remote place was not seen)."""
    if _is_remote(place):
        return ""
    return "https://www.instahyre.com/search-jobs/?" + _q(skills=words, location=place, page=str(page) if page > 1 else "")


def _wellfound_search(words: str, place: str, page: int) -> str:
    """The forms seen 2026-12-28: /role/<role>?page=<n>, and /role/r/<role> for remote roles (one page). The India location page
    redirected to all locations, so a place is not carried: the owner's location filter judges what is found. No recency
    filter on the site."""
    role = slug(words)
    if not role:
        return ""
    if _is_remote(place):
        return "https://wellfound.com/role/r/" + role if page == 1 else ""
    return "https://wellfound.com/role/" + role + ("?page=%d" % page if page > 1 else "")


# The category pages the site links to (2026-12-28). Its keyword search is a form whose address was not seen, and a guessed
# address showed an empty page, so a search word maps to a category or to nothing.
_CUTSHORT_CATEGORIES = ((r"\bfull ?stack\b", "fullstack-developer-jobs"), (r"\bback ?end\b", "backend-developer-jobs"),
                        (r"\bfront ?end\b", "frontend-developer-jobs"), (r"\bandroid\b", "android-developer-jobs"),
                        (r"\bios\b", "ios-developer-jobs"), (r"\b(devops|sre|site reliability)\b", "devops-jobs"),
                        (r"\b(data scien\w*|machine learning|ml)\b", "datascience-jobs"))


def _cutshort_search(words: str, place: str, page: int) -> str:
    """A category page (/jobs/<category>) for the first category the search words name, else "". Places are not carried (role
    pages with a city exist for some pairs only); no page address or recency filter was seen."""
    low = words.lower()
    for rx, cat in _CUTSHORT_CATEGORIES:
        if re.search(rx, low):
            return "https://cutshort.io/jobs/" + cat
    return ""


def _path(addr: str) -> str:
    return urlsplit(addr).path


def _instahyre_refine(f: Dict[str, str]) -> Dict[str, str]:
    # The card heading is "<Company> - <Title>".
    company, sep, title = f.get("title", "").partition(" - ")
    if sep and company and title and not f.get("company"):
        f = dict(f, company=company.strip(), title=title.strip())
    return f


_CUTSHORT_POSTED_RE = re.compile(r"^posted (?!by\b)", re.I)


def _cutshort_refine(f: Dict[str, str]) -> Dict[str, str]:
    # One line: "<places> · <years> · <pay> · <funding> · Posted <date>".
    parts = [p.strip() for p in f.get("location", "").split("·") if p.strip()]
    posted = next((p for p in parts if _CUTSHORT_POSTED_RE.match(p)), "")
    return dict(f, location=parts[0] if parts else "", posted=f.get("posted") or posted)


ADAPTERS: Dict[str, Adapter] = {a.key: a for a in (
    Adapter("linkedin", "LinkedIn", False,
            re.compile(r"https://(?:[a-z0-9-]+\.)*linkedin\.com/jobs/(?:view/(?:[^/?#]*-)?|[^?#]*\?(?:[^#]*&)?currentJobId=)"
                       r"(?P<id>\d{6,20})(?=[/?&]|$)"),
            _linkedin_search, lambda addr, sid: "https://www.linkedin.com/jobs/view/%s/" % sid, max_pages=1,
            from_id=lambda sid: "https://www.linkedin.com/jobs/view/%s/" % sid,
            signed_out_re=re.compile(_li.SIGNED_OUT_RE.pattern + r"|log in or sign up", re.I), block_re=_li.CHALLENGE_RE,
            home_redirect_blocks=True, recency="f_TPR=r86400 (past 24 hours)"),
    Adapter("naukri", "Naukri", False,
            re.compile(r"https://www\.naukri\.com/job-listings-(?:[a-z0-9]+-)+(?P<id>\d{12})(?=[/?]|$)"),
            _naukri_search, lambda addr, sid: "https://www.naukri.com" + _path(addr), max_pages=1, recency="none"),
    Adapter("indeed", "Indeed", False,
            re.compile(r"https://(?:www|[a-z]{2})\.indeed\.com/viewjob\?(?:[^#]*&)?jk=(?P<id>[0-9a-f]{16})(?=&|$)"),
            _indeed_search, lambda addr, sid: "https://%s/viewjob?jk=%s" % (urlsplit(addr).hostname, sid), max_pages=1,
            from_id=lambda sid: "https://in.indeed.com/viewjob?jk=%s" % sid, recency="none"),
    Adapter("glassdoor", "Glassdoor", True,
            re.compile(r"https://www\.glassdoor\.(?:com|co\.in)/job-listing/[a-z0-9-]+-JV_IC\d+_KO\d+,\d+_KE\d+,\d+\.htm"
                       r"\?(?:[^#]*&)?jl=(?P<id>\d{13})(?=&|$)"),
            _glassdoor_search, lambda addr, sid: "https://%s%s?jl=%s" % (urlsplit(addr).hostname, _path(addr), sid), max_pages=1,
            card={"card": 'li[data-test="jobListing"]', "title": ['a[data-test="job-title"]'],
                  "company": ['[class*="EmployerProfile_compactEmployerName"]'], "location": ['[data-test="emp-location"]'],
                  "posted": ['[data-test="job-age"]']},
            more_button='button[data-test="load-more"]',
            signed_out_css=("#signedOutGlobalNav", '[data-test="sign-in-button"]'), recency="none"),
    Adapter("instahyre", "Instahyre", True,
            re.compile(r"https://www\.instahyre\.com/job-(?P<id>\d{4,9})-[a-z0-9-]+/?(?=\?|$)"),
            _instahyre_search, lambda addr, sid: "https://www.instahyre.com" + _path(addr),
            card={"card": "div.employer-block", "title": ["h2.company-name"], "location": [".employer-chips-location"]},
            refine=_instahyre_refine, signed_out_css=("#nav-user-login", "#nav-user-signup"), ld_name_at=True,
            recency="none"),
    Adapter("wellfound", "Wellfound", True,
            re.compile(r"https://wellfound\.com/jobs/(?P<id>\d{5,10})-[a-z0-9-]+(?=\?|$)"),
            _wellfound_search, lambda addr, sid: "https://wellfound.com" + _path(addr),
            card={"prefix": "/jobs/", "climb": True, "group": '[data-testid="startup-header"]',
                  "group_company": ['[data-testid="startup-header"] h2'], "location": ["div.text-neutral-500 > span"],
                  "posted_from_text": True},
            signed_out_css=('header button:has-text("Log In")', 'header button:has-text("Sign Up")'), recency="none"),
    Adapter("cutshort", "Cutshort", True,
            re.compile(r"https://cutshort\.io/job/[A-Za-z0-9-]+-(?P<id>[A-Za-z0-9]{8})(?=\?|$)"),
            _cutshort_search, lambda addr, sid: "https://cutshort.io" + _path(addr), max_pages=1,
            card={"prefix": "/job/", "climb": True, "title": ['h2 a[href*="/job/"]'], "company": ['h3 a[href*="/company/"]'],
                  "location": ['p[color="SUBTLE"]'], "raw_location": True},
            refine=_cutshort_refine, signed_out_css=('button:has-text("Candidate login")',),
            signed_out_re=re.compile(r"\bcandidate login\b", re.I), recency="none"),
)}
UNVERIFIED = frozenset(k for k, a in ADAPTERS.items() if not a.verified)


# ------------------------------------------------------------------------------------------------------- module API
def search_url(key: str, query: str, location: str = "", page: int = 1) -> str:
    a = ADAPTERS.get(key)
    return a.search_url(query, location, page) if a is not None else ""


def job_page_url(key: str, site_id: Any, url: Any = "") -> str:
    a = ADAPTERS.get(key)
    return a.job_page_url(site_id, url) if a is not None else ""


def signed_in_markers(key: str) -> Dict[str, Tuple[str, ...]]:
    """{"signed_in": (), "signed_out": selectors seen only on signed-out pages}. No signed-in page was seen, so no signed-in
    marker is claimed for any site."""
    a = ADAPTERS.get(key)
    return {"signed_in": (), "signed_out": tuple(a.signed_out_css) if a is not None else ()}


def page_state(key: str, url: Any, title: Any, text: Any, password_fields: int = 0, sign_in_buttons: int = 0,
               requested: Any = "", status: int = 0) -> str:
    """"challenge" | "signed_out" | "" for a page of a known board, the block checked first."""
    a = ADAPTERS.get(key)
    if a is None:
        return ""
    if a.challenge(url, title, text, requested, status):
        return "challenge"
    joined = "\n".join(x for x in (_text(title, 300), str(text or "")) if x)
    return "signed_out" if a.signed_out(url, joined, password_fields, sign_in_buttons) else ""


def queries(profile: Any) -> List[Tuple[str, str]]:
    """At most MAX_QUERIES (role words, place) pairs in the owner's words: the role families (as the board-search links name
    them) and the current title, with each of the owner's places; "Remote" only when the owner allows remote work; no place
    when the owner set no location filter. Never wider than the owner's filters."""
    roles: List[str] = []
    for fam in getattr(profile, "families", None) or ():
        if fam in ROLE_TERMS:
            roles.append(ROLE_TERMS[fam])
    title = clean(getattr(profile, "current_title", ""))
    if title:
        roles.append(title)
    unique: List[str] = []
    for r in roles:
        if r.lower() not in (u.lower() for u in unique):
            unique.append(r)
    places, wants_remote = [], False
    for loc in getattr(profile, "locations", None) or ():
        p = clean(loc)
        if _is_remote(p):
            wants_remote = True
        elif p and p.lower() not in (x.lower() for x in places):
            places.append(p)
    remote = bool(getattr(profile, "allow_remote", False)) or wants_remote
    if places:
        spots = places + (["Remote"] if remote else [])
    else:
        spots = ["Remote"] if wants_remote else [""]
    pairs = sorted(((ri + li, ri, r, s) for ri, r in enumerate(unique) for li, s in enumerate(spots)))
    return [(r, s) for _, _, r, s in pairs[:MAX_QUERIES]]


def plan_pages(key: str, profile: Any) -> List[str]:
    """The result pages of one search run on `key`, in order: each query's pages 1..max_pages, duplicates dropped. The lane
    loads them MIN_GAP_S apart and stops a query's later pages when a page adds no new job."""
    a = ADAPTERS.get(key)
    if a is None:
        return []
    out: List[str] = []
    for words, place in queries(profile):
        for page in range(1, a.max_pages + 1):
            url = a.search_url(words, place, page)
            if not url:
                break
            if url not in out:
                out.append(url)
    return out


# ------------------------------------------------------------------------------------------------------- reading a page
_COLLECT_JS = r"""(cfg) => {
  const txt = (n) => n ? String(n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const out = {anchors: [], cards: [], ld: []};
  const links = Array.from(document.querySelectorAll('a[href]')).slice(0, cfg.max_anchors);
  for (const a of links) out.anchors.push([String(a.href || ''), txt(a).slice(0, 300)]);
  const first = (root, sels) => {
    for (const s of sels || []) { let n = null; try { n = root.querySelector(s); } catch (e) { continue; }
      const v = txt(n); if (v) return v; }
    return ''; };
  const every = (root, sels) => { const r = [];
    for (const s of sels || []) { let ns = []; try { ns = root.querySelectorAll(s); } catch (e) { continue; }
      for (const n of ns) { const v = txt(n); if (v) r.push(v.slice(0, 200)); if (r.length >= 8) return r; } }
    return r; };
  const key = (a) => { try { const u = new URL(a.href);
      if (!cfg.prefix || !u.pathname.startsWith(cfg.prefix)) return '';
      return u.pathname + (cfg.key_param ? '?' + (u.searchParams.get(cfg.key_param) || '') : ''); } catch (e) { return ''; } };
  let cards = [];
  if (cfg.card) { try { cards = Array.from(document.querySelectorAll(cfg.card)); } catch (e) { cards = []; } }
  else if (cfg.climb) {
    const seen = new Set();
    for (const a of links) {
      const k = key(a); if (!k) continue;
      let n = a;
      while (n.parentElement && n.parentElement !== document.body && n.parentElement !== document.documentElement) {
        let other = false;
        for (const x of n.parentElement.querySelectorAll('a[href]')) { const kx = key(x); if (kx && kx !== k) { other = true; break; } }
        if (other) break;
        n = n.parentElement;
      }
      if (!seen.has(n)) { seen.add(n); cards.push(n); }
    } }
  for (const c of cards.slice(0, cfg.max_cards)) {
    const hrefs = [];
    if (c.matches && c.matches('a[href]')) hrefs.push(String(c.href));
    for (const a of c.querySelectorAll('a[href]')) { hrefs.push(String(a.href)); if (hrefs.length >= 30) break; }
    let company = first(c, cfg.company);
    if (!company && cfg.group) { let g = c; while (g && !(g.querySelector && g.querySelector(cfg.group))) g = g.parentElement;
      if (g) company = first(g, cfg.group_company); }
    out.cards.push({hrefs: hrefs, title: first(c, cfg.title), company: company, location: every(c, cfg.location),
                    posted: first(c, cfg.posted), text: cfg.posted_from_text ? txt(c).slice(0, 2000) : ''});
  }
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    out.ld.push(String(s.textContent || '').slice(0, 300000)); if (out.ld.length >= 12) break; }
  return out;
}"""

_PAY_RE = re.compile(r"[$₹€£]|\b\d+(\.\d+)?\s*[kKlL]\b|\bequity\b|\b(lpa|ctc)\b", re.I)
_EXP_RE = re.compile(r"\byears?\b.*\bexp|\bexperience\b|\d+\s*-\s*\d+\s*years?\b", re.I)
_AGO_RE = re.compile(r"\b(\d+|an?|one)\s+(minute|hour|day|week|month|year)s?\s+ago\b", re.I)
_AGE_RE = re.compile(r"^\s*(\d+)\s*([hdwm])\+?\s*$", re.I)
_AGE_UNITS = {"h": "hours", "d": "days", "w": "weeks", "m": "months"}


def _snapshot(page, a: Adapter) -> Dict[str, Any]:
    try:
        d = page.evaluate(_COLLECT_JS, a.js_config())
    except Exception:
        d = None
    return d if isinstance(d, dict) else {}


def _location(values: Any) -> str:
    for v in values if isinstance(values, (list, tuple)) else [values]:
        s = _text(v)
        if s and not _PAY_RE.search(s) and not _EXP_RE.search(s) and not _AGO_RE.search(s):
            return s
    return ""


def _ld_items(data: Any):
    if isinstance(data, list):
        for x in data:
            yield from _ld_items(x)
    elif isinstance(data, dict):
        if isinstance(data.get("@graph"), list):
            yield from _ld_items(data["@graph"])
        yield data


def _ld_fields(a: Adapter, texts: Any) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for t in (texts if isinstance(texts, list) else [])[:_LD_MAX]:
        try:
            data = json.loads(str(t))
        except ValueError:
            continue
        for obj in _ld_items(data):
            kind = obj.get("@type")
            if kind == "ItemList":
                for it in obj.get("itemListElement") or []:
                    if not isinstance(it, dict):
                        continue
                    item = it.get("item")
                    url = it.get("url") or (item if isinstance(item, str) else (item or {}).get("url", ""))
                    name = it.get("name") or (item.get("name", "") if isinstance(item, dict) else "")
                    sid = a.site_id(url)
                    if not sid or sid in out:
                        continue
                    title, sep, company = str(name or "").rpartition(" at ") if a.ld_name_at else ("", "", "")
                    out[sid] = {"title": _title(title), "company": _text(company)} if sep and title else {"title": _title(name)}
            elif kind == "JobPosting":
                sid = a.site_id(obj.get("url"))
                if not sid or sid in out:
                    continue
                org = obj.get("hiringOrganization")
                place = obj.get("jobLocation")
                place = place[0] if isinstance(place, list) and place else place
                addr = place.get("address") if isinstance(place, dict) else None
                out[sid] = {"title": _title(obj.get("title")), "company": _text(org.get("name") if isinstance(org, dict) else org),
                            "location": _text(addr.get("addressLocality") if isinstance(addr, dict) else ""),
                            "posted": _text(obj.get("datePosted"))}
    return out


def _fields(a: Adapter, snap: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for c in (snap.get("cards") or [])[:_CARDS_MAX]:
        if not isinstance(c, dict):
            continue
        sid = next((s for s in (a.site_id(h) for h in (c.get("hrefs") or [])[:30]) if s), "")
        if not sid or sid in out:
            continue
        locs = c.get("location") if isinstance(c.get("location"), list) else []
        f = {"title": _title(c.get("title")), "company": _text(c.get("company")),
             "location": _text(locs[0] if locs else "") if a.card.get("raw_location") else _location(locs),
             "posted": _text(c.get("posted"))}
        if not f["posted"] and c.get("text"):
            m = _AGO_RE.search(str(c.get("text")))
            f["posted"] = m.group(0) if m else ""
        out[sid] = a.refine(f) if a.refine is not None else f
    for sid, f in _ld_fields(a, snap.get("ld")).items():
        cur = out.setdefault(sid, {"title": "", "company": "", "location": "", "posted": ""})
        for k, v in f.items():
            if v and not cur.get(k):
                cur[k] = v
    return out


def collect(page, key: str) -> List[Found]:
    """The job pages one result page links to (one page.evaluate): every link whose address is a job page of `key`, in page
    order, once per job id, at most MAX_PER_PAGE, with the card fields where the page has them."""
    a = ADAPTERS.get(key)
    if a is None:
        return []
    snap = _snapshot(page, a)
    fields = _fields(a, snap)
    out: Dict[str, Found] = {}
    for item in (snap.get("anchors") or [])[:_ANCHORS_MAX]:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        href, text = item
        sid = a.site_id(href)
        if not sid or sid in out:
            continue
        url = a.job_page_url(sid, href)
        if not url:
            continue
        f = fields.get(sid, {})
        title, company = f.get("title") or _title(text), f.get("company", "")
        if key == "linkedin":
            link = _li.parse_job_link(href)
            title = title or ("" if link.title.startswith("LinkedIn job ") else link.title)
            company = company or link.company
        out[sid] = Found(url, sid, _title(title), _text(company), _text(f.get("location")), _text(f.get("posted")))
        if len(out) >= MAX_PER_PAGE:
            break
    return list(out.values())


def _posted_text(value: str) -> str:
    s = _text(value)
    m = _AGE_RE.match(s)
    if m:
        return "%s %s ago" % (m.group(1), _AGE_UNITS[m.group(2).lower()])
    return re.sub(r"^posted\s*(on\s*)?:?\s*", "", s, flags=re.I)


def found_to_job(found: Found, key: str) -> Job:
    """The Job stored for a found link: source and token are the site key, id the site's job id, both addresses the canonical
    job page. Raises ValueError when `found` is not a job page of that site."""
    a = ADAPTERS.get(key)
    url = a.job_page_url(found.site_id, found.url) if a is not None else ""
    if not url:
        raise ValueError("not a %s job page" % (key or "known board"))
    pt = posting_time.normalize(_posted_text(found.posted))
    return Job(source=key, company=_text(found.company), token=key, id=str(found.site_id), title=_title(found.title),
               location=_text(found.location), url=url, apply_url=url, posted=posting_time.to_iso(pt),
               posted_conf=pt.confidence if pt.dt is not None else "")
