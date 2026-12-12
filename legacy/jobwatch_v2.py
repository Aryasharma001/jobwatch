#!/usr/bin/env python3
"""jobwatch v2 - finds NEW jobs that fit you, makes noise, and (optionally) fills/submits the application.

No AI, no tokens, no accounts. Reads public job feeds; applies through YOUR real browser (Edge/Chrome).

  python3 jobwatch.py                  setup on first run, then check every 15 min with a live countdown
  python3 jobwatch.py --test-alert     verify sound + popup
  python3 jobwatch.py --once           one check and exit
  python3 jobwatch.py --matches        list relevant jobs seen (with #id and application status)
  python3 jobwatch.py --plan 12        show how job #12's form would be answered (no browser, nothing sent)
  python3 jobwatch.py --apply 12       fill job #12 in your browser; you review and click Submit
  python3 jobwatch.py --apply 12 --auto-submit   same, but clicks Submit when every field is known
  python3 jobwatch.py --queue          answer the questions auto-apply could not (answers are remembered)
  python3 jobwatch.py --add "Stripe"   add a company by name or careers URL
  python3 jobwatch.py --discover       probe ~40 more companies for roles that fit you
  python3 jobwatch.py --links          LinkedIn/Naukri/Indeed search links (sites we cannot read)
  python3 jobwatch.py --setup | --answers    redo profile questions | redo application answers
  add --insecure ONLY if your work network breaks HTTPS certificates (job-feed reads only)

Auto-apply (Greenhouse + Ashby only) needs:  pip install playwright   (uses your installed Edge/Chrome)
Optional for work laptops with HTTPS inspection:  pip install truststore
Python 3.8+. Data lives in ~/.jobwatch (override with JOBWATCH_HOME).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import html
import json
import os
import random
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("JOBWATCH_HOME", str(Path.home() / ".jobwatch")))
PROFILE_PATH, ANSWERS_PATH, DB_PATH = HOME / "profile.json", HOME / "answers.json", HOME / "jobs.db"
TRACKER_PATH, SHOTS = HOME / "applications.csv", HOME / "screenshots"
APPLY_ATS = ("greenhouse", "ashby")

# ===================================================================================== transport
UA = "Mozilla/5.0 (compatible; jobwatch-personal/2.0)"
USE_CURL = bool(os.environ.get("JOBWATCH_FORCE_CURL"))
INSECURE = False


def _ssl_ctx():
    if INSECURE:
        return ssl._create_unverified_context()
    try:  # uses the OS trust store (Windows/macOS) - fixes most work-laptop HTTPS inspection problems
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
        return ctx
    cands = [os.environ.get("SSL_CERT_FILE", "")]
    try:
        import certifi
        cands.append(certifi.where())
    except ImportError:
        pass
    cands += ["/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"]
    for c in cands:
        if c and os.path.exists(c):
            return ssl.create_default_context(cafile=c)
    return ctx


def _curl_bin():
    return shutil.which("curl.exe" if os.name == "nt" else "curl")


def _http_curl(url, data, timeout):
    exe = _curl_bin()
    if not exe:
        raise RuntimeError("curl not found")
    cmd = [exe, "-sS", "-L", "--compressed", "-m", str(timeout), "-A", UA, "-H", "Accept: application/json, application/xml, */*",
           "-w", "\n%{http_code}"]
    if INSECURE:
        cmd.append("-k")
    inp = None
    if data is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        inp = json.dumps(data).encode()
    cmd.append(url)
    r = subprocess.run(cmd, input=inp, capture_output=True, timeout=timeout + 15)
    if r.returncode != 0:
        raise RuntimeError("curl: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    body, _, code = r.stdout.rpartition(b"\n")
    code = int(code or 0)
    if code >= 400:
        raise urllib.error.HTTPError(url, code, f"HTTP {code}", {}, None)
    return body.decode("utf-8", "replace")


def _http_urllib(url, data, timeout):
    headers = {"User-Agent": UA, "Accept": "application/json, application/xml, text/*;q=0.8, */*;q=0.5", "Accept-Encoding": "gzip"}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "replace")


def _is_ssl(e):
    return (isinstance(e, ssl.SSLError) or (isinstance(e, urllib.error.URLError) and isinstance(e.reason, ssl.SSLError))
            or "CERTIFICATE_VERIFY" in str(e) or "SSL certificate problem" in str(e))


def http(url, data=None, timeout=30, retries=3):
    global USE_CURL
    err = None
    for i in range(retries + 1):
        try:
            return _http_curl(url, data, timeout) if USE_CURL else _http_urllib(url, data, timeout)
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404):
                raise
            err = e
        except Exception as e:
            if _is_ssl(e) and not USE_CURL and _curl_bin():
                USE_CURL = True
                print("  (Python cannot verify HTTPS certificates here; switching to curl, which uses the OS certificate store)")
                continue
            if _is_ssl(e):
                raise
            err = e
        time.sleep(1.5 * (i + 1))
    raise err


def jget(url, data=None):
    return json.loads(http(url, data))


def preflight(interactive=True):
    """Test the network once and explain any failure instead of silently reporting 'could not detect'."""
    global INSECURE
    test = "https://api.lever.co/v0/postings/palantir?mode=json&limit=1"
    try:
        http(test, timeout=25, retries=1)
        return True
    except Exception as e:
        print(f"\nCannot reach the job feeds: {type(e).__name__}: {str(e)[:150]}")
        if _is_ssl(e):
            print("This is a certificate problem, typical on work laptops that inspect HTTPS (VPN/proxy). Fixes, best first:\n"
                  "  1) pip install truststore      (makes Python trust your OS/corporate certificates)\n"
                  "  2) re-run with --insecure      (skips certificate checks for read-only public job feeds only)")
            if interactive and sys.stdin.isatty():
                if input("Skip certificate checks for read-only job feeds this session? (y/n) [n]: ").strip().lower().startswith("y"):
                    INSECURE = True
                    try:
                        http(test, timeout=25, retries=1)
                        print("OK. (Applying uses your real browser, which is unaffected.)")
                        return True
                    except Exception as e2:
                        print(f"Still failing: {e2}")
        else:
            print("Check your internet/VPN/proxy. Opening https://api.lever.co/v0/postings/palantir?mode=json&limit=1 in a browser should show JSON.")
        return False


# ======================================================================================= helpers
def clean(text):
    t = html.unescape(text or "")
    t = re.sub(r"<(script|style).*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def flatten(x):
    if isinstance(x, dict):
        return " ".join(flatten(v) for v in x.values())
    if isinstance(x, list):
        return " ".join(flatten(v) for v in x)
    return str(x or "")


def ask(q, default=""):
    a = input(f"{q}" + (f" [{default}]" if default else "") + ": ").strip().strip('"')
    return a or default


def yes(q, default="n"):
    return ask(q + " (y/n)", default).lower().startswith("y")


# ====================================================================================== adapters
def list_greenhouse(tok):
    d = jget(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs")
    return [dict(id=str(j["id"]), title=j["title"], location=(j.get("location") or {}).get("name", ""), url=j["absolute_url"],
                 posted=(j.get("updated_at") or "")[:10], desc=None) for j in d.get("jobs", [])]


def desc_greenhouse(tok, j):
    return clean(jget(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs/{j['id']}").get("content", ""))


def list_lever(tok):
    out = []
    for j in jget(f"https://api.lever.co/v0/postings/{tok}?mode=json"):
        cat = j.get("categories") or {}
        extra = " ".join(clean(l.get("content", "")) for l in j.get("lists", []))
        posted = datetime.fromtimestamp(j["createdAt"] / 1000).strftime("%Y-%m-%d") if j.get("createdAt") else ""
        out.append(dict(id=j["id"], title=j["text"], location=cat.get("location") or ", ".join(cat.get("allLocations") or []),
                        url=j.get("hostedUrl", ""), posted=posted, desc=(j.get("descriptionPlain") or "") + " " + extra))
    return out


def list_ashby(tok):
    out = []
    for j in jget(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(tok)}").get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") if isinstance(s, dict) else str(s) for s in j.get("secondaryLocations", [])]
        out.append(dict(id=j["id"], title=j["title"], location="; ".join(x for x in locs if x), url=j.get("jobUrl") or j.get("applyUrl", ""),
                        posted=(j.get("publishedAt") or "")[:10], desc=j.get("descriptionPlain") or clean(j.get("descriptionHtml", ""))))
    return out


def list_rippling(tok):
    by = {}
    for r in jget(f"https://api.rippling.com/platform/api/ats/v1/board/{tok}/jobs"):
        j = by.setdefault(r["uuid"], dict(id=r["uuid"], title=r["name"], locs=[], url=r["url"], posted="", desc=None))
        lab = (r.get("workLocation") or {}).get("label")
        if lab and lab not in j["locs"]:
            j["locs"].append(lab)
    for j in by.values():
        j["location"] = "; ".join(j.pop("locs"))
    return list(by.values())


def desc_rippling(tok, j):
    return clean(flatten(jget(f"https://api.rippling.com/platform/api/ats/v1/board/{tok}/jobs/{j['id']}").get("description")))


def list_radancy(base):
    root = ET.fromstring(http(base.rstrip("/") + "/jobs/xml/?rss=true", timeout=60))
    out = []
    for e in root.iter("job"):
        g = lambda k: (e.findtext(k) or "").strip()
        out.append(dict(id=g("requisitionid") or g("referencenumber"), title=g("title"),
                        location=", ".join(x for x in (g("city"), g("state"), g("country")) if x), url=g("url"),
                        posted=g("date")[:16], desc=clean(g("description"))))
    return out


def list_smartrecruiters(tok):
    out, off = [], 0
    while True:
        d = jget(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings?limit=100&offset={off}")
        for j in d.get("content", []):
            l = j.get("location") or {}
            loc = ", ".join(x for x in (l.get("city"), (l.get("country") or "").upper()) if x) + (" (remote)" if l.get("remote") else "")
            out.append(dict(id=j["id"], title=j["name"], location=loc, url=f"https://jobs.smartrecruiters.com/{tok}/{j['id']}",
                            posted=(j.get("releasedDate") or "")[:10], desc=None))
        off += 100
        if off >= d.get("totalFound", 0) or not d.get("content"):
            return out


def desc_smartrecruiters(tok, j):
    return clean(flatten((jget(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings/{j['id']}").get("jobAd") or {}).get("sections")))


def list_amazon(query):
    """Amazon's public search feed (India, newest first). Alert-only: applying needs an Amazon login."""
    out = []
    for off in (0, 100, 200):
        q = urllib.parse.urlencode({"base_query": query, "loc_query": "India", "country": "IND", "result_limit": 100,
                                    "offset": off, "sort": "recent"})
        d = jget("https://www.amazon.jobs/en/search.json?" + q)
        for j in d.get("jobs", []):
            out.append(dict(id=str(j["id"]), title=j["title"], location=j.get("normalized_location") or j.get("location", ""),
                            url="https://www.amazon.jobs" + j["job_path"], posted=j.get("posted_date", ""),
                            desc=clean(" ".join([j.get("description", ""), j.get("basic_qualifications", ""),
                                                 j.get("preferred_qualifications", "")]))))
        if len(d.get("jobs", [])) < 100:
            break
    return out


