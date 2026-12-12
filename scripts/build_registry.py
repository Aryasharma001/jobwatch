#!/usr/bin/env python3
"""Rebuild src/jobwatch/sources/data/companies.json: probe candidate company boards live, keep only boards that return jobs.

    PYTHONPATH=src python scripts/build_registry.py                       # slug-probe greenhouse/lever/ashby/smartrecruiters
    PYTHONPATH=src python scripts/build_registry.py --all-ats             # also workable/recruitee/rippling/gem/breezy/teamtailor/personio
    PYTHONPATH=src python scripts/build_registry.py --cache probes.json   # resumable: reuse earlier probe results
    PYTHONPATH=src python scripts/build_registry.py --dry-run             # probe and print, do not write

Input: scripts/candidates.txt, one company per line (blank lines and '#' comments ignored):
    Razorpay                        probed as slug variants (razorpay, razor-pay) on every ATS
    Postman | getpostman            extra slug hints after '|', comma separated
    Nvidia = workday:nvidia/wd5/NVIDIAExternalCareerSite     explicit board (any ATS, no slug guessing)
    Amazon = amazon:software development engineer
    !lever:neon                     deny a slug that belongs to a different company with the same name

Politeness: at most 6 worker threads and net.py's 0.2 s per-host spacing. An entry is kept only when its board returned >0 jobs
and at least one of them has an engineering-looking title. Entries already in the registry are kept when a probe fails for a
transient reason (timeout, 5xx), and dropped when the board is gone (404) or empty.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobwatch import net  # noqa: E402
from jobwatch.models import Company  # noqa: E402
from jobwatch.sources import ATS, REGISTRY_PATH, _common  # noqa: E402

SLUG_ATS_DEFAULT = ("greenhouse", "lever", "ashby", "smartrecruiters")   # where nearly all engineering hiring lives
SLUG_ATS_ALL = SLUG_ATS_DEFAULT + ("workable", "recruitee", "rippling", "gem", "breezy", "teamtailor", "personio")   # slower, low yield
INDIA_RE = re.compile(r"india|bengaluru|bangalore|hyderabad|pune|mumbai|gurugram|gurgaon|noida|chennai|delhi|kolkata|ahmedabad|kochi", re.I)
_SUFFIX_RE = re.compile(r"\b(inc|llc|ltd|limited|pvt|technologies|technology|labs|software|systems|corp|corporation|group|co)\b")


def slug_variants(name: str, hints):
    n = re.sub(r"[^a-z0-9 &.-]", "", name.lower().replace("&", " and ")).replace(".", "").strip()
    core = re.sub(r"\s+", " ", _SUFFIX_RE.sub("", n)).strip()
    guessed = []
    for base in (n, core):
        guessed += [base.replace(" ", ""), base.replace(" ", "-")]
    # very short guessed slugs collide with unrelated companies; they are only used when given explicitly as a hint
    out = list(hints) + [g for g in guessed if len(g) >= 4]
    return list(dict.fromkeys(re.sub(r"-+", "-", s).strip("-") for s in out if s and len(s) > 1))


def parse_candidates(path: Path):
    """-> list of (name, [(ats, token)] explicit, [slug hints]). Lines '!ats:token' are returned with name '!' (deny list)."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("!"):
            ats, _, tok = line[1:].partition(":")
            out.append(("!", [(ats.strip(), tok.strip())], []))
            continue
        if "=" in line:
            name, spec = (x.strip() for x in line.split("=", 1))
            ats, _, tok = spec.partition(":")
            out.append((name, [(ats.strip(), tok.strip())], []))
        elif "|" in line:
            name, hints = (x.strip() for x in line.split("|", 1))
            out.append((name, [], [h.strip() for h in hints.split(",") if h.strip()]))
        else:
            out.append((line, [], []))
    return out


