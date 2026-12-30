"""Daily discovery of new companies' careers boards (the discovery lane: scheduler, once a day, never while a market sweep runs).

Where new boards come from (docs/SOURCES.md):
- The Wayback Machine's CDX index (ARCHIVE_CDX; its robots.txt is absent): board addresses on the vendors of ARCHIVE archived
  since the last run. Each pattern keeps its own start time; a failed lookup keeps it, so the next run covers that day too
  (LAG_S of overlap, because the index lags behind the captures). Requests are sequential, at least ARCHIVE_GAP_S apart, at
  most ARCHIVE_PAGES pages of ARCHIVE_LIMIT lines per pattern. A 429 or 503 with a Retry-After up to MAX_WAIT_S is waited out
  once; a longer wait, or a 429 with none, ends the archive lookups for this run. A pattern failing FAIL_BACKOFF runs in a row
  is tried once a week.
- Workable's documented cross-company search (WORKABLE_SEARCH, allowed by its robots.txt): engineering roles posted since the
  last run in India and the person's places. It names companies, not accounts, so each new name is looked up with the
  adapter's one documented account read, and kept only when that account's own name is the company's.
- Certificate transparency (crt.sh) is not used: its robots.txt answered HTTP 502 on every check, which keeps jobwatch away,
  so no vendor's certificates could be sampled.
- Ashby and SmartRecruiters are not looked for: robots.txt of their API hosts keeps jobwatch away (HTTP 401; Disallow: /), so a
  new board there could never be read here.

Every new board is read once through its adapter, robots.txt first, with the false-company guards of boardprobe (sandbox, demo
and test boards, placeholder postings, a guessed account whose name differs). It is added to the local companies table (tier
TIER, never the shipped registry) when it has an engineering posting in India or one of the person's places (Greenhouse, Lever
and Ashby also open remote ones), and is not a dream company or one marked Not this company. The market lane reads it every
sweep. At most MAX_ADD boards a day and MAX_PROBES reads a run; a board read once is not read again for SEEN_TTL_S.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlencode, urlsplit

from jobwatch import matching, net
from jobwatch.db import norm_company
from jobwatch.discovery import boardprobe as bp
from jobwatch.models import Company
from jobwatch.sources import ATS, _common, board_links, robots

TIER = "found"
STATE_KEY = "discovery_state"
SEEN_KEY = "discovery_seen"
ENABLED_KEY = "discovery_enabled"
EVERY_S = 24 * 3600.0
MAX_ADD = 100                 # new boards a day
MAX_PROBES = 300              # candidate boards read in one run
MAX_RUN_S = 2 * 3600.0        # a run ends after this long (pauses for market sweeps included); the rest waits for the next
ARCHIVE_CDX = "https://web.archive.org/cdx/search/cdx"
ARCHIVE_GAP_S = 2.0
ARCHIVE_LIMIT = 5000
ARCHIVE_PAGES = 3
ARCHIVE_TIMEOUT = 120
LAG_S = 2 * 86400.0
FIRST_WINDOW_S = 7 * 86400.0
MAX_WINDOW_S = 7 * 86400.0          # wider windows timed out (HTTP 504) on 2026-12-31
MAX_WAIT_S = 300.0
FAIL_BACKOFF = 3
BACKOFF_S = 7 * 86400.0
SEEN_TTL_S = 90 * 86400.0
SEEN_MAX = 30_000
PENDING_MAX = 3000
PENDING_TRIES = 2
WORKABLE_SEARCH = "https://jobs.workable.com/jobs.md"
WORKABLE_QUERIES = ("software engineer", "developer")
WORKABLE_PLACES = 3           # India and at most this many more of the person's places
WORKABLE_LOOKUPS = 10         # new company names looked up a run
WORKABLE_SLUGS = 2            # account names tried per company name
SEARCH_KEY = "workable search"

_INDIA_WORDS = ("India", "IND", "Bangalore", "Bengaluru", "Hyderabad", "Pune", "Chennai", "Gurgaon", "Gurugram", "Noida",
                "Mumbai", "Kolkata", "Ahmedabad", "Kochi", "Karnataka", "Telangana", "Maharashtra", "Tamil")
_WORKDAY_JOB = (r"^https?://[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com(:[0-9]+)?/([a-zA-Z]{2}-[a-zA-Z]{2}/)?[A-Za-z0-9_.-]+/job/"
                r"[^/]*(%s)[^/]*/")


@dataclass(frozen=True)
class Pattern:
    key: str
    ats: str
    url: str
    match: str = "prefix"
    filter: str = ""


ARCHIVE: Tuple[Pattern, ...] = (
    Pattern("keka", "keka", "keka.com", "domain", r"^https?://[a-z0-9-]+\.keka\.com(:[0-9]+)?/careers"),
    Pattern("zohorecruit.in", "zohorecruit", "zohorecruit.in", "domain",
            r"^https?://[a-z0-9-]+\.zohorecruit\.in(:[0-9]+)?/jobs/Careers"),
    Pattern("zohorecruit.com", "zohorecruit", "zohorecruit.com", "domain",
            r"^https?://[a-z0-9-]+\.zohorecruit\.com(:[0-9]+)?/jobs/Careers"),
    Pattern("workday", "workday", "myworkdayjobs.com", "domain"),     # filter: postings in India or your places (_workday_filter)
    Pattern("workable", "workable", "apply.workable.com/"),
    Pattern("lever", "lever", "jobs.lever.co/"),
    Pattern("greenhouse", "greenhouse", "boards.greenhouse.io/"),
    Pattern("greenhouse job-boards", "greenhouse", "job-boards.greenhouse.io/"),
    Pattern("kula", "kula", "careers.kula.ai/"),
    Pattern("recruitee", "recruitee", "recruitee.com", "domain"),
    Pattern("breezy", "breezy", "breezy.hr", "domain"),
    Pattern("bamboohr", "bamboohr", "bamboohr.com", "domain", r"^https?://[a-z0-9-]+\.bamboohr\.com(:[0-9]+)?/careers"),
    Pattern("teamtailor", "teamtailor", "teamtailor.com", "domain"),
    Pattern("pinpoint", "pinpoint", "pinpointhq.com", "domain"),
    Pattern("jazzhr", "jazzhr", "applytojob.com", "domain"),
)
# robots.txt is checked on the address each reader asks; these readers do not check it themselves
LIST_URL = {"greenhouse": "https://boards-api.greenhouse.io/v1/boards/{t}/jobs", "lever": "https://api.lever.co/v0/postings/{t}",
            "ashby": "https://api.ashbyhq.com/posting-api/job-board/{t}",
            "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{t}/postings",
            "recruitee": "https://{t}.recruitee.com/api/offers/", "breezy": "https://{t}.breezy.hr/json",
            "bamboohr": "https://{t}.bamboohr.com/careers/list", "teamtailor": "https://{t}.teamtailor.com/jobs.rss",
            "pinpoint": "https://{t}.pinpointhq.com/postings.json", "jazzhr": "https://{t}.applytojob.com/apply"}
_HOST_ATS = frozenset({"keka", "zohorecruit", "recruitee", "breezy", "bamboohr", "teamtailor", "pinpoint", "jazzhr"})
NOT_TENANT = frozenset({"www", "app", "api", "help", "blog", "developers", "developer", "status", "community", "support",
                        "partners", "docs", "marketplace", "login", "signup", "academy", "careers", "mail", "static", "cdn",
                        "assets", "accounts", "recruit", "admin", "portal", "web", "m", "go", "info", "hr", "jobs", "apply",
                        "test", "demo", "sandbox", "staging", "dev", "qa", "uat"})
NOT_PATH = frozenset({"j", "api", "static", "assets", "careers", "jobs", "robots.txt", "favicon.ico", "sitemap.xml", "en", "de",
                      "fr", "es", "auth", "candidates", "account", "accounts", "widget", "oops", "404", "privacy", "terms",
                      "cdn-cgi", "_next", "embed", "oneclick-ui", "sr-jobs", "job", "search", "login"})
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2,4})?$")
_WD_HOST = re.compile(r"([a-z0-9-]+)\.(wd\d{1,3})\.myworkdayjobs\.com")
_SEARCH_ROW = re.compile(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|")
_PLACEHOLDER = re.compile(r"^\s*(?:test|testing|demo|sample|dummy|template)(?:\s+(?:job|posting|role|position|opening))?\s*$"
                          r"|\bdo not apply\b", re.I)


def enabled(store) -> bool:
    try:
        return bool(store.get_setting(ENABLED_KEY, True))
    except Exception:
        return True


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _state(store) -> dict:
    try:
        st = store.get_setting(STATE_KEY, {})
    except Exception:
        st = {}
    return st if isinstance(st, dict) else {}


def last_run(store) -> Optional[float]:
    v = _state(store).get("last_run")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def status(store, now: Optional[float] = None) -> dict:
    """{"enabled", "last_run" (epoch or None), "today" (boards added on today's local date), "total", "sources"}. Never raises."""
    st = _state(store)
    t = time.time() if now is None else now
    return {"enabled": enabled(store), "last_run": last_run(store),
            "today": int(st.get("today") or 0) if st.get("day") == _day(t) else 0, "total": int(st.get("total") or 0),
            "sources": dict(st.get("sources") or {})}


def found_text(n: int) -> str:
    return "Found 1 new company's careers board today" if n == 1 else f"Found {n} new companies' careers boards today"


@dataclass
class DiscoveryRun:
    kind: str = "discovery"
    started: float = 0.0
    seconds: float = 0.0
    added: int = 0
    probed: int = 0
    candidates: int = 0
    requests: int = 0                   # archive and search requests
    pending: int = 0                    # candidates left for the next run
    errors: int = 0
    stopped: bool = False
    sources: dict = field(default_factory=dict)     # source -> {"tokens", "new", "added", "last"}
    boards: list = field(default_factory=list)      # "ats:token" of every board added
    error_messages: list = field(default_factory=list)

    def asdict(self):
        return asdict(self)

    def summary(self) -> str:
        return found_text(self.added)


# ---------------------------------------------------------------------------------------------------------- addresses -> tokens
def token_of(url: str, ats: str) -> Optional[str]:
    """The board token of `ats` in one archived address, or None (a vendor's own pages, a sandbox or test board, a malformed
    token)."""
    try:
        sp = urlsplit(str(url or "").strip())
        host = (sp.hostname or "").lower()
    except ValueError:
        return None
    if ats == "workday":
        m = _WD_HOST.fullmatch(host)
        parts = [p for p in unquote(sp.path).split("/") if p]
        if parts and _LOCALE.match(parts[0]):
            parts = parts[1:]
        if not m or len(parts) < 2 or parts[1] != "job" or parts[0].lower() in ("wday", "job"):
            return None
        tok = f"{m.group(1)}/{m.group(2)}/{parts[0]}"
    else:
        found = [c.token for c in board_links(str(url)) if c.ats == ats]
        if not found:
            return None
        tok = found[0].lower() if ats in ("keka", "zohorecruit", "jazzhr") else found[0]
        if ats in _HOST_ATS:
            label = tok.split(".", 1)[0].lower()
            if label in NOT_TENANT or label.startswith("www"):
                return None
        elif tok.lower() in NOT_PATH:
            return None
    if not bp.valid_token(ats, tok) or bp.is_noise_token(ats, tok):
        return None
    return tok


def archive_url(p: Pattern, since: float, resume: str = "", flt: str = "") -> str:
    q = {"url": p.url, "matchType": p.match, "from": time.strftime("%Y%m%d%H%M%S", time.gmtime(max(0.0, since))),
         "fl": "original", "collapse": "urlkey", "limit": str(ARCHIVE_LIMIT), "showResumeKey": "true"}
    if p.filter or flt:
        q["filter"] = "original:" + (p.filter or flt)
    if resume:
        q["resumeKey"] = resume
    return ARCHIVE_CDX + "?" + urlencode(q)


def _words(text: str) -> List[str]:
    return re.findall(r"[A-Za-z]+", text or "")


def _workday_filter(profile) -> str:
    """Workday's archived postings in India or one of the person's places (the place is written into each posting address)."""
    extra = []
    for loc in getattr(profile, "locations", None) or []:
        w = _words(loc)
        if w and " ".join(w).lower() not in ("remote", "india"):
            extra.append("[-_ ]?".join(x[:1].upper() + x[1:] for x in w))
    return _WORKDAY_JOB % "|".join(list(_INDIA_WORDS) + extra[:WORKABLE_PLACES])


def near_rule(profile) -> Callable[[str], bool]:
    """location -> True when it names one of the person's places (matching.location_variants; Remote is left to the vendor
    rules)."""
    terms = set()
    for loc in getattr(profile, "locations", None) or []:
        for v in matching.location_variants(loc or ""):
            if v and v not in ("remote", "anywhere"):
                terms.add(v)
    if not terms:
        return lambda loc: False
    rx = re.compile(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % "|".join(sorted(map(re.escape, terms), key=len, reverse=True)), re.I)
    return lambda loc: bool(rx.search(loc or ""))


def worth(ats: str, jobs, near: Callable[[str], bool]) -> int:
    """Engineering postings (no placeholders) located in India or the person's places, and for Greenhouse, Lever and Ashby open
    remote ones too: the harvest's place rules."""
    n = 0
    for j in jobs or ():
        if not _common.looks_engineering(j.title) or _PLACEHOLDER.search(j.title or ""):
            continue
        if bp.india_job(ats, j) or near(j.location) or (ats in bp.TOKEN_ATS and bp.is_remote(j.location)):
            n += 1
    return n


def probe_board(ats: str, token: str):
    """boardprobe.probe_jobs after robots.txt allows the address the reader asks (readers that check it themselves skip this)."""
    url = LIST_URL.get(ats)
    if url:
        try:
            robots.require(url.format(t=quote(token, safe="")))
        except Exception as e:
            return ("robots",) if "robots.txt asks jobwatch not to read" in str(e) else ("error", f"{type(e).__name__}: {e}")
    return bp.probe_jobs(ats, token)


def owner_name(ats: str, token: str) -> Optional[str]:
    fn = getattr(ATS.get(ats), "owner", None)
    try:
        return (fn(token) or None) if fn else None
    except Exception:
        return None


def _core(name: str) -> str:
    return bp.norm(bp.SUFFIX_RE.sub(" ", (name or "").lower()))


def owner_matches(name: str, owner) -> bool:
    """A guessed account belongs to `name`: its own name is the same once legal words are dropped (or one holds the other,
    five letters at least)."""
    a, b = _core(name), _core(owner or "")
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a))


