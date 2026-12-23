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

Boards in the registry that no candidate line names (the harvested ones, below) are carried over unchanged and are not re-probed here; remove one
with a `!ats:token` line. Entries matching --exclude are dropped.

Politeness: at most 6 worker threads and net.py's 0.2 s per-host spacing. An entry is kept only when its board returned >0 jobs
and at least one of them has an engineering-looking title. Entries already in the registry are kept when a probe fails for a
transient reason (timeout, 5xx), and dropped when the board is gone (404) or empty.

Harvested boards (add-only mode):
    PYTHONPATH=src python scripts/build_registry.py --tokens harvested.txt --exclude words.txt --cache probes.json [--max-add 3000]
--tokens files hold one `ats:token` per line (greenhouse, lever or ashby; '#' comments ignored), each taken from a real board URL.
The existing registry is kept (not re-probed) except entries matching --exclude, which are removed and printed; candidates.txt is
not read. Each new token is probed once; a board is added only when it has an engineering posting located in India or open remote
(remote, anywhere, worldwide or global wording that names no other country or region, unless it also says worldwide, global, Asia
or India). Sandbox, demo, test and internal boards are skipped. Boards already in the registry (same ats and token, or same name on
the same ats) are skipped, the best boards come first (India engineering postings, then remote ones), and --max-add caps the boards
taken from the ranking (a few can still be dropped afterwards by the name checks). --exclude names a file of words (one per line,
'#' comments); any token or name containing one is never probed or written.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import unicodedata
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
INDIA_RE = re.compile(r"\b(?:india|bengaluru|bangalore|hyderabad|pune|mumbai|gurugram|gurgaon|noida|chennai|delhi|kolkata|ahmedabad|kochi)\b", re.I)
REMOTE_RE = re.compile(r"\b(?:remote|anywhere|worldwide|global)\b", re.I)
REMOTE_ELSEWHERE_RE = re.compile(r"\b(?:us|usa|u\.s|united states|canada|uk|united kingdom|europe|emea|eu|latam|brazil|mexico|germany|france|spain|ireland|netherlands|poland|australia|japan|israel)\b", re.I)
REMOTE_OPEN_RE = re.compile(r"\b(?:worldwide|global|apac|asia|india)\b", re.I)
NOISE_RE = re.compile(r"internal|sandbox|example|staging|dummy|playground|\b(?:demo|test|testing|sample|trial)\b", re.I)
TOKEN_ATS = ("greenhouse", "lever", "ashby")   # hosts whose board URL carries the token as the first path segment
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
    """-> ('ok', jobs, eng, india, remote) | ('none',) | ('error', msg); eng, india and remote count engineering-looking postings."""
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
    remote = [j for j in eng if is_remote(j.location)]
    return ("ok", len(jobs), len(eng), len(india), len(remote))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def is_remote(location) -> bool:
    """A remote posting open to India: remote/anywhere/worldwide wording that does not name another country or region, unless it also says worldwide, global, Asia or India."""
    loc = location or ""
    return bool(REMOTE_RE.search(loc)) and (not REMOTE_ELSEWHERE_RE.search(loc) or bool(REMOTE_OPEN_RE.search(loc)))


def is_noise(*texts) -> bool:
    """A board that is a sandbox, demo, test or internal-staff board rather than an employer's public careers page."""
    return any(NOISE_RE.search(t or "") for t in texts)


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


# ------------------------------------------------------------------------------------------------ harvested tokens (add-only)
def parse_tokens(paths):
    """Files of `ats:token` lines -> de-duplicated [(ats, token)] in file order (ats lower-cased, token as written; unknown ATS skipped)."""
    out, seen = [], set()
    for p in paths:
        for raw in Path(p).read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            ats, sep, tok = line.partition(":")
            ats, tok = ats.strip().lower(), tok.strip().strip("/")
            if not sep or ats not in TOKEN_ATS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tok):
                continue
            if (ats, tok.lower()) not in seen:
                seen.add((ats, tok.lower()))
                out.append((ats, tok))
    return out


def load_words(path):
    if not path:
        return []
    words = (_norm(line.split("#", 1)[0]) for line in Path(path).read_text(encoding="utf-8").splitlines())
    return [w for w in words if w]