ADAPTERS = {"greenhouse": (list_greenhouse, desc_greenhouse), "lever": (list_lever, None), "ashby": (list_ashby, None),
            "rippling": (list_rippling, desc_rippling), "radancy": (list_radancy, None),
            "smartrecruiters": (list_smartrecruiters, desc_smartrecruiters), "amazon": (list_amazon, None)}

DEFAULT_COMPANIES = [
    {"name": "Databricks", "ats": "greenhouse", "token": "databricks"},
    {"name": "Rubrik", "ats": "greenhouse", "token": "rubrik"},
    {"name": "Rippling", "ats": "rippling", "token": "rippling"},
    {"name": "ServiceNow", "ats": "radancy", "token": "https://careers.servicenow.com"},
    {"name": "Serval", "ats": "ashby", "token": "Serval"},
]
KNOWN_SPECIAL = {"amazon": {"name": "Amazon", "ats": "amazon", "token": "software development engineer"}}

URL_PATTERNS = [
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)"),
    ("lever", r"jobs(?:\.eu)?\.lever\.co/([\w-]+)"), ("ashby", r"jobs\.ashbyhq\.com/([\w%.-]+)"),
    ("rippling", r"ats\.rippling\.com/([\w-]+)"), ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)"),
]


def probe(ats, tok):
    try:
        return len(ADAPTERS[ats][0](tok)) > 0
    except Exception as e:
        if _is_ssl(e):
            raise
        return False


