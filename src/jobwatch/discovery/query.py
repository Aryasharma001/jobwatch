from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from jobwatch.sources._common import off_limits_site

WINDOWS: Dict[str, int] = {"1h": 3600, "4h": 4 * 3600, "8h": 8 * 3600, "12h": 12 * 3600, "24h": 86400, "48h": 2 * 86400,
                           "72h": 3 * 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}

ATS_DOMAINS: Dict[str, List[str]] = {
    "greenhouse": ["boards.greenhouse.io", "job-boards.greenhouse.io"],
    "lever": ["jobs.lever.co"],
    "ashby": ["jobs.ashbyhq.com"],
    "workable": ["apply.workable.com", "jobs.workable.com"],
    "smartrecruiters": ["jobs.smartrecruiters.com"],
    "recruitee": ["recruitee.com"],
    "breezy": ["breezy.hr"],
    "teamtailor": ["teamtailor.com"],
    "bamboohr": ["bamboohr.com"],
    "personio": ["jobs.personio.de", "jobs.personio.com"],
    "workday": ["myworkdayjobs.com"],
    "jobvite": ["jobvite.com"],
    "icims": ["icims.com"],
    "pinpoint": ["pinpointhq.com"],
    "rippling": ["ats.rippling.com", "rippling-ats.com"],
    "gem": ["jobs.gem.com"],
    "join": ["join.com"],
    "dayforce": ["dayforcehcm.com"],
    "taleo": ["taleo.net"],
    "successfactors": ["successfactors.com"],
    "oracle": ["oraclecloud.com"],
    "paylocity": ["recruiting.paylocity.com"],
    "keka": ["keka.com"],
    "zoho": ["zohorecruit.com"],
    "jazzhr": ["applytojob.com"],
    "adp": ["workforcenow.adp.com", "myjobs.adp.com"],
    "dover": ["dover.io", "dover.com"],
    "homerun": ["homerun.co"],
    "factorial": ["factorialhr.com"],
    "avature": ["avature.net"],
    "other_ats": ["recruiting.ultipro.com", "careerplug.com", "paycomonline.net", "brassring.com", "csod.com", "freshteam.com",
                  "comeet.com", "careers-page.com", "jobscore.com", "applicantpro.com", "applicantstack.com",
                  "careers.hireology.com", "pageuppeople.com", "work.fountain.com", "recruitingbypaycor.com", "trakstar.com",
                  "catsone.com", "trinethire.com", "jobs.gusto.com", "careerpuck.com"],
    "careers": ["careers.*", "*/careers/*", "*/career/*"],
    "jobs": ["jobs.*", "people.*", "talent.*"],
    "openings": ["*/openings/*", "*/vacancies/*", "*/opportunities/*", "*/employment/*", "*/join-us/*", "*/work-with-us/*"],
}

# Keys whose postings resolve_lead can read through the ATS's own API, plus company careers pages: the default search set.
DEFAULT_ATS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "workday", "rippling", "teamtailor",
               "personio", "breezy", "gem", "bamboohr", "careers", "jobs")

# Aggregators that wildcard site: groups (careers.*, */openings/*) would otherwise surface; none of them names the employer's ATS.
AGGREGATORS = ("builtin.com", "remoterocketship.com", "jobgether.com", "ziprecruiter.com", "simplyhired.com", "monster.com",
               "careerbuilder.com", "dice.com", "jooble.org", "talent.com", "remotive.com", "himalayas.app")

REMOTE_MODES = ("include", "exclude", "only")


@dataclass(frozen=True)
class Query:
    text: str
    ats_key: str
    window: str


def _clean_title(t: str) -> str:
    return re.sub(r"\s+", " ", str(t or "").replace('"', " ")).strip()


def _term(word: str) -> str:
    w = re.sub(r"\s+", " ", str(word or "")).strip()
    return f'"{w.replace(chr(34), "")}"' if " " in w and not w.startswith('"') else w


def _or_group(parts: Sequence[str]) -> str:
    return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"


def _site_filters(key: str) -> List[str]:
    if key in ATS_DOMAINS:
        domains = ATS_DOMAINS[key]
    elif re.fullmatch(r"(?:\*\.|[\w-]+\.)*[\w-]+\.[a-z]{2,}(?:/[\w*./-]*)?", key, re.I):
        domains = [key.lower()]       # a raw domain the user typed, e.g. "careers.acme.example"
    else:
        return []
    return [f"site:{d}" for d in domains if not off_limits_site(d)]


def _pack(items: List[str], fits) -> List[List[str]]:
    chunks: List[List[str]] = []
    cur: List[str] = []
    for it in items:
        if cur and not fits(cur + [it]):
            chunks.append(cur)
            cur = []
        cur.append(it)
    if cur:
        chunks.append(cur)
    return chunks


def build_queries(titles: Iterable[str], *, ats: Optional[Iterable[str]] = None, window: str = "24h", location: str = "",
                  remote: str = "include", extra: Iterable[str] = (), exclude_boards: bool = True,
                  max_len: int = 1800) -> List[Query]:
    if window not in WINDOWS:
        raise ValueError(f"unknown window {window!r}; expected one of {', '.join(WINDOWS)}")
    if remote not in REMOTE_MODES:
        raise ValueError(f"unknown remote mode {remote!r}; expected one of {', '.join(REMOTE_MODES)}")
    seen_t, quoted = set(), []
    for t in titles or ():
        c = _clean_title(t)
        if c and not off_limits_site(c) and c.lower() not in seen_t:
            seen_t.add(c.lower())
            quoted.append(f'"{c}"')
    if not quoted:
        return []
    tail = [_term(location)] if location.strip() and not off_limits_site(location) else []
    tail += [_term(w) for w in extra if str(w or "").strip() and not off_limits_site(w)]
    if remote == "only":
        tail.append("remote")
    elif remote == "exclude":
        tail.append("-remote")
    keys = list(dict.fromkeys(str(k).strip() for k in (DEFAULT_ATS if ats is None else ats) if str(k).strip()))
    out: List[Query] = []
    seen_q = set()
    for key in keys:
        sites = _site_filters(key)
        if not sites:
            continue
        excl = [f"-site:{d}" for d in AGGREGATORS] if exclude_boards and any("*" in s for s in sites) else []

        def text(ts: List[str], ss: List[str]) -> str:
            return " ".join([_or_group(ts), _or_group(ss)] + tail + excl)

        longest = max(quoted, key=len)
        for site_chunk in _pack(sites, lambda ss: len(text([longest], ss)) <= max_len):
            for title_chunk in _pack(quoted, lambda ts: len(text(ts, site_chunk)) <= max_len):
                q = text(title_chunk, site_chunk)
                if q not in seen_q and not off_limits_site(q):
                    seen_q.add(q)
                    out.append(Query(q, key, window))
    return out
