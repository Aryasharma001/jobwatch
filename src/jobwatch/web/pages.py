"""HTML rendering. Pure functions: data in, string out. EVERYTHING dynamic goes through h() (html.escape)."""
from __future__ import annotations

import html
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import quote, urlencode

from ..models import FAMILIES, LEVELS

NAV = [("/", "Dashboard"), ("/jobs", "Jobs"), ("/needs-you", "Needs you"), ("/applications", "Applications"),
       ("/companies", "Companies"), ("/profile", "Profile &amp; answers"), ("/settings", "Settings"),
       ("/welcome", "How it works")]

FAMILY_LABELS = {"backend": "Backend", "fullstack": "Full stack", "frontend": "Frontend", "fde": "Forward deployed / solutions engineer",
                 "ml": "Machine learning / AI", "data": "Data engineering", "devops": "DevOps / SRE / platform",
                 "mobile": "Mobile", "security": "Security", "qa": "QA / SDET", "embedded": "Embedded / systems",
                 "generic": "Generalist software engineer"}
TIER_LABELS = {"strong": "Strong fit", "stretch": "Stretch", "other": "Other SDE job", "excluded": "Not engineering"}
STATUS_LABELS = {"QUEUED": "Queued", "NEEDS_HUMAN": "Needs you", "FILLED": "Filled, waiting for you to submit",
                 "SUBMITTED": "Submitted", "UNCONFIRMED": "Not confirmed", "ERROR": "Error", "NO_BROWSER": "No browser",
                 "SKIPPED": "Skipped"}
UNCONFIRMED_HINT = "check the confirmation email or the employer's page"
VERDICT_LABELS = {"auto": "Auto", "assist": "You click Submit", "alert": "Apply yourself"}
NEEDS_CATEGORIES = [("captcha", "CAPTCHA", "A CAPTCHA only you can solve. jobwatch never solves or bypasses one."),
                    ("code", "Emailed or security code", "The employer sent a code to your email. Enter it in the browser window."),
                    ("essay", "Essay or free-text question", "jobwatch never invents free-text answers."),
                    ("question", "Question jobwatch could not answer", "Answer once, tick remember, and it will not ask again."),
                    ("other", "Other", "Something else needs you. The reason is shown on each job.")]
STATE_LABELS = {"new": "New", "seen": "Seen", "saved": "Saved", "applied_manually": "Applied", "dismissed": "Dismissed"}
ROLE_TERMS = {"backend": "backend engineer", "fullstack": "full stack engineer", "frontend": "frontend engineer",
              "fde": "forward deployed engineer", "ml": "machine learning engineer", "data": "data engineer",
              "devops": "devops engineer", "mobile": "mobile engineer", "security": "security engineer", "qa": "sdet",
              "embedded": "embedded engineer", "generic": "software engineer"}

# (key, label, placeholder). Strings saved into the answers bank.
ANSWER_TEXT = [("first_name", "First name", ""), ("last_name", "Last name", ""), ("email", "Email", "you@example.com"),
               ("phone", "Phone (with country code)", "+91 98765 43210"), ("linkedin", "LinkedIn URL", ""),
               ("github", "GitHub URL (optional)", ""), ("website", "Portfolio or website (optional)", ""),
               ("city", "Current city", ""), ("country", "Country", ""), ("current_company", "Current company", ""),
               ("notice_days", "Notice period in days", "30"), ("current_ctc", "Current CTC, as you want it written", ""),
               ("expected_ctc", "Expected CTC", ""), ("how_heard", "How did you hear about us?", "Company website"),
               ("university", "University or college", ""), ("graduation_year", "Graduation year", ""),
               ("degree", "Degree", "B.Tech Computer Science")]
ANSWER_BOOL = [("authorized_to_work", "Legally authorized to work in the country of the jobs you apply to?"),
               ("needs_sponsorship", "Need visa sponsorship?"), ("willing_to_relocate", "Willing to relocate?"),
               ("willing_onsite", "Willing to work from the office or hybrid?"),
               ("worked_here_before", "Answer Yes to 'have you worked here before?' questions"),
               ("adult", "Over 18?")]
ESSENTIAL_KEYS = ("first_name", "last_name", "email", "phone", "city", "country", "notice_days", "expected_ctc")


def h(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


@dataclass
class Ctx:
    token: str = ""
    needs_count: int = 0
    flash: str = ""
    flash_kind: str = "info"
    last_alert_id: int = 0
    path: str = "/"


def csrf(ctx: Ctx) -> str:
    return f'<input type="hidden" name="csrf" value="{h(ctx.token)}">'


def fmt_time(s) -> str:
    s = str(s or "")
    return s[:16].replace("T", " ")


def fmt_date(s) -> str:
    return str(s or "")[:10]


def layout(ctx: Ctx, title: str, body: str, active: str = "/", heading: bool = True) -> str:
    nav = []
    for href, label in NAV:
        badge = f' <span class="badge" id="needs-badge">{ctx.needs_count}</span>' if href == "/needs-you" and ctx.needs_count else (
            ' <span class="badge" id="needs-badge" hidden>0</span>' if href == "/needs-you" else "")
        cls = ' class="active"' if href == active else ""
        nav.append(f'<a href="{href}"{cls}>{label}{badge}</a>')
    flash = f'<div class="flash {h(ctx.flash_kind)}" role="status">{h(ctx.flash)}</div>' if ctx.flash else ""
    h1 = f"<h1>{h(title)}</h1>" if heading else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h(title)} - jobwatch</title>