def detect(text):
    text = text.strip()
    if text.lower() in KNOWN_SPECIAL:
        return [KNOWN_SPECIAL[text.lower()]]
    found, slugs = [], []
    if text.startswith("http"):
        blob = text
        try:
            blob += " " + http(text, timeout=20, retries=1)
        except Exception as e:
            if _is_ssl(e):
                raise
        for ats, pat in URL_PATTERNS:
            for m in re.finditer(pat, blob):
                tok = urllib.parse.unquote(m.group(1))
                if tok.lower() not in ("embed", "v1") and probe(ats, tok):
                    found.append({"name": tok, "ats": ats, "token": tok})
        parts = urllib.parse.urlparse(text)
        base = f"{parts.scheme}://{parts.netloc}"
        try:
            if "<job>" in http(base + "/jobs/xml/?rss=true", timeout=30, retries=0)[:4000000]:
                found.append({"name": parts.netloc, "ats": "radancy", "token": base})
        except Exception:
            pass
        slugs = [p for p in parts.netloc.split(".") if p not in ("www", "careers", "jobs", "com", "io", "co", "in", "ai")][:1]
    else:
        n = re.sub(r"[^a-z0-9 -]", "", text.lower()).strip()
        slugs = list(dict.fromkeys([n.replace(" ", ""), n.replace(" ", "-")]))
    if not found:
        for s in slugs:
            for ats in ("greenhouse", "lever", "ashby", "rippling", "smartrecruiters"):
                if probe(ats, s):
                    found.append({"name": s, "ats": ats, "token": s})
            if found:
                break
    seen, uniq = set(), []
    for f in found:
        k = (f["ats"], f["token"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq


# ======================================================================================= matching
FAMILIES = {
    "backend": r"back[- ]?end|server[- ]side|distributed systems?|platform engineer|infrastructure|cloud engineer|\bapi\b",
    "fullstack": r"full[- ]?stack", "frontend": r"front[- ]?end|\bui engineer|\bweb engineer|\breact\b|\bangular\b",
    "fde": r"forward[- ]deployed|\bfde\b|deployment engineer|solutions? engineer|customer engineer|implementation engineer",
    "ml": r"machine learning|\bml\b|\bai\b|\bllm\b|applied scientist|research engineer|gen ?ai|data scientist|deep learning|\bnlp\b",
    "data": r"data engineer|analytics engineer|\betl\b|data platform|big data",
    "devops": r"devops|\bsre\b|site reliability|reliability engineer|release engineer|build engineer",
    "mobile": r"android|\bios\b|mobile|flutter|react native", "security": r"security engineer|appsec|application security",
    "qa": r"\bsdet\b|\bqa\b|quality (assurance )?engineer|test engineer|automation engineer|engineer in test|engineer - test",
}
GENERIC_RE = re.compile(r"software engineer|software developer|software development engineer|\bsde\b|\bswe\b|\bmts\b|\bdeveloper\b|\bengineer\b", re.I)
NON_ENG_RE = re.compile(r"\b(sales|account executive|recruit\w*|marketing|legal|counsel|finance|accountant|designer|product manager|"
                        r"program manager|people|hr|customer success|support|operations|partner|business development|talent|payroll|"
                        r"compliance|writer|analyst)\b", re.I)
MGMT_RE = re.compile(r"\b(manager|director|vp|vice president|head of|chief|president)\b", re.I)
SENIOR_CEILING_RE = re.compile(r"\b(staff|principal|distinguished|fellow|architect|lead)\b", re.I)
INTERN_RE = re.compile(r"\b(intern|internship|trainee|apprentice)\b", re.I)
LEVEL_NUM_RE = re.compile(r"\b(?:sde|swe|mts|software engineer|software development engineer|engineer|developer|engineering)\s*[-–:]?\s*(iv|iii|ii|i|[1-5])\b", re.I)
ENTRY_WORDS_RE = re.compile(r"\b(junior|jr|associate|graduate|new grad|entry|early career|fresher)\b", re.I)
SYNONYMS = [("bengaluru", "bangalore"), ("gurugram", "gurgaon"), ("bombay", "mumbai"), ("new delhi", "delhi")]
INDIA_CITIES = ["bangalore", "hyderabad", "pune", "mumbai", "delhi", "gurgaon", "noida", "chennai", "kolkata", "ahmedabad", "kochi",
                "jaipur", "chandigarh", "indore", "thiruvananthapuram", "coimbatore"]
LEVEL_FIT = {"entry": (0, 3.5, 0, 5), "mid": (3, 6, 1.5, 7), "senior": (5.5, 10, 3.5, 12), "staff": (9, 99, 7, 99)}
YOE_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*)?\+?\s*(?:years?|yrs?)\b", re.I)


def norm(s):
    s = (s or "").lower()
    for a, b in SYNONYMS:
        s = s.replace(a, b)
    return s


def title_level(title):
    t = re.sub(r"member of technical staff", "mts", title, flags=re.I)
    lvl = None
    m = LEVEL_NUM_RE.search(t)
    if m:
        lvl = {"i": "entry", "1": "entry", "ii": "mid", "2": "mid", "iii": "senior", "3": "senior"}.get(m.group(1).lower(), "staff")
    if re.search(r"\b(senior|sr)\b", t, re.I) and lvl in (None, "entry", "mid"):
        lvl = "senior"
    if lvl is None and ENTRY_WORDS_RE.search(t):
        lvl = "entry"
    return lvl


def required_yoe(desc):
    for m in YOE_RE.finditer(desc or ""):
        ctx = desc[max(0, m.start() - 90): m.end() + 90].lower()
        lo = int(m.group(1))
        if "experience" in ctx and lo <= 25:
            return lo, (int(m.group(2)) if m.group(2) else None)
    return None


def classify(job, p):
    """-> dict(status STRONG|REVIEW|None, reasons, needs_desc)."""
    title = job["title"]
    t = re.sub(r"member of technical staff", "mts", title, flags=re.I)
    yoe, why, stretch = float(p["yoe"]), [], False
    no = lambda r: {"status": None, "reasons": [r], "needs_desc": False}
    if INTERN_RE.search(t) and not p.get("allow_intern"):
        return no("intern/trainee")
    if MGMT_RE.search(t):
        return no("management title")
    if yoe < 8 and SENIOR_CEILING_RE.search(t):
        return no(f"too senior for {yoe:g} yrs")
    for w in p.get("exclude_words", []):
        if w and w.lower() in t.lower():
            return no(f"excluded word '{w}'")
    hits, targets = {f for f, rx in FAMILIES.items() if re.search(rx, t, re.I)}, set(p["families"])
    if NON_ENG_RE.search(t) and not hits:
        return no("not an engineering role")
    if hits & targets:
        why.append("role: " + "/".join(sorted(hits & targets)))
    elif hits:
        return no("role family " + "/".join(sorted(hits)) + " not in your targets")
    elif GENERIC_RE.search(t):
        if targets & {"backend", "fullstack", "generic"}:
            why.append("role: generic engineer title")
        else:
            return no("generic title, your targets are specific")
    else:
        return no("not an engineering role")
    locs = [norm(x) for x in p.get("locations", []) if x.strip()]
    if "india" in locs:
        locs += INDIA_CITIES
    loc = norm(job["location"])
    plain_remote = "remote" in loc and not re.sub(r"remote|hybrid|anywhere|work from home|wfh|[^a-z]", "", loc)
    if locs and not any(l in loc for l in locs) and not (p.get("allow_remote") and plain_remote):
        return no("location: " + (job["location"] or "unknown")[:40])
    why.append("location ok")
    lvl = title_level(title)
    if lvl:
        s_lo, s_hi, l_lo, l_hi = LEVEL_FIT[lvl]
        if s_lo <= yoe <= s_hi:
            why.append(f"level {lvl} fits")
        elif l_lo <= yoe <= l_hi:
            stretch = True
            why.append(f"level {lvl} is a stretch")
        else:
            return no(f"level {lvl} does not fit {yoe:g} yrs")
    desc = job.get("desc")
    if desc is None:
        return {"status": "REVIEW", "reasons": why, "needs_desc": True}
    req = required_yoe(desc)
    if req:
        lo = req[0]
        if lo <= yoe + 0.5:
            why.append(f"asks {lo}+ yrs")
        elif lo <= yoe + 1.5:
            stretch = True
            why.append(f"asks {lo}+ yrs (stretch)")
        else:
            return no(f"asks {lo}+ yrs, you have {yoe:g}")
    elif lvl is None:
        stretch = True
        why.append("no level or years stated")
    return {"status": "REVIEW" if stretch else "STRONG", "reasons": why, "needs_desc": False}


# =================================================================================== notifications
def _win_popup(title, msg):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x1000 | 0x40 | 0x40000)  # system-modal, info icon, topmost
    except Exception:
        pass


def play(loud):
    if sys.platform == "darwin":
        for _ in range(3 if loud else 1):
            subprocess.run(["afplay", f"/System/Library/Sounds/{'Sosumi' if loud else 'Glass'}.aiff"], check=False)
    elif os.name == "nt":
        import winsound
        for f in ([880, 1175, 880, 1175, 880, 1175] if loud else [1000]):
            winsound.Beep(f, 280)
    else:
        for _ in range(3 if loud else 1):
            print("\a", end="", flush=True)
            time.sleep(0.4)


def notify(title, msg, loud=True, speak="", sound=True):
    print("\a", end="", flush=True)
    if os.name == "nt":
        threading.Thread(target=_win_popup, args=(title, msg), daemon=True).start()
    elif sys.platform == "darwin":
        q = lambda s: s.replace("\\", " ").replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{q(msg)}" with title "{q(title)}"'], check=False)
    else:
        subprocess.run(["notify-send", title, msg], check=False)
    if sound:
        try:
            play(loud)
        except Exception as e:
            print(f"(could not play sound: {e})")
        if loud and speak and sys.platform == "darwin":
            subprocess.run(["say", speak], check=False)


