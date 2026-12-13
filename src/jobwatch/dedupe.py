"""The same opening arrives from its ATS board, aggregator feeds and web search; it must be stored once. Pure, no I/O."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from functools import lru_cache
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple

from . import posting_time
from .matching import _INDIA_CITIES, _SYNONYMS, _norm_loc
from .models import Job

__all__ = ["SOURCE_PRIORITY", "RANK_ATS", "RANK_LEAD", "RANK_FEED", "CONF_RANK", "rank_source", "job_rank", "norm_company",
           "norm_title", "norm_location", "canonical_url", "ats_triple", "identity", "index_rows", "dedupe_jobs", "DedupeResult",
           "Upgrade"]

RANK_ATS, RANK_LEAD, RANK_FEED = 3, 2, 1
ATS_SOURCES = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "breezy", "teamtailor", "personio",
               "bamboohr", "workday", "rippling", "gem", "radancy", "amazon")
FEED_SOURCES = ("remoteok", "remotive", "himalayas", "arbeitnow", "jobicy", "workingnomads", "weworkremotely", "wwr", "adzuna",
                "hn_hiring")
SOURCE_PRIORITY: Dict[str, int] = {**{s: RANK_ATS for s in ATS_SOURCES}, **{s: RANK_FEED for s in FEED_SOURCES}}
CONF_RANK = {posting_time.EXACT: 2, posting_time.DATE_ONLY: 1, posting_time.INFERRED: 1, posting_time.UNKNOWN: 0, "": 0}

_LEGAL = frozenset("inc incorporated llc llp ltd limited gmbh pvt private corp corporation co plc sa ag bv nv srl sas oy ab pte "
                   "pty kk".split())
_TITLE_SYN = {"sr": "senior", "snr": "senior", "jr": "junior", "jnr": "junior"}
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}
_EXTRA_PLACE_SYN = {"us": "united states", "u s": "united states", "america": "united states", "gb": "united kingdom",
                    "great britain": "united kingdom", "england": "united kingdom", "deutschland": "germany"}
_KNOWN_PLACES = frozenset(_INDIA_CITIES + [b for _, b in _SYNONYMS] + list(_EXTRA_PLACE_SYN) + list(_EXTRA_PLACE_SYN.values()) + (
    "india germany france spain italy netherlands belgium ireland portugal poland sweden norway denmark finland austria "
    "switzerland czechia romania greece hungary estonia lithuania latvia ukraine turkey israel canada mexico brazil argentina "
    "chile colombia peru australia singapore japan china taiwan korea vietnam thailand indonesia malaysia philippines pakistan "
    "bangladesh nepal egypt nigeria kenya europe emea apac latam americas eu asia africa berlin munich hamburg frankfurt paris "
    "london dublin amsterdam madrid barcelona lisbon warsaw krakow prague vienna zurich stockholm copenhagen oslo helsinki "
    "toronto vancouver montreal seattle austin boston chicago denver atlanta tokyo seoul sydney melbourne dubai").split()
    + ["new york", "san francisco", "los angeles", "bay area", "north america", "south america", "south korea", "new zealand",
       "united arab emirates", "czech republic", "hong kong", "tel aviv", "sao paulo", "mexico city", "abu dhabi"])

_REMOTE_RX = re.compile(r"remote|work from home|\bwfh\b|anywhere|worldwide|distributed|telecommut|home[- ]based")
_LOC_FILLER_RX = re.compile(r"\b(?:remote(?:ly)?|hybrid|on[- ]?site|in[- ]office|office|anywhere|worldwide|global(?:ly)?|"
                            r"work from home|wfh|distributed|flexible|full[- ]?time|part[- ]?time|home[- ]based|telecommut\w*|"
                            r"only|based|first|friendly|time ?zones?|tz|hq|headquarters|location|locations|multiple|any)\b")
_LOC_SPLIT_RX = re.compile(r"\s*(?:[,;|/()\[\]+]|\s[-–—]\s|\bor\b|\band\b|&)\s*")
_BRACKET_RX = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
_TRAIL_SPLIT_RX = re.compile(r"\s+[-–—|:]\s+|\s*[,|]\s*")
_GENDER_RX = re.compile(r"[mfwdx]\s*/\s*[mfwdx](?:\s*/\s*[mfwdx])?|all genders|any gender")
_TITLE_TOKEN_RX = re.compile(r"[a-z0-9]+(?:\+\+|#)?")
_ATS_HOST_RX = re.compile(r"greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|recruitee\.com|smartrecruiters\.com|rippling\.com|"
                          r"myworkdayjobs\.com|teamtailor\.com|personio\.(?:de|com)|breezy\.hr|gem\.com|bamboohr\.com", re.I)


class Upgrade(NamedTuple):
    job_id: int
    job: Job
    fields: Dict[str, Any]


class DedupeResult(NamedTuple):
    kept: List[Job]
    dropped: List[Tuple[Job, str, Any]]
    merged: List[Upgrade]


def _fold(s: Any) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def rank_source(source: str) -> int:
    return SOURCE_PRIORITY.get(str(source or "").strip().lower(), RANK_LEAD)


def _get(x: Any, name: str, default: Any = "") -> Any:
    if isinstance(x, dict):
        v = x.get(name, default)
    else:
        v = getattr(x, name, default)
    return default if v is None else v


def job_rank(job_or_row: Any) -> int:
    r = rank_source(_get(job_or_row, "source"))
    if r < RANK_LEAD and ats_triple(_get(job_or_row, "apply_url")):
        return RANK_LEAD
    return r


def norm_company(s: Any) -> str:
    t = re.sub(r"(?<![a-z])([a-z])\.([a-z])\.", r"\1\2", _fold(s)).replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", t)
    while len(words) > 1 and words[0] == "the":
        words.pop(0)
    while len(words) > 1 and (words[-1] in _LEGAL or words[-1] == "and"):
        words.pop()
    return " ".join(words)


@lru_cache(maxsize=65536)
def _loc_parts(s: str) -> Tuple[bool, FrozenSet[str]]:
    n = _norm_loc(s)
    remote = bool(_REMOTE_RX.search(n))
    places = set()
    for seg in _LOC_SPLIT_RX.split(n):
        seg = " ".join(re.sub(r"[^a-z0-9 ]", " ", _LOC_FILLER_RX.sub(" ", seg)).split())
        if seg:
            places.add(_EXTRA_PLACE_SYN.get(seg, seg))
    return remote, frozenset(places)


def _render_loc(parts: Tuple[bool, FrozenSet[str]]) -> str:
    remote, places = parts
    body = "|".join(sorted(places))
    if remote:
        return "remote:" + body if body else "remote"
    return body


def _parse_loc(key: str) -> Tuple[bool, FrozenSet[str]]:
    if key == "remote":
        return True, frozenset()
    if key.startswith("remote:"):
        return True, frozenset(key[7:].split("|"))
    return False, frozenset(p for p in key.split("|") if p)


def norm_location(s: Any) -> str:
    return _render_loc(_loc_parts(str(s or "")))


def _loc_compatible(a: Tuple[bool, FrozenSet[str]], b: Tuple[bool, FrozenSet[str]]) -> bool:
    (ra, pa), (rb, pb) = a, b
    if (not ra and not pa) or (not rb and not pb):
        return True
    if ra != rb:
        return False
    return pa <= pb or pb <= pa


def _aside(inner: str, loc_places: FrozenSet[str]) -> Optional[Tuple[bool, FrozenSet[str]]]:
    s = inner.strip()
    if not s or _GENDER_RX.fullmatch(s) or (re.search(r"\d{3,}", s) and len(s.split()) <= 3):
        return False, frozenset()
    remote, places = _loc_parts(s)
    if all(p in _KNOWN_PLACES or p in loc_places for p in places):
        return remote, places
    return None


@lru_cache(maxsize=65536)
def _split_title(title: str, loc_places: FrozenSet[str] = frozenset()) -> Tuple[str, bool, FrozenSet[str]]:
    hint_remote, hint = False, set()

    def drop(m):
        nonlocal hint_remote
        got = _aside(m.group(1), loc_places)
        if got is None:
            return " " + m.group(1) + " "
        hint_remote |= got[0]
        hint.update(got[1])
        return " "

    t = _BRACKET_RX.sub(drop, _fold(title))
    t = re.sub(r"#\s*\d+", " ", t)
    segs = [p for p in _TRAIL_SPLIT_RX.split(t.strip()) if p.strip()]
    while len(segs) > 1:
        got = _aside(segs[-1], loc_places)
        if got is None:
            break
        segs.pop()
        hint_remote |= got[0]
        hint.update(got[1])
    toks = _TITLE_TOKEN_RX.findall(" ".join(segs).replace("&", " and "))
    out = []
    for i, w in enumerate(toks):
        w = _TITLE_SYN.get(w, w)
        out.append(_ROMAN[w] if i > 0 and w in _ROMAN else w)
    while len(out) > 1 and out[-1] in ("remote", "hybrid", "onsite"):
        hint_remote |= out.pop() == "remote"
    return " ".join(out), hint_remote, frozenset(hint)


def norm_title(s: Any) -> str:
    return _split_title(str(s or ""))[0]


def _identity_parts(x: Any) -> Tuple[str, str, Tuple[bool, FrozenSet[str]]]:
    loc = _loc_parts(str(_get(x, "location")))
    title, hint_remote, hint = _split_title(str(_get(x, "title")), loc[1])
    if not loc[0] and not loc[1]:
        loc = (hint_remote or bool(_get(x, "remote", False)), hint)
    return norm_company(_get(x, "company")), title, loc


def identity(job_or_row: Any) -> Tuple[str, str, str]:
    c, t, loc = _identity_parts(job_or_row)
    return c, t, _render_loc(loc)


def canonical_url(u: Any) -> str:
    from jobwatch.discovery.extract import canonical_url as _canon
    return re.sub(r"^https?://(?:www\.)?", "", _canon(str(u or ""))).lower()


def ats_triple(url: Any) -> Optional[Tuple[str, str, str]]:
    from jobwatch.sources.leads import parse_job_url
    u = str(url or "").strip()
    if not u or not _ATS_HOST_RX.search(u):
        return None
    try:
        got = parse_job_url(u)
    except Exception:
        return None
    if not got or not got[2]:
        return None
    return got[0], got[1].lower(), got[2]


def _conf(x: Any) -> str:
    pt = posting_time.normalize(_get(x, "posted"))
    conf = _get(x, "posted_conf")
    if conf == posting_time.UNKNOWN:
        return posting_time.UNKNOWN
    if conf in posting_time.CONFIDENCES and pt.dt is not None:
        return conf
    return pt.confidence


class _Memo:
    def __init__(self):
        self.canon: Dict[str, str] = {}
        self.triple: Dict[str, Optional[Tuple[str, str, str]]] = {}

    def url(self, u: str) -> str:
        if u not in self.canon:
            self.canon[u] = canonical_url(u) if u else ""
        return self.canon[u]

    def ats(self, u: str) -> Optional[Tuple[str, str, str]]:
        if u not in self.triple:
            self.triple[u] = ats_triple(u) if u else None
        return self.triple[u]


def _signature(x: Any, memo: _Memo) -> Tuple[Optional[Tuple[str, str, str]], List[str], Tuple[str, str, Tuple[bool, FrozenSet[str]]]]:
    apply_url, url = str(_get(x, "apply_url")), str(_get(x, "url"))
    triple = memo.ats(apply_url) or memo.ats(url)
    urls = list(dict.fromkeys(c for c in (memo.url(apply_url), memo.url(url)) if c))
    return triple, urls, _identity_parts(x)


def index_rows(rows: Iterable[Dict[str, Any]]) -> Dict[Any, Any]:
    memo, out = _Memo(), {}
    for r in rows:
        jid = r.get("id")
        if jid is None:
            continue
        triple, urls, (c, t, loc) = _signature(r, memo)
        out.setdefault(("key", r.get("key") or ""), jid)
        out.setdefault(("meta", jid), (job_rank(r), r.get("posted_conf") or _conf(r)))
        if triple:
            out.setdefault(("ats",) + triple, jid)
        for u in urls:
            out.setdefault(u, jid)
        if c and t:
            out.setdefault((c, t, _render_loc(loc)), jid)
    return out


class _Item:
    __slots__ = ("job", "rank", "triple", "urls", "ct", "loc", "layer", "_conf")

    def __init__(self, job: Job, memo: _Memo):
        self.job = job
        self.triple, self.urls, (c, t, self.loc) = _signature(job, memo)
        self.rank = rank_source(job.source)
        if self.rank < RANK_LEAD and memo.ats(job.apply_url or ""):
            self.rank = RANK_LEAD
        self.ct = (c, t) if c and t else None
        self.layer = ""
        self._conf: Optional[str] = None

    @property
    def conf(self) -> str:
        if self._conf is None:
            self._conf = _conf(self.job)
        return self._conf

    def better_than(self, other: "_Item") -> bool:
        return (self.rank, CONF_RANK.get(self.conf, 0)) > (other.rank, CONF_RANK.get(other.conf, 0))


class _Group:
    __slots__ = ("members", "best", "target", "anchor", "layer", "parent", "idx")

    def __init__(self, item: _Item, idx: int):
        self.members = [item]
        self.best = item
        self.target: Optional[int] = None
        self.anchor: Optional[_Item] = None
        self.layer = ""
        self.parent: Optional["_Group"] = None
        self.idx = idx

    def root(self) -> "_Group":
        g = self
        while g.parent is not None:
            g = g.parent
        return g

    def add(self, item: _Item, layer: str) -> None:
        item.layer = item.layer or layer
        self.members.append(item)
        if item.better_than(self.best):
            self.best.layer = self.best.layer or layer
            self.best = item

    def absorb(self, other: "_Group", layer: str) -> None:
        other.parent = self
        for m in other.members:
            m.layer = m.layer or layer
        self.members.extend(other.members)
        if other.best.better_than(self.best):
            self.best = other.best
        if self.target is None:
            self.target, self.layer, self.anchor = other.target, other.layer, other.anchor
        elif self.anchor is None and other.target == self.target:
            self.anchor = other.anchor


def _pick(cands: Dict[Any, List[Tuple[bool, FrozenSet[str]]]], loc: Tuple[bool, FrozenSet[str]]) -> Any:
    exact = [g for g, locs in cands.items() if loc in locs]
    if len(exact) == 1:
        return exact[0]
    ok = [g for g, locs in cands.items() if all(_loc_compatible(loc, other) for other in locs)]
    specific = [g for g in ok if any(r or p for r, p in cands[g])]
    if len(specific) == 1:
        return specific[0]
    return ok[0] if len(ok) == 1 and not specific else None


def _fold_fields(best: _Item, items: List[_Item]) -> Job:
    j, upd = best.job, {}
    if len(items) < 2:
        return j
    descs = [i.job.description for i in items if i.job.description]
    if descs:
        longest = max(descs, key=len)
        if len(longest) > len(j.description or ""):
            upd["description"] = longest
    timed = max(items, key=lambda i: CONF_RANK.get(i.conf, 0))
    if CONF_RANK.get(timed.conf, 0) > CONF_RANK.get(best.conf, 0):
        upd["posted"], upd["posted_conf"] = timed.job.posted, timed.conf
    for name in ("salary", "location", "apply_url"):
        if not getattr(j, name):
            v = next((getattr(i.job, name) for i in items if getattr(i.job, name)), "")
            if v:
                upd[name] = v
    return replace(j, **upd) if upd else j


def _upgrade_fields(item: _Item, job: Job) -> Dict[str, Any]:
    out: Dict[str, Any] = {"url": job.url or None, "apply_url": job.apply_url or None, "source_rank": item.rank}
    if job.posted and CONF_RANK.get(item.conf, 0) > 0:
        out["posted"], out["posted_conf"] = job.posted, item.conf
    if job.description:
        out["description"] = job.description
    return {k: v for k, v in out.items() if v is not None}


def _existing_match(item: _Item, existing: Dict[Any, Any], ex_ct: Dict[Tuple[str, str], Dict[Any, list]]) -> Tuple[Optional[int], str]:
    jid = existing.get(("key", item.job.key))
    if jid is not None:
        return jid, "key"
    if item.triple and ("ats",) + item.triple in existing:
        return existing[("ats",) + item.triple], "ats"
    for u in item.urls:
        if u in existing:
            return existing[u], "url"
    if item.ct and item.ct in ex_ct:
        jid = _pick(ex_ct[item.ct], item.loc)
        if jid is not None:
            return jid, "identity"
    return None, ""


def dedupe_jobs(jobs: Iterable[Job], existing: Optional[Dict[Any, Any]] = None) -> DedupeResult:
    existing = existing or {}
    ex_ct: Dict[Tuple[str, str], Dict[Any, list]] = {}
    for k, v in existing.items():
        if isinstance(k, tuple) and len(k) == 3:
            ex_ct.setdefault((k[0], k[1]), {}).setdefault(v, []).append(_parse_loc(k[2]))
    memo = _Memo()
    by_key: Dict[str, _Group] = {}
    by_ats: Dict[Tuple[str, str, str], _Group] = {}
    by_url: Dict[str, _Group] = {}
    by_ct: Dict[Tuple[str, str], Dict[_Group, list]] = {}
    groups: List[_Group] = []
    order: List[_Item] = []
    for job in jobs:
        item = _Item(job, memo)
        order.append(item)
        found: List[Tuple[_Group, str]] = []
        if job.key in by_key:
            found.append((by_key[job.key].root(), "key"))
        if item.triple and item.triple in by_ats:
            found.append((by_ats[item.triple].root(), "ats"))
        found += [(by_url[u].root(), "url") for u in item.urls if u in by_url]
        if item.ct and item.ct in by_ct:
            cands: Dict[_Group, list] = {}
            for cg, locs in by_ct[item.ct].items():
                cands.setdefault(cg.root(), []).extend(locs)
            picked = _pick(cands, item.loc)
            if picked is not None:
                found.append((picked, "identity"))
        ex_id, ex_layer = _existing_match(item, existing, ex_ct) if existing else (None, "")
        if not found:
            g = _Group(item, len(groups))
            groups.append(g)
        else:
            layer = found[0][1]
            roots = list(dict.fromkeys(r for r, _ in found))
            g = min(roots, key=lambda r: r.idx)
            for r in roots:
                if r is not g:
                    g.absorb(r, layer)
            g.add(item, layer)
        if ex_id is not None and g.target is None:
            g.target, g.layer = ex_id, ex_layer
        if ex_layer == "key" and g.anchor is None and ex_id == g.target:
            g.anchor = item
        by_key.setdefault(job.key, g)
        if item.triple:
            by_ats.setdefault(item.triple, g)
        for u in item.urls:
            by_url.setdefault(u, g)
        if item.ct:
            locs = by_ct.setdefault(item.ct, {}).setdefault(g, [])
            if item.loc not in locs:
                locs.append(item.loc)
    kept: List[Job] = []
    merged: List[Upgrade] = []
    outcome: Dict[int, str] = {}
    into: Dict[int, Any] = {}
    for g in groups:
        if g.parent is not None:
            continue
        best = g.best
        for i in g.members:
            into[id(i)] = best.job.key if g.target is None else g.target
        if g.target is None:
            kept.append(_fold_fields(best, g.members))
            outcome[id(best)] = "kept"
            continue
        if g.anchor is not None:
            kept.append(_fold_fields(g.anchor, g.members) if g.anchor is best else g.anchor.job)
            outcome[id(g.anchor)] = "kept"
            if best is g.anchor:
                continue
        rank, conf = existing.get(("meta", g.target), (RANK_ATS, posting_time.EXACT))
        if best.rank > rank or CONF_RANK.get(best.conf, 0) > CONF_RANK.get(conf, 0):
            job = _fold_fields(best, [i for i in g.members if i is not g.anchor])
            merged.append(Upgrade(g.target, job, _upgrade_fields(best, job)))
            outcome[id(best)] = "merged"
        for i in g.members:
            if i is not g.anchor and i is not best:
                i.layer = "stored:" + g.layer if not i.layer else i.layer
        if id(best) not in outcome:
            best.layer = "stored:" + g.layer
    dropped = [(i.job, i.layer or "duplicate", into[id(i)]) for i in order if id(i) not in outcome]
    return DedupeResult(kept, dropped, merged)
