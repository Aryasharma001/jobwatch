"""One live read of a candidate board and the place rules that decide whether it is worth sweeping. Shared by
scripts/build_registry.py (the one-time registry harvest) and the daily discovery lane (discovery/tenants.py).

probe_jobs(ats, token) reads a board once through its adapter and returns its postings; probe(ats, token) returns the
harvest's counts. A Greenhouse, Lever or Ashby board is worth sweeping with an engineering posting located in India or open
remote; a board on any other vendor only with one located in India (an Indian place name, Workday's place in the posting
address, or SmartRecruiters' country code IN). Sandbox, demo, test and internal boards are noise.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import quote

from jobwatch import net
from jobwatch.models import Company
from jobwatch.sources import ATS, _common, robots

INDIA_RE = re.compile(r"\b(?:india|bengaluru|bangalore|hyderabad|pune|mumbai|gurugram|gurgaon|ncr|noida|chennai|delhi|"
                      r"kolkata|ahmedabad|"
                      r"kochi|jaipur|indore|chandigarh|coimbatore|thiruvananthapuram|trivandrum)\b", re.I)
# place names shared with other countries: in one location segment next to that country they are not India
_ELSEWHERE = r"japan|pakistan|sindh|new york|ny|ontario|canada|usa|united states|u\.s\.a?"
NOT_INDIA_RE = re.compile(rf"\b(?:kochi|hyderabad|delhi|ncr)\b[^;|]*\b(?:{_ELSEWHERE})\b"
                          rf"|\b(?:{_ELSEWHERE})\b[^;|]*\b(?:kochi|hyderabad|delhi|ncr)\b", re.I)
REMOTE_RE = re.compile(r"\b(?:remote|anywhere|worldwide|global)\b", re.I)
REMOTE_ELSEWHERE_RE = re.compile(r"\b(?:us|usa|u\.s|united states|canada|uk|united kingdom|europe|emea|eu|latam|brazil|mexico|"
                                 r"germany|france|spain|ireland|netherlands|poland|australia|japan|israel)\b", re.I)
REMOTE_OPEN_RE = re.compile(r"\b(?:worldwide|global|apac|asia|india)\b", re.I)
NOISE_RE = re.compile(r"internal|sandbox|example|staging|dummy|playground|\b(?:demo|test|testing|sample|trial)\b", re.I)
TOKEN_ATS = ("greenhouse", "lever", "ashby")   # hosts whose board URL carries the token as the first path segment
INDIA_ATS = ("keka", "zohorecruit", "workable", "workday", "smartrecruiters", "jazzhr", "kula", "oraclecloud")   # India required
HARVEST_ATS = TOKEN_ATS + INDIA_ATS
TOKEN_FORM = {"keka": r"[a-z0-9][a-z0-9-]*", "jazzhr": r"[a-z0-9][a-z0-9-]*",
              "zohorecruit": r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)*",
              "oraclecloud": r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.oraclecloud\.com/[A-Za-z0-9_-]+",
              "workday": r"[a-z0-9][a-z0-9-]*/wd\d{1,3}/[A-Za-z0-9][A-Za-z0-9_.-]*"}
SR_INDIA_RE = re.compile(r"(?:^|,\s*)IN(?:\s*\(remote\))?$")   # SmartRecruiters locations end in an upper-case country code
TOKEN_DEFAULT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
NOISE_TOKEN_RE = re.compile(r"demo|sandbox|staging|dummy|(?:^|[-_./])(?:test|testing|trial|uat|qa)(?:\d*$|[-_./])", re.I)
VENDOR_GAP = {"keka": 0.5, "zohorecruit": 0.3, "workday": 0.3, "smartrecruiters": 0.3, "jazzhr": 0.3, "kula": 1.0,
              "oraclecloud": 1.0, "workable": 3.0}   # seconds between probe starts on one vendor
MAX_HOLD = 900            # a 429 asking for a longer wait (or no stated wait) leaves that vendor for the next run
SUFFIX_RE = re.compile(r"\b(inc|llc|ltd|limited|pvt|technologies|technology|labs|software|systems|corp|corporation|group|co)\b")
_NO_HOST_RE = re.compile(r"could not resolve host|name or service not known|nodename nor servname|getaddrinfo failed", re.I)


def slug_variants(name: str, hints=()):
    n = re.sub(r"[^a-z0-9 &.-]", "", name.lower().replace("&", " and ")).replace(".", "").strip()
    core = re.sub(r"\s+", " ", SUFFIX_RE.sub("", n)).strip()
    guessed = []
    for base in (n, core):
        guessed += [base.replace(" ", ""), base.replace(" ", "-")]
    # very short guessed slugs collide with unrelated companies; they are only used when given explicitly as a hint
    out = list(hints) + [g for g in guessed if len(g) >= 4]
    return list(dict.fromkeys(re.sub(r"-+", "-", s).strip("-") for s in out if s and len(s) > 1))


def valid_token(ats: str, token: str) -> bool:
    return bool(re.fullmatch(TOKEN_FORM.get(ats, TOKEN_DEFAULT), token or ""))


def probe_jobs(ats: str, token: str):
    """-> ('ok', jobs, owner) | ('none',) | ('robots',) | ('error', msg[, retry_after]); owner is the board's own name when the
    same answer carries it (Workable, Zoho Recruit, Kula), else None."""
    owner = None
    try:
        if ats == "lever":   # US data centre only: the EU fallback in fetch() would double the cost of every miss
            jobs = ATS[ats].parse(_common.jget(f"https://api.lever.co/v0/postings/{token}?mode=json"), token, token)
        elif ats == "workable":   # the adapter's one documented GET per account, without a retry so a 429 is never repeated
            url = ATS[ats].LIST_URL.format(quote(token))
            robots.require(url)
            d = _common.jget(url, retries=0)
            jobs, owner = ATS[ats].parse(d, token, token), (d or {}).get("name")
        elif ats in ("zohorecruit", "kula"):   # no name passed: the reader takes the board's own name from its feed or page
            jobs = ATS[ats].fetch(Company("", ats, token))
            owner = next((j.company for j in jobs if j.company), None)
        else:
            jobs = ATS[ats].fetch(Company(token, ats, token))
    except net.HttpError as e:
        if e.status == 429:
            return ("error", str(e), e.hold if e.hold is not None else e.retry_after)
        return ("none",) if e.status in (400, 403, 404, 410, 422) else ("error", str(e))
    except (ValueError, KeyError, ET.ParseError):
        return ("none",)                      # not JSON or XML / unexpected shape (an HTML "no such site" page): no such board
    except Exception as e:
        cause = e.__cause__ if isinstance(e.__cause__, net.HttpError) else None
        if cause is not None and cause.status == 429:
            return ("error", str(e), cause.hold if cause.hold is not None else cause.retry_after)
        if "robots.txt asks jobwatch not to read" in str(e):
            return ("robots",)
        if "HTTP 40" in str(e) or _NO_HOST_RE.search(str(e)):
            return ("none",)
        return ("error", f"{type(e).__name__}: {e}")
    return ("ok", list(jobs or []), owner or None)


def india_job(ats: str, job) -> bool:
    """A posting located in India by the harvest's rules (place name, Workday's posting address, SmartRecruiters' code IN)."""
    return (in_india(job.location) or (ats == "workday" and in_india(workday_place(job.url)))
            or (ats == "smartrecruiters" and bool(SR_INDIA_RE.search((job.location or "").strip()))))