<meta name="csrf" content="{h(ctx.token)}"><meta name="last-alert" content="{int(ctx.last_alert_id)}">
<link rel="stylesheet" href="/static/style.css"></head>
<body>
<header class="top"><a class="brand" href="/">jobwatch</a><nav>{''.join(nav)}</nav>
<div class="live" id="live-pill" title="What jobwatch is doing right now"><span class="dot"></span><span id="live-text">...</span></div></header>
<div id="sound-bar" class="soundbar" hidden>Click here once to turn on alert sounds in this tab.</div>
<main>{flash}{h1}{body}</main>
<div id="toasts" aria-live="polite"></div>
<script src="/static/app.js"></script>
</body></html>"""


# ------------------------------------------------------------------------------------------ small widgets
def tier_badge(tier: str, score=None) -> str:
    sc = f" {int(score)}" if isinstance(score, (int, float)) and tier in ("strong", "stretch", "other") else ""
    return f'<span class="tier t-{h(tier)}">{h(TIER_LABELS.get(tier, tier))}{h(sc)}</span>'


def status_badge(status: str) -> str:
    if not status:
        return ""
    return f'<span class="st s-{h(status)}">{h(STATUS_LABELS.get(status, status))}</span>'


def post_button(ctx: Ctx, action: str, label: str, nxt: str, cls: str = "btn small", extra: str = "", confirm: str = "") -> str:
    conf = f' data-confirm="{h(confirm)}"' if confirm else ""
    return (f'<form method="post" action="{h(action)}" class="inline"{conf}>{csrf(ctx)}'
            f'<input type="hidden" name="next" value="{h(nxt)}">{extra}<button class="{h(cls)}">{h(label)}</button></form>')


def external_link(url: str, label: str, cls: str = "btn small") -> str:
    u = str(url or "")
    if not u.lower().startswith(("http://", "https://")):
        return ""
    return f'<a class="{h(cls)}" href="{h(u)}" target="_blank" rel="noopener noreferrer" data-open>{h(label)}</a>'


def portal_links(profile) -> list:
    """Alert-only sites: deep links built from the profile. The USER opens them; jobwatch never reads those sites."""
    locs = [l for l in (profile.locations or []) if l and l.lower() != "remote"]
    loc = locs[0] if locs else "India"
    out = []
    fams = list(profile.families or ["backend"])[:4]
    for fam in fams:
        term = ROLE_TERMS.get(fam, "software engineer")
        q, lq = quote(term), quote(loc)
        slug_t, slug_l = term.replace(" ", "-"), loc.lower().replace(" ", "-")
        out.append(("LinkedIn", term, f"https://www.linkedin.com/jobs/search/?keywords={q}&location={lq}&f_TPR=r3600&sortBy=DD"))
        out.append(("Naukri", term, f"https://www.naukri.com/{quote(slug_t)}-jobs-in-{quote(slug_l)}?jobAge=1"))
        out.append(("Indeed", term, f"https://in.indeed.com/jobs?q={q}&l={lq}&fromage=1&sort=date"))
    out.append(("Wellfound", "startup jobs", "https://wellfound.com/jobs"))
    out.append(("Cutshort", "tech jobs", "https://www.cutshort.io/jobs"))
    out.append(("Instahyre", "tech jobs", "https://www.instahyre.com/search-jobs/"))
    return out


def verdict_badge(j: dict) -> str:
    v = j.get("apply_verdict") or ""
    if v not in VERDICT_LABELS:
        return ""
    return f'<span class="vd vd-{h(v)}" title="{h(j.get("apply_reason") or "")}">{h(VERDICT_LABELS[v])}</span>'


def stats_card(stats) -> str:
    """The honest split of what jobwatch did by itself. No percentages, no inflated wording."""
    if not isinstance(stats, dict):
        return ""
    rows = [("auto_submitted", "submitted by jobwatch", "every required answer was known and a confirmation was seen", "/applications?status=SUBMITTED"),
            ("filled_waiting", "filled, waiting for your Submit click", "you read the form and click Submit", "/applications?status=FILLED"),
            ("needs_you", "need you", "an answer, a CAPTCHA or a code only you can give", "/needs-you"),
            ("unconfirmed", "sent but not confirmed", "check the confirmation email or the employer's page", "/applications?status=UNCONFIRMED"),
            ("alert_only", "on sites jobwatch cannot fill", "you get the alert and the link, and you apply yourself", "/jobs?verdict=alert")]
    items = "".join(f'<li><a href="{h(href)}"><strong>{_num(stats.get(k))}</strong> {h(lbl)}</a> <span class="muted">{h(note)}</span></li>'
                    for k, lbl, note, href in rows)
    return ('<section class="statscard" id="stats-card"><h2>What jobwatch did by itself</h2>'
            f'<ul class="split">{items}</ul>'
            '<p class="muted">jobwatch finds, ranks and prepares applications. CAPTCHAs, emailed codes, essays and sites such as LinkedIn, '
            'Indeed, Naukri and Workday stay with you.</p></section>')


def leads_box(ctx: Ctx) -> str:
    return f"""<section class="leadsbox" id="add-leads"><h2>Add leads</h2>
<p class="muted">Got jobs from an alert email or a friend? Paste one per line: <code>Cloud Developer at Acme Corp</code>, a company name,
or a link to the employer's own careers page. jobwatch looks for the posting on the company's public job board and adds it to your jobs.
LinkedIn, Indeed, Naukri and similar pages are never opened by jobwatch, so paste the title and company from them instead.</p>
<form method="post" action="/leads/add">{csrf(ctx)}<label>Leads<textarea name="leads" rows="4" maxlength="20000" required
placeholder="Cloud Developer at Acme Corp&#10;Acme Corp - Software Engineer&#10;https://boards.greenhouse.io/acme/jobs/123"></textarea></label>
<button class="btn primary">Find these jobs</button> <span class="muted">This can take a few seconds per line.</span></form></section>"""


def leads_results_page(results: list) -> str:
    labels = {"found": "Found", "not_found": "Not found", "off_limits": "Not fetched", "error": "Could not check"}
    rows = []
    for r in results[:200]:
        status = str(r.get("status") or "")
        extra = ""
        if status == "off_limits":
            site = str(r.get("site") or "That site")
            extra = (f'<p class="muted">{h(site)} pages are never fetched by jobwatch, because that site does not allow automated reading. '
                     'Paste the job as "Title at Company", or paste the employer\'s own careers link, and jobwatch will look for it.</p>')
        jobs = "".join(f'<li><a href="/job/{_num(j.get("id"))}">{h(j.get("title"))}</a> at {h(j.get("company"))} '
                       f'{tier_badge(str(j.get("tier") or ""), j.get("score"))} {verdict_badge({"apply_verdict": j.get("verdict"), "apply_reason": ""})}</li>'
                       for j in (r.get("jobs") or [])[:10])
        rows.append(f'<li class="lead-row s-{h(status)}"><div><strong>{h(r.get("lead"))}</strong> '
                    f'<span class="st">{h(labels.get(status, status))}</span></div><p>{h(r.get("message"))}</p>{extra}'
                    f'{"<ul>" + jobs + "</ul>" if jobs else ""}</li>')
    found = sum(1 for r in results if r.get("status") == "found")
    head = f'<p>{found} of {len(results)} lines turned into jobs. Found jobs are in <a href="/jobs?tier=all">your jobs</a>.</p>'
    return (f'{head}<ul class="leadlist">{"".join(rows)}</ul>'
            '<p><a class="btn" href="/">Back to the dashboard</a> <a class="btn" href="/jobs">Back to jobs</a></p>')


def import_results_page(results: list) -> str:
    labels = {"added": "Added", "exists": "Already on your watchlist", "not_found": "No public job board found"}
    rows = "".join(f'<li><strong>{h(r.get("name"))}</strong> <span class="st">{h(labels.get(str(r.get("status")), r.get("status")))}</span> '
                   f'<span class="muted">{h(", ".join(str(b) for b in (r.get("boards") or [])))}</span></li>' for r in results[:200])
    added = sum(1 for r in results if r.get("status") == "added")
    return (f'<p>{added} of {len(results)} companies added. New companies are checked now; the first scan is stored quietly.</p>'
            f'<ul class="leadlist">{rows}</ul><p><a class="btn" href="/companies">Back to companies</a></p>')


def needs_category(note, reason="") -> str:
    """Group key for a NEEDS_HUMAN job from the runner's note and the stored preflight reason."""
    t = f"{note or ''} {reason or ''}".lower()
    if "captcha" in t or "human" in t and "verify" in t:
        return "captcha"
    if re.search(r"security code|verification code|emailed code|code step", t):
        return "code"
    if "essay" in t or "free text" in t or "free-text" in t:
        return "essay"
    if "missing:" in t or "question" in t or "unknown" in t or "answer" in t:
        return "question"
    return "other"


# --------------------------------------------------------------------------------------------- dashboard
def status_text(st: dict) -> str:
    """Server-side first paint of the live status line (the JS keeps it fresh)."""
    ap = (st.get("applying") or {}).get("current")
    if ap:
        return f"Applying: {ap.get('label', '')}"
    sc = st.get("scheduler") or {}
    if sc.get("state") == "checking":
        return f"Checking {sc.get('what', '')} now..."
    if sc.get("running"):
        return "Waiting for the next check"
    return "Automatic checking is paused"


