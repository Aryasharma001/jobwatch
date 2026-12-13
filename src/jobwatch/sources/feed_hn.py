"""Hacker News 'Ask HN: Who is hiring?' via the public Algolia HN API (no auth). Parses the latest monthly thread's top-level
comments into jobs; keeps only engineering ones. Comment header convention: 'Company | Role | Location | REMOTE | ...'."""
from __future__ import annotations

import re
from typing import List, Optional

from jobwatch.models import Job, Profile
from jobwatch.sources._common import SourceInfo, clean, is_unusual_title, iso, jget, looks_engineering

NAME = "hn_hiring"
INFO = SourceInfo(NAME, "feed", False, "hn.algolia.com public HN API: latest 'Who is hiring?' thread, engineering comments only; alert-only")
_LOC_HINT = re.compile(r"remote|onsite|on-site|hybrid|\b(usa?|uk|eu|india|canada|germany|london|berlin|nyc|new york|sf|san francisco|"
                       r"bangalore|bengaluru|hyderabad|pune|mumbai|delhi|gurgaon|singapore|toronto|paris|amsterdam|remote)\b", re.I)

_ROLE_NOUN = re.compile(r"\b(?:engineers?|developers?|programmers?|architects?|scientists?|sre|sde|swe|sdet|devops|mts|"
                        r"technologists?|wranglers?|ninjas?|wizards?|hackers?|coders?|builders?|specialists?|analysts?|"
                        r"administrators?|admins?|leads?|managers?|heads?|directors?|cto|vp|interns?|staff|designers?)\b", re.I)
_TAGLINE_RX = re.compile(r"^(?:we|we're|our|join|help|helping|on a mission|building|making|bringing|empowering|creating|"
                         r"reinventing|transforming|powering|enabling|changing|revolutioni[sz]ing|democrati[sz]ing|redefining|"
                         r"simplifying|connecting|solving|shaping|the future|the world's|the leading|the first)\b", re.I)


def latest_thread_id(data: dict) -> Optional[str]:
    for h in (data or {}).get("hits", []):
        if re.search(r"who is hiring", h.get("title", ""), re.I) and not re.search(r"wants to be hired", h.get("title", ""), re.I):
            return str(h["objectID"])
    return None


def _header(text: str) -> str:
    first = re.split(r"<p>|<br\s*/?>|\n", text, maxsplit=1)[0]
    return clean(first)


def _tagline(part: str) -> bool:
    words = part.split()
    return len(words) > 8 or bool(_TAGLINE_RX.match(part)) or (len(words) >= 5 and not _ROLE_NOUN.search(part))


def _pick_title(parts: List[str]) -> Optional[str]:
    """The header part that reads most like a role title: an engineering title with a role noun, then any engineering title,
    then a weak tech hint; a company tagline ("Building the developer platform for AI") is never a title."""
    best, best_rank = None, 9
    for p in parts:
        if len(p) > 120 or _tagline(p) or not looks_engineering(p):
            continue
        rank = (0 if _ROLE_NOUN.search(p) else 2) + (1 if is_unusual_title(p) else 0)
        if rank < best_rank:
            best, best_rank = p, rank
    return best


def parse_comment(c: dict) -> Optional[Job]:
    text = c.get("text")
    if not text or c.get("author") is None:   # deleted/dead comments have no text or author
        return None
    head = _header(text)
    parts = [p.strip() for p in head.split("|") if p.strip()]
    if len(parts) < 2:
        return None
    body = clean(text)
    title = _pick_title(parts[1:])
    if title is None:
        if not looks_engineering(head):
            return None
        title = next((p for p in parts[1:] if not _tagline(p) and not _LOC_HINT.search(p)), None)
        if title is None:
            return None
    company = re.sub(r"\s*\(.*?\)\s*$", "", parts[0])[:80]
    loc = "; ".join(p for p in parts[1:] if p != title and _LOC_HINT.search(p) and len(p) <= 60)
    remote = bool(re.search(r"\bremote\b", head, re.I))
    url = f"https://news.ycombinator.com/item?id={c['id']}"
    return Job(source=NAME, company=company or "HN", token=NAME, id=str(c["id"]), title=title[:140], location=loc, url=url, apply_url=url,
               posted=iso(c.get("created_at")), description=body, remote=remote)


def parse(thread: dict) -> List[Job]:
    out = []
    for c in thread.get("children", []):   # direct children = top-level comments = one job post each
        j = parse_comment(c)
        if j:
            out.append(j)
    return out


def fetch(profile: Profile) -> List[Job]:
    tid = latest_thread_id(jget("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=8"))
    if not tid:
        return []
    return parse(jget(f"https://hn.algolia.com/api/v1/items/{tid}", timeout=60))