def probe(ats: str, token: str):
    """-> ('ok', jobs, eng, india, remote[, owner]) | ('none',) | ('robots',) | ('error', msg[, retry_after]); eng, india and
    remote count engineering-looking postings."""
    r = probe_jobs(ats, token)
    if r[0] != "ok":
        return r
    jobs, owner = r[1], r[2]
    if not jobs:
        return ("none",)
    eng = [j for j in jobs if _common.looks_engineering(j.title)]
    india = [j for j in eng if india_job(ats, j)]
    remote = [j for j in eng if is_remote(j.location)]
    return ("ok", len(jobs), len(eng), len(india), len(remote)) + ((owner,) if owner else ())


def in_india(location) -> bool:
    """An Indian place name in a location segment (';' or '|' separated) that does not put that name in another country."""
    return any(INDIA_RE.search(s) and not NOT_INDIA_RE.search(s) for s in re.split(r"[;|]", location or ""))


def workday_place(url) -> str:
    """The primary location Workday writes into a posting address (`.../job/Bengaluru-India/Title_R1` -> 'Bengaluru India')."""
    m = re.search(r"/job/([^/]+)/", url or "")
    return re.sub(r"[-_]+", " ", m.group(1)) if m else ""


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def is_remote(location) -> bool:
    """A remote posting open to India: remote/anywhere/worldwide wording that does not name another country or region, unless it
    also says worldwide, global, Asia or India."""
    loc = location or ""
    return bool(REMOTE_RE.search(loc)) and (not REMOTE_ELSEWHERE_RE.search(loc) or bool(REMOTE_OPEN_RE.search(loc)))


