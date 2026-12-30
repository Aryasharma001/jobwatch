"""A dream company's plain careers page: its same-site job links and JSON-LD JobPosting blocks, read from the raw HTML.

One conditional GET per scout (net.get_page: ETag / Last-Modified when the server sends them), robots.txt respected, jobwatch's
own User-Agent, no script run and no browser. A link not seen before is a new role; its one detail page is read (detail()).
verdict() is the plain answer at paste time: an ATS board with N open roles, a plain page with N job links, or a page that shows
no jobs until scripts run.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
import threading
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from jobwatch import net
from jobwatch.models import Job
from jobwatch.sources._common import clean, iso, off_limits_site

SOURCE = "careers"
ROBOTS_AGENT = "jobwatch"
ROBOTS_TTL_S = 12 * 3600
ROBOTS_RETRY_S = 600.0       # robots.txt unreachable (5xx, network): the site is left alone this long
TIMEOUT = 20
MAX_ROLES = 500
DESC_MAX = 20_000
VENDOR = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workday": "Workday",
          "smartrecruiters": "SmartRecruiters", "workable": "Workable", "recruitee": "Recruitee", "teamtailor": "Teamtailor",
          "personio": "Personio", "breezy": "Breezy",
          "rippling": "Rippling", "radancy": "Radancy", "bamboohr": "BambooHR", "pinpoint": "Pinpoint", "keka": "Keka",
          "freshteam": "Freshteam", "jobvite": "Jobvite", "jazzhr": "JazzHR", "zohorecruit": "Zoho Recruit", "gem": "Gem"}
_JOB_WORD = re.compile(r"job|career|opening|position|vacanc|requisition|opportunit|role", re.I)
_LISTING_SEG = re.compile(r"^(?:jobs?|careers?|openings?|positions?|vacancies|opportunities|roles|search|all|list|"
                          r"index(?:\.html?)?)$", re.I)
_NOT_JOB_SEG = re.compile(r"^(?:life|culture|benefits|perks|teams?|about|faq|values|diversity|inclusion|events?|blog|news|press|"
                          r"locations?|offices?|students?|university|graduates|how-we-hire|hiring-process|interview(?:ing)?|"
                          r"privacy|cookies?|terms|login|sign-?in|register|saved|alerts?)(?:[-_].*)?$", re.I)
_NAV_TEXT = re.compile(r"^(?:(?:all|view|see|browse|search|open|current|our)\s+)*(?:jobs?|careers?|openings?|positions?|roles?|"
                       r"opportunities|vacancies)(?:\s+at\s+.*)?$|^(?:apply(?:\s+now)?|learn more|read more|home|back|next|"
                       r"previous|"
                       r"more|details|here|click here|view (?:job|role|details)|see details)$", re.I)
_LD_RE = re.compile(r"<script[^>]+type\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", re.I | re.S)
_SPA_RE = re.compile(r"<div[^>]+id\s*=\s*[\"'](?:root|app|__next|__nuxt|main-app)[\"']", re.I)
_REMOTE_RE = re.compile(r"\bremote\b|work from home|anywhere", re.I)

_robots_lock = threading.Lock()
_robots: Dict[str, Tuple[float, object]] = {}     # scheme://host -> (until, RobotFileParser | True (allow all) | False)


@dataclass
class Role:
    url: str
    title: str
    location: str = ""
    description: Optional[str] = None
    posted: str = ""
    company: str = ""


@dataclass
class Scan:
    status: str                         # "ok" | "not_modified" | "robots" | "error"
    roles: List[Role] = field(default_factory=list)
    etag: str = ""
    last_modified: str = ""
    kind: str = ""                      # "page" (roles found) | "script_only" (none) | "" (not read)
    note: str = ""                      # a plain sentence for robots, error and script_only
    html: str = ""
    company: str = ""


# ------------------------------------------------------------------------------------------------------------ helpers
def page_key(url: str) -> str:
    """The stable token of one careers page: host (and port) + path + query, without the scheme, "www." or a trailing slash."""
    p = urlsplit(str(url or "").strip())
    host = (p.netloc or "").lower()
    host = host[4:] if host.startswith("www.") else host
    path = re.sub(r"/+$", "", p.path or "")
    return host + path + ("?" + p.query if p.query else "")


def job_id(url: str) -> str:
    return hashlib.sha1(_norm(url).encode("utf-8")).hexdigest()[:16]


def _norm(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), re.sub(r"/+$", "", p.path) or "/", p.query, ""))


def _site(host: str) -> str:
    labels = [x for x in (host or "").lower().split(":")[0].split(".") if x]
    if labels and labels[0] == "www":
        labels = labels[1:]
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "ac", "gov", "edu"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else ".".join(labels)


def _text(s) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", _html.unescape(str(s or ""))))).strip()


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: List[Tuple[str, str]] = []
        self._href: Optional[str] = None
        self._buf: List[str] = []
        self._skip = 0
        self.title, self._in_title, self.h1, self._in_h1 = "", False, "", False
        self.site_name = ""
        self.text_len = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag == "a" and a.get("href"):
            self._href, self._buf = a.get("href"), []
        elif tag == "title":
            self._in_title = True
        elif tag == "h1" and not self.h1:
            self._in_h1 = True
        elif tag == "meta" and (a.get("property") or a.get("name")) == "og:site_name":
            self.site_name = str(a.get("content") or "").strip()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._buf).split())))
            self._href = None
        elif tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False

    def handle_data(self, data):
        if self._skip:
            return
        self.text_len += len(data.strip())
        if self._href is not None:
            self._buf.append(data)
        if self._in_title:
            self.title += data
        if self._in_h1:
            self.h1 += data


def _parse(html: str) -> _Links:
    p = _Links()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        pass
    return p


def _title_like(text: str) -> bool:
    words = text.split()
    return 3 <= len(text) <= 140 and 1 <= len(words) <= 16 and bool(re.search(r"[A-Za-z]", text)) and not _NAV_TEXT.match(text)


def _job_path(page: str, url: str) -> bool:
    p = urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    if not any(_JOB_WORD.search(s) for s in segs) and not _JOB_WORD.search(p.query or ""):
        return False
    if _norm(url) == _norm(page):
        return False
    if segs and (_LISTING_SEG.match(segs[-1]) or _NOT_JOB_SEG.match(segs[-1])) and not re.search(r"\d", p.query or ""):
        return False
    return bool(segs) or bool(re.search(r"\d", p.query or ""))


def job_links(html: str, base: str) -> List[Role]:
    """Pure: the same-site links of `html` whose path reads like one job (a job, career, opening or position path that is not the
    listing itself) and whose text reads like a title, de-duplicated, in page order."""
    parsed = _parse(html)
    site = _site(urlsplit(base).hostname or "")
    out: Dict[str, Role] = {}
    for href, text in parsed.links:
        href = _html.unescape(href or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base, href).split("#", 1)[0]
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or _site(p.hostname or "") != site or off_limits_site(url):
            continue
        if not _title_like(text) or not _job_path(base, url):
            continue
        out.setdefault(_norm(url), Role(url=url, title=text[:300]))
        if len(out) >= MAX_ROLES:
            break
    return list(out.values())


def _ld_items(data):
    if isinstance(data, list):
        for x in data:
            yield from _ld_items(x)
    elif isinstance(data, dict):
        if isinstance(data.get("@graph"), list):
            yield from _ld_items(data["@graph"])
        yield data


def _is_posting(obj: dict) -> bool:
    kind = obj.get("@type")
    return kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind)


def _place(loc) -> str:
    places = loc if isinstance(loc, list) else [loc]
    out = []
    for one in places[:5]:
        addr = one.get("address") if isinstance(one, dict) else None
        if isinstance(addr, str):
            out.append(_text(addr))
            continue
        if not isinstance(addr, dict):
            continue
        country = addr.get("addressCountry")
        country = country.get("name") if isinstance(country, dict) else country
        parts = [_text(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"), country)]
        out.append(", ".join(dict.fromkeys(p for p in parts if p)))
    return "; ".join(p for p in dict.fromkeys(out) if p)[:300]


def ld_postings(html: str, base: str) -> List[Role]:
    """Pure: every JSON-LD JobPosting in the raw HTML (a page that lists roles, or one posting's own page)."""
    out: List[Role] = []
    for block in _LD_RE.findall(html or "")[:50]:
        try:
            data = json.loads(block.strip())
        except ValueError:
            try:
                data = json.loads(_html.unescape(block.strip()))
            except ValueError:
                continue
        for obj in _ld_items(data):
            if not isinstance(obj, dict) or not _is_posting(obj):
                continue
            title = _text(obj.get("title") or obj.get("name"))[:300]
            if not title:
                continue
            link = str(obj.get("url") or obj.get("sameAs") or "").strip()
            ident = obj.get("identifier")
            ident = ident.get("value") if isinstance(ident, dict) else ident
            url = urljoin(base, link) if link else base + "#job-" + re.sub(r"[^a-z0-9]+", "-", str(ident or title).lower())[:60]
            org = obj.get("hiringOrganization")
            remote = str(obj.get("jobLocationType") or "").upper() == "TELECOMMUTE"
            location = _place(obj.get("jobLocation")) or ("Remote" if remote else "")
            desc = clean(obj.get("description"))[:DESC_MAX] if obj.get("description") else None
            out.append(Role(url=url, title=title, location=location, description=desc, posted=iso(obj.get("datePosted") or ""),
                            company=_text(org.get("name") if isinstance(org, dict) else org)[:200]))
    return out


def roles_of(html: str, base: str) -> List[Role]:
    """JSON-LD postings first (they carry the most), then the job links no posting already names."""
    roles: Dict[str, Role] = {}
    for r in ld_postings(html, base) + job_links(html, base):
        k = _norm(r.url)
        if k not in roles:
            roles[k] = r
        elif r.title and not roles[k].title:
            roles[k].title = r.title
    return list(roles.values())[:MAX_ROLES]


def scripts_only(html: str) -> bool:
    """A page that is mostly script: its jobs appear only once scripts run."""
    parsed = _parse(html)
    scripts = len(re.findall(r"<script\b", html or "", re.I))
    return bool(_SPA_RE.search(html or "")) or (scripts >= 3 and parsed.text_len < 1500) or parsed.text_len < 200


_HOST_WORD = re.compile(r"^(?:careers?|jobs?)[-_]|[-_]?(?:careers?|jobs)$", re.I)
_BRAND_NOISE = re.compile(r"^(?:careers?|jobs?)\s+(?:at|@)\s+|\s*[-|:]?\s*\b(?:careers?|jobs)$", re.I)
_LIST_TEXT = re.compile(r"\b(?:jobs?|careers?|openings?|positions?|roles|vacanc(?:y|ies)|opportunities)\b", re.I)


def host_name(url: str) -> str:
    """The company a careers host names, its words for jobs dropped: acmecareers.com -> "Acme", careers.acme.com -> "Acme",
    jobs.globex.io -> "Globex"."""
    host = (urlsplit(str(url or "")).hostname or "").lower()
    if not host or re.fullmatch(r"[\d.]+|[0-9a-f]*:[0-9a-f:]*", host):
        return host
    label = (_site(host).split(".") or [host])[0]
    word = label
    for _ in range(2):
        cut = _HOST_WORD.sub("", word)
        word = cut if len(cut) >= 2 else word
    return " ".join(p.capitalize() for p in re.split(r"[-_]+", word) if p) or label


def _brand(name) -> str:
    """A name from the page, without "Careers at" / "Jobs" around it; "" for a word that names no company."""
    text = _BRAND_NOISE.sub("", " ".join(str(name or "").split())).strip(" -|:")
    return "" if not text or re.fullmatch(r"(?i)home|careers?|jobs?|join us|openings?", text) else text[:120]


def _ld_org(html: str) -> str:
    for block in _LD_RE.findall(html or "")[:50]:
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for obj in _ld_items(data):
            kind = obj.get("@type") if isinstance(obj, dict) else None
            kinds = kind if isinstance(kind, list) else [kind]
            if any(k in ("Organization", "Corporation") for k in kinds) and _brand(_text(obj.get("name"))):
                return _brand(_text(obj.get("name")))
    return ""


def list_elsewhere(html: str, base: str) -> str:
    """Pure: the first link whose words name the job list ("Jobs", "See open roles") and that leads to another site, one that
    is not a job board jobwatch reads; "" when there is none."""
    from jobwatch import sources as real
    site = _site(urlsplit(base).hostname or "")
    for href, text in _parse(html).links:
        url = urljoin(base, _html.unescape(href or "").strip()).split("#", 1)[0]
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or _site(p.hostname) == site or off_limits_site(url):
            continue
        if _LIST_TEXT.search(text or "") and not real.board_links(url):
            return url
    return ""


def company_name(html: str, url: str, roles: Optional[List[Role]] = None, typed: str = "") -> str:
    """The company a careers page belongs to, never its marketing words: the name the person typed, else the JSON-LD
    hiringOrganization of its postings, a JSON-LD Organization, og:site_name, then the host (host_name)."""
    typed = " ".join(str(typed or "").split())
    if typed and not re.match(r"https?://", typed, re.I):
        return typed[:120]
    for r in roles or ():
        if _brand(r.company):
            return _brand(r.company)
    return _ld_org(html) or _brand(_parse(html).site_name) or host_name(url)


# ------------------------------------------------------------------------------------------------------------ robots.txt
def robots_allowed(url: str, now: Optional[float] = None) -> bool:
    """True when the site's robots.txt lets jobwatch read `url`. No robots.txt (4xx other than 401/403) allows everything; 401,
    403, 5xx or no answer at all is read as "keep away" (RFC 9309), the last two only for ROBOTS_RETRY_S."""
    p = urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}".lower()
    t = time.time() if now is None else now
    with _robots_lock:
        hit = _robots.get(origin)
    if hit is None or hit[0] <= t:
        until, rule = t + ROBOTS_TTL_S, True
        try:
            text = net.http_get(origin + "/robots.txt", timeout=10, retries=0)
            rp = RobotFileParser()
            rp.parse(text.splitlines())
            rp.modified()
            rule = rp
        except net.HttpError as e:
            if e.status in (401, 403):
                rule = False
            elif e.status >= 500 or e.status == 429:
                rule, until = False, t + ROBOTS_RETRY_S
        except Exception:
            rule, until = False, t + ROBOTS_RETRY_S
        with _robots_lock:
            _robots[origin] = hit = (until, rule)
    rule = hit[1]
    if rule is True or rule is False:
        return bool(rule)
    try:
        return bool(rule.can_fetch(ROBOTS_AGENT, url))
    except Exception:
        return False