def probe(ats: str, token: str):
    """-> ('ok', jobs, eng, india) | ('none',) | ('error', msg)"""
    try:
        if ats == "lever":   # US data centre only: the EU fallback in fetch() would double the cost of every miss
            jobs = ATS[ats].parse(_common.jget(f"https://api.lever.co/v0/postings/{token}?mode=json"), token, token)
        else:
            jobs = ATS[ats].fetch(Company(token, ats, token))
    except net.HttpError as e:
        return ("none",) if e.status in (400, 403, 404, 410, 422) else ("error", str(e))
    except (ValueError, KeyError):
        return ("none",)                      # not JSON / unexpected shape: no such board
    except Exception as e:
        if "HTTP 40" in str(e):
            return ("none",)
        return ("error", f"{type(e).__name__}: {e}")
    if not jobs:
        return ("none",)
    eng = [j for j in jobs if _common.looks_engineering(j.title)]
    india = [j for j in eng if INDIA_RE.search(j.location or "")]
    return ("ok", len(jobs), len(eng), len(india))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def board_owner(ats: str, token: str):
    """The company name a board says it belongs to, where the ATS exposes it cheaply; None when unknown."""
    try:
        if ats == "greenhouse":
            return _common.jget(f"https://boards-api.greenhouse.io/v1/boards/{token}").get("name")
        if ats == "smartrecruiters":
            c = _common.jget(f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=1").get("content") or [{}]
            return (c[0].get("company") or {}).get("name")
        if ats == "recruitee":
            o = _common.jget(f"https://{token}.recruitee.com/api/offers/").get("offers") or [{}]
            return o[0].get("company_name")
    except Exception:
        return None
    return None


def mentions_company(name: str, ats: str, token: str):
    """Lever/Ashby boards expose no owner name, but their posting text does: the company name should appear in it.
    Returns True/False, or None when the board could not be re-read."""
    try:
        jobs = ATS[ats].fetch(Company(name, ats, token)) if ats == "ashby" else \
            ATS[ats].parse(_common.jget(f"https://api.lever.co/v0/postings/{token}?mode=json"), token, name)
    except Exception:
        return None
    text = _norm(" ".join((j.description or "") + " " + j.title for j in jobs[:60]))
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) >= 3 and w not in ("inc", "labs", "the", "and", "group")]
    full = _norm(name)
    return bool(full and full in text) or bool(words and _norm(words[0]) in text)