def is_noise(*texts) -> bool:
    """A board that is a sandbox, demo, test or internal-staff board rather than an employer's public careers page."""
    return any(NOISE_RE.search(t or "") for t in texts)


def is_noise_token(ats: str, token: str) -> bool:
    """is_noise() for a token, plus, on the India vendors, demo or test words inside a tenant or site name ('acmedemo',
    'x/wd1/Site_Test')."""
    return is_noise(re.sub(r"[-_./]+", " ", token)) or (ats in INDIA_ATS and bool(NOISE_TOKEN_RE.search(token)))


def _printable(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))


def display_name(ats: str, token: str, owner=None) -> str:
    """The board's own name when the ATS gives one, else the token made readable ('acme-corp' -> 'Acme Corp')."""
    if owner and owner.strip():
        return re.sub(r"\s+", " ", _printable(owner)).strip()
    if ats == "workday":
        token = token.split("/", 1)[0]
    elif ats == "zohorecruit" and "." in token:   # a site host: acme.zohorecruit.in -> acme, careers.acme.com -> acme
        labels = token.split(".")
        token = labels[1] if labels[0] in ("careers", "career", "jobs") and len(labels) > 2 else labels[0]
    words = re.split(r"[-_.\s]+", token)
    return " ".join(w[:1].upper() + w[1:] for w in words if w) or token


def same_company(candidate: str, owner) -> bool:
    """Loose match: a slug that merely collides with another company's board must not be registered."""
    a, b = norm(candidate), norm(owner)
    if not a or not b:
        return True
    return a in b or b in a or a[:5] == b[:5]


class Pacer:
    """Per-vendor pacing for probes: a minimum gap between probe starts (VENDOR_GAP) and 429 holds."""

    def __init__(self, gaps=None, max_hold=MAX_HOLD):
        self.gaps, self.max_hold = VENDOR_GAP if gaps is None else gaps, max_hold
        self.lock, self.next, self.until, self.stopped = threading.Lock(), {}, {}, set()

    def wait(self, ats: str) -> bool:
        """Sleep until `ats` may be probed again; False when the vendor is stopped for this run."""
        while True:
            with self.lock:
                if ats in self.stopped:
                    return False
                now = time.time()
                at = max(self.next.get(ats, 0), self.until.get(ats, 0))
                if at <= now:
                    self.next[ats] = now + self.gaps.get(ats, 0)
                    return True
            time.sleep(min(1.0, at - now))

    def hold(self, ats: str, retry_after) -> bool:
        """A 429: pause `ats` for its Retry-After (at least 60 s) and return True, or stop it for this run (wait unknown or longer
        than max_hold) and return False."""
        with self.lock:
            if retry_after is None or retry_after > self.max_hold:
                self.stopped.add(ats)
                return False
            self.until[ats] = max(self.until.get(ats, 0), time.time() + max(60.0, float(retry_after)))
            return True
