"""Hits/candidates -> live postings, each read from the employer's own ATS (which gives the exact posted time; search-engine
date filters are coarse recall only)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, List, Optional, Union
from urllib.parse import urlparse

from jobwatch import matching
from jobwatch.discovery import careers as _careers
from jobwatch.discovery.extract import Candidate, Hit, extract, parse_pasted
from jobwatch.discovery.providers import Budget, ProviderBlocked
from jobwatch.discovery.query import Query
from jobwatch.models import Job
from jobwatch.sources import leads
from jobwatch.sources._common import off_limits_site


@dataclass
class DiscoveryResult:
    jobs: List[Job] = field(default_factory=list)
    dead: List[str] = field(default_factory=list)          # candidate links whose posting is gone or unreadable
    resolved: int = 0
    skipped: int = 0                                       # candidates over the cap + postings older than max_age_hours
    notes: List[str] = field(default_factory=list)
    age_unknown: List[str] = field(default_factory=list)   # job keys kept without a readable posted time


def _candidates(items) -> List[Candidate]:
    if isinstance(items, str):
        items = [items]
    cands: List[Candidate] = []
    hits: List[Hit] = []
    for it in items or ():
        if isinstance(it, Candidate):
            cands.append(it)
        elif isinstance(it, Hit):
            hits.append(it)
        elif isinstance(it, str):
            hits.extend(parse_pasted(it))
    out, seen = [], set()
    for c in cands + extract(hits):
        k = c.url or f"lead:{c.title.lower()}@{c.company.lower()}"
        if k in seen or off_limits_site(c.url) or off_limits_site(c.company):
            continue
        seen.add(k)
        out.append(c)
    return out


def _posted_at(posted: str) -> Optional[datetime]:
    s = str(posted or "").strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        parse = getattr(matching, "parse_posted", None)
        d = parse(s) if parse else None
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _label(c: Candidate) -> str:
    return c.url or f"{c.title} at {c.company}"


def _domain_of(c: Candidate) -> Optional[str]:
    if c.ats or not c.url:
        return None
    return urlparse(c.url).hostname


def discover(candidates_or_hits: Union[str, Iterable[Union[Candidate, Hit, str]]], *,
             resolve: Callable[..., List[Job]] = leads.resolve_lead,
             careers: Callable[..., List[Job]] = _careers.find_careers_postings,
             now: Optional[datetime] = None, max_candidates: int = 60,
             max_age_hours: Optional[float] = None) -> DiscoveryResult:
    res = DiscoveryResult()
    try:
        cands = _candidates(candidates_or_hits)
    except Exception as e:
        res.notes.append(f"could not read the input: {type(e).__name__}: {e}")
        return res
    if len(cands) > max_candidates:
        res.skipped += len(cands) - max_candidates
        res.notes.append(f"{len(cands) - max_candidates} candidates over the cap of {max_candidates} were not checked")
        cands = cands[:max_candidates]
    seen = set()
    for c in cands:
        label = _label(c)
        jobs: List[Job] = []
        try:
            jobs = list(resolve(c.url or f"{c.title} at {c.company}") or [])
        except Exception as e:
            res.notes.append(f"{label}: {type(e).__name__}: {e}")
        if not jobs:
            if c.url:
                res.dead.append(c.url)
            if c.company and c.title:
                try:
                    jobs = list(careers(c.company, c.title, domain=_domain_of(c)) or [])
                    if jobs:
                        res.notes.append(f"{label}: found {len(jobs)} matching posting(s) on {c.company}'s own boards")
                except Exception as e:
                    res.notes.append(f"{label}: careers search failed: {type(e).__name__}: {e}")
        jobs = [j for j in jobs if isinstance(j, Job) and not off_limits_site(j.url) and not off_limits_site(j.apply_url)]
        if jobs:
            res.resolved += 1
        for j in jobs:
            if j.key not in seen:
                seen.add(j.key)
                res.jobs.append(j)
    if max_age_hours is not None:
        cutoff = (now or datetime.now(timezone.utc))
        cutoff = (cutoff if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)) - timedelta(hours=float(max_age_hours))
        kept = []
        for j in res.jobs:
            at = _posted_at(j.posted)
            if at is None:
                res.age_unknown.append(j.key)
                kept.append(j)
            elif at >= cutoff:
                kept.append(j)
            else:
                res.skipped += 1
        res.jobs = kept
    return res


def run_provider(provider, queries: Iterable[Union[Query, str]], *, budget: Optional[Budget] = None, window: str = "24h",
                 notes: Optional[List[str]] = None, max_hits: int = 200) -> List[Hit]:
    notes = notes if notes is not None else []
    out: List[Hit] = []
    seen = set()
    if provider is None:
        return out
    for q in queries or ():
        if budget is not None and not budget.take():
            notes.append("search API budget reached; remaining queries were not sent")
            break
        try:
            hits = provider.search(q, getattr(q, "window", window))
        except ProviderBlocked as e:
            if budget is not None:
                budget.block()
            notes.append(str(e))
            break
        except Exception as e:
            notes.append(f"search API query failed: {e}")
            continue
        for h in hits or ():
            if h.url and h.url not in seen and not off_limits_site(h.url):
                seen.add(h.url)
                out.append(h)
        if len(out) >= max_hits:
            break
    return out[:max_hits]
