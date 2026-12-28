"""How many live postings could jobwatch fill on its own? A read-only coverage audit for developers.

For a seeded random sample of software postings on Greenhouse, Ashby and Lever boards from the bundled registry, it reads each
application form exactly as jobwatch does (`apply.forms.read_form`) and plans it (`apply.resolver.build_plan`) with a complete
fake profile and a synthetic resume, then counts the postings with nothing left for a person and tallies why the others stop.

What it does on the network: the same public GET reads jobwatch performs for a board and a form, plus Ashby's read-only GraphQL
query, at jobwatch's own per-host spacing (`net`). It never opens a browser, never fills a field, never clicks anything and never
submits. Nothing personal is used: the profile is Test User with example.com addresses, written into the home folder you give
(default: a new temporary folder, never ~/.jobwatch).

    PYTHONPATH=src python scripts/coverage_audit.py --seed 11 --per-ats 40 --probe 300 --out audit.json
    PYTHONPATH=src python scripts/coverage_audit.py --from-forms audit.forms.json      # re-plan saved forms, no network

`--save-forms` keeps the forms that were read so a later run can re-measure the same postings offline after a resolver change
(Greenhouse and Ashby field kinds are mapped again from the vendor's own field type, so a change to those maps counts too).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import random
import re
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

SDE_RE = re.compile(r"software|backend|back-end|full.?stack|frontend|front-end|platform|infrastructure|\bsre\b|devops|data engineer|"
                    r"ml engineer|developer", re.I)
INDIA_RE = re.compile(r"india|bengaluru|bangalore|hyderabad|pune|mumbai|gurgaon|gurugram|noida|chennai|delhi|kolkata|ahmedabad|kochi",
                      re.I)
VENDORS = ("greenhouse", "ashby", "lever")
RESUME_LINES = (
    "Test User", "Software Engineer", "Bengaluru, India | test@example.com | +1 555 0100",
    "linkedin.com/in/test-user | https://github.com/testuser", "",
    "SUMMARY", "Software engineer with 4 years of experience building backend services and web applications.", "",
    "EXPERIENCE", "Software Engineer, Acme Corp          Jan 2024 - Present",
    "- Built Python and Java services on AWS with Docker and Kubernetes.",
    "- Wrote SQL against PostgreSQL; built React dashboards for internal tools.", "",
    "Associate Software Engineer | Globex | Jan 2023 - Dec 2023", "- Java and SQL services; CI with Git and Jenkins.", "",
    "EDUCATION", "Bachelor of Technology in Computer Science", "Example University, 2018 - 2022", "",
    "SKILLS", "Languages: Python, Java, SQL, JavaScript", "Cloud & Tools: AWS, Docker, Kubernetes, Git, Jenkins",
    "Frontend: React", "Databases: PostgreSQL, MySQL")


def _pdf(lines) -> bytes:
    """A one-page text PDF (Helvetica, uncompressed text drawn with Tj) that apply/resume_infer.py reads."""
    def lit(s: str) -> bytes:
        return b"(" + s.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"
    content = b"BT /F1 10 Tf 13 TL 60 770 Td " + b" ".join(lit(ln) + b" Tj T*" for ln in lines) + b" ET"
    stream = zlib.compress(content)
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream"]
    out = bytearray(b"%PDF-1.4\n")
    for n, body in enumerate(objs, 1):
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    return bytes(out + b"trailer\n<< /Root 1 0 R >>\n%%EOF\n")


def fake_answers(home: str):
    from jobwatch.apply import answers as A
    resume = os.path.join(home, "resume.pdf")
    with open(resume, "wb") as fh:
        fh.write(_pdf(RESUME_LINES))
    a = A.default_answers()
    a.update(first_name="Test", last_name="User", email="test@example.com", phone="+15550100", linkedin="https://example.com/in/test-user",
             github="https://example.com/testuser", website="https://example.com", resume_path=resume, city="Bengaluru",
             country="India", region="Karnataka", postal_code="560001", yoe=4, notice_days="30", expected_ctc="2400000",
             current_ctc="1800000", current_fixed_ctc="1500000", skill_years="Python: 3; Java: 4; SQL: 4; AWS: 3; Docker: 3; Kubernetes: 3; React: 3; Git: 4",
             current_company="Acme Corp", current_title="Software Engineer", how_heard="Company website",
             university="Example University", graduation_year="2022", graduation_month="June", degree="B.Tech Computer Science",
             field_of_study="Computer Science", languages="English", work_status="India: citizen", available_from="Immediately",
             work_authorised_in="India", authorized_to_work=True, needs_sponsorship=False, willing_to_relocate=False,
             willing_onsite=True, worked_here_before=False, adult=True, consent=True, preferred_work_mode=["remote", "hybrid"])
    return a


def pick_job(board, loc_re):
    from jobwatch import sources
    from jobwatch.models import Company
    try:
        jobs = sources.fetch_company(Company(board["name"], board["ats"], board["token"]))
    except Exception:
        return None
    pool = [j for j in jobs if SDE_RE.search(j.title or "") and (loc_re is None or loc_re.search(j.location or ""))]
    return random.Random(board["token"]).choice(pool) if pool else None


def job_dict(j):
    return {"source": j.source, "token": j.token, "job_id": j.id, "url": j.url, "apply_url": j.apply_url, "title": j.title,
            "company": j.company, "location": j.location, "salary": j.salary}


def read_one(job):
    from jobwatch.apply import forms
    try:
        form = forms.read_form(job)
        return {"job": job, "meta": dict(form.meta), "questions": [q.asdict() for q in form]}
    except Exception as e:
        return {"job": job, "error": f"{type(e).__name__}: {str(e)[:120]}"}


def plan_one(entry, answers):
    from jobwatch.apply import forms, resolver, runner
    job = entry["job"]
    r = {"ats": job["source"], "token": job["token"], "id": job["job_id"], "location": job.get("location", "")}
    if "error" in entry:
        r["error"] = entry["error"]
        return r
    kinds = {"greenhouse": forms._GH_KINDS, "ashby": forms._ASHBY_KINDS}.get(job["source"])
    qs = forms.Form([forms.Question(**dict(q, kind=kinds.get(q["ftype"], "other") if kinds else q["kind"])) for q in entry["questions"]],
                    entry.get("meta"))
    plan = resolver.build_plan(job, answers, qs)
    verdict, _why = runner.preflight(job, plan)
    r.update(verdict=verdict, questions=len(qs), ftypes=sorted({q.ftype for q in qs}),
             fills=[{"label": f.label[:160], "value": f.option or f.value, "how": f.how} for f in plan.fills if f.kind != "file"],
             missing=[{"label": q.label[:160], "kind": q.kind, "ftype": q.ftype, "options": q.options[:40],
                       "why": plan.why.get(q.label, "")} for q in plan.missing])
    return r


def category(why: str) -> str:
    return re.sub(r"\s*[(\[].*", "", why or "").strip() or "unknown"


def summary(results) -> str:
    out = []
    head = f"{'vendor':<11}{'sampled':>8}{'errors':>8}{'planned':>9}{'auto':>6}{'share':>7}"
    out += [head, "-" * len(head)]
    cats = collections.defaultdict(collections.Counter)
    total_ok = total_clean = 0
    for ats in VENDORS:
        rs = [r for r in results if r["ats"] == ats]
        ok = [r for r in rs if "error" not in r]
        clean = [r for r in ok if not r["missing"] and r["verdict"] == "auto"]
        total_ok, total_clean = total_ok + len(ok), total_clean + len(clean)
        out.append(f"{ats:<11}{len(rs):>8}{len(rs) - len(ok):>8}{len(ok):>9}{len(clean):>6}{100 * len(clean) / max(1, len(ok)):>6.0f}%")
        for r in ok:
            for m in r["missing"]:
                cats[category(m["why"])][ats] += 1
    out.append(f"{'all':<11}{'':>8}{'':>8}{total_ok:>9}{total_clean:>6}{100 * total_clean / max(1, total_ok):>6.0f}%")
    out += ["", "Blocking questions by category (a posting can have several):",
            f"{'category':<52}" + "".join(f"{a:>11}" for a in VENDORS) + f"{'all':>6}"]
    for c, n in sorted(cats.items(), key=lambda kv: -sum(kv[1].values())):
        out.append(f"{c[:51]:<52}" + "".join(f"{n[a]:>11}" for a in VENDORS) + f"{sum(n.values()):>6}")
    ashby = collections.Counter(t for r in results if r["ats"] == "ashby" and "error" not in r for t in r["ftypes"])
    if ashby:
        out += ["", "Ashby field types seen (postings using each): " + ", ".join(f"{k} {v}" for k, v in sorted(ashby.items()))]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--per-ats", type=int, default=40, help="postings to sample per vendor")
    ap.add_argument("--probe", type=int, default=300, help="boards to read per vendor while looking for postings")
    ap.add_argument("--out", default="", help="write the per-posting results here (JSON)")
    ap.add_argument("--home", default="", help="jobwatch home for the fake profile (default: a new temporary folder)")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--india-only", dest="india", action="store_true", default=True, help="postings located in India (default)")
    where.add_argument("--all", dest="india", action="store_false", help="postings anywhere")
    ap.add_argument("--save-forms", default="", help="keep the forms read in this JSON file")
    ap.add_argument("--from-forms", default="", help="plan the forms saved by --save-forms instead of reading the network")
    args = ap.parse_args(argv)

    home = args.home or tempfile.mkdtemp(prefix="jobwatch-audit-")
    os.makedirs(home, exist_ok=True)
    os.environ["JOBWATCH_HOME"] = home
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
    answers = fake_answers(home)
    t0 = time.time()
    if args.from_forms:
        with open(args.from_forms, encoding="utf-8") as fh:
            entries = json.load(fh)
    else:
        from jobwatch.sources import REGISTRY_PATH
        with open(REGISTRY_PATH, encoding="utf-8") as fh:
            boards = json.load(fh)["companies"]
        rng = random.Random(args.seed)
        chosen = []
        for ats in VENDORS:
            pool = [b for b in boards if b.get("ats") == ats]
            rng.shuffle(pool)
            chosen += pool[:args.probe]
        loc_re = INDIA_RE if args.india else None
        with ThreadPoolExecutor(6) as ex:
            picked = list(ex.map(lambda b: pick_job(b, loc_re), chosen))
        by = collections.defaultdict(list)
        for b, j in zip(chosen, picked):
            if j is not None and len(by[b["ats"]]) < args.per_ats:
                by[b["ats"]].append(job_dict(j))
        with ThreadPoolExecutor(6) as ex:
            entries = list(ex.map(read_one, [j for ats in VENDORS for j in by[ats]]))
        if args.save_forms:
            with open(args.save_forms, "w", encoding="utf-8") as fh:
                json.dump(entries, fh, indent=1)
    results = [plan_one(e, answers) for e in entries]
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=1)
    print(f"postings {len(results)}, {time.time() - t0:.0f} s, home {home}\n")
    print(summary(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