def clear_robots() -> None:
    with _robots_lock:
        _robots.clear()


ROBOTS_NOTE = ("This site's robots.txt asks automated readers to stay away from that page, so jobwatch does not read it. "
               "Paste one job link from it instead.")
SCRIPT_NOTE = "This page shows no jobs until scripts run: paste one job link from it."
NO_LINKS_NOTE = "No job links found on this page: paste one job link from it."


# ------------------------------------------------------------------------------------------------------------ reading
def read(url: str, etag: str = "", last_modified: str = "") -> Scan:
    """One scout of a careers page: robots.txt, then one conditional GET. Never raises."""
    if off_limits_site(url):
        return Scan("error", note="That site is never read by jobwatch.")
    try:
        if not robots_allowed(url):
            return Scan("robots", note=ROBOTS_NOTE)
        page = net.get_page(url, etag, last_modified, timeout=TIMEOUT)
    except Exception as e:
        status = getattr(e, "status", None)
        return Scan("error", note=f"Could not read the page ({'HTTP %d' % status if status else type(e).__name__}).")
    if page.status == 304:
        return Scan("not_modified", etag=page.etag, last_modified=page.last_modified)
    roles = roles_of(page.text, page.url or url)
    kind = "page" if roles else "script_only"
    note = "" if roles else (SCRIPT_NOTE if scripts_only(page.text) else NO_LINKS_NOTE)
    return Scan("ok", roles, page.etag, page.last_modified, kind, note, page.text, company_name(page.text, url, roles))


