"""Dream companies: the list jobwatch reads every 5 minutes (page kind, last read, open and new roles), add one by link or name,
the market sweep switch, the daily search for new companies' boards (one line and its switch), add leads, bulk import, and the
two result pages.

Pure functions: view-models in, Markup out. The add, leads and import forms work as plain HTML. Enable, disable, remove and the
market switch are form[data-enhance] (in-place); the leads and import forms answer with a result page, so they navigate normally.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field as dc_field
from typing import List, Mapping, Optional, Sequence

from ..ui import shell
from ..ui.components import (Column, Row, button, csrf, empty, field, fig, form_actions, hidden, is_web_url, ledger,
                             link_button, page_head, post_form, section, stamp, tier_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

MAX_PASTE = 20_000
TITLE = "Dream companies"
LEDE = ("Paste a careers page link or type a company name. Each one is read every 5 minutes. A new engineering role there "
        "that fits your filters raises an alert and is pinned at the top of Jobs for a day.")
LEADS_HINT = ("Got jobs from an alert email or a friend? Paste one per line: a title and company such as "
              "\"Cloud Developer at Acme Corp\", a company name, or a link to the employer's own careers page. jobwatch looks "
              "for the posting on the company's public job board and adds it to your jobs.")
LEADS_LIMIT = ("Indeed, Naukri, LinkedIn and similar pages are never opened by jobwatch, so paste the title and company from "
               "them instead.")
LEAD_STATUS = {"found": ("Found", "ok"), "not_found": ("Not found", "muted"), "off_limits": ("Not fetched", "stretch"),
               "error": ("Could not check", "signal")}
IMPORT_STATUS = {"added": ("Added", "ok"), "exists": ("Already a dream company", "muted"),
                 "not_found": ("No public job board found", "stretch")}
VENDORS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workday": "Workday",
           "smartrecruiters": "SmartRecruiters", "workable": "Workable", "recruitee": "Recruitee", "teamtailor": "Teamtailor",
           "personio": "Personio", "breezy": "Breezy", "rippling": "Rippling", "radancy": "Radancy", "bamboohr": "BambooHR",
           "pinpoint": "Pinpoint", "keka": "Keka", "freshteam": "Freshteam", "jobvite": "Jobvite", "jazzhr": "JazzHR",
           "zohorecruit": "Zoho Recruit", "gem": "Gem", "amazon": "Amazon jobs", "atlassian": "Careers site", "kula": "Kula",
           "oraclecloud": "Oracle Recruiting"}


@dataclass(frozen=True)
class CompanyRow:
    name: str
    ats: str
    token: str
    enabled: bool = True
    page_kind: str = "ats"      # ats | page | script_only | "" (a name only, or a page robots.txt keeps jobwatch away from)
    last_scout: str = ""        # "3 min ago", "not read yet", "" when it is not read at all
    open_roles: int = 0
    new_roles: int = 0
    note: str = ""              # why it is not read, or why the last read failed
    careers_url: str = ""       # the page pasted, or the job list to open yourself when jobwatch does not read it


@dataclass(frozen=True)
class CompaniesVM:
    companies: Sequence[CompanyRow] = ()
    market_size: Optional[int] = None       # companies in the built-in registry, None when unknown
    market_enabled: bool = True
    market_minutes: int = 15                # minutes between whole-market searches (Settings)
    discovery: Mapping = dc_field(default_factory=dict)    # discovery/tenants.status(): enabled, last_run, today, total


@dataclass(frozen=True)
class LeadJob:
    id: int
    title: str
    company: str = ""
    tier: str = ""
    score: Optional[float] = None
    verdict: str = ""


@dataclass(frozen=True)
class LeadResult:
    lead: str
    status: str
    message: str = ""
    site: str = ""
    jobs: Sequence[LeadJob] = ()


@dataclass(frozen=True)
class ImportResult:
    name: str
    status: str
    boards: Sequence[str] = ()


def kind_label(c: CompanyRow) -> str:
    """The page kind in plain words."""
    if c.ats == "name":
        return "Name only"
    if c.ats == "careers":
        return {"page": "Careers page", "script_only": "Needs a job link"}.get(c.page_kind, "Not read")
    return VENDORS.get(c.ats, c.ats.capitalize()) + " board"


# ------------------------------------------------------------------------------------------------ dream list
def _market(ctx: Ctx, vm: CompaniesVM) -> Markup:
    size = "%d companies" % vm.market_size if vm.market_size is not None else "a registry of companies"
    state = stamp("ON", "ok") if vm.market_enabled else stamp("OFF", "muted")
    text = tpl("Besides your dream companies, jobwatch reads a built-in registry of {size} every {every} minutes (pick 15, 30 "
               "or 60 in Settings) and public job feeds every 15 minutes. It is currently {state}. The first read of each "
               "board is stored quietly; after that you are told about new strong and stretch matches.",
               size=fig(size), every=str(vm.market_minutes), state=state)
    switch = post_form(ctx, "/companies/market", "Turn the market sweep off" if vm.market_enabled else "Turn the market sweep on",
                       next_url="/companies", size="md", fields={"enabled": "0" if vm.market_enabled else "1"})
    return section("The whole market", el("p", text, class_="co__text"), switch, _discovery(ctx, vm), id="market")


def _when(epoch, now: Optional[float] = None) -> str:
    """'today at 14:05', 'yesterday at 09:10', 'on 28 Dec at 18:00' (local time), 'not yet' when it has not run."""
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool) or epoch <= 0:
        return "not yet"
    t, n = time.localtime(epoch), time.localtime(time.time() if now is None else now)
    days = (time.mktime((n.tm_year, n.tm_mon, n.tm_mday, 0, 0, 0, 0, 0, -1)) -
            time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))) / 86400.0
    day = "today" if round(days) == 0 else "yesterday" if round(days) == 1 else "on " + time.strftime("%d %b", t).lstrip("0")
    return "%s at %s" % (day, time.strftime("%H:%M", t))


def _discovery(ctx: Ctx, vm: CompaniesVM, now: Optional[float] = None) -> Markup:
    """One line: when the daily search for new companies' boards last ran, the boards it added today and in total, its switch."""
    d = vm.discovery or {}
    on = bool(d.get("enabled", True))
    today, total = int(d.get("today") or 0), int(d.get("total") or 0)
    text = tpl("Every day jobwatch also finds new companies' careers boards (Keka, Zoho Recruit, Workday and others) with "
               "engineering roles in India or your places, and adds them to the whole market. Last run: {when}; {today} added "
               "today, {total} in total. It is {state}.",
               when=_when(d.get("last_run"), now), today=fig(str(today)), total=fig(str(total)),
               state=stamp("ON", "ok") if on else stamp("OFF", "muted"))
    switch = post_form(ctx, "/companies/discovery", "Turn the daily search off" if on else "Turn the daily search on",
                       next_url="/companies", size="md", fields={"enabled": "0" if on else "1"})
    return el("div", el("p", text, class_="co__text"), switch, id="discovery")


