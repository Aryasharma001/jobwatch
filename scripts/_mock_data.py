"""Deterministic dummy data for the UI preview (docs/UI_DESIGN.md section 10). Pure: builds plain objects, touches no store.

Everything is fictional: company names come from word lists, people are invented, every URL is on example.com. Awkward and
hostile rows are on purpose (long and unicode titles, a missing location, no description, markup in every text field, scores 0
and 100, jobs older than 30 days) so views are checked against them. Seed with `random.Random(7)` for reproducible pages.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Tuple

from jobwatch.models import Company, Fit, Job

FIRST = ["Acme", "Northwind", "Bluefern", "Quillon", "Tamarack", "Halcyon", "Verdant", "Copperleaf", "Lumen", "Orchard", "Saffron",
         "Meridian", "Larkspur", "Foxglove", "Granite", "Juniper", "Kestrel", "Marlow", "Nimbus", "Ostrich", "Pinecone", "Redwood",
         "Sable", "Thistle", "Umber", "Vesper", "Willow", "Yarrow", "Zephyr", "Alder", "Brindle", "Cobalt", "Dunmore", "Elmstead"]
SECOND = ["Corp", "Labs", "Systems", "Works", "Analytics", "Cloud", "Robotics", "Health", "Payments", "Logistics", "Studio", "Networks",
          "Software", "Dynamics", "Freight", "Learning", "Mobility", "Security", "Commerce", "Media"]
CITIES = ["Bengaluru, India", "Hyderabad, India", "Pune, India", "Mumbai, India", "Chennai, India", "Gurugram, India", "Noida, India",
          "Remote", "Remote - India", "Berlin, Germany", "Remote (EU)"]
SOURCES = [("greenhouse", 35), ("lever", 20), ("ashby", 15), ("workable", 5), ("remoteok", 8), ("hn_hiring", 5), ("rippling", 4),
           ("smartrecruiters", 4), ("workday", 4)]
APPLYABLE = {"greenhouse", "lever", "ashby", "workable"}
DOMAINS = ["ecommerce", "fintech", "health", "edtech", "travel", "logistics", "media", "gaming", "devtools", "security", "enterprise",
           "ai_data", "telecom", "mobility"]
REASONS = {"auto": "Standard form; every field can be filled.", "assist": "Form has a section jobwatch does not recognise.",
           "alert": "This site cannot be filled by jobwatch; apply on the posting."}
# family -> (titles, level words); tier plans pick families that fit
TITLES = {"backend": ["Backend Engineer", "Software Engineer, Platform", "Backend Developer (Python)", "Software Development Engineer II",
                      "Software Engineer, Payments", "API Engineer"],
          "fullstack": ["Full Stack Engineer", "Software Engineer, Product", "Fullstack Developer (TypeScript)"],
          "devops": ["Platform Engineer", "Site Reliability Engineer", "DevOps Engineer"],
          "data": ["Data Engineer", "Analytics Engineer", "Data Platform Engineer"],
          "ml": ["Machine Learning Engineer", "Applied Scientist, Search", "MLOps Engineer"],
          "frontend": ["Frontend Engineer", "UI Engineer", "Web Developer"],
          "mobile": ["Android Engineer", "iOS Engineer", "Mobile Developer"],
          "qa": ["SDET", "Quality Engineer"], "security": ["Security Engineer", "Application Security Engineer"],
          "embedded": ["Embedded Software Engineer", "Firmware Engineer"]}
LEVELS = [("", "mid", 60), ("Junior ", "entry", 12), ("Senior ", "senior", 20), ("Staff ", "staff", 8)]
HOSTILE = ["<script>alert(1)</script>", "\"'><img src=x onerror=alert(1)>", "Fish &amp; Chips <b>Engineer</b>"]
LONG_TITLE = ("Senior Staff Principal Backend Platform Reliability Engineer, Distributed Data Infrastructure and Developer "
              "Productivity (Payments Core, Ledger and Settlement Services)")[:120]
LONG_COMPANY = "The International Consortium for Advanced Distributed Computing and Open Research Infrastructure Holdings Limited"
DESC = ["You will design and run services that other teams depend on. We use Python, Go and PostgreSQL, deploy to Kubernetes, and "
        "care about clear code, tests and calm on-call weeks. {yrs}+ years of experience building backend systems is a plus.",
        "Join a small team shipping customer-facing features end to end: TypeScript, React, REST and GraphQL APIs, and a pragmatic "
        "approach to testing. Experience with cloud infrastructure helps. {yrs} years or more preferred.",
        "Own pipelines that move events from many products into a warehouse that analysts trust. SQL, Python, Airflow and dbt. "
        "Strong fundamentals matter more than any single tool. About {yrs} years of relevant work."]


@dataclass
class Row:
    job: Job
    fit: Fit
    age_days: int = 0
    state: str = "new"
    verdict: Tuple[str, str] = ("", "")
    history: List[Tuple[str, str, float]] = field(default_factory=list)   # (status, note, minutes before now) oldest first
    note: str = ""


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "company"


def company_names(rng: random.Random, n: int) -> List[str]:
    combos = [f"{a} {b}" for a in FIRST for b in SECOND]
    rng.shuffle(combos)
    return combos[:n]


def registry(rng: random.Random, n: int = 312) -> List[Company]:
    """Fictional 'market' boards (only their count is ever shown)."""
    names = [f"{a} {b}" for a in FIRST for b in SECOND]
    rng.shuffle(names)
    return [Company(nm, "greenhouse", slug(nm) + f"-{i}", True, "market") for i, nm in enumerate(names[:n])]


def watchlist(rng: random.Random, n: int = 14) -> List[Company]:
    out = [Company(nm, rng.choice(["greenhouse", "lever", "ashby"]), slug(nm), i % 7 != 3, "watch")
           for i, nm in enumerate(company_names(rng, n))]
    out.append(Company("<script>alert(1)</script> Labs", "greenhouse", "hostile-labs", True, "watch"))
    return out


def _pick(rng: random.Random, weighted: list):
    """Weighted choice among tuples whose last item is the weight; returns the item without it (a scalar for 2-tuples)."""
    w = rng.choices(weighted, weights=[x[-1] for x in weighted])[0]
    return w[0] if len(w) == 2 else w[:-1]


def _desc(rng: random.Random, strong: bool) -> str:
    return rng.choice(DESC).format(yrs=rng.choice([1, 2, 3]) if strong else rng.choice([5, 6, 8]))


def build_rows(rng: random.Random, now: datetime, n: int = 220) -> List[Row]:
    """About n jobs across all tiers, sources, domains and verdicts, plus the awkward and hostile rows."""
    names = company_names(rng, 60)
    plan = ["strong"] * 46 + ["stretch"] * 58 + ["other"] * (n - 104)
    fam_for = {"strong": ["backend", "backend", "fullstack"], "stretch": ["devops", "data", "backend", "fullstack", "ml"],
               "other": ["frontend", "mobile", "qa", "security", "embedded", "ml", "data"]}
    rows: List[Row] = []
    for i, tier in enumerate(plan):
        fam = rng.choice(fam_for[tier])
        prefix, level = _pick(rng, LEVELS if tier != "strong" else [x for x in LEVELS if x[1] in ("mid", "entry")])
        if tier == "other" and rng.random() < 0.5:
            prefix, level = "Staff ", "staff"
        company = rng.choice(names)
        source = _pick(rng, SOURCES)
        lo, hi = {"strong": (78, 99), "stretch": (45, 77), "other": (1, 44)}[tier]
        job = Job(source=source, company=company, token=slug(company), id=str(1000 + i), title=prefix + rng.choice(TITLES[fam]),
                  location=rng.choice(CITIES), url=f"https://example.com/{slug(company)}/jobs/{1000 + i}",
                  apply_url=f"https://example.com/{slug(company)}/jobs/{1000 + i}/apply", remote=False,
                  posted=(now - timedelta(days=rng.choice([0, 0, 1, 2, 3, 5, 8, 13, 21, 34, 45]))).strftime("%Y-%m-%d"),
                  description=_desc(rng, tier == "strong"), salary=rng.choice(["", "", "", "INR 18-28 LPA", "EUR 60-80k"]))
        fit = Fit(tier, rng.randint(lo, hi), level, [fam], None, rng.sample(
            {"strong": ["backend role", "location matches", "level matches your experience", "skills overlap"],
             "stretch": ["level one step above", "adjacent role family", "location matches"],
             "other": ["too senior for your experience", "not one of your role families", "outside your locations"]}[tier], 2),
            False, rng.sample(DOMAINS, rng.choice([0, 1, 1, 2])))
        state = _pick(rng, [("new", 62), ("seen", 18), ("saved", 8), ("applied_manually", 4), ("dismissed", 8)])
        age = 0 if (tier == "strong" and i < 14) else min(62, int(rng.expovariate(1 / 9)))
        verdict = ("", "")
        if tier != "other":
            v = ("auto" if rng.random() < .6 else "assist") if source in APPLYABLE else "alert"
            verdict = (v, REASONS[v])
        rows.append(Row(job, fit, age, "new" if (tier == "strong" and i < 14) else state, verdict))
    rows.extend(_awkward(rng, now))
    _extremes(rows)
    return rows


def _awkward(rng: random.Random, now: datetime) -> List[Row]:
    def mk(i, title, company, tier, score, **kw) -> Row:
        job = Job(source=kw.pop("source", "greenhouse"), company=company, token=slug(company)[:40] or "x", id=str(9000 + i),
                  title=title, location=kw.pop("location", "Bengaluru, India"),
                  url=kw.pop("url", f"https://example.com/odd/{9000 + i}"), apply_url=f"https://example.com/odd/{9000 + i}/apply",
                  posted=(now - timedelta(days=kw.pop("posted_days", 1))).strftime("%Y-%m-%d"),
                  description=kw.pop("description", "A role with an awkward listing.\nSecond line & more."))
        v = kw.pop("verdict", "assist" if tier != "other" else "")
        return Row(job, Fit(tier, score, "mid", ["backend"], None, kw.pop("reasons", ["backend role"]), False, []),
                   kw.pop("age", 2), kw.pop("state", "new"), (v, REASONS.get(v, "")) if v else ("", ""))
    return [
        mk(1, LONG_TITLE, "Acme Corp", "strong", 91),
        mk(2, "Ingénieur Logiciel Sénior – Données (H/F)", "Zürich Café Systèmes", "strong", 84, location="Zürich, Schweiz"),
        mk(3, "ソフトウェアエンジニア (バックエンド)", "東京ロボティクス株式会社", "stretch", 66, location="東京, 日本"),
        mk(4, "Backend Engineer", LONG_COMPANY, "strong", 88),
        mk(5, "Platform Engineer", "Northwind Labs", "stretch", 58, location=""),
        mk(6, "Software Engineer", "Bluefern Works", "strong", 80, description=None),
        mk(7, HOSTILE[0], "Acme Corp", "strong", 86, reasons=[HOSTILE[1]], description=HOSTILE[2],
           url="https://example.com/odd?a=1&b=\"2\"&c=<x>"),
        mk(8, HOSTILE[1], HOSTILE[0] + " Corp", "stretch", 62, location='"quoted" & <i>place</i>'),
        mk(9, HOSTILE[2], "Fish & Chips Ltd", "other", 30, description=HOSTILE[0]),
        mk(10, "Backend Engineer, 2019 archive", "Northwind Labs", "other", 12, age=75, posted_days=80, state="seen"),
        mk(11, "Site Reliability Engineer", "Halcyon Cloud", "stretch", 55, age=48, posted_days=52, state="dismissed"),
        mk(12, "Senior Engineer, Payments Core", "Verdant Payments", "strong", 79, age=41, posted_days=44, source="rippling",
           verdict="alert"),
    ]


def _extremes(rows: List[Row]) -> None:
    """Exactly one score 100 and one score 0."""
    strong = [r for r in rows if r.fit.tier == "strong" and r.job.id.isdigit() and int(r.job.id) < 9000]
    other = [r for r in rows if r.fit.tier == "other" and int(r.job.id) < 9000]
    strong[3].fit.score, other[5].fit.score = 100, 0


def applications_plan(rows: List[Row], rng: random.Random, now: datetime = None) -> Dict[str, int]:
    """Attach application histories to strong/stretch rows on applyable sites: every status and every needs-you category
    (captcha, emailed code, essay, unanswered question, other). Returns how many rows got each status."""
    pool = [r for r in rows if r.fit.tier in ("strong", "stretch") and r.job.source in APPLYABLE and r.state != "dismissed"
            and int(r.job.id) < 9000]
    rng.shuffle(pool)
    items = ([("SUBMITTED", "submitted by jobwatch; confirmation page seen")] * 6
             + [("FILLED", "form filled; waiting for your click on Submit")] * 4
             + [("UNCONFIRMED", "clicked Submit; no confirmation page was seen")] * 2
             + [("ERROR", "browser error: the page did not load (TimeoutError)")] * 2
             + [("NO_BROWSER", "no browser available for automatic filling")]
             + [("SKIPPED", "skipped: company cooldown")] * 2 + [("QUEUED", "waiting to start")] * 2
             + [("NEEDS_HUMAN", n) for n in ("stopped: a CAPTCHA appeared (only you can solve it)",
                                              "waiting for the emailed security code",
                                              "free-text question: Why do you want to work here? (essay)",
                                              "missing: Expected salary, Earliest start date",
                                              "missing: Years of experience with Kafka [confirm resume suggestion: rule:kafka]",
                                              "The form changed shape while filling; open it in your browser.")])
    before = {"SUBMITTED": ("QUEUED", "FILLED"), "FILLED": ("QUEUED",), "UNCONFIRMED": ("QUEUED", "FILLED"), "QUEUED": ()}
    counts: Dict[str, int] = {}
    stamp = now or datetime.now()
    since_midnight = stamp.hour * 60.0 + stamp.minute + stamp.second / 60.0
    for row, (status, note) in zip(pool, items):
        days = rng.choice([0, 0, 1, 2, 4, 7, 12])
        end = 1.0 + rng.random() * 90 + days * 24 * 60.0      # minutes before now
        if not days:
            end = min(end, max(0.5, since_midnight - 0.5))
        hist, at = [(status, note, end)], end
        for earlier in reversed(before.get(status, ("QUEUED",))):
            at += 5 + rng.random() * 40
            hist.insert(0, (earlier, "waiting to start" if earlier == "QUEUED" else "form filled", at))
        row.history = hist
        counts[status] = counts.get(status, 0) + 1
    for r in pool:      # markup in one stored application note
        if r.history and r.history[-1][0] == "SUBMITTED":
            r.history[-1] = ("SUBMITTED", HOSTILE[1], r.history[-1][2])
            break
    return counts