def dashboard(ctx: Ctx, st: dict, alerts: list, profile, counts: dict, network, mode: str, journey: Optional[dict] = None,
              stats: Optional[dict] = None) -> str:
    net = ""
    if network and not network[0]:
        net = f'<div class="flash warn">Network problem: {h(network[1])}</div>'
    last = (st.get("scheduler") or {}).get("last_watch") or {}
    last_line = h(last.get("summary", "No check has finished yet.")) if last else "No check has finished yet."
    mode_txt = {"off": "Auto-apply is OFF: you press Assisted apply yourself.",
                "review": "Auto-apply: REVIEW mode. jobwatch fills the form, you click Submit.",
                "auto": "Auto-apply: AUTO mode. jobwatch submits only when every required answer is known."}[mode]
    cards = "".join(f'<a class="card stat" href="{h(href)}"><div class="num" id="{h(i)}">{h(v)}</div><div class="lbl">{h(lbl)}</div></a>'
                    for i, v, lbl, href in [
                        ("c-new", counts.get("new_today", 0), "new fitting jobs today", "/jobs?since=1"),
                        ("c-strong", counts.get("strong_total", 0), "strong fits waiting", "/jobs?tier=strong"),
                        ("c-needs", counts.get("needs_you", 0), "need your answer", "/needs-you"),
                        ("c-applied", f"{counts.get('applied_today', 0)}/{counts.get('cap', 0)}", "applications today", "/applications"),
                        ("c-total", counts.get("total", 0), "jobs known in the market", "/jobs?tier=all")])
    feed = "".join(alert_li(a) for a in reversed(alerts)) or '<li class="muted empty">No alerts yet. They appear here the moment a new fitting job shows up.</li>'
    portals = "".join(f'<a class="btn small ghost" href="{h(u)}" target="_blank" rel="noopener noreferrer">{h(site)}: {h(lbl)}</a>'
                      for site, lbl, u in portal_links(profile))
    return f"""{net}{setup_banner(journey)}
<section class="hero" id="hero"><div class="hero-main"><div class="hero-state" id="hero-state">{h(status_text(st))}</div>
<div class="hero-count" id="hero-count"></div><div class="muted" id="hero-detail"></div></div>
<div class="hero-actions"><form method="post" action="/settings/check-now" class="inline">{csrf(ctx)}<input type="hidden" name="next" value="/">
<button class="btn primary">Check now</button></form></div></section>
<p class="muted">{last_line} {h(mode_txt)}</p>
<section class="cards">{cards}</section>
{stats_card(stats)}{leads_box(ctx)}
<section><h2>Alerts <button class="btn small ghost" id="sound-toggle" type="button">Sound: on</button>
<button class="btn small ghost" id="sound-test" type="button">Test sound</button></h2>
<ul class="alerts" id="alert-feed">{feed}</ul></section>
<section><h2>Sites jobwatch cannot read</h2>
<p class="muted">LinkedIn, Naukri, Indeed and similar sites do not allow automated reading, so jobwatch never touches them.
These buttons open searches built from your profile in a new tab. You look, you apply.</p>
<div class="chips">{portals}</div></section>"""


def alert_li(a: dict) -> str:
    cls = "loud" if a.get("loud") else "soft"
    link = a.get("link") or ""
    title = h(a.get("title", ""))
    if link.startswith("/"):
        title = f'<a href="{h(link)}">{title}</a>'
    return (f'<li class="alert {cls}" data-id="{int(a.get("id", 0))}"><span class="when">{h(datetime.fromtimestamp(a.get("ts", 0)).strftime("%H:%M"))}</span> '
            f'<strong>{title}</strong> <span>{h(a.get("message", ""))}</span></li>')


# --------------------------------------------------------------------------------------------------- jobs
def _job_actions(ctx: Ctx, j: dict, nxt: str) -> str:
    jid = j["id"]
    parts = [external_link(j.get("url") or j.get("apply_url"), "Open posting", "btn small primary")]
    if j.get("_applyable"):
        parts.append(post_button(ctx, f"/job/{jid}/apply", "Assisted apply", nxt, "btn small"))
    parts.append(post_button(ctx, f"/job/{jid}/applied", "Mark applied", nxt))
    if j.get("state") == "saved":
        parts.append(post_button(ctx, f"/job/{jid}/seen", "Unsave", nxt, "btn small ghost"))
    else:
        parts.append(post_button(ctx, f"/job/{jid}/saved", "Save", nxt, "btn small ghost"))
    if j.get("state") == "dismissed":
        parts.append(post_button(ctx, f"/job/{jid}/seen", "Restore", nxt, "btn small ghost"))
    else:
        parts.append(post_button(ctx, f"/job/{jid}/dismissed", "Dismiss", nxt, "btn small ghost"))
    return "".join(parts)


def job_card(ctx: Ctx, j: dict, nxt: str, detail: bool = False, mine: Optional[dict] = None) -> str:
    chips = []
    for d in (j.get("domains") or []):
        if mine and d in mine:
            chips.append(f'<span class="chip dom" title="Matches your background">{h(mine[d])}</span>')
    if j.get("level"):
        chips.append(f'<span class="chip">{h(j["level"])}</span>')
    for f in (j.get("families") or []):
        chips.append(f'<span class="chip">{h(FAMILY_LABELS.get(f, f))}</span>')
    if j.get("remote"):
        chips.append('<span class="chip">remote</span>')
    if j.get("required_yoe") is not None:
        chips.append(f'<span class="chip">asks {h(j["required_yoe"])}+ yrs</span>')
    if j.get("salary"):
        chips.append(f'<span class="chip">{h(j["salary"])}</span>')
    reasons = j.get("reasons") or []
    shown = reasons if detail else reasons[:3]
    why = "".join(f"<li>{h(r)}</li>" for r in shown)
    new = '<span class="newtag">NEW</span> ' if j.get("state") == "new" else ""
    state = f'<span class="st s-state">{h(STATE_LABELS.get(j.get("state"), ""))}</span>' if j.get("state") in ("saved", "applied_manually", "dismissed") else ""
    title = f'<a href="/job/{int(j["id"])}">{h(j.get("title", ""))}</a>'
    return f"""<article class="job t-{h(j.get('tier'))}" id="job-{int(j['id'])}">
<div class="job-head"><div><h3>{new}{title}</h3><div class="muted">{h(j.get('company', ''))} &middot; {h(j.get('location') or 'location not stated')}
&middot; via {h(j.get('source', ''))} &middot; posted {h(fmt_date(j.get('posted')) or 'unknown')} &middot; seen {h(fmt_time(j.get('first_seen')))}</div></div>
<div class="job-tags">{tier_badge(j.get('tier', ''), j.get('score'))} {verdict_badge(j)} {status_badge(j.get('app_status') or '')} {state}</div></div>
<div class="chips">{''.join(chips)}</div>
<ul class="why">{why}</ul>
<div class="actions">{_job_actions(ctx, j, nxt)}</div></article>"""


def _opts(pairs, current) -> str:
    return "".join(f'<option value="{h(v)}"{" selected" if str(v) == str(current) else ""}>{h(l)}</option>' for v, l in pairs)