def search_rows(text: str) -> List[Tuple[str, str, str]]:
    """(title, company, location) of each row of a Workable job-search answer (a Markdown table)."""
    out = []
    for line in str(text or "").splitlines():
        m = _SEARCH_ROW.match(line.strip())
        if m and m.group(1) != "Title" and not set(m.group(1)) <= set("-: "):
            out.append((m.group(1), m.group(2), m.group(3)))
    return out


# ------------------------------------------------------------------------------------------------------------------- the run
class _Stop(Exception):
    pass


class _Run:
    def __init__(self, store, profile, *, now, clock, sleep, get, probe, owner, registry, turn, should_stop, gaps, patterns,
                 search, max_add, max_probes):
        self.store, self.profile, self.now, self.clock, self.sleep = store, profile, now, clock, sleep
        self.get, self.probe, self.owner, self.registry = get, probe, owner, registry
        self.turn, self.should_stop, self.patterns, self.search = turn, should_stop, patterns, search
        self.max_add, self.max_probes = max_add, max_probes
        self.pacer = bp.Pacer(gaps=bp.VENDOR_GAP if gaps is None else gaps, max_hold=-1)   # a 429: that vendor waits a day
        self.state = _state(store)
        seen = store.get_setting(SEEN_KEY, {})
        self.seen: Dict[str, float] = {k: float(v) for k, v in (seen.items() if isinstance(seen, dict) else ())
                                       if isinstance(v, (int, float)) and now - float(v) < SEEN_TTL_S}
        self.res = DiscoveryRun(started=now)
        self.last_archive = -1e18
        self.archive_open = True
        self.near = near_rule(profile)

    # -------------------------------------------------------------------------------------------- pacing and stopping
    def go(self) -> None:
        """Before each request: stop when asked or past MAX_RUN_S; wait for the market lane's turn (never overlapping a sweep)."""
        if (self.should_stop and self.should_stop()) or self.clock() - self.now > MAX_RUN_S:
            raise _Stop()
        if self.turn is not None and not self.turn():
            raise _Stop()

    def _wait(self, seconds: float) -> None:
        """Wait between requests; a market sweep that falls due meanwhile runs (the turn is given up while waiting)."""
        end = self.clock() + max(0.0, seconds)
        while self.clock() < end:
            if (self.should_stop and self.should_stop()) or (self.turn is not None and not self.turn()):
                raise _Stop()
            self.sleep(min(1.0, end - self.clock()))

    def source(self, key: str) -> dict:
        return self.res.sources.setdefault(key, {"tokens": 0, "new": 0, "added": 0, "last": ""})

    # ------------------------------------------------------------------------------------------------------------ archive
    def archive_get(self, url: str) -> str:
        """One archive request, at least ARCHIVE_GAP_S after the last; a 429 or 503 with a short Retry-After is waited out
        once."""
        for attempt in range(2):
            self._wait(self.last_archive + ARCHIVE_GAP_S - self.clock())
            self.go()
            self.res.requests += 1
            try:
                return self.get(url, ARCHIVE_TIMEOUT)
            except net.HttpError as e:
                if e.status not in (429, 503):
                    raise
                wait = e.hold if e.hold is not None else e.retry_after
                if wait is None and e.status == 503:
                    raise                                   # overloaded: this pattern fails, the others are still asked
                if attempt or wait is None or wait > MAX_WAIT_S:
                    self.archive_open = False
                    raise
                self.last_archive = self.clock()
                self._wait(max(float(wait), ARCHIVE_GAP_S))
            finally:
                self.last_archive = self.clock()
        raise RuntimeError("unreachable")

    def archive(self, out: List[Tuple[str, str, str]]) -> None:
        """Adds (ats, token, "") of each archived board to `out` as each pattern completes (kept when the run stops)."""
        cursors = dict(self.state.get("cursor") or {})
        fails = dict(self.state.get("fails") or {})
        robots_ok = None
        for p in self.patterns:
            if not self.archive_open:
                break
            streak, tried = (fails.get(p.key) or [0, 0])[:2]
            if streak >= FAIL_BACKOFF and self.now - float(tried) < BACKOFF_S:
                self.source(p.key)["last"] = "skipped: failed %d runs in a row" % streak
                continue
            cur = cursors.get(p.key)
            since = (float(cur) - LAG_S) if isinstance(cur, (int, float)) else self.now - FIRST_WINDOW_S
            since = max(since, self.now - MAX_WINDOW_S)
            flt = _workday_filter(self.profile) if p.ats == "workday" else ""
            if robots_ok is None:
                robots_ok = robots.can_fetch(archive_url(p, since, flt=flt))
            if not robots_ok:
                self.source(p.key)["last"] = "robots.txt keeps jobwatch away"
                break
            src, toks, got, resume, done = self.source(p.key), set(), [], "", False
            try:
                for _page in range(ARCHIVE_PAGES):
                    lines = self.archive_get(archive_url(p, since, resume, flt)).splitlines()
                    resume = lines[-1].strip() if len(lines) >= 2 and not lines[-2].strip() else ""
                    for line in (lines[:-2] if resume else lines):
                        tok = token_of(line, p.ats)
                        if tok and (p.ats, tok.lower()) not in toks:
                            toks.add((p.ats, tok.lower()))
                            got.append((p.ats, tok, ""))
                    if not resume:
                        done = True
                        break
                out += got
                src["last"] = "ok" if done else "ok, more than %d pages" % ARCHIVE_PAGES
                cursors[p.key] = self.now
                fails.pop(p.key, None)
            except _Stop:
                raise
            except Exception as e:
                src["last"] = "HTTP %d" % e.status if isinstance(e, net.HttpError) else type(e).__name__
                fails[p.key] = [int(streak) + 1, self.now]
                cursors.setdefault(p.key, since + LAG_S)        # the next run asks from the same time again
            finally:
                src["tokens"] += len(toks)
                self.state["cursor"], self.state["fails"] = cursors, fails

    # ------------------------------------------------------------------------------------------------- Workable's search
    def search_names(self, known_names: set, out: List[Tuple[str, str, str]]) -> None:
        last = self.state.get("workable_at")
        days = 7 if not isinstance(last, (int, float)) else min(7, max(1, math.ceil((self.now - float(last)) / 86400.0)))
        places = ["India"] + [p for p in (getattr(self.profile, "locations", None) or [])
                              if _words(p) and " ".join(_words(p)).lower() not in ("india", "remote")][:WORKABLE_PLACES]
        src, names, ok = self.source(SEARCH_KEY), {}, False
        for place in dict.fromkeys(places):
            for q in WORKABLE_QUERIES:
                url = WORKABLE_SEARCH + "?" + urlencode({"query": q, "location": place, "day_range": days})
                if not robots.can_fetch(url):
                    src["last"] = "robots.txt keeps jobwatch away"
                    return
                self.go()
                self.res.requests += 1
                try:
                    text = self.get(url, 30)
                    ok = True
                except net.HttpError as e:
                    src["last"] = "HTTP %d" % e.status
                    if e.status == 429:
                        out += self._names(names, known_names, src)
                        return
                    continue
                except Exception as e:
                    src["last"] = type(e).__name__
                    continue
                for title, company, loc in search_rows(text):
                    if _common.looks_engineering(title) and (bp.in_india(loc) or self.near(loc)):
                        names.setdefault(" ".join(company.split()), loc)
        if ok:
            self.state["workable_at"] = self.now
            src["last"] = "ok"
        out += self._names(names, known_names, src)

    def _names(self, names: dict, known_names: set, src: dict) -> List[Tuple[str, str, str]]:
        out, looked = [], 0
        for name in names:
            key = "name:workable:" + bp.norm(name)
            if (name.casefold(), "workable") in known_names or key in self.seen or bp.is_noise(name):
                continue
            if looked >= WORKABLE_LOOKUPS:
                break
            looked += 1
            self.seen[key] = self.now
            src["tokens"] += 1
            out += [("workable", s, name) for s in bp.slug_variants(name)[:WORKABLE_SLUGS] if bp.valid_token("workable", s)]
        return out

    # ------------------------------------------------------------------------------------------------------------ probing
    def run(self) -> DiscoveryRun:
        res, store = self.res, self.store
        day = _day(self.now)
        today = int(self.state.get("today") or 0) if self.state.get("day") == day else 0
        room = max(0, self.max_add - today)
        try:
            listed = list(self.registry() or [])
        except Exception:
            listed = []
        try:
            listed += list(store.list_companies(enabled_only=False))
        except Exception:
            pass
        known = {(c.ats, str(c.token).lower()) for c in listed}
        known_names = {(str(c.name).casefold(), c.ats) for c in listed}
        try:
            hidden = set(store.suppressed_companies())
        except Exception:
            hidden = set()
        pending = [tuple(x) for x in (self.state.get("pending") or []) if isinstance(x, list) and len(x) == 4]
        found: List[Tuple[str, str, str]] = []
        later: List[list] = []
        try:
            if room:
                self.archive(found)
                if self.search:
                    self.search_names(known_names, found)
        except _Stop:
            res.stopped = True
        queue: List[tuple] = [(a, t, n, int(k)) for a, t, n, k in pending
                              if (a, str(t).lower()) not in known and f"{a}:{str(t).lower()}" not in self.seen]
        have = {(a, t.lower()) for a, t, _n, _k in queue}
        fresh: Dict[str, list] = {}
        for ats, tok, name in found:
            k = (ats, tok.lower())
            if k in have or k in known or f"{ats}:{tok.lower()}" in self.seen or ats not in ATS:
                continue
            have.add(k)
            fresh.setdefault(_source_key(ats, name), []).append((ats, tok, name, 0))
            self.source(_source_key(ats, name))["new"] += 1
        lanes = list(fresh.values())          # one of each source in turn, so one busy vendor does not take every read
        while any(lanes):
            queue += [lane.pop(0) for lane in lanes if lane]
        res.candidates = len(queue)
        named_done: set = set()
        added: List[Company] = []
        for i, (ats, tok, name, tries) in enumerate(queue):
            if res.stopped or len(added) >= room or res.probed >= self.max_probes:
                later += [[a, t, n, k] for a, t, n, k in queue[i:]]
                break
            if name and bp.norm(name) in named_done:
                continue
            if not self.pacer.wait(ats):
                later.append([ats, tok, name, tries])
                continue
            try:
                self.go()
            except _Stop:
                res.stopped = True
                later += [[a, t, n, k] for a, t, n, k in queue[i:]]
                break
            res.probed += 1
            r = self.probe(ats, tok)
            if r[0] == "error":
                res.errors += 1
                if len(r) > 2 and not self.pacer.hold(ats, r[2]):
                    res.error_messages.append(f"{ats} asked jobwatch to wait: its boards are read next time")
                if tries + 1 < PENDING_TRIES:
                    later.append([ats, tok, name, tries + 1])
                continue
            self.seen[f"{ats}:{tok.lower()}"] = self.now
            if r[0] != "ok" or not worth(ats, r[1], self.near):
                continue
            owner = r[2] if len(r) > 2 else None
            if name and not owner_matches(name, owner):
                continue
            if ats == "greenhouse" and not owner:
                owner = self.owner(ats, tok)
            title = name or bp.display_name(ats, tok, owner)
            if bp.is_noise(title) or (title.casefold(), ats) in known_names or norm_company(title) in hidden \
                    or _is_dream(store, title, ats, tok):
                continue
            known_names.add((title.casefold(), ats))
            if name:
                named_done.add(bp.norm(name))
            added.append(Company(title[:200], ats, tok, True, TIER))
            self.source(_source_key(ats, name))["added"] += 1
        n = 0
        if added:
            try:
                n = int(store.add_found_boards(added))
            except Exception as e:
                res.errors += 1
                res.error_messages.append(f"could not store the new boards: {type(e).__name__}")
        res.added, res.boards = n, [f"{c.ats}:{c.token}" for c in added]
        res.pending = len(later[:PENDING_MAX])
        self._save(day, today + n, later[:PENDING_MAX])
        res.seconds = max(0.0, self.clock() - self.now)
        return res

    def _save(self, day: str, today: int, later: list) -> None:
        st = self.state
        stats = dict(st.get("sources") or {})
        for key, s in self.res.sources.items():
            old = stats.get(key) or {}
            stats[key] = {"runs": int(old.get("runs") or 0) + 1, "tokens": int(old.get("tokens") or 0) + s["tokens"],
                          "new": int(old.get("new") or 0) + s["new"], "added": int(old.get("added") or 0) + s["added"],
                          "last": s["last"] or old.get("last", "")}
        st.update(last_run=self.now, day=day, today=today, total=int(st.get("total") or 0) + self.res.added,
                  last_added=self.res.added, pending=later, sources=stats)
        keep = sorted(self.seen.items(), key=lambda kv: kv[1])[-SEEN_MAX:]
        try:
            self.store.set_setting(STATE_KEY, st)
            self.store.set_setting(SEEN_KEY, dict(keep))
        except Exception as e:
            self.res.errors += 1
            self.res.error_messages.append(f"could not save the discovery state: {type(e).__name__}")