def _company_row(ctx: Ctx, c: CompanyRow) -> Row:
    ids = {"ats": c.ats, "token": c.token}
    toggle = post_form(ctx, "/companies/" + ("disable" if c.enabled else "enable"), "Turn off" if c.enabled else "Turn on",
                       next_url="/companies", kind="ghost", fields=ids)
    remove = post_form(ctx, "/companies/remove", "Remove", next_url="/companies", kind="ghost", fields=ids,
                       confirm="Remove this company from your dream companies?")
    read = c.ats != "name" and (c.ats != "careers" or c.page_kind == "page") and c.page_kind != "script_only"
    when = (c.last_scout or "not read yet") if read else "not read"
    if not c.enabled:
        when = "off"
    link = (el("a", "Open careers page" if read else "Open their job list", href=c.careers_url, target="_blank",
               rel="noopener", class_="co__link") if is_web_url(c.careers_url) else None)
    name = el("div", el("strong", c.name), el("div", c.note, class_="co__token") if c.note else None,
              el("div", link) if link else None)
    return Row(cells=[name, el("span", kind_label(c)), el("span", when, class_="co__token"),
                      str(c.open_roles) if read else "", str(c.new_roles) if read else "",
                      el("div", toggle, remove, class_="actions")],
               muted=not c.enabled)


def _dream_list(ctx: Ctx, vm: CompaniesVM) -> Markup:
    cols = (Column("Company"), Column("Page"), Column("Last read", mono=True), Column("Open roles", numeric=True),
            Column("New roles", numeric=True), Column("Actions", hidden_label=True))
    on = sum(1 for c in vm.companies if c.enabled)
    lede = ("%d on your list, %d read every 5 minutes." % (len(vm.companies), on)) if vm.companies else ""
    nothing = empty("You have no dream companies yet.", "Paste a careers page link or type a company name.",
                    link_button("#add-company", "Add a dream company", kind="primary"))
    table = ledger(cols, [_company_row(ctx, c) for c in vm.companies], "Dream companies", empty=nothing)
    return section("Your dream companies", el("div", table, class_="co__list"), id="watchlist", lede=lede)


def _add_company(ctx: Ctx) -> Markup:
    form = el("form", csrf(ctx), hidden("next", "/companies"),
              field("text", "Careers page link or company name", required=True, wide=True, maxlength="300",
                    placeholder="https://careers.example.com or Acme Corp",
                    hint="jobwatch reads the page once and tells you what it found. This can take several seconds."),
              form_actions(button("Add", kind="primary", type_="submit")),
              method="post", action="/companies/add", class_="co__form", data_enhance=True)
    return section("Add a dream company", form, id="add-company", level=3)


