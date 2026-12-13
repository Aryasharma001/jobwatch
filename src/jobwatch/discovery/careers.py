from __future__ import annotations

import re
import time
from typing import Callable, List, Optional
from urllib.parse import quote, urlparse

from jobwatch import net
from jobwatch.discovery.extract import URL_RE
from jobwatch.discovery.providers import Fetcher
from jobwatch.models import Company, Job
from jobwatch.sources import leads
from jobwatch.sources._common import SourceError, is_ssl_error, off_limits_site

MAX_PROBES = leads.MAX_PROBES
TIMEOUT = leads.TIMEOUT
MAX_BOARDS = 3
DEADLINE = 30.0
SSL_MSG = "HTTPS certificate check failed; see Settings for the certificate tip"


def _domain(domain: Optional[str]) -> str:
    d = str(domain or "").strip().lower()
    if not d:
        return ""
    host = urlparse(d if "://" in d else "https://" + d).hostname or ""
    host = re.sub(r"^(www|careers|jobs)\.", "", host)
    return host if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) and not off_limits_site(host) else ""


def _board_urls(slug: str) -> List[str]:
    q = quote(slug)
    out = [f"https://job-boards.greenhouse.io/{q}", f"https://jobs.lever.co/{q}", f"https://jobs.ashbyhq.com/{q}",
           f"https://apply.workable.com/{q}"]
    if re.fullmatch(r"[a-z0-9-]+", slug):
        out.append(f"https://{slug}.recruitee.com")
    return out


def candidate_career_urls(company: str, domain: Optional[str] = None) -> List[str]:
    if off_limits_site(company or "") or off_limits_site(domain or ""):
        return []
    d = _domain(domain)
    urls = [f"https://careers.{d}", f"https://{d}/careers", f"https://{d}/jobs", f"https://jobs.{d}"] if d else []
    for slug in leads.slug_variants(company or "")[:2]:
        urls += _board_urls(slug)
    return [u for u in dict.fromkeys(urls) if not off_limits_site(u)]


class _Probes:
    def __init__(self, n: int, deadline: float):
        self.left, self.until = n, time.monotonic() + deadline

    def take(self) -> bool:
        if self.left <= 0 or time.monotonic() > self.until:
            return False
        self.left -= 1
        return True


def _boards_in_page(page: str) -> List[Company]:
    out, seen = [], set()
    for u in URL_RE.findall(page or ""):
        if off_limits_site(u):
            continue
        parsed = leads.parse_job_url(u)
        if parsed and parsed[1] and (parsed[0], parsed[1].lower()) not in seen:
            seen.add((parsed[0], parsed[1].lower()))
            out.append(Company(parsed[1], parsed[0], parsed[1]))
    return out


def find_careers_postings(company: str, title: str, *, fetch: Optional[Fetcher] = None, domain: Optional[str] = None,
                          location: str = "", resolve_company: Optional[Callable[[str], List[Company]]] = None,
                          fetch_board: Optional[Callable[[Company], List[Job]]] = None) -> List[Job]:
    company = re.sub(r"\s+", " ", company or "").strip()
    if not company or not str(title or "").strip() or off_limits_site(company) or off_limits_site(domain or ""):
        return []
    fetch = fetch or net.http_get
    resolve_company = resolve_company or leads.resolve_company
    if fetch_board is None:
        import jobwatch.sources as S
        fetch_board = S.fetch_company
    probes = _Probes(MAX_PROBES, DEADLINE)
    pool: List[Job] = []
    seen = set()

    def read_boards(boards: List[Company], name: str) -> None:
        for c in boards[:MAX_BOARDS]:
            k = (c.ats, c.token.lower())
            if k in seen or not probes.take():
                continue
            seen.add(k)
            try:
                pool.extend(fetch_board(Company(name or c.name, c.ats, c.token)))
            except Exception as e:
                if is_ssl_error(e.__cause__ or e):
                    raise SourceError(SSL_MSG) from None

    try:
        read_boards(resolve_company(company), company)
    except SourceError:
        raise
    except Exception as e:
        if is_ssl_error(e):
            raise SourceError(SSL_MSG) from None
    if not leads.rank(pool, title, location):
        d = _domain(domain)
        for url in (candidate_career_urls(company, d)[:4] if d else []):
            if not probes.take():
                break
            try:
                page = fetch(url, timeout=TIMEOUT, retries=0)
            except Exception as e:
                if is_ssl_error(e):
                    raise SourceError(SSL_MSG) from None
                continue
            boards = _boards_in_page(page)
            if boards:
                read_boards(boards, company)
                break
    return [j for j in leads.rank(pool, title, location) if leads.title_score(title, j.title) >= leads.MIN_TITLE_SCORE]
