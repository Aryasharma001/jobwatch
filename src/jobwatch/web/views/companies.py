"""Companies: the watchlist registry, the market sweep switch, add one company, add leads, bulk import, and the two result pages.

Pure functions: view-models in, Markup out. The add-company, leads and import forms work as plain HTML. Enable, disable, remove and the
market switch are form[data-enhance] (in-place); the leads and import forms answer with a result page, so they navigate normally.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

from ..ui import shell
from ..ui.components import (Column, Row, button, csrf, empty, field, fig, form_actions, hidden, ledger, link_button,
                             page_head, post_form, section, stamp, tier_stamp, verdict_stamp)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl

MAX_PASTE = 20_000
LEADS_HINT = ("Got jobs from an alert email or a friend? Paste one per line: a title and company such as "
              "\"Cloud Developer at Acme Corp\", a company name, or a link to the employer's own careers page. jobwatch looks "
              "for the posting on the company's public job board and adds it to your jobs.")
LEADS_LIMIT = ("Indeed, Naukri and similar pages are never opened by jobwatch on its own, so paste the title and company from "
               "them instead, or sign in to that site once under Settings, Signed-in sites, and jobwatch opens its links in its "
               "own window there. LinkedIn is the same unless you switch on LinkedIn Easy Apply in Settings (off by default): then jobwatch "
               "opens only the LinkedIn job links you add, in its own browser window where you signed in yourself, and never "
               "reads search results.")
SESSIONS_HREF = "/settings#sessions"
LEAD_STATUS = {"found": ("Found", "ok"), "not_found": ("Not found", "muted"), "off_limits": ("Not fetched", "stretch"),
               "error": ("Could not check", "signal")}
IMPORT_STATUS = {"added": ("Added", "ok"), "exists": ("Already on your watchlist", "muted"),
                 "not_found": ("No public job board found", "stretch")}


@dataclass(frozen=True)
class CompanyRow:
    name: str
    ats: str
    token: str
    enabled: bool = True


@dataclass(frozen=True)
class CompaniesVM:
    companies: Sequence[CompanyRow] = ()
    market_size: Optional[int] = None       # companies in the built-in registry, None when unknown
    market_enabled: bool = True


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
    sign_in: str = ""        # the core's one sentence on signing in to that site once (sessions.SIGN_IN_HINT), "" otherwise


@dataclass(frozen=True)
class ImportResult:
    name: str
    status: str
    boards: Sequence[str] = ()


# ------------------------------------------------------------------------------------------------ registry page
def _market(ctx: Ctx, vm: CompaniesVM) -> Markup:
    size = "%d companies" % vm.market_size if vm.market_size is not None else "a registry of companies"
    state = stamp("ON", "ok") if vm.market_enabled else stamp("OFF", "muted")
    text = tpl("jobwatch also sweeps a built-in registry of {size} plus public job feeds every couple of hours, so you see "
               "essentially every software opening, not just your list. It is currently {state}. The first sweep stores "
               "everything quietly; after that you are alerted about new strong and stretch matches.",
               size=fig(size), state=state)
    switch = post_form(ctx, "/companies/market", "Turn the market sweep off" if vm.market_enabled else "Turn the market sweep on",
                       next_url="/companies", size="md", fields={"enabled": "0" if vm.market_enabled else "1"})
    return section("The whole market", el("p", text, class_="co__text"), switch, id="market")


def _company_row(ctx: Ctx, c: CompanyRow) -> Row:
    ids = {"ats": c.ats, "token": c.token}
    toggle = post_form(ctx, "/companies/" + ("disable" if c.enabled else "enable"), "Turn off" if c.enabled else "Turn on",
                       next_url="/companies", kind="ghost", fields=ids)
    remove = post_form(ctx, "/companies/remove", "Remove", next_url="/companies", kind="ghost", fields=ids,
                       confirm="Remove this company from your watchlist?")
    return Row(cells=[el("strong", c.name), c.ats, el("span", c.token, class_="co__token"),
                      stamp("On", "ok") if c.enabled else stamp("Off", "muted"), el("div", toggle, remove, class_="actions")],
               muted=not c.enabled)


def _watchlist(ctx: Ctx, vm: CompaniesVM) -> Markup:
    cols = (Column("Company"), Column("Source", mono=True), Column("Board"), Column("Watching"),
            Column("Actions", hidden_label=True))
    on = sum(1 for c in vm.companies if c.enabled)
    lede = ("%d on your list, %d being checked every few minutes." % (len(vm.companies), on)) if vm.companies else ""
    nothing = empty("Your personal watchlist is empty.", "Add a company you care about; it is checked every few minutes.",
                    link_button("#add-company", "Add a company", kind="primary"))
    table = ledger(cols, [_company_row(ctx, c) for c in vm.companies], "Watchlist companies", empty=nothing)
    return section("Your watchlist", el("div", table, class_="co__list"), id="watchlist", lede=lede)


def _add_company(ctx: Ctx) -> Markup:
    form = el("form", csrf(ctx), hidden("next", "/companies"),
              field("text", "Company name or careers page link", required=True, wide=True, maxlength="300",
                    placeholder="Acme Corp or https://boards.greenhouse.io/acme",
                    hint="jobwatch looks for the company's public job board. This can take several seconds."),
              form_actions(button("Find and add", kind="primary", type_="submit")),
              method="post", action="/companies/add", class_="co__form", data_enhance=True)
    return section("Add a company", form, id="add-company", level=3)


def _add_leads(ctx: Ctx) -> Markup:
    form = el("form", csrf(ctx), hidden("next", "/companies"),
              field("leads", "Leads", kind="textarea", required=True, wide=True, maxlength=str(MAX_PASTE),
                    placeholder="Cloud Developer at Acme Corp\nAcme Corp - Software Engineer\nhttps://boards.greenhouse.io/acme/jobs/123",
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
    return section("Bulk import companies", form, id="import", level=3)


def render(ctx: Ctx, vm: CompaniesVM) -> Markup:
    head = page_head("Companies", eyebrow="Registry",
                     lede="The employers jobwatch checks for you, and the built-in market sweep behind them.",
                     actions=[link_button("#add-company", "Add a company", kind="primary", icon_name="plus")])
    adding = section("Add to jobwatch", el("div", _add_company(ctx), _add_leads(ctx), _import(ctx), class_="co__panels"),
                     id="add", lede="One company, a pasted list of jobs, or a long list of names.")
    body = join([head, _watchlist(ctx, vm), _market(ctx, vm), adding])
    return shell.document(ctx, "Companies", body, active="/companies", heading=False)


# ------------------------------------------------------------------------------------------------ result pages
def _lead_job(j: LeadJob) -> Markup:
    return el("li", el("a", j.title, href="/job/%d" % j.id), " at ", j.company, " ", tier_stamp(j.tier, j.score), " ",
              verdict_stamp(j.verdict))


def _lead(r: LeadResult) -> Markup:
    label, variant = LEAD_STATUS.get(r.status, (r.status, "muted"))
    off = None
    if r.status == "off_limits":
        off = el("p", "%s pages are never fetched by jobwatch, because that site does not allow automated reading. Paste the job "
                      "as \"Title at Company\", or paste the employer's own careers link, and jobwatch will look for it."
                 % (r.site or "That site"), class_="note")
    sign_in = el("p", r.sign_in, " ", el("a", "Signed-in sites", href=SESSIONS_HREF), class_="note") if r.sign_in else None
    return el("li", el("div", el("strong", r.lead, class_="result__name"), stamp(label, variant), class_="result__head"),
              el("p", r.message, class_="result__msg") if r.message else None, off, sign_in,
              el("ul", [_lead_job(j) for j in r.jobs], class_="result__jobs") if r.jobs else None, class_="result")


def render_leads(ctx: Ctx, results: Sequence[LeadResult], found: int, total: int) -> Markup:
    """`found` of `total` lines turned into jobs (counted over every line; `results` may show fewer)."""
    lede = tpl("{found} of {total} lines turned into jobs. Found jobs are in {link}.", found=str(found), total=str(total),
               link=el("a", "your jobs", href="/jobs?tier=all"))
    rows: List[Markup] = [_lead(r) for r in results]
    body = join([page_head("Your leads", eyebrow="Add leads", lede=lede),
                 el("ol", rows, class_="result-list", aria_label="Results for each line") if rows else
                 empty("Nothing was looked up.", "Paste a job or a company name and try again.",
                       link_button("/companies#add-leads", "Add leads")),
                 el("div", link_button("/", "Back to the dashboard"), link_button("/jobs", "Back to jobs"), class_="actions result__back")])
    return shell.document(ctx, "Your leads", body, active="/jobs", heading=False)


def _imported(r: ImportResult) -> Markup:
    label, variant = IMPORT_STATUS.get(r.status, (r.status, "muted"))
    boards = ", ".join(str(b) for b in r.boards)
    return el("li", el("div", el("strong", r.name, class_="result__name"), stamp(label, variant), class_="result__head"),
              el("p", boards, class_="result__msg result__boards") if boards else None, class_="result")


def render_import(ctx: Ctx, results: Sequence[ImportResult], added: int, total: int) -> Markup:
    """`added` of `total` companies were new (counted over every name; `results` may show fewer)."""
    lede = tpl("{added} of {total} companies added. New companies are checked now; the first scan is stored quietly.",
               added=str(added), total=str(total))
    rows = [_imported(r) for r in results]
    body = join([page_head("Import companies", eyebrow="Bulk import", lede=lede),
                 el("ol", rows, class_="result-list", aria_label="Results for each company") if rows else
                 empty("Nothing was imported.", "Type or paste at least one company name.",
                       link_button("/companies#import", "Back to the import form")),
                 el("div", link_button("/companies", "Back to companies"), class_="actions result__back")])
    return shell.document(ctx, "Import companies", body, active="/companies", heading=False)