def _add_leads(ctx: Ctx) -> Markup:
    form = el("form", csrf(ctx), hidden("next", "/companies"),
              field("leads", "Leads", kind="textarea", required=True, wide=True, maxlength=str(MAX_PASTE),
                    placeholder=("Cloud Developer at Acme Corp\nAcme Corp - Software Engineer\n"
                                 "https://boards.greenhouse.io/acme/jobs/123"),
                    hint="This can take a few seconds per line."),
              form_actions(button("Find these jobs", kind="primary", type_="submit")),
              method="post", action="/leads/add", class_="co__form")
    return section("Add leads", el("p", LEADS_HINT, class_="co__text"), el("p", LEADS_LIMIT, class_="co__text co__limit"), form,
                   id="add-leads", level=3)


def _import(ctx: Ctx) -> Markup:
    form = el("form", csrf(ctx),
              field("names", "Company names, one per line", kind="textarea", required=True, wide=True, maxlength=str(MAX_PASTE),
                    placeholder="Acme Corp\nExample Systems",
                    hint="Each name is looked up on public job boards. Names with no public board are listed, not guessed."),
              form_actions(button("Find and add all", kind="primary", type_="submit")),
              method="post", action="/companies/import", class_="co__form")
    return section("Add several dream companies", form, id="import", level=3)


def render(ctx: Ctx, vm: CompaniesVM) -> Markup:
    head = page_head(TITLE, eyebrow="Read every 5 minutes", lede=LEDE,
                     actions=[link_button("#add-company", "Add a dream company", kind="primary", icon_name="plus")])
    adding = section("Add to jobwatch", el("div", _add_company(ctx), _add_leads(ctx), _import(ctx), class_="co__panels"),
                     id="add", lede="One dream company, a pasted list of jobs, or a long list of names.")
    body = join([head, _dream_list(ctx, vm), _market(ctx, vm), adding])
    return shell.document(ctx, TITLE, body, active="/companies", heading=False)


# ------------------------------------------------------------------------------------------------ result pages
def _lead_job(j: LeadJob) -> Markup:
    return el("li", el("a", j.title, href="/job/%d" % j.id), " at ", j.company, " ", tier_stamp(j.tier, j.score))


def _lead(r: LeadResult) -> Markup:
    label, variant = LEAD_STATUS.get(r.status, (r.status, "muted"))
    off = None
    if r.status == "off_limits":
        off = el("p", "%s pages are never fetched by jobwatch, because that site does not allow automated reading. Paste the job "
                      "as \"Title at Company\", or paste the employer's own careers link, and jobwatch will look for it."
                 % (r.site or "That site"), class_="note")
    return el("li", el("div", el("strong", r.lead, class_="result__name"), stamp(label, variant), class_="result__head"),
              el("p", r.message, class_="result__msg") if r.message else None, off,
              el("ul", [_lead_job(j) for j in r.jobs], class_="result__jobs") if r.jobs else None, class_="result")


def render_leads(ctx: Ctx, results: Sequence[LeadResult], found: int, total: int) -> Markup:
    """`found` of `total` lines turned into jobs (counted over every line; `results` may show fewer)."""
    lede = tpl("{found} of {total} lines turned into jobs. Found jobs are in {link}.", found=str(found), total=str(total),
               link=el("a", "your jobs", href="/"))
    rows: List[Markup] = [_lead(r) for r in results]
    body = join([page_head("Your leads", eyebrow="Add leads", lede=lede),
                 el("ol", rows, class_="result-list", aria_label="Results for each line") if rows else
                 empty("Nothing was looked up.", "Paste a job or a company name and try again.",
                       link_button("/companies#add-leads", "Add leads")),
                 el("div", link_button("/", "Back to your jobs"), class_="actions result__back")])
    return shell.document(ctx, "Your leads", body, active="/", heading=False)


def _imported(r: ImportResult) -> Markup:
    label, variant = IMPORT_STATUS.get(r.status, (r.status, "muted"))
    boards = ", ".join(str(b) for b in r.boards)
    return el("li", el("div", el("strong", r.name, class_="result__name"), stamp(label, variant), class_="result__head"),
              el("p", boards, class_="result__msg result__boards") if boards else None, class_="result")


def render_import(ctx: Ctx, results: Sequence[ImportResult], added: int, total: int) -> Markup:
    """`added` of `total` companies were new (counted over every name; `results` may show fewer)."""
    lede = tpl("{added} of {total} companies added. New dream companies are read now; the first read is stored quietly.",
               added=str(added), total=str(total))
    rows = [_imported(r) for r in results]
    body = join([page_head("Add dream companies", eyebrow="Several at once", lede=lede),
                 el("ol", rows, class_="result-list", aria_label="Results for each company") if rows else
                 empty("Nothing was added.", "Type or paste at least one company name.",
                       link_button("/companies#import", "Back to the form")),
                 el("div", link_button("/companies", "Back to dream companies"), class_="actions result__back")])
    return shell.document(ctx, "Add dream companies", body, active="/companies", heading=False)