def jobs_page(ctx: Ctx, jobs: list, total: int, f: dict, page: int, per_page: int, source_names: list,
              hidden_other: int, nxt: str, domain_labels: Optional[dict] = None, mine: Optional[dict] = None) -> str:
    tier_opts = [("fit", "Best fits (strong + stretch)"), ("strong", "Strong fits only"), ("stretch", "Stretch only"),
                 ("all", "ALL software jobs (every level and area)")]
    view_opts = [("active", "Active (not dismissed)"), ("saved", "Saved"), ("applied", "Applied"), ("dismissed", "Dismissed"), ("all", "Everything")]
    since_opts = [("", "any time"), ("1", "last 24 hours"), ("3", "last 3 days"), ("7", "last week"), ("30", "last month")]
    level_opts = [("", "any level")] + [(l, l) for l in LEVELS]
    fam_opts = [("", "any area")] + [(x, FAMILY_LABELS.get(x, x)) for x in FAMILIES]
    src_opts = [("", "any source")] + [(s, s) for s in source_names]
    rem_opts = [("", "remote or not"), ("1", "remote only")]
    verdict_opts = [("", "any")] + list(VERDICT_LABELS.items())
    dom_filter = ""
    if domain_labels:
        dom_opts = [("", "any industry")] + [(k, v) for k, v in domain_labels.items()]
        dom_filter = f'<label>Industry<select name="domain">{_opts(dom_opts, f.get("domain"))}</select></label>\n'
    sort_opts = [("score", "Best fit first"), ("newest", "Newest first")]
    hint = ""
    if f.get("tier") == "fit" and hidden_other:
        hint = (f'<div class="flash info">{hidden_other} more software jobs are hidden because they are not a strong or stretch fit for your profile '
                f'(other levels or areas). <a href="{h(url_with(f, tier="all", page=1))}">Show all software jobs</a>.</div>')
    form = f"""<form method="get" action="/jobs" class="filters">
<label class="wide">Search<input type="search" name="q" value="{h(f.get('q', ''))}" placeholder="title, company, keyword"></label>
<label>Show<select name="tier">{_opts(tier_opts, f.get('tier'))}</select></label>
<label>Location<input name="location" value="{h(f.get('location', ''))}" placeholder="e.g. Bengaluru"></label>
<label>Level<select name="level">{_opts(level_opts, f.get('level'))}</select></label>
<label>Area<select name="family">{_opts(fam_opts, f.get('family'))}</select></label>
<label>Company<input name="company" value="{h(f.get('company', ''))}"></label>
{dom_filter}<label>Source<select name="source">{_opts(src_opts, f.get('source'))}</select></label>
<label>Remote<select name="remote">{_opts(rem_opts, f.get('remote'))}</select></label>
<label>Posted<select name="since">{_opts(since_opts, f.get('since'))}</select></label>
<label>Status<select name="view">{_opts(view_opts, f.get('view'))}</select></label>
<label>Sort<select name="sort">{_opts(sort_opts, f.get('sort'))}</select></label>
<label>How to apply<select name="verdict">{_opts(verdict_opts, f.get('verdict'))}</select></label>
<div class="filter-actions"><button class="btn primary">Apply filters</button> <a class="btn ghost" href="/jobs">Reset</a></div></form>"""
    pages = max(1, (total + per_page - 1) // per_page)
    start = (page - 1) * per_page + 1 if total else 0
    summary = f'<p class="muted">Showing {start}-{min(total, page * per_page)} of {total} jobs.</p>'
    cards = "".join(job_card(ctx, j, nxt, mine=mine) for j in jobs) or (
        '<div class="empty-box">No jobs match these filters yet. '
        'The first check stores the whole market quietly; alerts start after that. Try <a href="/jobs?tier=all">all software jobs</a> '
        'or press Check now on the dashboard.</div>')
    pager = ""
    if pages > 1:
        prev = f'<a class="btn small" href="{h(url_with(f, page=page - 1))}">&larr; Newer/better</a>' if page > 1 else ""
        nxt_l = f'<a class="btn small" href="{h(url_with(f, page=page + 1))}">More &rarr;</a>' if page < pages else ""
        pager = f'<div class="pager">{prev} <span class="muted">page {page} of {pages}</span> {nxt_l}</div>'
    return f"{leads_box(ctx)}{hint}{form}{summary}{cards}{pager}"


def url_with(f: dict, **over) -> str:
    d = {k: v for k, v in f.items() if v not in ("", None)}
    for k, v in over.items():
        if v in ("", None):
            d.pop(k, None)
        else:
            d[k] = v
    return "/jobs?" + urlencode(d)


def job_detail(ctx: Ctx, j: dict, nxt: str, mine: Optional[dict] = None) -> str:
    desc = (j.get("description") or "").strip()
    desc_html = f'<pre class="desc">{h(desc[:8000])}</pre>' if desc else '<p class="muted">The description has not been fetched yet. Open the posting to read it.</p>'
    return f"""<p><a href="/jobs">&larr; all jobs</a></p>{job_card(ctx, j, nxt, detail=True, mine=mine)}
<h2>Application</h2><p>{status_badge(j.get('app_status') or '') or '<span class="muted">Not started.</span>'} {h(j.get('app_note') or '')}
{h(UNCONFIRMED_HINT.capitalize() + '.') if j.get('app_status') == 'UNCONFIRMED' else ''}</p>
<h2>Description</h2>{desc_html}"""


# --------------------------------------------------------------------------------------------- needs you
def _q_input(i: int, q: dict) -> str:
    kind, opts = q.get("kind", "text"), q.get("options") or []
    name = f"q_{i}"
    if kind in ("select", "multiselect") and opts:
        multi = " multiple" if kind == "multiselect" else ""
        return (f'<select name="{name}"{multi}>' + ('' if multi else '<option value="">choose...</option>')
                + "".join(f'<option value="{h(o)}">{h(o)}</option>' for o in opts) + "</select>")
    if kind in ("bool", "checkbox"):
        return f'<select name="{name}"><option value="">choose...</option><option value="yes">Yes</option><option value="no">No</option></select>'
    if kind == "textarea":
        return f'<textarea name="{name}" rows="3"></textarea>'
    if kind == "file":
        return f'<input name="{name}" placeholder="full path to the file on this computer">'
    return f'<input name="{name}">'


def needs_page(ctx: Ctx, items: list, nxt: str) -> str:
    if not items:
        return ('<div class="empty-box">Nothing is waiting for you. When a job needs an answer that jobwatch does not have yet '
                '(or a step only you can do), it shows up here and you hear an alert.</div>')
    out = ["<p class=\"muted\">jobwatch never guesses and never submits with a required question unanswered. Answer below once, tick "
           "<em>remember</em>, and it will not ask again.</p>"]
    groups: dict = {}
    for it in items:
        j = it["job"]
        groups.setdefault(needs_category(j.get("app_note"), j.get("apply_reason")), []).append(it)
    for key, title, blurb in NEEDS_CATEGORIES:
        if key not in groups:
            continue
        out.append(f'<section class="needs-group" id="needs-{key}"><h2>{h(title)} ({len(groups[key])})</h2><p class="muted">{h(blurb)}</p>')
        out.extend(_needs_item(ctx, it, key, nxt) for it in groups[key])
        out.append("</section>")
    return "".join(out)


def _needs_item(ctx: Ctx, it: dict, cat: str, nxt: str) -> str:
    j, qs, err = it["job"], it.get("questions") or [], it.get("error")
    rows = []
    for i, q in enumerate(qs):
        req = ' <span class="req">required</span>' if q.get("required", True) else ""
        rows.append(f"""<div class="q"><label><strong>{h(q.get('label'))}</strong>{req}</label>
<input type="hidden" name="label_{i}" value="{h(q.get('label'))}"><input type="hidden" name="kind_{i}" value="{h(q.get('kind'))}">
{_q_input(i, q)}
<div class="q-opts"><label><input type="checkbox" name="remember_{i}" value="1" checked> remember this answer</label>
<label><input type="checkbox" name="skip_{i}" value="1"> skip: leave blank (does not apply to me)</label></div></div>""")
    if err:
        body = f'<p class="flash warn">Could not read the form right now: {h(err)}. Open the posting and apply by hand, or try again.</p>'
        btn = ""
    elif qs:
        body = "".join(rows)
        btn = '<button class="btn primary">Save answers and apply now</button>'
    elif cat in ("captcha", "code"):
        body = '<p>This step needs you in the browser window. Press the button to reopen it, finish the step there, then click Submit.</p>'
        btn = '<button class="btn primary">Reopen and apply</button>'
    else:
        body = '<p>All questions are answered now.</p>'
        btn = '<button class="btn primary">Apply now</button>'
    reason = str(j.get("apply_reason") or "")
    why = f'<p class="muted">Why: {h(reason)}</p>' if reason and reason not in str(j.get("app_note") or "") else ""
    return f"""<article class="job"><div class="job-head"><div><h3><a href="/job/{int(j['id'])}">{h(j.get('title'))}</a></h3>
<div class="muted">{h(j.get('company'))} &middot; {h(j.get('location'))}</div></div><div class="job-tags">{tier_badge(j.get('tier', ''), j.get('score'))}</div></div>
<p class="muted">{h(j.get('app_note') or '')}</p>{why}
<form method="post" action="/needs-you/{int(j['id'])}">{csrf(ctx)}<input type="hidden" name="n" value="{len(qs)}">{body}
<div class="actions">{btn} {external_link(j.get('url') or j.get('apply_url'), 'Open posting')}</div></form>
<div class="actions">{post_button(ctx, f"/job/{int(j['id'])}/dismissed", "Dismiss this job", nxt, "btn small ghost")}</div></article>"""


# ---------------------------------------------------------------------------------------- applications
def applications_page(ctx: Ctx, rows: list, status: str, by_status: dict) -> str:
    tabs = ['<a class="chip%s" href="/applications">All</a>' % (" on" if not status else "")]
    for s, label in STATUS_LABELS.items():
        n = by_status.get(s, 0)
        tabs.append(f'<a class="chip{" on" if s == status else ""}" href="/applications?status={h(s)}">{h(label)} ({int(n)})</a>')
    trs = []

    def unconf(r):
        return f' <em class="muted">{h(UNCONFIRMED_HINT.capitalize())}.</em>' if r.get("status") == "UNCONFIRMED" else ""

    for r in rows:
        link = external_link(r.get("url"), "Posting", "btn small ghost")
        jid = r.get("job_id") or r.get("id")
        title = f'<a href="/job/{int(jid)}">{h(r.get("title"))}</a>' if jid else h(r.get("title"))
        trs.append(f'<tr><td>{h(fmt_time(r.get("time") or r.get("updated") or r.get("ts") or ""))}</td><td>{h(r.get("company"))}</td><td>{title}</td>'
                   f'<td>{h(r.get("location"))}</td><td>{h(r.get("fit") or r.get("tier") or "")}</td><td>{status_badge(r.get("status") or "")}</td>'
                   f'<td>{h(r.get("note"))}{unconf(r)}</td><td>{link}</td></tr>')
    table = ('<div class="tablewrap"><table><thead><tr><th>When</th><th>Company</th><th>Role</th><th>Location</th><th>Fit</th><th>Status</th>'
             f'<th>Note</th><th></th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>') if trs else \
        '<div class="empty-box">No applications yet. Use Assisted apply on a job, or Mark applied after applying by hand, and they are tracked here.</div>'
    return f'<p><a class="btn" href="/applications.csv">Download CSV</a></p><div class="chips">{"".join(tabs)}</div>{table}'


# ------------------------------------------------------------------------------------------- companies
def companies_page(ctx: Ctx, companies: list, market_size, market_enabled: bool, found: list, nxt: str) -> str:
    rows = []
    for c in companies:
        action = "disable" if c.get("enabled", True) else "enable"
        hid = f'<input type="hidden" name="ats" value="{h(c["ats"])}"><input type="hidden" name="token" value="{h(c["token"])}">'
        rows.append(f'<tr><td>{h(c["name"])}</td><td>{h(c["ats"])}</td><td class="muted">{h(c["token"])}</td>'
                    f'<td>{"on" if c.get("enabled", True) else "off"}</td><td class="actions">'
                    f'{post_button(ctx, "/companies/" + action, "Turn " + ("off" if action == "disable" else "on"), nxt, "btn small ghost", hid)}'
                    f'{post_button(ctx, "/companies/remove", "Remove", nxt, "btn small ghost", hid, "Remove this company from your watchlist?")}</td></tr>')
    table = ('<div class="tablewrap"><table><thead><tr><th>Company</th><th>Source</th><th>Board</th><th>Watching</th><th></th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>') if rows else \
        '<div class="empty-box">Your personal watchlist is empty. Add a company you care about; it is checked every few minutes.</div>'
    found_html = ""
    if found:
        found_html = '<div class="flash ok">Added: ' + ", ".join(f"{h(c['name'])} ({h(c['ats'])})" for c in found) + "</div>"
    size = f"{market_size} companies" if market_size is not None else "a registry of companies"
    mkt_label = "Turn the market sweep off" if market_enabled else "Turn the market sweep on"
    return f"""{found_html}
<section><h2>The whole market</h2><p>jobwatch also sweeps a built-in registry of <strong>{h(size)}</strong> plus public job feeds every couple of hours,
so you see essentially every software opening, not just your list. It is currently <strong>{"ON" if market_enabled else "OFF"}</strong>.
The first sweep stores everything quietly; after that you are alerted about new strong and stretch matches.</p>
{post_button(ctx, "/companies/market", mkt_label, nxt, "btn", '<input type="hidden" name="enabled" value="%s">' % ("0" if market_enabled else "1"))}</section>
<section><h2>Add a company to your watchlist</h2>
<form method="post" action="/companies/add" class="row">{csrf(ctx)}<input type="hidden" name="next" value="/companies">
<input name="text" required placeholder="Company name or careers page link, e.g. Acme Corp or https://boards.greenhouse.io/acme" class="grow">
<button class="btn primary">Find and add</button></form>
<p class="muted">jobwatch looks for the company's public job board. This can take several seconds.</p></section>
<section><h2>Import many</h2><form method="post" action="/companies/import">{csrf(ctx)}
<label>Company names, one per line<textarea name="names" rows="4" maxlength="20000" required placeholder="Acme Corp&#10;Example Systems"></textarea></label>
<button class="btn primary">Find and add all</button> <span class="muted">Each name is looked up on public job boards. Names with no public board are listed, not guessed.</span></form></section>
<section><h2>Your watchlist</h2>{table}</section>"""


# ------------------------------------------------------------------------------------ profile / onboarding
def path_status(path: str) -> str:
    p = str(path or "").strip().strip('"').strip("'")
    if not p:
        return '<span class="pathcheck warn">not set</span>'
    return ('<span class="pathcheck ok">file found</span>' if os.path.isfile(os.path.expanduser(p))
            else '<span class="pathcheck bad">file NOT found at that path</span>')


def profile_fields(profile, mode: str) -> str:
    fam = "".join(f'<label class="check"><input type="checkbox" name="families" value="{h(f)}"{" checked" if f in profile.families else ""}> {h(FAMILY_LABELS.get(f, f))}</label>'
                  for f in FAMILIES)
    modes = [("off", "Off", "jobwatch only alerts you. You apply yourself (with Assisted apply if you like)."),
             ("review", "Review", "jobwatch fills the form in your browser and stops. You read it and click Submit."),
             ("auto", "Auto", "jobwatch also clicks Submit, but only when every required question is answered. Never on a CAPTCHA.")]
    mhtml = "".join(f'<label class="radio"><input type="radio" name="auto_mode" value="{v}"{" checked" if v == mode else ""}> <strong>{l}</strong> {h(d)}</label>'
                    for v, l, d in modes)
    return f"""<fieldset class="step"><legend>About you</legend>
<label>Your current role or title<input name="current_title" value="{h(profile.current_title)}" placeholder="e.g. Software Engineer"></label>
<label>Years of experience<input name="yoe" type="number" step="0.5" min="0" max="60" value="{h(profile.yoe)}" required></label>
<label>Where have you worked? (comma separated, optional)<input name="past_employers" value="{h(', '.join(getattr(profile, 'past_employers', None) or []))}" placeholder="e.g. Acme Corp, Example Bank" aria-describedby="employers-help"></label>
<p class="muted" id="employers-help">Only used to rank matches from similar industries higher. It never hides a job and stays on this computer.</p></fieldset>
<fieldset class="step"><legend>What you are looking for</legend>
<div class="checks">{fam}</div>
<label>Locations (comma separated)<input name="locations" value="{h(', '.join(profile.locations))}" placeholder="India, Bengaluru, Pune"></label>
<label class="check"><input type="checkbox" name="allow_remote" value="1"{" checked" if profile.allow_remote else ""}> Include remote jobs</label>
<label class="check"><input type="checkbox" name="allow_intern" value="1"{" checked" if profile.allow_intern else ""}> Include internships</label>
<label>Skip jobs containing these words (comma separated, optional)<input name="exclude_words" value="{h(', '.join(profile.exclude_words))}"></label></fieldset>
<fieldset class="step"><legend>Applying</legend>{mhtml}
<label>Most applications per day<input name="max_apply_per_day" type="number" min="0" max="200" value="{h(profile.max_apply_per_day)}"></label></fieldset>"""


def answer_fields(answers: dict, essentials_only: bool = False) -> str:
    out = []
    for key, label, ph in ANSWER_TEXT:
        if essentials_only and key not in ESSENTIAL_KEYS:
            continue
        out.append(f'<label>{h(label)}<input name="ans_{key}" value="{h(answers.get(key) or "")}" placeholder="{h(ph)}"></label>')
    rp = answers.get("resume_path") or ""
    resume = (f'<label>Full path to your resume (PDF)<input name="ans_resume_path" id="resume_path" value="{h(rp)}" '
              f'placeholder="C:\\Users\\you\\resume.pdf or /Users/you/resume.pdf" data-check="1"></label>'
              f'<div class="muted" id="resume_status">{path_status(rp)} jobwatch only checks that the file exists. It is uploaded only to forms you apply to.</div>')
    out.insert(0, resume)
    if not essentials_only:
        out.append(f'<label>Cover letter file (optional)<input name="ans_cover_letter_path" value="{h(answers.get("cover_letter_path") or "")}"></label>')
        for key, label in ANSWER_BOOL:
            v = answers.get(key)
            cur = "yes" if v is True else "no" if v is False else ""
            out.append(f'<label>{h(label)}<select name="ans_{key}">{_opts([("", "not answered (ask me)"), ("yes", "Yes"), ("no", "No")], cur)}</select></label>')
        out.append(f'<label class="check"><input type="checkbox" name="ans_consent" value="1"{" checked" if answers.get("consent") else ""}> '
                   'Tick privacy, consent and "my information is accurate" boxes for me (only if you accept them)</label>')
        out.append('<p class="muted">Gender, race, disability and similar questions are never answered for you except by choosing '
                   '"decline to self-identify".</p>')
    return f'<input type="hidden" name="ans_present" value="1">' + "".join(out)


def onboarding_page(ctx: Ctx, profile, answers: dict, mode: str) -> str:
    return f"""<p class="lead">A few quick steps so jobwatch knows what to look for and how to fill applications. You can change everything later. When you finish, it starts its first sweep of the market and shows you the progress.</p>
<form method="post" action="/onboarding" class="wizard" id="wizard">{csrf(ctx)}
{profile_fields(profile, mode)}
<fieldset class="step"><legend>Your details for application forms</legend>
<p class="muted">Stored only on this computer, in your jobwatch folder.</p>{answer_fields(answers, essentials_only=True)}</fieldset>
<div class="wizard-nav"><button type="button" class="btn" id="wiz-back" hidden>Back</button>
<button type="button" class="btn primary" id="wiz-next" hidden>Next</button>
<button class="btn primary" id="wiz-finish">Save and start the first sweep</button></div></form>"""


def profile_page(ctx: Ctx, profile, answers: dict, mode: str, rules: list, labels: Optional[dict] = None) -> str:
    rule_rows = "".join(f'<li><code>{h(r.get("match"))}</code> &rarr; {h("(skip)" if r.get("answer") == "__skip__" else r.get("answer"))}</li>' for r in rules[:50])
    rules_html = (f'<h2>Remembered answers ({len(rules)})</h2><ul class="rules">{rule_rows}</ul>' if rules else "")
    return f"""<form method="post" action="/profile">{csrf(ctx)}
{profile_fields(profile, mode)}
<fieldset class="step" id="answers"><legend>Answers for application forms</legend>{answer_fields(answers)}</fieldset>
<p><button class="btn primary">Save</button></p></form>{background_section(ctx, profile, labels or {})}{rules_html}"""


# ------------------------------------------------------------------- background (domains) and guided first run
DOMAIN_MODES = [("prefer", "Prefer", "Jobs from your industries rank higher. Nothing is ever hidden or demoted."),
                ("focus", "Focus", "A strong fit from a different industry is shown as a stretch. Jobs with no clear industry are not affected."),
                ("off", "Off", "Industry plays no part in matching.")]


def _local(url) -> str:
    u = str(url or "")
    return u if u.startswith("/") and not u.startswith("//") else "/profile"


def domain_chips(ctx: Ctx, keys: list, labels: dict, nxt: str) -> str:
    if not keys:
        return ('<p class="muted">No industry detected, and that is fine: matching works without one. '
                'Add one yourself or press Re-detect after more jobs are stored.</p>')
    items = []
    for k in keys:
        label = labels.get(k, k)
        items.append(f'<li class="chip dom"><span>{h(label)}</span><form method="post" action="/profile/domains" class="inline">{csrf(ctx)}'
                     f'<input type="hidden" name="action" value="remove"><input type="hidden" name="domain" value="{h(k)}">'
                     f'<input type="hidden" name="next" value="{h(nxt)}"><button class="chip-x" title="Remove {h(label)}" '
                     f'aria-label="Remove {h(label)}">&times;</button></form></li>')
    return f'<ul class="chiplist" aria-label="Your industries">{"".join(items)}</ul>'


def domain_tools(ctx: Ctx, keys: list, labels: dict, nxt: str) -> str:
    avail = [(k, v) for k, v in labels.items() if k not in keys]
    add = ""
    if avail:
        add = (f'<form method="post" action="/profile/domains" class="row">{csrf(ctx)}<input type="hidden" name="action" value="add">'
               f'<input type="hidden" name="next" value="{h(nxt)}"><label class="inline-label">Add a domain'
               f'<select name="domain">{_opts(avail, "")}</select></label><button class="btn small">Add domain</button></form>')
    redo = post_button(ctx, "/profile/domains", "Re-detect", nxt, "btn small ghost", '<input type="hidden" name="action" value="redetect">')
    return f'<div class="row domain-tools">{add}{redo}</div>'


def background_section(ctx: Ctx, profile, labels: dict) -> str:
    if not labels:
        return ""
    nxt = "/profile#background"
    mode = getattr(profile, "domain_mode", "prefer")
    keys = [k for k in (getattr(profile, "domains", None) or []) if k in labels]
    radios = "".join(f'<label class="radio"><input type="radio" name="domain_mode" value="{v}"{" checked" if v == mode else ""}> '
                     f'<strong>{h(t)}</strong> {h(d)}</label>' for v, t, d in DOMAIN_MODES)
    auto = " checked" if getattr(profile, "domains_auto", True) else ""
    return f"""<section id="background"><h2>Your background</h2>
<p class="muted">jobwatch guesses your industries from where you have worked, your title and the jobs you save or apply to.
It is only used to rank matches; it stays on this computer.</p>
{domain_chips(ctx, keys, labels, nxt)}{domain_tools(ctx, keys, labels, nxt)}
<form method="post" action="/profile/domains" class="bg-mode">{csrf(ctx)}<input type="hidden" name="action" value="mode">
<input type="hidden" name="auto_present" value="1"><input type="hidden" name="next" value="{h(nxt)}">
<fieldset class="step"><legend>How should industry count?</legend>{radios}
<label class="check"><input type="checkbox" name="domains_auto" value="1"{auto}> Detect my industries automatically after each sweep</label>
<p><button class="btn primary">Save</button></p></fieldset></form></section>"""


def setup_banner(j: Optional[dict]) -> str:
    if not j or j.get("stage") in ("ready", "applying") or j.get("profile_done") is False:
        return ""
    prog = j.get("progress")
    if j.get("sweep_running") and prog and len(prog) == 2:
        txt = f"The first market sweep is running ({int(prog[0])} of {int(prog[1])} companies)."
    elif j.get("sweep_running"):
        txt = "The first market sweep is running."
    else:
        txt = "Your first market sweep has not finished yet."
    return (f'<div class="setup-banner" role="status"><div><strong>Finish setup.</strong> {h(txt)} '
            'See what is happening and what to do next.</div><a class="btn primary small" href="/start">Continue setup</a></div>')


def fmt_interval(minutes) -> str:
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return "few minutes"
    if m >= 60 and (m / 60).is_integer():
        n = int(m // 60)
        return "hour" if n == 1 else f"{n} hours"
    if m == 1:
        return "minute"
    return f"{m:g} minutes"


def welcome_page(ctx: Ctx, profile, has_profile: bool, market_size) -> str:
    watch_every, market_every = fmt_interval(profile.interval_minutes), fmt_interval(profile.market_interval_minutes)
    size = (f"{int(market_size)} companies" if isinstance(market_size, int) and market_size > 0 else "the companies in its built-in registry")
    steps = [("Create your profile", "Your role, years of experience, the kinds of work and places you want. Optionally, where you have worked, so "
              "similar industries rank higher. Your details for application forms stay on this computer."),
             ("First market sweep", f"jobwatch reads the public job boards of {size} plus open job feeds and stores every software opening. "
              "The first sweep is quiet (no alerts) and can take several minutes. You watch its progress."),
             ("Review your matches", "Each job is labelled Strong fit, Stretch or Other, with the reasons shown. Start with Strong fits; "
              "the rest of the market is one click away."),
             ("Apply: assisted or Auto", "Assisted: jobwatch fills the form in your browser and you click Submit. Auto: it also submits, "
              "but only when every required question has an answer. Off: alerts only.")]
    stepper = "".join(f'<li class="step-item"><span class="num" aria-hidden="true">{i}</span><div><h3>{h(t)}</h3><p>{h(d)}</p></div></li>'
                      for i, (t, d) in enumerate(steps, 1))
    tips = [("Keep this window open", f"jobwatch only works while it runs. It checks your watchlist every {watch_every} and sweeps the "
             f"whole market every {market_every}."),
            ("Fill your answers once", "Notice period, expected pay, work authorization and the like live under Profile and answers. "
             "Anything missing is asked once, then remembered."),
            ("Add your resume path", "Give the full path to your resume PDF so it can be uploaded. The page tells you whether the file is found."),
            ("Pick Review before Auto", "Watch a few applications being filled and submit them yourself. Switch to Auto when you trust the answers."),
            ("Use exclude words", "List words that should rule a job out, such as a role type or technology you do not want."),
            ("Check Needs you daily", "Questions jobwatch will not guess wait there. Answer once and it remembers."),
            ("Click the page once for sound", "Browsers block sound until you interact with the page. One click anywhere turns alerts on."),
            ("On a work laptop", "If job boards fail with certificate errors, install truststore first. Settings has a last-resort switch.")]
    tips_html = "".join(f'<li><h3>{h(t)}</h3><p>{h(d)}</p></li>' for t, d in tips)
    never = ["Solve or bypass a CAPTCHA, an emailed security code or a login. It stops and waits for you.",
             "Log in to, or read, LinkedIn, Naukri or Indeed. It only opens search links for you to use yourself.",
             "Submit an application while a required question is unanswered.",
             "Answer gender, race, disability or similar questions for you, other than choosing \"decline to self-identify\".",
             "Apply to anything until you switch from Off to Review or Auto."]
    never_html = "".join(f"<li>{h(x)}</li>" for x in never)
    dash = '<a class="btn" href="/">Open dashboard</a>' if has_profile else ""
    cta = f'<div class="cta"><a class="btn primary big" href="/onboarding">Create my profile</a>{dash}</div>'
    return f"""<section class="landing-hero"><h1>Find every new software job, and spend less time applying.</h1>
<p class="lead">jobwatch watches public job boards, scores each opening against your profile, alerts you the moment a new one fits,
and fills the application in your own browser.</p>
<p class="muted">Runs only on this computer. No account and no AI service. Your details go only to the application forms you choose to apply to.</p>
{cta}</section>
<section><h2>How it works</h2><ol class="stepper">{stepper}</ol></section>
<section><h2>Use it optimally</h2><ul class="tips">{tips_html}</ul></section>
<section><h2>What it will never do</h2><ul class="never">{never_html}</ul></section>
<section class="landing-end">{cta}</section>"""


def _step(n: int, state: str, title: str, body: str) -> str:
    label = {"done": "Done", "current": "In progress", "todo": "Not yet"}[state]
    return (f'<li class="step-item {state}"><span class="num" aria-hidden="true">{n}</span><div class="step-body">'
            f'<h2>{h(title)} <span class="state-label">{label}</span></h2>{body}</div></li>')


def _checklist(items: list) -> str:
    if not items:
        return ""
    rows = []
    for it in items:
        ok = bool(it.get("ok"))
        fix = "" if ok else f' <a href="{h(_local(it.get("fix_url")))}">Fix this</a>'
        rows.append(f'<li class="{"ok" if ok else "bad"}"><span class="mark">{"Ready" if ok else "Missing"}</span> {h(it.get("label", ""))}{fix}</li>')
    return f'<ul class="checklist">{"".join(rows)}</ul>'


def _num(x) -> int:
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def start_page(ctx: Ctx, j: dict, labels: dict, stats: Optional[dict] = None) -> str:
    done, running = bool(j.get("sweep_done")), bool(j.get("sweep_running"))
    mode = j.get("mode") if j.get("mode") in ("off", "review", "auto") else "off"
    counts, apply = j.get("counts") or {}, j.get("apply") or {}
    checklist = j.get("checklist") or []
    started = bool(apply.get("started"))
    prog = j.get("progress")
    prog = prog if isinstance(prog, (list, tuple)) and len(prog) == 2 and _num(prog[1]) > 0 else None
    s1 = '<p>Your profile is saved. You can change it any time in <a href="/profile">Profile and answers</a>.</p>'
    # step 2
    if done:
        s2 = "<p>The first sweep is finished. jobwatch will alert you when a new job fits.</p>"
    elif running or prog:
        if prog:
            bar = f'<progress id="sweep-bar" value="{_num(prog[0])}" max="{_num(prog[1])}" aria-label="Sweep progress"></progress>'
            txt = f"{_num(prog[0])} of {_num(prog[1])} companies checked"
        else:
            bar, txt = '<progress id="sweep-bar" aria-label="Sweep progress"></progress>', "Sweep running..."
        s2 = (f'{bar}<p class="muted" id="sweep-text" aria-live="polite">{h(txt)}</p>'
              '<p class="muted">This can take several minutes. You can leave this page open or come back later.</p>'
              '<noscript><p class="muted">Reload this page to see the latest progress.</p></noscript>')
    else:
        s2 = ('<p>The first sweep has not started. It reads the public job boards and stores every software opening quietly.</p>'
              + post_button(ctx, "/settings/market-now", "Start the first sweep", "/start", "btn primary"))
    # step 3
    if done:
        tot = _num(counts.get("total"))
        s3 = (f'<p><strong>{_num(counts.get("strong"))}</strong> strong fits and <strong>{_num(counts.get("stretch"))}</strong> stretch '
              f'among <strong>{tot}</strong> software jobs known.</p>'
              '<div class="actions"><a class="btn primary" href="/jobs?tier=strong">Review matches</a>'
              '<a class="btn" href="/jobs?tier=all">See every software job</a></div>')
        if labels:
            keys = [k for k in (j.get("domains") or []) if k in labels]
            s3 += (f'<h3>Your background</h3><p class="muted">Detected industries help rank matches higher. Remove any that are wrong.</p>'
                   f'{domain_chips(ctx, keys, labels, "/start")}{domain_tools(ctx, keys, labels, "/start")}')
    else:
        s3 = '<p class="muted">Your matches, and the industries jobwatch detects for you, appear here when the sweep finishes.</p>'
    # step 4
    cap, today = _num(apply.get("cap")), _num(apply.get("done_today"))
    n = min(_num(counts.get("applyable_strong")), max(cap - today, 0))
    checks = _checklist(checklist)
    blocked = [c.get("label", "") for c in checklist if not c.get("ok")]
    if mode == "off":
        s4 = ('<p>Auto-apply is <strong>off</strong>, so you apply yourself. Open a match and use Assisted apply, or switch to '
              'Review in <a href="/profile">your profile</a> to let jobwatch fill forms for you.</p>' + checks)
    elif started:
        s4 = (f'<p><strong>Applying has started: {_num(apply.get("queued"))} queued.</strong> '
              + ("Each one is submitted only when every required answer is known." if mode == "auto"
                 else "A browser window opens for each one. Check it and click Submit yourself.")
              + '</p><div class="actions"><a class="btn" href="/applications">Applications</a><a class="btn" href="/needs-you">Needs you</a></div>')
    else:
        btn_label = ("Start applying to the top %d (you check each one)" % n) if mode == "review" else "Start applying now"
        can = bool(j.get("ready_to_apply")) and done and n > 0
        if can:
            action = (f'<form method="post" action="/start/apply" class="inline">{csrf(ctx)}'
                      f'<button class="btn primary">{h(btn_label)}</button></form>')
        else:
            action = f'<button class="btn primary" disabled>{h(btn_label)}</button>'
        if mode == "review":
            intro = "<p>Review mode: jobwatch fills each form in your browser and stops. You read it and click Submit.</p>"
        else:
            intro = ("<p>Auto mode: jobwatch starts applying by itself when the sweep ends, and submits only when every required "
                     "question is answered.</p>")
        why = ""
        if blocked:
            why = '<p class="muted">Finish the checklist below first: ' + h(", ".join(blocked)) + ".</p>"
        elif not done:
            why = '<p class="muted">Available when the sweep finishes.</p>'
        elif n == 0:
            why = '<p class="muted">No strong matches that jobwatch can fill yet. New ones will appear under Jobs.</p>'
        s4 = f"{intro}{checks}{why}<div class='actions'>{action}</div>"
    st = ["done" if j.get("profile_done", True) else "current",
          "done" if done else ("current" if j.get("profile_done", True) else "todo"),
          ("done" if started else "current") if done else "todo",
          "done" if started else ("current" if done else "todo")]
    steps = "".join(_step(i, s, t, b) for i, (s, t, b) in enumerate(
        zip(st, ["Create your profile", "First market sweep", "Review your matches", "Apply: assisted or Auto"], [s1, s2, s3, s4]), 1))
    poll = ' data-poll="1"' if not done else ""
    return (f'<p class="lead">Here is where you are, and what to do next.</p>'
            f'<div id="journey"{poll}><ol class="stepper vertical">{steps}</ol></div>{stats_card(stats)}')


# ------------------------------------------------------------------------------------------------ settings
def pacing_section(ctx: Ctx, pacing: Optional[dict]) -> str:
    p = pacing or {}
    fields = [("company_cooldown_days", "Days to wait before applying to the same company again", 0, 60, 7),
              ("apply_gap_min", "Shortest pause between applications (seconds)", 0, 600, 20),
              ("apply_gap_max", "Longest pause between applications (seconds)", 0, 600, 60),
              ("max_apply_per_day", "Most applications per day", 0, 100, 10)]
    inputs = "".join(f'<label>{h(lbl)}<input type="number" name="{k}" min="{lo}" max="{hi}" step="1" value="{h(p.get(k, d))}" required></label>'
                     for k, lbl, lo, hi, d in fields)
    return (f'<section id="pacing"><h2>Pacing</h2><p class="muted">Applying slowly and unevenly is kinder to employers and looks like a person. '
            f'jobwatch waits a random time between the two pauses, and applies to a company at most once per cooldown.</p>'
            f'<form method="post" action="/settings/pacing">{csrf(ctx)}{inputs}<button class="btn primary">Save pacing</button></form></section>')


def adzuna_section(ctx: Ctx, status: Optional[dict]) -> str:
    st = status or {}
    if st.get("configured"):
        now = (f'<p>Currently <strong>set</strong> (App ID {h(st.get("app_id_masked") or "")}). The key is never shown again.</p>'
               f'<form method="post" action="/settings/adzuna" class="inline">{csrf(ctx)}<input type="hidden" name="clear" value="1">'
               '<button class="btn small ghost">Remove the key</button></form>')
    else:
        now = '<p>Currently <strong>not set</strong>. That is fine: jobwatch works without it.</p>'
    return (f'<section id="adzuna"><h2>Adzuna job listings for India (optional)</h2>'
            '<p class="muted">Adds more Indian listings. Get a free App ID and key from Adzuna\'s developer site. They are stored only on this '
            'computer and sent only to Adzuna when jobwatch sweeps its listings. They are not shown again after you save.</p>'
            f'{now}<form method="post" action="/settings/adzuna" autocomplete="off">{csrf(ctx)}'
            '<label>App ID<input name="app_id" maxlength="100" autocomplete="off"></label>'
            '<label>App key<input name="app_key" type="password" maxlength="200" autocomplete="new-password"></label>'
            '<button class="btn primary">Save</button></form></section>')


def settings_page(ctx: Ctx, profile, events: list, insecure: bool, os_alerts: bool, network, nxt: str,
                  pacing: Optional[dict] = None, adzuna: Optional[dict] = None) -> str:
    ev = "".join(f'<tr class="lv-{h(e.get("level"))}"><td>{h(fmt_time(e.get("time") or e.get("ts") or ""))}</td><td>{h(e.get("level"))}</td>'
                 f'<td>{h(e.get("message"))}</td></tr>' for e in events) or '<tr><td colspan="3" class="muted">No events yet.</td></tr>'
    net = ""
    if network:
        net = f'<p class="muted">Last network check: {h("OK" if network[0] else "PROBLEM")}: {h(network[1])}</p>'
    return f"""{pacing_section(ctx, pacing)}{adzuna_section(ctx, adzuna)}<section><h2>How often</h2><form method="post" action="/settings">{csrf(ctx)}
<label>Check my watchlist every (minutes)<input type="number" name="interval_minutes" min="1" max="1440" step="1" value="{h(int(profile.interval_minutes) if float(profile.interval_minutes).is_integer() else profile.interval_minutes)}"></label>
<label>Sweep the whole market every (minutes)<input type="number" name="market_interval_minutes" min="15" max="2880" step="5" value="{h(int(profile.market_interval_minutes) if float(profile.market_interval_minutes).is_integer() else profile.market_interval_minutes)}"></label>
<label class="check"><input type="checkbox" name="os_alerts" value="1"{" checked" if os_alerts else ""}> Also make sounds and popups outside the browser (operating system alerts)</label>
<button class="btn primary">Save</button></form></section>
<section><h2>Alerts</h2><div class="row">{post_button(ctx, "/settings/test-alert", "Send a test alert", nxt, "btn")}
{post_button(ctx, "/settings/check-now", "Check my watchlist now", nxt, "btn")}
{post_button(ctx, "/settings/market-now", "Sweep the market now", nxt, "btn")}
{post_button(ctx, "/settings/preflight", "Test my network connection", nxt, "btn")}</div>{net}</section>
<section><h2>Certificates (work laptops)</h2>
<p>If your network inspects HTTPS, job boards may fail with certificate errors. First try <code>pip install truststore</code>.
Turning the switch below on skips certificate checks for the <em>read-only public job feeds</em> only.
<strong class="warnbox">Warning: this removes protection against someone tampering with those downloads. Leave it off unless you need it.</strong></p>
<form method="post" action="/settings/insecure" class="row">{csrf(ctx)}<input type="hidden" name="enabled" value="{'0' if insecure else '1'}">
<button class="btn{' danger' if not insecure else ''}">{'Turn certificate checks back ON (safe)' if insecure else 'Skip certificate checks (not recommended)'}</button>
<span>Currently: <strong>{'checks SKIPPED' if insecure else 'checks on'}</strong></span></form></section>
<section><h2>Recent events</h2><div class="tablewrap"><table><thead><tr><th>When</th><th>Level</th><th>What happened</th></tr></thead><tbody>{ev}</tbody></table></div></section>"""


def error_page(ctx: Ctx, code: int, message: str) -> str:
    return layout(ctx, f"Error {code}", f'<p>{h(message)}</p><p><a href="/">Back to the dashboard</a></p>')
