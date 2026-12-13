from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from jobwatch.sources import leads
from jobwatch.sources._common import clean, off_limits_site


@dataclass(frozen=True)
class Hit:
    url: str
    title: str = ""
    snippet: str = ""


@dataclass(frozen=True)
class Candidate:
    url: str
    ats: str
    token: str
    job_id: str
    company: str
    title: str


URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]{}]+", re.I)
_BARE_RE = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}/[^\s<>\"'()\[\]{}]*", re.I)
_CRUMB_RE = re.compile(r"^((?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,})((?:\s*›\s*[^\s›]+)+)\s*$", re.I)
_MD_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_TRACKING = re.compile(r"^(utm_\w+|gclid|gbraid|wbraid|fbclid|msclkid|dclid|yclid|mc_cid|mc_eid|_hsenc|_hsmi|igshid|trk|"
                       r"trkinfo|ref|referrer|refid|source|src|gh_src|lever-source(\[\])?|lever-origin|lever-via|ashby_src|"
                       r"utm|si|share|campaign|medium|ved|sa|usg)$", re.I)
_BRAND = re.compile(r"\s*[|·•–—-]\s*(greenhouse|lever|ashby|ashbyhq|workable|smartrecruiters|recruitee|teamtailor|breezy(\s*hr)?|"
                    r"bamboohr|personio|workday|rippling|gem|careers?|jobs?)\s*$", re.I)
_APPLY_PREFIX = re.compile(r"^(job application for|apply for|apply to|application for|job:)\s+", re.I)
_TRAIL = ".,;:!?)]>'\"…"


def _with_scheme(u: str) -> str:
    return u if re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", u, re.I) else "https://" + u


def canonical_url(url: str) -> str:
    u = str(url or "").strip().rstrip(_TRAIL)
    if not u:
        return ""
    try:
        p = urlparse(_with_scheme(u))
        port = p.port
    except ValueError:
        return ""
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return ""
    host = p.hostname.lower()
    if port and port not in (80, 443):
        host = f"{host}:{port}"
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)])
    path = re.sub(r"/{2,}", "/", p.path).rstrip("/")
    return urlunparse((p.scheme.lower(), host, path, "", query, ""))


def _tidy_title(title: str) -> str:
    t = clean(title)
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(2):
        t = _BRAND.sub("", t).strip()
    return _APPLY_PREFIX.sub("", t).strip()


def _split(title: str) -> Tuple[str, str]:
    t = _tidy_title(title)
    if not t:
        return "", ""
    jt, company, _ = leads.split_lead(t)
    return jt, company


def _company_from_token(token: str) -> str:
    base = token.split("/")[0] if token else ""
    return re.sub(r"[-_]+", " ", base).strip()


def extract(hits: Iterable[Hit]) -> List[Candidate]:
    out: List[Candidate] = []
    seen = set()
    for h in hits or ():
        raw = str(getattr(h, "url", "") or "").strip()
        title = str(getattr(h, "title", "") or "")
        if off_limits_site(raw) or off_limits_site(title):
            continue
        jt, company = _split(title)
        if not raw:
            if jt and company:
                key = ("lead", jt.lower(), company.lower())
                if key not in seen:
                    seen.add(key)
                    out.append(Candidate("", "", "", "", company, jt))
            continue
        url = canonical_url(raw)
        if not url or off_limits_site(url) or url in seen:
            continue
        seen.add(url)
        ats, token, job_id = leads.parse_job_url(url) or ("", "", "")
        out.append(Candidate(url, ats, token, job_id, company or _company_from_token(token), jt))
    return out


def _urls_in(line: str) -> List[Tuple[str, str]]:
    md = _MD_RE.findall(line)
    if md:
        return [(u, t) for t, u in md]
    m = _CRUMB_RE.match(line.strip())
    if m:
        parts = [s.strip() for s in m.group(2).split("›") if s.strip() and s.strip() not in ("...", "…")]
        return [("/".join([m.group(1)] + parts), "")]
    found = [u.rstrip(_TRAIL) for u in URL_RE.findall(line)]
    if not found:
        found = [u.rstrip(_TRAIL) for u in _BARE_RE.findall(line) if "@" not in u]
    return [(u, "") for u in found]


def _titleish(line: str) -> bool:
    if len(line) > 160 or line.endswith((".", "…")):
        return False
    jt, company = _split(line)
    return bool(jt and company) or bool(leads._ROLE_RE.search(line))


def parse_pasted(text: str) -> List[Hit]:
    """With any link present, text lines only title or describe links (a snippet must not become a lead); without links
    each line is a lead of its own."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in re.split(r"[\r\n]+", text or "")]
    tokens: List[Tuple[str, str, str]] = []
    for ln in lines:
        if not ln:
            continue
        pairs = _urls_in(ln)
        if pairs:
            rest = URL_RE.sub(" ", _MD_RE.sub(" ", ln)).strip(" -|:•·")
            for u, t in pairs:
                tokens.append(("url", u, t or (rest if len(pairs) == 1 and not _CRUMB_RE.match(ln) else "")))
        else:
            tokens.append(("text", ln, ""))
    if not any(k == "url" for k, _, _ in tokens):
        return [Hit("", lead) for lead in leads.parse_leads(text or "") if not off_limits_site(lead)]
    hits: List[Hit] = []
    pending: List[str] = []
    prev: Optional[int] = None

    def flush_snippet(lines_: List[str]) -> None:
        if prev is not None and lines_:
            h = hits[prev]
            hits[prev] = Hit(h.url, h.title, (h.snippet + " " + " ".join(lines_)).strip())

    for kind, val, inline in tokens:
        if kind == "text":
            pending.append(val)
            continue
        title = inline
        if not title and pending:
            idx = next((i for i in reversed(range(len(pending))) if _titleish(pending[i])), None)
            if idx is None:
                idx = 0 if prev is None else None
            if idx is not None:
                flush_snippet(pending[:idx])
                title = pending[idx]
            else:
                flush_snippet(pending)
        elif pending:
            flush_snippet(pending)
        pending = []
        hits.append(Hit(val, title, ""))
        prev = len(hits) - 1
    flush_snippet(pending)
    return [h for h in hits if not off_limits_site(h.url)]
