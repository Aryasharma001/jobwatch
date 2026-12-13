"""Shared helpers for every source module. Standard library only; all HTTP goes through jobwatch.net."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from jobwatch import net

TIMEOUT = 25      # seconds per request: market sweeps touch hundreds of boards, one slow host must not stall them
RETRIES = 2


class SourceError(Exception):
    """A source could not be read. The message is meant to be shown to the user / written to the event log."""


@dataclass
class SourceInfo:
    name: str
    kind: str          # "ats" (one company board) | "feed" (broad aggregator, not tied to a company)
    applyable: bool    # True only where the apply agent can fill the form (greenhouse, ashby, lever, workable, recruitee)
    notes: str = ""

    def asdict(self):
        return dict(name=self.name, kind=self.kind, applyable=self.applyable, notes=self.notes)


def is_ssl_error(e: BaseException) -> bool:
    """True for certificate-verification failures (not 'no such board'): callers re-raise these so the UI can explain them."""
    import ssl
    import urllib.error
    return (isinstance(e, ssl.SSLError) or (isinstance(e, urllib.error.URLError) and isinstance(e.reason, ssl.SSLError))
            or "CERTIFICATE_VERIFY" in str(e) or "SSL certificate problem" in str(e))


# Job sites that are never fetched (login/CAPTCHA walls, scraping forbidden by their terms). Keyed by a host label.
OFF_LIMITS = {"linkedin": "LinkedIn", "lnkd": "LinkedIn", "indeed": "Indeed", "naukri": "Naukri", "glassdoor": "Glassdoor",
              "instahyre": "Instahyre", "wellfound": "Wellfound", "cutshort": "Cutshort"}
_HOST_RE = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.I)


def off_limits_site(text: str) -> str:
    """Display name of the off-limits job site when `text` is or contains a link/host of one (e.g. 'LinkedIn'), else ''.
    Pure string check: callers use it BEFORE any request so those sites are never contacted."""
    for m in _HOST_RE.finditer(str(text or "")):
        host = m.group(0).lower()
        labels = host.split(".")
        for lab in labels[:-1]:
            if lab in OFF_LIMITS:
                return OFF_LIMITS[lab]
        if host == "angel.co" or host.endswith(".angel.co"):
            return "Wellfound"
    return ""


def jget(url: str, **kw):
    kw.setdefault("timeout", TIMEOUT)
    kw.setdefault("retries", RETRIES)
    return net.get_json(url, **kw)


def jpost(url: str, payload: dict, **kw):
    kw.setdefault("timeout", TIMEOUT)
    kw.setdefault("retries", RETRIES)
    return net.post_json(url, payload, **kw)


def tget(url: str, **kw) -> str:
    kw.setdefault("timeout", TIMEOUT)
    kw.setdefault("retries", RETRIES)
    return net.http_get(url, **kw)


def clean(text) -> str:
    """HTML (possibly entity-escaped HTML) -> single-line plain text."""
    t = html.unescape(str(text or ""))
    t = re.sub(r"<(script|style).*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<(br|/p|/li|/h\d|/div)\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    t = re.sub(r"[ \t\r\f\v ]+", " ", t)
    t = re.sub(r"\s*\n\s*", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def flatten(x) -> str:
    if isinstance(x, dict):
        return " ".join(flatten(v) for v in x.values())
    if isinstance(x, list):
        return " ".join(flatten(v) for v in x)
    return str(x or "")


def epoch_iso(v) -> str:
    """Unix seconds or milliseconds -> ISO date-time (UTC). '' when unusable."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n > 1e11:
        n /= 1000.0
    return datetime.fromtimestamp(n, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(s) -> str:
    """Best-effort normalisation of the date strings the feeds use to an ISO string; '' when unknown."""
    s = str(s or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        return epoch_iso(s)
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)", s)
    if m:
        return f"{m.group(1)}T{m.group(2)}"
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(re.sub(r"\s+", " ", s), fmt).strftime("%Y-%m-%dT%H:%M:%S" if "%H" in fmt else "%Y-%m-%d")
        except ValueError:
            continue
    return ""


def relative_posted(text: str, today: Optional[datetime] = None) -> str:
    """'Posted 3 Days Ago' / 'Posted Today' / 'Posted 30+ Days Ago' -> ISO date (approximate for '30+')."""
    t = (text or "").lower()
    now = today or datetime.now()
    if "today" in t:
        d = 0
    elif "yesterday" in t:
        d = 1
    else:
        m = re.search(r"(\d+)\+?\s*day", t)
        if not m:
            return ""
        d = int(m.group(1))
    return (now - timedelta(days=d)).strftime("%Y-%m-%d")


# A deliberately generous title filter used ONLY by broad non-company feeds (remote boards, HN) where most rows are not engineering.
# The real fit decision is matching.score(); this just keeps sales/marketing/support noise out of the database.
_ENG_RE = re.compile(
    r"engineer|developer|\bsde\b|\bswe\b|\bsdet\b|programmer|devops|\bsre\b|\bmts\b|member of technical staff|architect|"
    r"software|full[- ]?stack|back[- ]?end|front[- ]?end|\bqa\b|machine learning|\bml\b|\bllm\b|data scientist|data engineer|"
    r"research scientist|applied scientist|\bandroid\b|\bios\b|embedded|firmware|\bcto\b|tech(nical)? lead|"
    r"site reliability|platform|\bpython\b|\bjava\b|golang|\brust\b|\breact\b|\bnode\b", re.I)
_NOT_ENG_RE = re.compile(
    r"\b(sales|account executive|account manager|recruit\w*|marketing|copywrit\w*|content writer|bookkeep\w*|accountant|"
    r"customer (success|support|service)|support specialist|social media|virtual assistant|sdr|bdr|business development|"
    r"call center|telemarketer|paralegal|nurse|driver)\b", re.I)


def looks_engineering(title: str) -> bool:
    t = title or ""
    if not _ENG_RE.search(t):
        return False
    # "Sales Engineer"/"Solutions Engineer" are kept (the fit scorer has an FDE family); plain sales/marketing titles are dropped
    return not (_NOT_ENG_RE.search(t) and not re.search(r"engineer|developer|programmer|architect", t, re.I))


def remote_location(loc: str) -> str:
    """Normalise the free-form 'where can I work from' text of remote boards so the matcher's rules work:
    worldwide-ish -> 'Remote - Anywhere' (plain remote), otherwise 'Remote - <restriction>'."""
    s = re.sub(r"\s+", " ", str(loc or "")).strip()
    low = s.lower()
    if not s or re.fullmatch(r"(remote[ ,-]*)?(worldwide|anywhere( in the world)?|global(ly)?|earth|any location|world)?", low):
        return "Remote - Anywhere"
    return "Remote - " + s
