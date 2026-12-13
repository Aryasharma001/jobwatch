"""Shared helpers for every source module. Standard library only; all HTTP goes through jobwatch.net."""
from __future__ import annotations

import encodings.idna as idna_codec
import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Optional
from urllib.parse import unquote

from jobwatch import net, posting_time
from jobwatch.matching import WEAK_TECH_HINT_RX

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
_UHOST_RE = re.compile(r"(?:[\w-]+\.)+[\w-]{2,}")
_TLD_RE = re.compile(r"[a-z]{2,}|xn--[a-z0-9-]+")
# Characters IDNA (nameprep table B.1) silently drops, and the dot variants the idna codec treats as label separators.
_HOST_FOLD = dict.fromkeys(map(ord, "­͏᠆᠋᠌᠍​‌‍⁠﻿"), None)
_HOST_FOLD.update(dict.fromkeys(range(0xFE00, 0xFE10), None))
_HOST_FOLD.update(dict.fromkeys(map(ord, "。．｡"), "."))


def _host_text(text: str) -> str:
    if "%" in text:
        text = unquote(text)
    if not text.isascii():
        text = unicodedata.normalize("NFKC", text).translate(_HOST_FOLD)
    return text


def _ascii_label(label: str) -> str:
    if label.isascii():
        return label.lower()
    try:
        return idna_codec.ToASCII(label).decode("ascii").lower()
    except UnicodeError:
        return label.lower()


def off_limits_site(text: str) -> str:
    """Display name of the off-limits job site when `text` is or contains a link/host of one (e.g. 'LinkedIn'), else ''.
    Pure string check: callers use it BEFORE any request so those sites are never contacted. Hosts are read the way the
    request layer would resolve them (percent-decoding, NFKC, IDNA mapping, Unicode dots), so look-alike spellings match too."""
    text = _host_text(str(text or ""))
    for m in (_HOST_RE if text.isascii() else _UHOST_RE).finditer(text):
        labels = [_ascii_label(lab) for lab in m.group(0).split(".")]
        if not _TLD_RE.fullmatch(labels[-1]):
            continue
        for lab in labels[:-1]:
            if lab in OFF_LIMITS:
                return OFF_LIMITS[lab]
        if labels[-2:] == ["angel", "co"]:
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


def iso(v, source_tz: Optional[tzinfo] = None) -> str:
    """Any posting-date value (ISO, epoch s/ms, RFC 2822, 'March 5, 2026', '3 days ago') -> posting_time.to_iso form; '' when unknown."""
    return posting_time.to_iso(posting_time.normalize(v, source_tz=source_tz))


def epoch_iso(v) -> str:
    return iso(v)


def relative_posted(text: str, today: Optional[datetime] = None) -> str:
    """'Posted 3 Days Ago' / 'Posted Today' / 'Posted 30+ Days Ago' (a lower bound) -> UTC timestamp relative to `today`."""
    return posting_time.to_iso(posting_time.normalize(text, now=today))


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


def weak_tech_hint(title: str) -> bool:
    return bool(WEAK_TECH_HINT_RX.search(title or ""))


def looks_engineering(title: str) -> bool:
    t = title or ""
    if not _ENG_RE.search(t):
        # unusual but technical titles ("Technologist", "Code Wrangler") get in; matching reads their description
        return weak_tech_hint(t) and not _NOT_ENG_RE.search(t)
    # "Sales Engineer"/"Solutions Engineer" are kept (the fit scorer has an FDE family); plain sales/marketing titles are dropped
    return not (_NOT_ENG_RE.search(t) and not re.search(r"engineer|developer|programmer|architect", t, re.I))


def is_unusual_title(title: str) -> bool:
    return looks_engineering(title) and not _ENG_RE.search(title or "")


def remote_location(loc: str) -> str:
    """Normalise the free-form 'where can I work from' text of remote boards so the matcher's rules work:
    worldwide-ish -> 'Remote - Anywhere' (plain remote), otherwise 'Remote - <restriction>'."""
    s = re.sub(r"\s+", " ", str(loc or "")).strip()
    low = s.lower()
    if not s or re.fullmatch(r"(remote[ ,-]*)?(worldwide|anywhere( in the world)?|global(ly)?|earth|any location|world)?", low):
        return "Remote - Anywhere"
    return "Remote - " + s