def _source_key(ats: str, name: str) -> str:
    return SEARCH_KEY if name else ats


def _is_dream(store, name: str, ats: str, token: str) -> bool:
    try:
        return bool(store.is_dream(company=name, source=ats, token=token))
    except Exception:
        return False


def _http_get(url: str, timeout: float) -> str:
    return net.http_get(url, timeout=timeout, retries=0)


def run(store, profile, *, should_stop: Optional[Callable[[], bool]] = None, wait_turn: Optional[Callable[[], bool]] = None,
        on_progress: Optional[Callable] = None, now: Optional[float] = None, clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep, get: Callable[[str, float], str] = _http_get,
        probe: Callable = probe_board, owner: Callable = owner_name, registry: Optional[Callable] = None,
        gaps: Optional[dict] = None, vendors: Optional[Tuple[str, ...]] = None, search: Optional[bool] = None,
        max_add: int = MAX_ADD, max_probes: int = MAX_PROBES) -> DiscoveryRun:
    """One discovery run (see the module text). `vendors` limits the archive patterns to those whose key or vendor is named, and
    Workable's search to runs that name "workable" (None: all); `wait_turn()` is the scheduler's gate before each request."""
    if registry is None:
        from jobwatch.sources import market_companies as registry
    pats = tuple(p for p in ARCHIVE if vendors is None or p.key in vendors or p.ats in vendors)
    look = (vendors is None or "workable" in vendors) if search is None else bool(search)
    r = _Run(store, profile, now=clock() if now is None else now, clock=clock, sleep=sleep, get=get, probe=probe, owner=owner,
             registry=registry, turn=wait_turn, should_stop=should_stop, gaps=gaps, patterns=pats, search=look,
             max_add=max(0, int(max_add)), max_probes=max(0, int(max_probes)))
    res = r.run()
    if on_progress:
        try:
            on_progress(res.probed, res.candidates)
        except Exception:
            pass
    return res