def excluded(text: str, words) -> bool:
    t = _norm(text)
    return any(w in t for w in words)


def worth_sweeping(r) -> bool:
    """Probe result has an engineering posting in India or remote/worldwide (5-field results only)."""
    return bool(r) and r[0] == "ok" and len(r) >= 5 and r[2] > 0 and (r[3] > 0 or r[4] > 0)


def _printable(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))


def display_name(ats: str, token: str, owner=None) -> str:
    """The board's own name when the ATS gives one, else the token made readable ('acme-corp' -> 'Acme Corp')."""
    if owner and owner.strip():
        return re.sub(r"\s+", " ", _printable(owner)).strip()
    words = re.split(r"[-_.\s]+", token)
    return " ".join(w[:1].upper() + w[1:] for w in words if w) or token


def select_additions(existing, results, words, max_add):
    """existing: registry entries; results: {(ats, token): probe result}. -> (chosen [(ats, token, result)], drop counts).
    Pure: no network. Names are checked again (with the board's own name) by the caller before writing."""
    have = {(e["ats"], e["token"].lower()) for e in existing}
    drops = Counter()
    pool = []
    for (ats, tok), r in results.items():
        if excluded(tok, words):
            drops["excluded"] += 1
        elif is_noise(tok):
            drops["sandbox, demo, test or internal board"] += 1
        elif (ats, tok.lower()) in have:
            drops["already in registry"] += 1
        elif not r or r[0] == "error" or (r[0] == "ok" and len(r) < 5):
            drops["probe error (retried next run)"] += 1
        elif r[0] != "ok":
            drops["no board / no jobs"] += 1
        elif r[2] == 0:
            drops["no engineering postings"] += 1
        elif not worth_sweeping(r):
            drops["no India or remote engineering postings"] += 1
        else:
            pool.append((ats, tok, r))
    pool.sort(key=lambda x: (-x[2][3], -x[2][4], -x[2][2], x[0], x[1].lower()))
    if len(pool) > max_add:
        drops["over --max-add cap"] += len(pool) - max_add
    return pool[:max_add], drops