def same_company(candidate: str, owner) -> bool:
    """Loose match: a slug that merely collides with another company's board must not be registered."""
    a, b = _norm(candidate), _norm(owner)
    if not a or not b:
        return True
    return a in b or b in a or a[:5] == b[:5]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", default=str(ROOT / "scripts" / "candidates.txt"))
    ap.add_argument("--out", default=str(REGISTRY_PATH))
    ap.add_argument("--all-ats", action="store_true", help="also slug-probe workable/recruitee/rippling/gem/breezy/teamtailor/personio (about 2x slower)")
    ap.add_argument("--cache", help="JSON file with earlier probe results (read and updated); makes reruns resumable")
    ap.add_argument("--threads", type=int, default=6, help="worker threads (max 6)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    _common.TIMEOUT, _common.RETRIES = 15, 1
    threads = max(1, min(6, a.threads))
    out_path = Path(a.out)
    previous = set()
    if out_path.exists():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            previous = {(c["ats"], c["token"]) for c in (data["companies"] if isinstance(data, dict) else data)}
        except (OSError, ValueError, KeyError):
            pass
    cache = {}
    if a.cache and Path(a.cache).exists():
        cache = json.loads(Path(a.cache).read_text(encoding="utf-8"))

    slug_ats = SLUG_ATS_ALL if a.all_ats else SLUG_ATS_DEFAULT
    tasks = {}   # (ats, token) -> candidate display name (first wins)
    trusted = set()   # explicit "Name = ats:token" lines: the author vouches for the board, no identity check
    denied = set()
    for name, explicit, hints in parse_candidates(Path(a.candidates)):
        if name == "!":
            denied.update(explicit)
            continue
        for ats, tok in explicit:
            tasks.setdefault((ats, tok), name)
            trusted.add((ats, tok))
        if not explicit:
            for i, s in enumerate(slug_variants(name, hints)):
                for ats in slug_ats:
                    if ats == "lever" and i >= 2:   # Lever answers misses slowly (seconds); the first two variants catch nearly all real boards
                        continue
                    tasks.setdefault((ats, s), name)
    for k in denied:
        tasks.pop(k, None)
    todo = [k for k in tasks if f"{k[0]}:{k[1]}" not in cache]
    print(f"{len(tasks)} probes ({len(todo)} not cached), {threads} threads", file=sys.stderr)

    lock, done, errored = threading.Lock(), [0], set()

    def run(k):
        r = list(probe(*k))
        with lock:
            if r[0] != "error":      # transient failures are retried on the next run instead of being remembered
                cache[f"{k[0]}:{k[1]}"] = r
            else:
                errored.add(k)
            done[0] += 1
            if done[0] % 200 == 0:
                print(f"  {done[0]}/{len(todo)}", file=sys.stderr, flush=True)
                if a.cache:
                    Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    with ThreadPoolExecutor(max_workers=threads) as ex:
        list(ex.map(run, todo))
    if a.cache:
        Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    winners = [k for k in tasks if cache.get(f"{k[0]}:{k[1]}", ["error"])[0] == "ok" and cache[f"{k[0]}:{k[1]}"][2] > 0
               and k[0] in ("greenhouse", "smartrecruiters", "recruitee") and f"owner:{k[0]}:{k[1]}" not in cache
               and k not in trusted]
    mention = [k for k in tasks if cache.get(f"{k[0]}:{k[1]}", ["error"])[0] == "ok" and cache[f"{k[0]}:{k[1]}"][2] > 0
               and k[0] in ("lever", "ashby") and f"mention:{k[0]}:{k[1]}" not in cache and k not in trusted]

    def owner(k):
        o = board_owner(*k)
        with lock:
            cache[f"owner:{k[0]}:{k[1]}"] = o
    def mentions(k):
        m = mentions_company(tasks[k], *k)
        with lock:
            if m is not None:
                cache[f"mention:{k[0]}:{k[1]}"] = m
    with ThreadPoolExecutor(max_workers=threads) as ex:
        list(ex.map(owner, winners))
        list(ex.map(mentions, mention))
    if a.cache:
        Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    entries, india_total, eng_total, errors, collisions = [], 0, 0, 0, []
    for k, name in tasks.items():
        r = cache.get(f"{k[0]}:{k[1]}", ["error"])
        if r[0] == "ok" and r[2] > 0:
            own = cache.get(f"owner:{k[0]}:{k[1]}")
            if cache.get(f"mention:{k[0]}:{k[1]}") is False:
                collisions.append(f"{name} -> {k[0]}:{k[1]} never mentions the company in its postings")
                continue
            if own and k not in trusted and not same_company(name, own):
                collisions.append(f"{name} -> {k[0]}:{k[1]} belongs to {own!r}")
                continue
            entries.append({"name": name, "ats": k[0], "token": k[1], "tier": "market"})
            india_total += r[3]
            eng_total += r[2]
        elif r[0] == "error":
            errors += 1
            if k in previous:
                entries.append({"name": name, "ats": k[0], "token": k[1], "tier": "market"})
    for c in collisions:
        print("  skipped (slug belongs to another company):", c, file=sys.stderr)
    entries.sort(key=lambda e: (e["name"].lower(), e["ats"], e["token"]))
    by_ats = Counter(e["ats"] for e in entries)
    doc = {"generated": date.today().isoformat(), "count": len(entries), "per_ats": dict(sorted(by_ats.items())),
           "engineering_jobs_seen": eng_total, "india_engineering_jobs_seen": india_total, "companies": entries}
    print(f"registry: {len(entries)} boards ({len({e['name'] for e in entries})} companies), per ATS {dict(by_ats)}; "
          f"{eng_total} engineering postings seen, {india_total} in India; {errors} probes errored (transient)")
    if a.dry_run:
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
