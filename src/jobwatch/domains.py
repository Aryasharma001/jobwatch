"""Industry domains (fintech, health, e-commerce, ...) inferred automatically from text. Standard library only.

The lexicon in `data/domains.json` is generic industry vocabulary (never company names). Matching works on whole words: text is
folded to lower-case ASCII words, then the longest known phrase at each position wins (so "health insurance", a benefits phrase in
the ignore list, can never count as a health term, and "payment gateway" counts once, not also as "payment"). A plural "s"/"es"/
"ies" on the last word is accepted. A domain needs at least `min_hits` DISTINCT terms, so a single word such as "payments" never
classifies a job on its own.

No I/O apart from reading the lexicon once; `infer_user_domains` only talks to the store object it is given.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

__all__ = ["DOMAINS", "LABELS", "classify_text", "classify_name", "job_domains", "company_domains", "infer_user_domains",
           "normalize_company", "top_domains"]

_DATA = Path(__file__).resolve().parent / "data" / "domains.json"
_IGNORE = object()        # marker for benefit/boilerplate phrases that must not count
_MAX_CHARS = 20000        # classify at most this much text per job (descriptions can be huge)
_WORD_RX = re.compile(r"[a-z0-9]+")

# infer_user_domains weights and thresholds
W_EMPLOYER = 1.0
W_TITLE = 0.6
W_LEARN_TOP, W_LEARN_SECOND, LEARN_CAP = 0.12, 0.06, 0.6
MIN_CONFIDENCE = 0.3      # absolute minimum combined strength
MIN_RELATIVE = 0.4        # and at least this share of the strongest domain

_SUFFIXES = {"inc", "incorporated", "llc", "llp", "ltd", "limited", "pvt", "private", "corp", "corporation", "co", "company",
             "gmbh", "plc", "sa", "ag", "bv", "nv", "pte", "pty", "technologies", "technology", "tech", "labs", "lab",
             "software", "solutions", "systems", "group", "holdings", "india", "global", "international", "hq"}


def _fold(s: str) -> str:
    s = s or ""
    if not s.isascii():
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return s.lower()


def _tokens(text: str) -> List[str]:
    return _WORD_RX.findall(_fold(text))


def _variants(tok: str) -> List[str]:
    out = [tok]
    if len(tok) > 4 and tok.endswith("ies"):
        out.append(tok[:-3] + "y")
    if len(tok) > 3 and tok.endswith("es"):
        out.append(tok[:-2])
    if len(tok) > 3 and tok.endswith("s"):
        out.append(tok[:-1])
    return out


class _Lexicon:
    def __init__(self, raw: dict):
        doms = raw.get("domains") or {}
        self.keys: Tuple[str, ...] = tuple(doms)
        self.labels: Dict[str, str] = {k: str(v.get("label") or k) for k, v in doms.items()}
        self.weights: Dict[str, float] = {k: float(v.get("weight", 1.0)) for k, v in doms.items()}
        # phrase (tuple of words) -> (canonical, set of domains) or _IGNORE
        self.text: Dict[tuple, Any] = {}
        self.name: Dict[tuple, Any] = {}
        for k, v in doms.items():
            for term in v.get("terms") or []:
                self._add(self.text, term, k)
                self._add(self.name, term, k)
            for term in v.get("name_terms") or []:
                self._add(self.name, term, k)
        for phrase in raw.get("ignore") or []:
            t = tuple(_tokens(phrase))
            if t and t not in self.text:
                self.text[t] = _IGNORE
        self.first_text = self._firsts(self.text)
        self.first_name = self._firsts(self.name)

    @staticmethod
    def _firsts(table: dict) -> Dict[str, Tuple[int, ...]]:
        """first word -> phrase lengths starting with it (longest first). One-word terms also list their plural spellings,
        so the scan skips every other word with a single dict lookup."""
        sizes: Dict[str, Set[int]] = {}
        for t in table:
            w = t[0]
            forms = [w]
            if len(t) == 1:
                forms += [w + "s", w + "es"] + ([w[:-1] + "ies"] if w.endswith("y") else [])
            for f in forms:
                sizes.setdefault(f, set()).add(len(t))
        return {w: tuple(sorted(v, reverse=True)) for w, v in sizes.items()}

    @staticmethod
    def _add(table: dict, term: str, dom: str) -> None:
        t = tuple(_tokens(term))
        if not t:
            return
        cur = table.get(t)
        if cur is None or cur is _IGNORE:
            cur = (" ".join(t), set())
            table[t] = cur
        cur[1].add(dom)


def _load() -> _Lexicon:
    try:
        raw = json.loads(_DATA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return _Lexicon(raw if isinstance(raw, dict) else {})


_LEX = _load()
DOMAINS: Tuple[str, ...] = _LEX.keys
LABELS: Dict[str, str] = dict(_LEX.labels)
_ORDER = {k: i for i, k in enumerate(DOMAINS)}


def _scan(tokens: List[str], table: dict, first: Dict[str, Tuple[int, ...]], into: Optional[Dict[str, Set[str]]] = None,
          prefix: str = "") -> Dict[str, Set[str]]:
    """Greedy longest-match scan. Returns domain -> set of distinct canonical terms found."""
    out = into if into is not None else {}
    n, i = len(tokens), 0
    while i < n:
        sizes = first.get(tokens[i])
        if sizes is None:
            i += 1
            continue
        found, used = None, 1
        for size in sizes:
            if size > n - i:
                continue
            head = tuple(tokens[i:i + size - 1])
            for last in _variants(tokens[i + size - 1]):
                e = table.get(head + (last,))
                if e is not None:
                    found, used = e, size
                    break
            if found is not None:
                break
        if found is not None and found is not _IGNORE:
            canon, doms = found
            for d in doms:
                out.setdefault(d, set()).add(prefix + canon)
        i += used
    return out


def _strength(dom: str, terms: Set[str]) -> float:
    w = sum(1.5 if " " in t.split(":", 1)[-1] else 1.0 for t in terms)
    return round((1.0 - math.exp(-w / 3.0)) * _LEX.weights.get(dom, 1.0), 3)


def _short_strength(dom: str, hits: int) -> float:
    return round(min(0.8, 0.5 + 0.15 * (hits - 1)) * _LEX.weights.get(dom, 1.0), 3)


def classify_text(text: str, *, min_hits: int = 2) -> Dict[str, float]:
    """domain -> strength 0..1 for a piece of text. A domain needs >= min_hits distinct lexicon terms (whole words)."""
    if not text:
        return {}
    hits = _scan(_tokens(text[:_MAX_CHARS]), _LEX.text, _LEX.first_text)
    need = max(1, int(min_hits))
    return {d: _strength(d, t) for d, t in hits.items() if len(t) >= need}


def classify_name(name: str) -> Dict[str, float]:
    """Domains suggested by a company name alone ("Acme Health" -> health). One hit is enough here: names are short and
    deliberate. Uses the lexicon plus the name-only vocabulary ("bank", "pay", "learn", ...)."""
    hits = _scan(_tokens(name or ""), _LEX.name, _LEX.first_name)
    return {d: _short_strength(d, len(t)) for d, t in hits.items()}


def _short_text(text: str) -> Dict[str, float]:
    hits = _scan(_tokens(text or ""), _LEX.text, _LEX.first_text)
    return {d: _short_strength(d, len(t)) for d, t in hits.items()}


def _job_fields(job: Any) -> Tuple[str, str, str]:
    if isinstance(job, dict):
        g = job.get
        return str(g("title") or ""), str(g("description") or ""), str(g("company") or "")
    return str(getattr(job, "title", "") or ""), str(getattr(job, "description", "") or ""), \
        str(getattr(job, "company", "") or "")


def job_domains(job: Any) -> Dict[str, float]:
    """Domains of one job from its title + description + company name (a company-name hit counts as one distinct term)."""
    title, desc, company = _job_fields(job)
    tokens = _tokens(title) + ["|"] + _tokens(desc[:_MAX_CHARS])
    hits = _scan(tokens, _LEX.text, _LEX.first_text)
    if company:
        _scan(_tokens(company), _LEX.name, _LEX.first_name, into=hits, prefix="name:")
    return {d: _strength(d, t) for d, t in hits.items() if len(t) >= 2}


def company_domains(jobs: Iterable[Any]) -> Dict[str, float]:
    """Aggregate a company's jobs (titles + descriptions): mean strength over informative jobs (those with a description or a
    signal). With 3+ informative jobs a domain must show up in at least 2 of them."""
    acc: Dict[str, float] = {}
    support: Dict[str, int] = {}
    n = 0
    for j in jobs or []:
        d = job_domains(j)
        if d or _job_fields(j)[1]:
            n += 1
        for k, v in d.items():
            acc[k] = acc.get(k, 0.0) + v
            support[k] = support.get(k, 0) + 1
    if not n:
        return {}
    need = 1 if n < 3 else 2
    out = {k: round(acc[k] / n, 3) for k in acc if support[k] >= need}
    return {k: v for k, v in out.items() if v >= 0.1}


def top_domains(strengths: Dict[str, float], n: int = 2) -> List[str]:
    items = [(k, v) for k, v in (strengths or {}).items() if v > 0 and k in _ORDER]
    items.sort(key=lambda kv: (-kv[1], _ORDER[kv[0]]))
    return [k for k, _ in items[:n]]


def normalize_company(name: str) -> str:
    """Case/punctuation/suffix-insensitive company key: 'ACME Technologies Pvt. Ltd.' -> 'acme'."""
    toks = _WORD_RX.findall(_fold(name).replace("&", " and "))
    full = list(toks)
    while toks and toks[0] == "the":
        toks.pop(0)
    while len(toks) > 1 and toks[-1] in _SUFFIXES:
        toks.pop()
    return " ".join(toks or full)


def _add(combined: Dict[str, float], strengths: Dict[str, float], weight: float) -> None:
    for k, v in (strengths or {}).items():
        if k in _ORDER:
            combined[k] = combined.get(k, 0.0) + weight * float(v)


def infer_user_domains(store, profile, *, limit: int = 3, company_map: Optional[Dict[str, Dict[str, float]]] = None
                       ) -> List[str]:
    """The user's likely domains, strongest first; [] when nothing is confident (then domains play no role).

    Evidence, by weight: (1) past employers: a name found in the store (normalised) uses that company's aggregated domains
    (`company_map` when given, else computed from the store's job sample), otherwise the name itself is classified;
    (2) the current title; (3) jobs the user saved / applied to (their stored domains)."""
    combined: Dict[str, float] = {}
    employers = [str(e).strip() for e in (getattr(profile, "past_employers", None) or []) if str(e).strip()]
    index: Dict[str, str] = {}
    if employers and store is not None:
        try:
            names = list(store.company_names())
        except Exception:
            names = []
        for nm in names:
            key = normalize_company(nm)
            if key:
                index.setdefault(key, nm)
                index.setdefault(key.replace(" ", ""), nm)
    for e in employers:
        key = normalize_company(e)
        match = index.get(key) or index.get(key.replace(" ", ""))
        found: Dict[str, float] = {}
        if match:
            if company_map is not None:
                found = dict(company_map.get(match) or {})
            else:
                try:
                    found = company_domains(store.company_job_sample(match, 200))
                except Exception:
                    found = {}
        _add(combined, found or classify_name(e), W_EMPLOYER)
    _add(combined, _short_text(getattr(profile, "current_title", "") or ""), W_TITLE)
    if store is not None:
        try:
            engaged = list(store.engaged_domains())
        except Exception:
            engaged = []
        learned: Dict[str, float] = {}
        for doms in engaged:
            for pos, d in enumerate(list(doms or [])[:2]):
                learned[d] = learned.get(d, 0.0) + (W_LEARN_TOP if pos == 0 else W_LEARN_SECOND)
        _add(combined, {k: min(LEARN_CAP, v) for k, v in learned.items()}, 1.0)
    if not combined:
        return []
    best = max(combined.values())
    keep = [(k, v) for k, v in combined.items() if v >= MIN_CONFIDENCE - 1e-9 and v >= MIN_RELATIVE * best]
    keep.sort(key=lambda kv: (-kv[1], _ORDER[kv[0]]))
    return [k for k, _ in keep[:max(0, int(limit))]]