def detail(url: str, title: str = "") -> Optional[Role]:
    """One posting's own page (one GET, robots.txt respected): its JSON-LD JobPosting, else `title` (the link text) and the
    page's text. None when it cannot be read."""
    if off_limits_site(url):
        return None
    try:
        if not robots_allowed(url):
            return None
        html = net.http_get(url, timeout=TIMEOUT, retries=1)
    except Exception:
        return None
    posts = ld_postings(html, url)
    if posts:
        r = posts[0]
        r.url = url
        return r
    # Without a JobPosting the link's own text stays the title: a page's h1 or <title> is often the logo or a slogan.
    body = re.sub(r"<(script|style|noscript|template|nav|header|footer)\b.*?</\1>", " ", html, flags=re.S | re.I)
    return Role(url=url, title=str(title or "")[:300], description=clean(body)[:DESC_MAX] or None)


def description(job: Job) -> str:
    r = detail(job.url or job.apply_url)
    return (r.description or "") if r else ""


def to_job(role: Role, company: str, token: str) -> Job:
    loc = role.location or ""
    return Job(source=SOURCE, company=company or role.company, token=token, id=job_id(role.url), title=role.title, location=loc,
               url=role.url, apply_url=role.url, posted=role.posted or "", description=role.description,
               remote=bool(_REMOTE_RE.search(loc)))