# ============================================================================================ db
def db_connect():
    HOME.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS jobs(key TEXT PRIMARY KEY, company TEXT, title TEXT, location TEXT, url TEXT, posted TEXT,
                 status TEXT, reasons TEXT, first_seen TEXT)""")
    have = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
    for col in ("ats", "token", "jid", "app_status", "app_note"):
        if col not in have:
            c.execute(f"ALTER TABLE jobs ADD COLUMN {col} TEXT")
    return c


COLS = "rowid,key,company,title,location,url,status,reasons,ats,token,jid,app_status,app_note"


def get_row(db, rowid):
    r = db.execute(f"SELECT {COLS} FROM jobs WHERE rowid=?", (rowid,)).fetchone()
    return dict(zip(COLS.split(","), r)) if r else None


def set_app(db, rowid, status, note=""):
    db.execute("UPDATE jobs SET app_status=?, app_note=? WHERE rowid=?", (status, note[:500], rowid))
    db.commit()


def tracker(row, status, note=""):
    new = not TRACKER_PATH.exists()
    with open(TRACKER_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "company", "title", "location", "url", "match", "application_status", "note"])
        w.writerow([datetime.now().isoformat(timespec="seconds"), row["company"], row["title"], row["location"], row["url"],
                    row["status"], status, note])


def line(company, job, res):
    return f"[{res['status']}] {company} | {job['title']} | {job['location'][:50]}\n         {job['url']}\n         ({'; '.join(res['reasons'])})"


# ======================================================================= answers + form planning
def load_answers():
    return json.loads(ANSWERS_PATH.read_text()) if ANSWERS_PATH.exists() else None


def save_answers(a):
    HOME.mkdir(parents=True, exist_ok=True)
    ANSWERS_PATH.write_text(json.dumps(a, indent=2))


# (regex on lowercased label, answers key). Order matters: first match wins.
STD = [
    (r"preferred (first )?name", "first_name"), (r"first name|given name", "first_name"), (r"last name|surname|family name", "last_name"),
    (r"^(full |legal |your )?name$", "full_name"), (r"e-?mail", "email"), (r"phone|mobile|contact number", "phone"),
    (r"linkedin", "linkedin"), (r"github", "github"), (r"portfolio|personal (web)?site|website|blog", "website"),
    (r"resume|\bcv\b", "__resume"), (r"cover letter", "__cover"),
    (r"graduat\w* year|year of graduation|passing year|year of passing", "graduation_year"), (r"universit|college|institut", "university"),
    (r"^degree|highest (level of )?(education|degree|qualification)|qualification", "degree"),
    (r"current (company|employer)", "current_company"), (r"current (job )?(title|role|position)", "current_title"),
    (r"notice period|period of notice|serving.*notice|how (soon|early) .*join|available to join|joining time", "notice_days"), (r"(current|present) (ctc|salary|compensation|annual)", "current_ctc"),
    (r"(expected|desired|target).*(ctc|salary|compensation|pay)|salary expectation|compensation expectation", "expected_ctc"),
    (r"years? of .*experience|how many years|total experience|experience in years", "yoe"),
    (r"authori[sz]ed to work|legally (authori[sz]ed|eligible|able)|right to work|eligible to work|work authori[sz]ation", "authorized_to_work"),
    (r"sponsor", "needs_sponsorship"),
    (r"on-?site|in[- ]office|from (our|the) .*office|hybrid|in-person|days a week|days per week", "willing_onsite"),
    (r"relocat", "willing_to_relocate"),
    (r"(worked|employed|work) (for|at|with) .*(before|previously|currently)|previously (worked|employed)|current(ly)? (an )?employ|former employee|ever (worked|been employed)", "worked_here_before"),
    (r"how did you (hear|find|learn)|where did you (hear|find)|referral source|source of", "how_heard"),
    (r"\bcity\b|current location|where are you (based|located)|^location", "city"), (r"\bcountry\b", "country"),
    (r"18 years|legal age|over 18|at least 18", "adult"),
    (r"gender|\bsex\b|\brace\b|ethnic|veteran|disabilit|pronoun|sexual orientation|transgender|lgbt|identify as", "__eeo"),
    (r"consent|agree|acknowledge|certif|privacy|terms|accurate|truthful|gdpr|data processing", "consent"),
]
DECLINE_RE = re.compile(r"decline|prefer not|do not wish|don.t wish|not to (say|answer|disclose)|rather not", re.I)


def _nums(opt):
    """Option text -> (lo, hi) numeric range in days/years-ish units, e.g. '30 days' (30,30), '1-3 years' (1,3), '2 months' (60,60)."""
    s = opt.lower()
    mult = 30 if "month" in s else (7 if "week" in s else 1)
    m = re.findall(r"\d+(?:\.\d+)?", s)
    if not m:
        return (0, 0) if re.search(r"immediate|none|fresher", s) else None
    nums = [float(x) * mult for x in m]
    return (nums[0], nums[1]) if len(nums) > 1 else (nums[0], 999 * mult if "+" in s or "more" in s else nums[0])


def pick_option(value, options):
    if not options:
        return None
    if isinstance(value, bool):
        rx = r"^\s*(yes|y|true|i do|i am|i will)\b" if value else r"^\s*(no|n|false|i do not|i am not|i don.t|i will not)\b"
        for o in options:
            if re.search(rx, o, re.I):
                return o
        return None
    s = str(value).strip().lower()
    for o in options:
        if o.strip().lower() == s:
            return o
    for o in options:
        if o.lower().startswith(s):
            return o
    for o in options:
        if s and (s in o.lower() or o.lower() in s):
            return o
    try:
        v = float(s)
    except ValueError:
        return None
    best, gap = None, 1e9
    for o in options:
        r = _nums(o)
        if r and r[0] <= v <= r[1]:
            return o
        if r and abs(r[0] - v) < gap:
            best, gap = o, abs(r[0] - v)
    return best if gap <= 1 else None


def resolve(q, a):
    """Question dict + answer bank -> dict(value, option, how) or None (cannot answer confidently)."""
    label = re.sub(r"[*:]", "", q["label"].lower()).strip()
    kind, opts = q["kind"], q.get("options", [])
    key, raw, how = None, None, ""
    for r in a.get("rules", []):
        if re.search(r["match"], label, re.I):
            raw, how = r["answer"], "saved rule"
            break
    if raw == "__skip__":
        return {"value": None, "option": None, "how": "you chose to skip (conditional question)", "skip": True}
    m = re.search(r"(?:more than|at least|over|minimum|min\.?)\s*(\d+)\+?\s*years?", label)
    if raw is None and m and kind in ("select", "bool", "checkbox") and a.get("yoe") not in (None, ""):
        raw, how = float(a["yoe"]) >= float(m.group(1)), f"profile: {a['yoe']} yrs vs {m.group(1)}"
    if raw is None:
        for rx, k in STD:
            if re.search(rx, label):
                key = k
                break
        if key == "__resume":
            raw, how = a.get("resume_path"), "resume file"
        elif key == "__cover":
            raw, how = a.get("cover_letter_path"), "cover letter file"
        elif key == "__eeo":
            if kind in ("select", "multiselect"):
                o = next((o for o in opts if DECLINE_RE.search(o)), None)
                return {"value": o, "option": o, "how": "declined to self-identify"} if o else None
            return None
        elif key == "full_name":
            raw, how = f"{a.get('first_name', '')} {a.get('last_name', '')}".strip(), "profile"
        elif key:
            raw, how = a.get(key), f"profile: {key}"
            if key == "notice_days" and kind in ("text", "textarea") and str(raw).isdigit():
                raw = f"{raw} days"
            if key == "consent" and not a.get("consent"):
                return None
    if raw is None or raw == "":
        return None
    if kind == "file":
        return {"value": raw, "option": None, "how": how} if os.path.exists(str(raw)) else None
    if kind in ("select", "multiselect") and key == "worked_here_before" and not raw:
        o = next((o for o in opts if re.search(r"\bnever\b|^\s*no\b|\bnot\b", o, re.I)), None)
        return {"value": o, "option": o, "how": how} if o else None
    if kind in ("select", "multiselect"):
        cands = [raw] + (["LinkedIn", "Company website", "Careers", "Job board", "Other"] if key == "how_heard" else [])
        for c in cands:
            o = pick_option(c, opts)
            if o:
                return {"value": o, "option": o, "how": how}
        return None
    if kind in ("bool", "checkbox"):
        return {"value": bool(raw) if not isinstance(raw, str) else raw.lower().startswith("y"), "option": None, "how": how}
    if kind in ("text", "textarea"):
        return {"value": ("Yes" if raw else "No") if isinstance(raw, bool) else str(raw), "option": None, "how": how}
    return None


def gh_questions(tok, jid):
    d = jget(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs/{jid}?questions=true")
    kinds = {"input_text": "text", "textarea": "textarea", "input_file": "file", "multi_value_single_select": "select",
             "multi_value_multi_select": "multiselect"}
    qs = []
    for q in (d.get("questions") or []) + (d.get("location_questions") or []):
        fields = q.get("fields") or []
        if not fields:
            continue
        f = next((x for x in fields if x["type"] == "input_file"), fields[0])
        qs.append(dict(label=q.get("label", ""), required=bool(q.get("required")), kind=kinds.get(f["type"], "other"),
                       name=f["name"], options=[v.get("label", "") for v in f.get("values", [])]))
    return qs


ASHBY_Q = ("query ApiJobPosting($o: String!, $i: String!) { jobPosting(organizationHostedJobsPageName: $o, jobPostingId: $i) "
           "{ id title applicationForm { sections { title fieldEntries { ... on FormFieldEntry { isRequired field } } } } } }")


def ashby_questions(org, jid):
    d = jget("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting",
             {"operationName": "ApiJobPosting", "variables": {"o": org, "i": jid}, "query": ASHBY_Q})
    jp = (d.get("data") or {}).get("jobPosting")
    if not jp:
        raise RuntimeError("Ashby returned no form for this job (closed or not found)")
    kinds = {"String": "text", "Email": "text", "Phone": "text", "Number": "text", "Date": "text", "Location": "text",
             "LongText": "textarea", "Boolean": "bool", "ValueSelect": "select", "MultiValueSelect": "multiselect", "File": "file"}
    qs = []
    for s in jp["applicationForm"]["sections"]:
        for e in s["fieldEntries"]:
            f = e.get("field")
            if not f:
                continue
            opts = [o.get("label", "") for o in (f.get("selectableValues") or f.get("options") or []) if isinstance(o, dict)]
            qs.append(dict(label=f.get("title", ""), required=bool(e.get("isRequired")), kind=kinds.get(f.get("type"), "other"),
                           name=f.get("path", ""), options=opts))
    return qs


def build_plan(row, a):
    qs = gh_questions(row["token"], row["jid"]) if row["ats"] == "greenhouse" else ashby_questions(row["token"], row["jid"])
    fills, missing = [], []
    for q in qs:
        if re.fullmatch(r"\s*(latitude|longitude)\s*", q["label"], re.I):
            continue  # hidden fields the Location picker fills in by itself
        r = resolve(q, a)
        if r and r.get("skip"):
            continue
        if r is None:
            if q["required"]:
                missing.append(q)
            continue
        fills.append(dict(q, **r))
    return {"fills": fills, "missing": missing, "questions": qs}


def apply_url(row):
    if row["ats"] == "greenhouse":
        return f"https://job-boards.greenhouse.io/{row['token']}/jobs/{row['jid']}"
    u = row["url"].split("?")[0].rstrip("/")
    return u if u.endswith("/application") else u + "/application"


def print_plan(row, plan):
    print(f"\n#{row['rowid']} {row['company']} | {row['title']} | {row['location'][:40]}\n  {apply_url(row)}")
    for f in plan["fills"]:
        v = "<file>" if f["kind"] == "file" else str(f["value"])[:50]
        print(f"   OK      {f['label'][:60]:<60} -> {v}   ({f['how']})")
    for q in plan["missing"]:
        o = f"  options: {' | '.join(q['options'][:6])}" if q["options"] else ""
        print(f"   MISSING {q['label'][:60]:<60} [{q['kind']}, required]{o}")
    print(f"  => {'READY: every required field is answered' if not plan['missing'] else str(len(plan['missing'])) + ' required question(s) need you'}")


# ================================================================================== browser apply
SUCCESS_RE = re.compile(r"thank you for (applying|your application|your interest)|application (has been |was )?(submitted|received|sent)|"
                        r"thanks for applying|we.ve received your application|successfully submitted|application complete", re.I)
CODE_RE = re.compile(r"security code|verification code|enter the code", re.I)
CHALLENGE_RE = re.compile(r"verify you are human|select all images|complete the captcha|i.m not a robot", re.I)


def launch_browser(pw, p):
    (HOME / "browser").mkdir(parents=True, exist_ok=True)
    last = None
    for ch in ([p["browser"]] if p.get("browser") else ["msedge", "chrome", None]):
        try:
            return pw.chromium.launch_persistent_context(str(HOME / "browser"), channel=ch, headless=False, viewport=None,
                                                         args=["--start-maximized"])
        except Exception as e:
            last = e
    raise RuntimeError(f"could not start Edge/Chrome ({str(last)[:120]}). Install Chrome/Edge or run: playwright install chromium")


def find_control(page, f):
    if f.get("name"):
        for sel in (f'[id="{f["name"]}"]', f'[name="{f["name"]}"]'):
            loc = page.locator(sel)
            if loc.count():
                return loc.first
    lab = re.sub(r"\s*\*\s*$", "", f["label"])[:80]
    loc = page.get_by_label(lab, exact=False)
    if loc.count():
        return loc.first
    raise RuntimeError("field not found on page")


def pick_in_combobox(page, ctrl, option):
    ctrl.click()
    page.keyboard.type(option[:30])
    page.wait_for_timeout(350)
    opt = page.get_by_role("option", name=re.compile(re.escape(option[:40]), re.I))
    if opt.count():
        opt.first.click()
    else:
        page.keyboard.press("Enter")


def fill_one(page, f):
    kind, v = f["kind"], f["value"]
    if kind == "file":
        el = page.locator(f'[id="{f["name"]}"]') if f.get("name") else None
        if el is not None and el.count() and (el.first.get_attribute("type") or "") == "file":
            el.first.set_input_files(v)
        else:
            page.locator('input[type="file"]').nth(1 if "cover" in f["label"].lower() else 0).set_input_files(v)
        return
    if kind == "bool":
        yes_no = "Yes" if v else "No"
        box = page.locator(f'[id="{f["name"]}"]') if f.get("name") else None
        if box is not None and box.count():
            btn = box.first.get_by_role("button", name=yes_no, exact=True)
            if btn.count():
                btn.first.click()
                return
        lab = page.get_by_text(f["label"][:60], exact=False).first
        lab.locator("xpath=ancestor::*[.//button][1]").get_by_role("button", name=yes_no, exact=True).first.click()
        return
    ctrl = find_control(page, f)
    tag = ctrl.evaluate("e => e.tagName").lower()
    if kind in ("text", "textarea"):
        if (ctrl.get_attribute("role") or "") == "combobox" or ctrl.get_attribute("aria-autocomplete"):
            pick_in_combobox(page, ctrl, str(v))  # e.g. Greenhouse Location: type, then choose the suggestion
            return
        ctrl.fill(str(v))
        if str(v) and ctrl.input_value() != str(v):
            raise RuntimeError("value did not stick")
    elif kind == "checkbox":
        ctrl.check() if v else ctrl.uncheck()
    elif kind == "select":
        if tag == "select":
            ctrl.select_option(label=f["option"])
        else:
            pick_in_combobox(page, ctrl, f["option"])
    elif kind == "multiselect":
        pick_in_combobox(page, ctrl, f["option"])
    else:
        raise RuntimeError("unsupported field type")


def wait_for_success(page, seconds):
    end, warned = time.time() + seconds, False
    while time.time() < end:
        try:
            txt = page.inner_text("body", timeout=3000)
        except Exception:
            return False  # window closed
        if SUCCESS_RE.search(txt) or re.search(r"confirmation|submitted", page.url, re.I):
            return True
        if (CODE_RE.search(txt) or CHALLENGE_RE.search(txt)) and not warned:
            warned = True
            end = max(end, time.time() + 600)
            notify("jobwatch: NEEDS YOU NOW", "Security code / CAPTCHA step. Complete it in the browser window and click Submit.", True,
                   speak="Action needed in the browser")
        time.sleep(2)
    return False


def apply_in_browser(row, plan, p, auto_submit):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "NO_BROWSER", "pip install playwright  (then re-run)"
    SHOTS.mkdir(parents=True, exist_ok=True)
    shot = str(SHOTS / (hashlib.md5(row["key"].encode()).hexdigest()[:10] + ".png"))
    with sync_playwright() as pw:
        ctx = launch_browser(pw, p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(apply_url(row), wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            failed = []
            for f in plan["fills"]:
                try:
                    fill_one(page, f)
                except Exception as e:
                    failed.append(f"{f['label'][:45]} ({str(e).splitlines()[0][:50]})")
            page.screenshot(path=shot, full_page=True)
            print(f"   filled {len(plan['fills']) - len(failed)}/{len(plan['fills'])} fields; screenshot: {shot}")
            if failed:
                print("   could not fill: " + "; ".join(failed))
                notify("jobwatch: finish by hand", f"{row['company']}: {len(failed)} field(s) need you. Fix them and click Submit.", True)
                ok = wait_for_success(page, 900)
                return ("SUBMITTED", "finished by hand") if ok else ("NEEDS_HUMAN", "unfilled: " + "; ".join(failed))
            if auto_submit:
                btn = page.get_by_role("button", name=re.compile(r"^\s*submit", re.I))
                if not btn.count():
                    btn = page.locator('button[type="submit"]')
                print("   all fields filled, clicking Submit...")
                btn.last.click()
                ok = wait_for_success(page, 60)
                return ("SUBMITTED", "auto-submitted") if ok else ("NEEDS_HUMAN", "submit not confirmed; check the browser/screenshot")
            notify(f"jobwatch: READY - {row['company']}", f"{row['title']}: form filled. Review and click Submit.", True, speak="Application ready to submit")
            ok = wait_for_success(page, 900)
            return ("SUBMITTED", "submitted by you") if ok else ("FILLED", "filled, not submitted")
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def run_apply(db, rowid, p, a, auto_submit=False):
    row = get_row(db, rowid)
    if not row or row["ats"] not in APPLY_ATS:
        print(f"#{rowid}: auto-apply only supports {', '.join(APPLY_ATS)}. Apply manually: {row['url'] if row else '?'}")
        return
    if row["app_status"] == "SUBMITTED":
        print(f"#{rowid}: already submitted")
        return
    if not a:
        print("No application answers yet. Run: python3 jobwatch.py --answers")
        return
    try:
        plan = build_plan(row, a)
    except Exception as e:
        set_app(db, rowid, "ERROR", f"{type(e).__name__}: {e}")
        print(f"#{rowid}: could not read the application form: {e}")
        return
    print_plan(row, plan)
    if plan["missing"]:
        set_app(db, rowid, "NEEDS_HUMAN", "missing: " + "; ".join(q["label"][:50] for q in plan["missing"]))
        tracker(row, "NEEDS_HUMAN", "missing answers")
        notify(f"jobwatch: NEEDS YOUR ANSWER - {row['company']}", f"{len(plan['missing'])} required question(s). Run: jobwatch.py --queue",
               True, speak="Application needs your answers")
        return
    status, note = apply_in_browser(row, plan, p, auto_submit)
    set_app(db, rowid, status, note)
    tracker(row, status, note)
    print(f"   => {status}: {note}")


# ========================================================================================== cycle
def scan_company(db, comp, p, sound):
    lister, describer = ADAPTERS[comp["ats"]]
    jobs = lister(comp["token"])
    prefix = f"{comp['ats']}:{comp['token']}:"
    known = {r[0] for r in db.execute("SELECT key FROM jobs WHERE key LIKE ?", (prefix + "%",))}
    baseline, new, found = not known, 0, []
    for j in jobs:
        key = prefix + j["id"]
        if key in known:
            continue
        new += 1
        res = classify(j, p)
        if res["needs_desc"]:
            try:
                j["desc"] = describer(comp["token"], j) if describer else ""
                time.sleep(0.2)
            except Exception as e:
                if _is_ssl(e):
                    raise
                j["desc"] = ""
            res = classify(j, p)
        db.execute("INSERT OR IGNORE INTO jobs(key,company,title,location,url,posted,status,reasons,first_seen,ats,token,jid) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (key, comp["name"], j["title"], j["location"], j["url"], j["posted"], res["status"], "; ".join(res["reasons"]),
                    datetime.now().isoformat(timespec="seconds"), comp["ats"], comp["token"], j["id"]))
        if res["status"]:
            found.append((key, j, res))
    db.commit()
    return len(jobs), new, baseline, found


def run_cycle(p, a, sound=True, portals=False, auto_submit=False):
    db = db_connect()
    print(f"\n[{datetime.now():%H:%M:%S}] checking {len(p['companies'])} companies")
    base_list, alerts, errors = [], [], 0
    for comp in p["companies"]:
        print(f"  {comp['name']:<14}", end=" ", flush=True)
        try:
            total, new, baseline, found = scan_company(db, comp, p, sound)
            print(f"{total:>4} jobs, {new:>4} new, {len(found)} relevant" + ("  (first scan: baseline, no alerts)" if baseline else ""))
            (base_list if baseline else alerts).extend((comp, k, j, r) for k, j, r in found)
        except Exception as e:
            errors += 1
            print(f"ERROR {type(e).__name__}: {str(e)[:90]}")
    if base_list:
        base_list.sort(key=lambda x: x[3]["status"] != "STRONG")
        print(f"\nCurrently open and relevant ({len(base_list)}). You'll be alerted for anything NEW after this. "
              f"Use --matches for ids, --apply ID to apply to one of these:")
        for comp, k, j, r in base_list[:25]:
            print("  " + line(comp["name"], j, r))
        if len(base_list) > 25:
            print(f"  ... and {len(base_list) - 25} more (python3 jobwatch.py --matches)")
    for comp, key, j, res in alerts:
        loud = res["status"] == "STRONG"
        if not loud and not p.get("alert_review", True):
            continue
        print("\n" + "!" * 70 + f"\nNEW {res['status']} MATCH - APPLY NOW\n" + line(comp["name"], j, res))
        notify(f"NEW {res['status']}: {comp['name']}", f"{j['title']} - {j['location'][:40]}", loud, speak=f"New match at {comp['name']}", sound=sound)
        if loud and p.get("auto_apply") and comp["ats"] in APPLY_ATS:
            done = db.execute("SELECT COUNT(*) FROM jobs WHERE app_status IN ('SUBMITTED','FILLED') AND first_seen>=?",
                              (datetime.now().strftime("%Y-%m-%d"),)).fetchone()[0]
            if done >= p.get("max_apply_per_day", 10):
                print(f"   daily auto-apply limit ({done}) reached; apply manually")
                continue
            rid = db.execute("SELECT rowid FROM jobs WHERE key=?", (key,)).fetchone()[0]
            print(f"   starting application for #{rid} ...")
            run_apply(db, rid, p, a, auto_submit)
    if portals:
        portal_cycle(p, db, sound)
    needs = db.execute("SELECT COUNT(*) FROM jobs WHERE app_status='NEEDS_HUMAN'").fetchone()[0]
    print(f"  cycle done: {len(alerts)} new relevant, {errors} source error(s), {needs} application(s) waiting for you")
    db.close()
    return errors == len(p["companies"])


def wait_with_countdown(seconds, p):
    end = time.time() + seconds
    while True:
        left = end - time.time()
        if left <= 0:
            break
        try:
            db = db_connect()
            needs = db.execute("SELECT COUNT(*) FROM jobs WHERE app_status='NEEDS_HUMAN'").fetchone()[0]
            db.close()
        except Exception:
            needs = 0
        sys.stdout.write(f"\r  WAITING  next check at {datetime.fromtimestamp(end):%H:%M:%S} (in {int(left) // 60:02d}:{int(left) % 60:02d})"
                         f"  | waiting for you: {needs}  | Ctrl-C to stop   ")
        sys.stdout.flush()
        time.sleep(min(1, left))
    sys.stdout.write("\r" + " " * 100 + "\r")


def portal_cycle(p, db, sound):
    """UNTESTED optional: LinkedIn/Indeed via python-jobspy. Alert only. Check their terms before using."""
    try:
        from jobspy import scrape_jobs
    except ImportError:
        print("  portals: pip install python-jobspy to enable; skipping")
        return
    terms = {"backend": "backend engineer", "fullstack": "full stack engineer", "fde": "forward deployed engineer", "ml": "machine learning engineer",
             "data": "data engineer", "devops": "devops engineer", "frontend": "frontend engineer", "mobile": "mobile engineer",
             "security": "security engineer", "qa": "sdet"}
    for fam in p["families"]:
        try:
            df = scrape_jobs(site_name=["linkedin", "indeed"], search_term=terms.get(fam, "software engineer"),
                             location=(p.get("locations") or ["India"])[0], results_wanted=25, hours_old=3, country_indeed="India")
        except Exception as e:
            print(f"  portals {fam}: ERROR {str(e)[:80]}")
            continue
        for r in df.to_dict("records"):
            s = lambda k: r.get(k) if isinstance(r.get(k), str) else ""
            j = dict(id=s("job_url"), title=s("title"), location=s("location"), url=s("job_url"), posted=str(r.get("date_posted") or ""),
                     desc=s("description") or None)
            key = "portal::" + j["url"]
            if not j["url"] or db.execute("SELECT 1 FROM jobs WHERE key=?", (key,)).fetchone():
                continue
            res = classify(j, p)
            db.execute("INSERT OR IGNORE INTO jobs(key,company,title,location,url,posted,status,reasons,first_seen,ats) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (key, s("company"), j["title"], j["location"], j["url"], j["posted"], res["status"], "; ".join(res["reasons"]),
                        datetime.now().isoformat(timespec="seconds"), "portal"))
            if res["status"]:
                print("\n" + "!" * 70 + "\nNEW PORTAL MATCH - NOT APPLIED. APPLY MANUALLY NOW\n" + line(s("company"), j, res))
                notify(f"PORTAL {res['status']}: {s('company')}", j["title"], res["status"] == "STRONG", speak="New portal job. Apply now.", sound=sound)
        db.commit()


# ========================================================================================== setup
def setup():
    print("\nA few questions so I can find roles that really fit you.\n")
    company = ask("Current company")
    title = ask("Current role/title (e.g. Software Engineer, SDE-1, Backend Engineer)")
    yoe = float(ask("Years of experience (number, e.g. 2)", "2"))
    guess = [f for f, rx in FAMILIES.items() if re.search(rx, title, re.I)] or ["backend"]
    print("Role families:", ", ".join(FAMILIES))
    fam = [x.strip() for x in ask("Which do you want? (comma separated)", ",".join(guess)).split(",") if x.strip() in FAMILIES]
    locs = [x.strip() for x in ask("Locations (comma separated; 'India' matches any Indian city)", "India").split(",")]
    remote = yes("Include remote roles?", "n")
    excl = [x.strip() for x in ask("Extra words that exclude a title (optional; staff/senior/manager are already excluded)", "").split(",") if x.strip()]
    comps = list(DEFAULT_COMPANIES)
    print("\nWatching by default:", ", ".join(c["name"] for c in comps))
    for item in [x.strip() for x in ask("Add companies (names or careers URLs, comma separated; 'amazon' works; blank to skip)", "").split(",") if x.strip()]:
        comps += add_company(item)
    p = dict(current_company=company, current_title=title, yoe=yoe, families=fam or ["backend"], locations=locs, allow_remote=remote,
             exclude_words=excl, alert_review=True, interval=15, companies=comps, auto_apply=False, auto_submit=False, max_apply_per_day=10)
    print("\nAuto-apply (Greenhouse + Ashby only). Default is SAFE: it fills the form in your browser and waits for you to click Submit.")
    if yes("Enable auto-apply for STRONG matches?", "n"):
        p["auto_apply"] = True
        p["auto_submit"] = yes("Also click Submit automatically when EVERY required field is known? (say n until you trust it)", "n")
        setup_answers(p)
    save(p)
    print(f"\nSaved to {PROFILE_PATH}\n")
    return p


def setup_answers(p=None):
    a = load_answers() or {"rules": []}
    print("\nApplication answers (used to fill forms; edit later in " + str(ANSWERS_PATH) + " or re-run --answers)\n")
    spec = [("first_name", "First name", ""), ("last_name", "Last name", ""), ("email", "Email", ""), ("phone", "Phone (with country code)", "+91"),
            ("linkedin", "LinkedIn URL", ""), ("github", "GitHub URL (optional)", ""), ("website", "Portfolio/website (optional)", ""),
            ("resume_path", "Full path to your resume PDF", ""), ("city", "Current city", "Bengaluru"), ("country", "Country", "India"),
            ("current_company", "Current company", (p or {}).get("current_company", "")), ("current_title", "Current title", (p or {}).get("current_title", "")),
            ("yoe", "Years of experience", str((p or {}).get("yoe", "2"))), ("notice_days", "Notice period in days", "30"),
            ("current_ctc", "Current CTC (as you want it written)", ""), ("expected_ctc", "Expected CTC", ""), ("how_heard", "How did you hear about us", "LinkedIn"),
            ("university", "University/college name", ""), ("graduation_year", "Graduation year", ""), ("degree", "Degree (e.g. B.Tech Computer Science)", "")]
    for k, q, d in spec:
        while True:
            v = ask(q, str(a.get(k, d)))
            if k == "resume_path" and v and not os.path.exists(v):
                print("   file not found, try again (drag the file into this window to paste its path)")
                continue
            a[k] = v
            break
    for k, q, d in [("authorized_to_work", "Legally authorized to work in the country of the jobs you apply to?", "y"),
                    ("needs_sponsorship", "Need visa sponsorship?", "n"), ("willing_to_relocate", "Willing to relocate?", "n"),
                    ("willing_onsite", "Willing to work from office/hybrid?", "y"), ("worked_here_before", "(For 'worked here before?' questions) answer yes?", "n"),
                    ("adult", "Over 18?", "y"),
                    ("consent", "Auto-tick privacy/consent/'info is accurate' checkboxes? (only yes if you accept them)", "n")]:
        a[k] = yes(q, "y" if a.get(k, d == "y") else "n")
    a.setdefault("rules", [])
    save_answers(a)
    print("Saved. EEO/demographic questions are never answered by this tool except by choosing 'decline to self-identify'.")
    return a


def add_company(text):
    try:
        found = detect(text)
    except Exception as e:
        print(f"  could not check '{text}': {e}")
        return []
    if not found:
        print(f"  could not auto-detect '{text}'. Paste its careers page URL (or a Greenhouse/Lever/Ashby board URL) instead.")
    for f in found:
        print(f"  detected: {f['name']} on {f['ats']}")
    return found


def save(p):
    HOME.mkdir(parents=True, exist_ok=True)
    PROFILE_PATH.write_text(json.dumps(p, indent=2))


def load():
    return json.loads(PROFILE_PATH.read_text()) if PROFILE_PATH.exists() else None


# ======================================================================================= commands
SEED = ["Stripe", "Cloudflare", "Datadog", "MongoDB", "Elastic", "Confluent", "Postman", "Razorpay", "Groww", "Meesho", "PhonePe", "Juspay",
        "Zeta", "Samsara", "Airtable", "Figma", "Vercel", "Anthropic", "Scale AI", "Glean", "Retool", "Ramp", "Brex", "Plaid", "Coinbase", "GitLab",
        "Twilio", "Okta", "Zscaler", "Nutanix", "Sprinklr", "Chargebee", "Clevertap", "Dream11", "Rapido", "Zepto", "Cred", "Netskope",
        "Cohesity", "Commvault", "Harness"]


def discover(p):
    print(f"Probing {len(SEED)} companies (finds only those on Greenhouse/Lever/Ashby/Rippling/SmartRecruiters)...")
    have, good = {c["token"].lower() for c in p["companies"]}, []
    for name in SEED:
        try:
            fs = detect(name)
        except Exception as e:
            print(f"  stopped: {e}")
            return
        for f in fs:
            if f["token"].lower() in have:
                continue
            try:
                jobs = ADAPTERS[f["ats"]][0](f["token"])
            except Exception:
                continue
            hits = [j for j in jobs if classify(dict(j, desc=j["desc"] if j["desc"] is not None else ""), p)["status"]]
            print(f"  {name:<12} {f['ats']:<10} {len(jobs):>4} jobs, {len(hits)} look relevant")
            if hits:
                good.append(f)
        time.sleep(0.3)
    if good and yes("\nAdd the companies with relevant roles to your watchlist?", "n"):
        p["companies"] += good
        save(p)
        print("Added.")


def show_matches():
    db = db_connect()
    rows = db.execute("SELECT rowid,status,company,title,location,url,first_seen,app_status FROM jobs WHERE status IS NOT NULL "
                      "ORDER BY status='STRONG' DESC, first_seen DESC LIMIT 80").fetchall()
    for i, s, c, t, l, u, f, ap in rows:
        print(f"#{i:<4}[{s}] {c} | {t} | {l[:40]} | seen {f[:16]}" + (f" | APPLICATION: {ap}" if ap else "") + f"\n         {u}")
    print(f"\n{len(rows)} shown. Apply to one with: python3 jobwatch.py --apply ID")


def show_plan(rowid):
    db = db_connect()
    row, a = get_row(db, rowid), load_answers()
    if not row:
        return print("no such job id")
    if row["ats"] not in APPLY_ATS:
        return print(f"auto-apply supports {', '.join(APPLY_ATS)} only. Apply manually: {row['url']}")
    print_plan(row, build_plan(row, a or {}))


def queue_cmd(p):
    db, a = db_connect(), load_answers()
    if not a:
        return print("Run --answers first.")
    rows = db.execute("SELECT rowid FROM jobs WHERE app_status='NEEDS_HUMAN'").fetchall()
    if not rows:
        return print("Nothing waiting for you.")
    for (rid,) in rows:
        row = get_row(db, rid)
        try:
            plan = build_plan(row, a)
        except Exception as e:
            print(f"#{rid} {row['company']}: cannot read form ({e})")
            continue
        print_plan(row, plan)
        for q in plan["missing"]:
            opts = f"\n    options: {' | '.join(q['options'])}" if q["options"] else ""
            ans = input(f"\n  QUESTION: {q['label']} [{q['kind']}]{opts}\n  your answer (type SKIP if this question is conditional and should stay blank; Enter = leave this job for later): ").strip()
            if not ans:
                break
            a["rules"].append({"match": re.escape(re.sub(r"[*:]", "", q["label"].lower()).strip()),
                               "answer": "__skip__" if ans.upper() == "SKIP" else
                               (ans.lower().startswith("y") if q["kind"] in ("bool", "checkbox") else ans)})
            save_answers(a)
            print("    saved: the same question will be answered automatically next time")
        plan = build_plan(row, a)
        if not plan["missing"] and yes(f"\nAll answered. Open #{rid} in your browser and fill it now?", "y"):
            run_apply(db, rid, p, a, False)


def portal_links(p):
    role = {"backend": "backend engineer", "fullstack": "full stack engineer", "fde": "forward deployed engineer"}
    print("Open these in your browser (sites we cannot read or apply on; newest first):")
    for fam in p["families"]:
        term, loc = role.get(fam, fam + " engineer"), (p.get("locations") or ["India"])[0]
        q = urllib.parse.quote(term)
        print(f"  LinkedIn {fam:<9} https://www.linkedin.com/jobs/search/?keywords={q}&location={urllib.parse.quote(loc)}&f_TPR=r3600&sortBy=DD")
        print(f"  Naukri   {fam:<9} https://www.naukri.com/{term.replace(' ', '-')}-jobs-in-{loc.lower().replace(' ', '-')}?jobAge=1")
        print(f"  Indeed   {fam:<9} https://in.indeed.com/jobs?q={q}&l={urllib.parse.quote(loc)}&fromage=1&sort=date")
    print("  Also: https://wellfound.com/jobs  https://www.cutshort.io/jobs  https://www.instahyre.com/search-jobs/")


def main():
    global INSECURE
    ap = argparse.ArgumentParser(description="Personal job watcher + assisted apply.")
    for f in ("setup", "answers", "once", "discover", "matches", "queue", "links", "portals", "test-alert", "no-sound", "auto-submit", "insecure"):
        ap.add_argument("--" + f, action="store_true")
    ap.add_argument("--add")
    ap.add_argument("--plan", type=int)
    ap.add_argument("--apply", type=int)
    ap.add_argument("--interval", type=float, help="minutes between checks (default 15)")
    a = ap.parse_args()
    INSECURE = a.insecure
    if getattr(a, "test_alert"):
        print("Firing a test alert: you should hear beeps (and see a popup)...")
        notify("jobwatch TEST: Databricks", "Software Engineer - Bengaluru (not a real job)", True, "New match at Databricks")
        time.sleep(1.5)
        return print("Done. If you heard nothing, check your volume/mute; the popup text above is the same message.")
    p = None if a.setup else load()
    if p is None:
        p = setup()
    if a.answers:
        return setup_answers(p)
    if a.matches:
        return show_matches()
    if a.plan:
        return show_plan(a.plan)
    if a.links:
        return portal_links(p)
    if not preflight():
        sys.exit("Stopping: no network path to the job feeds (see messages above).")
    if a.add:
        have = {(c["ats"], c["token"].lower()) for c in p["companies"]}
        p["companies"] += [f for f in add_company(a.add) if (f["ats"], f["token"].lower()) not in have]
        return save(p)
    if a.discover:
        return discover(p)
    if a.queue:
        return queue_cmd(p)
    if a.apply:
        db = db_connect()
        return run_apply(db, a.apply, p, load_answers(), a.auto_submit or p.get("auto_submit", False))
    interval = a.interval or p.get("interval", 15)
    if sys.platform == "darwin" and not a.once:
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    ans = load_answers()
    mode = ("AUTO-APPLY (" + ("auto-submit" if (a.auto_submit or p.get("auto_submit")) else "you click Submit") + ")") if p.get("auto_apply") else "alerts only"
    print(f"Profile: {p['current_title']} @ {p['current_company']}, {p['yoe']:g} yrs, targets {','.join(p['families'])}, "
          f"locations {','.join(p['locations'])}\nMode: {mode}. Checking every {interval:g} min. Ctrl-C to stop.")
    while True:
        try:
            all_failed = run_cycle(p, ans, sound=not a.no_sound, portals=a.portals, auto_submit=a.auto_submit or p.get("auto_submit", False))
            if all_failed:
                print("  every source failed this cycle: check VPN/internet/certificates (see messages above)")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"cycle failed: {type(e).__name__}: {e}")
        if a.once:
            break
        wait_with_countdown(max(30, interval * 60 + random.uniform(-30, 30)), p)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nstopped")