def add_tokens(a, out_path: Path) -> int:
    words = load_words(a.exclude)
    data = json.loads(out_path.read_text(encoding="utf-8"))
    existing = [e for e in data["companies"] if not (excluded(e["name"], words) or excluded(e["token"], words))]
    for e in data["companies"]:
        if e not in existing:
            print(f"existing entry removed by --exclude: {e['ats']}:{e['token']} ({e['name']})", file=sys.stderr)
    cache = json.loads(Path(a.cache).read_text(encoding="utf-8")) if a.cache and Path(a.cache).exists() else {}
    have = {(e["ats"], e["token"].lower()) for e in existing}
    cands = parse_tokens(a.tokens)
    n_excl = sum(excluded(t, words) for _, t in cands)
    todo = [k for k in cands if not excluded(k[1], words) and (k[0], k[1].lower()) not in have
            and (cache.get(f"{k[0]}:{k[1]}", ["error"])[0] == "error" or
                 (cache[f"{k[0]}:{k[1]}"][0] == "ok" and len(cache[f"{k[0]}:{k[1]}"]) < 5))]
    threads = max(1, min(6, a.threads))
    print(f"{len(cands)} harvested tokens, {n_excl} excluded, {len(todo)} to probe, {threads} threads", file=sys.stderr)
    lock, done, pause = threading.Lock(), [0], {}

    def run(k):
        while time.time() < pause.get(k[0], 0):   # a 429 pauses that host for every worker
            time.sleep(1)
        r = list(probe(*k))
        with lock:
            if r[0] == "error" and "HTTP 429" in r[1]:
                pause[k[0]] = time.time() + 60
                print(f"  {k[0]} answered 429, pausing it 60 s", file=sys.stderr, flush=True)
            if r[0] != "error":
                cache[f"{k[0]}:{k[1]}"] = r
            done[0] += 1
            if done[0] % 500 == 0:
                print(f"  {done[0]}/{len(todo)}", file=sys.stderr, flush=True)
                if a.cache:
                    Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    with ThreadPoolExecutor(max_workers=threads) as ex:
        list(ex.map(run, todo))
    if a.cache:
        Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    results = {k: cache.get(f"{k[0]}:{k[1]}") for k in cands}
    chosen, drops = select_additions(existing, results, words, a.max_add)
    gh = [(ats, tok) for ats, tok, _ in chosen if ats == "greenhouse" and f"owner:greenhouse:{tok}" not in cache]

    def owner(k):
        o = board_owner(*k)
        with lock:
            cache[f"owner:{k[0]}:{k[1]}"] = o
    with ThreadPoolExecutor(max_workers=threads) as ex:
        list(ex.map(owner, gh))
    if a.cache:
        Path(a.cache).write_text(json.dumps(cache), encoding="utf-8")

    names = {(e["name"].casefold(), e["ats"]) for e in existing}
    added, eng, india, remote, postings = [], 0, 0, 0, 0
    for ats, tok, r in chosen:
        name = display_name(ats, tok, cache.get(f"owner:{ats}:{tok}") if ats == "greenhouse" else None)
        if excluded(name, words):
            drops["excluded"] += 1
            continue
        if is_noise(name):
            drops["sandbox, demo, test or internal board"] += 1
            continue
        if (name.casefold(), ats) in names:
            drops["same name already on this ATS"] += 1
            continue
        names.add((name.casefold(), ats))
        added.append({"name": name, "ats": ats, "token": tok, "tier": "market"})
        postings, eng, india, remote = postings + r[1], eng + r[2], india + r[3], remote + r[4]
    entries = sorted(existing + added, key=lambda e: (e["name"].lower(), e["ats"], e["token"]))
    by_ats = Counter(e["ats"] for e in entries)
    doc = {"generated": date.today().isoformat(), "count": len(entries), "per_ats": dict(sorted(by_ats.items())),
           "engineering_jobs_seen": data.get("engineering_jobs_seen", 0) + eng,
           "india_engineering_jobs_seen": data.get("india_engineering_jobs_seen", 0) + india, "companies": entries}
    print(f"added {len(added)} boards {dict(Counter(e['ats'] for e in added))}: {postings} postings, {eng} engineering, "
          f"{india} India engineering, {remote} remote engineering; dropped {dict(drops)}")
    print(f"registry: {len(entries)} boards, per ATS {dict(by_ats)}")
    if a.dry_run:
        return 0
    out_path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", out_path)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tokens", action="append", help="file of harvested `ats:token` lines (repeatable): add-only mode, see above")
    ap.add_argument("--exclude", help="file of words (one per line): tokens and names containing one are skipped")
    ap.add_argument("--max-add", type=int, default=3000, help="add-only mode: most boards taken from the ranking, best first")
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
    if a.tokens:
        return add_tokens(a, out_path)
    words = load_words(a.exclude)
    previous_entries = []
    if out_path.exists():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            previous_entries = list(data["companies"] if isinstance(data, dict) else data)
        except (OSError, ValueError, KeyError):
            pass
    previous = {(c["ats"], c["token"]) for c in previous_entries}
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
    for k in [k for k, n in tasks.items() if words and (excluded(k[1], words) or excluded(n, words))]:
        tasks.pop(k)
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
    handled = {(k[0], k[1].lower()) for k in tasks} | {(a_.strip(), t.strip().lower()) for a_, t in denied}
    carried = [e for e in previous_entries if (e["ats"], e["token"].lower()) not in handled
               and not (words and (excluded(e["name"], words) or excluded(e["token"], words)))]
    entries += [{"name": e["name"], "ats": e["ats"], "token": e["token"], "tier": e.get("tier", "market")} for e in carried]
    entries.sort(key=lambda e: (e["name"].lower(), e["ats"], e["token"]))
    by_ats = Counter(e["ats"] for e in entries)
    doc = {"generated": date.today().isoformat(), "count": len(entries), "per_ats": dict(sorted(by_ats.items())),
           "engineering_jobs_seen": eng_total, "india_engineering_jobs_seen": india_total, "companies": entries}
    print(f"registry: {len(entries)} boards ({len({e['name'] for e in entries})} companies), per ATS {dict(by_ats)}; "
          f"{eng_total} engineering postings seen, {india_total} in India; {errors} probes errored (transient); "
          f"{len(carried)} boards not named in the candidates carried over unchanged")
    if a.dry_run:
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