# ------------------------------------------------------------------------------------------------------------ verdict
def _boards_text(found: List[tuple]) -> str:
    parts = []
    for c, n in found:
        vendor = VENDOR.get(c.ats, c.ats.capitalize())
        one = f"{vendor} board found: {n} open role{'' if n == 1 else 's'}"
        if c.ats == "workday":
            one += " (Workday is read through two searches only)"
        parts.append(one)
    return "; ".join(parts) + ". Checked every 5 minutes."


def _counts(src, text: str, **kw) -> List[tuple]:
    fn = getattr(src, "detect_counts", None)
    if fn is not None:
        return list(fn(text, **kw) or [])
    out = []
    for c in (src.detect(text) or []) if kw.get("guess", True) else []:      # a sources facade without counts (tests)
        try:
            n = len(src.fetch_company(c) or [])
        except Exception:
            n = 0
        out.append((c, n))
    return out


def verdict(text: str, src=None, name: str = "") -> dict:
    """What a pasted careers link or company name is, in plain words, read live:
    {"kind": "ats" | "page" | "script_only" | "robots" | "none" | "off_limits" | "error", "boards": [(Company, open roles)],
     "roles": job links on a plain page, "url": the careers link ("" for a name), "name": the company, "text": the sentence,
     "etag", "last_modified", "list_url": the page's job list on another site that asks jobwatch not to read it}. `src`: the
     sources facade (default jobwatch.sources); `name`: the company name the person typed, if any. Never raises (a
     certificate failure is "error")."""
    from jobwatch import sources as real
    src = src or real
    text = (text or "").strip()
    typed = " ".join(str(name or "").split())[:120]
    out = {"kind": "none", "boards": [], "roles": 0, "url": "", "name": typed or text, "text": "", "etag": "",
           "last_modified": "", "list_url": ""}
    site = off_limits_site(text)
    if site:
        out.update(kind="off_limits", text=f"{site} pages are never read by jobwatch. Paste the company's own careers page link.")
        return out
    is_url = bool(re.match(r"https?://", text, re.I))
    try:
        if not is_url:
            found = _counts(src, text)
            if found:
                out.update(kind="ats", boards=found, text=_boards_text(found))
            else:
                out["text"] = (f"No public job board found for {text}. jobwatch still marks its jobs as a dream company wherever "
                               "they show up. Paste its careers page link to have it checked every 5 minutes.")
            return out
        out["url"] = text
        if real.board_links(text):
            found = _counts(src, text)
            if found:
                out.update(kind="ats", boards=found, name=found[0][0].name, text=_boards_text(found))
            else:
                out.update(kind="error", text="That job board did not answer with open roles. Check the link and try again.")
            return out
        scan = read(text)
        if scan.status == "robots":
            out.update(kind="robots", name=typed or host_name(text), text=ROBOTS_NOTE)
            return out
        if scan.status != "ok":
            out.update(kind="error", text=scan.note + " Check the link and try again.")
            return out
        out["name"] = typed or scan.company or host_name(text)
        found = _counts(src, text, page=scan.html, guess=False)
        if not found and not scan.roles:
            elsewhere = list_elsewhere(scan.html, text)
            if elsewhere and not robots_allowed(elsewhere):        # only that site's robots.txt is ever read
                out.update(kind="robots", list_url=elsewhere,
                           text=f"{out['name']}'s job list is on another site that asks tools like jobwatch not to read it. "
                                f"jobwatch will not read it; open it yourself: {elsewhere}")
                return out
            found = _counts(src, text, page=scan.html) or _boards_from_job_link(src, text)
        if found:
            out.update(kind="ats", boards=found, text=_boards_text(found))
            return out
        if scan.roles:
            n = len(scan.roles)
            out.update(kind="page", roles=n, etag=scan.etag, last_modified=scan.last_modified,
                       text=f"Plain page: {n} job link{'' if n == 1 else 's'}; new links will be reported.")
            return out
        out.update(kind="script_only", text=scan.note or SCRIPT_NOTE)
        return out
    except Exception as e:
        out.update(kind="error", text=f"Could not look that up right now ({type(e).__name__}). Check your connection and try "
                                      "again.")
        return out


def _boards_from_job_link(src, url: str) -> List[tuple]:
    """A pasted job link the page reader could not use: the board it belongs to, found by the lead resolver."""
    from jobwatch import sources as real
    from jobwatch.models import Company
    try:
        jobs = (getattr(src, "resolve_lead", None) or real.resolve_lead)(url)
    except Exception:
        return []
    out, seen = [], set()
    for j in jobs or []:
        if j.source in real.ATS and (j.source, j.token.lower()) not in seen:
            seen.add((j.source, j.token.lower()))
            board = Company(j.company or j.token, j.source, j.token)
            try:
                probe = getattr(src, "_probe_count", None)
                n = probe(j.source, j.token) if probe else len(src.fetch_company(board) or [])
            except Exception:
                n = 0
            if n:
                out.append((board, n))
    return out
