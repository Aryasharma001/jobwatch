"""Search (/search): search-engine link-outs the user opens in their own browser, grouped by engine, and a paste box that hands
the copied results page to jobwatch (POST /search/paste, field results). Pure: SearchVM in, Markup out.

Link-outs are plain a[target=_blank][rel="noopener noreferrer"]; the route passes only https links on each engine's own host.
The "Search other job boards" panel at the top is a GET form (no script needed); its fields live in the query string only.
Hooks: none beyond the kit (the paste form is form[data-enhance]).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ...discovery.boards import PRIVACY, WINDOWS as BOARD_WINDOWS, BoardLink, window_label as board_window_label
from ..ui.components import (Column, Tally, button, check, csrf, empty, field, fig, form_actions, hidden, icon, ledger, link_button,
                             notice, page_head, section, tally)
from ..ui.context import Ctx
from ..ui.html import Markup, el, join, tpl
from ..ui.shell import document
from ._discovery import AtsOption, ats_field, ats_label, window_field, window_label

TITLE = "Search"
ENGINES: Tuple[Tuple[str, str], ...] = (("google", "Google"), ("duckduckgo", "DuckDuckGo"), ("bing", "Bing"), ("brave", "Brave"))
ENGINE_HOSTS: Dict[str, str] = {"google": "www.google.com", "duckduckgo": "duckduckgo.com", "bing": "www.bing.com",
                                "brave": "search.brave.com"}
MAX_RESULTS = 200000
COARSE = ("Search engines only filter by date roughly: some know just a day, a week or a month, so a short window is widened "
          "to the closest one they have. jobwatch confirms the exact posting time from the company's own job board.")
YOUR_BROWSER = ("These searches run in your browser, not on this computer: jobwatch never opens or reads a search engine's "
                "results page itself.")


@dataclass(frozen=True)
class SearchLink:
    label: str
    engine: str
    ats_key: str
    window: str
    url: str


@dataclass(frozen=True)
class DeadLink:
    url: str
    company: str = ""
    title: str = ""


@dataclass(frozen=True)
class PasteResult:
    when: str                     # "14:05"
    found: int = 0
    new: int = 0
    dead: Tuple[DeadLink, ...] = ()
    age_unknown: int = 0
    notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class BoardQuery:
    keywords: str = ""
    location: str = ""
    remote: bool = False
    window: str = "7d"


@dataclass(frozen=True)
class SearchVM:
    available: bool = True        # the engine can build link-outs in this install
    window: str = "week"
    ats: Tuple[str, ...] = ()
    options: Tuple[AtsOption, ...] = ()
    links: Tuple[SearchLink, ...] = ()
    paired: bool = False
    result: Optional[PasteResult] = None
    board_query: BoardQuery = BoardQuery()
    boards: Tuple[BoardLink, ...] = ()


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _board_state(vm: SearchVM) -> Markup:
    q = vm.board_query
    return join([hidden("kw", q.keywords), hidden("loc", q.location), hidden("remote", "1") if q.remote else None,
                 hidden("age", q.window)])


def _board_item(b: BoardLink) -> Markup:
    when = board_window_label(b.applied_window) or "No date filter"
    aria = "%s, %s (opens a new tab)" % (b.label, when.lower())
    return el("li", el("a", icon("external"), el("span", b.label, class_="btn__label"), href=b.url, target="_blank",
                       rel="noopener noreferrer", class_="btn btn--sm", aria_label=aria),
              el("span", when, class_="board__when"), el("p", b.note, class_="board__note") if b.note else None, class_="board")


def _boards(vm: SearchVM) -> Markup:
    q = vm.board_query
    carry = join([hidden("pick", "1"), hidden("window", vm.window), [hidden("ats", a) for a in vm.ats]])
    form = el("form", carry,
              el("div", field("kw", "Job words", q.keywords, id="boards-kw", maxlength="100", placeholder="backend engineer"),
                 field("loc", "Place", q.location, id="boards-loc", maxlength="100", placeholder="Pune"),
                 field("age", "Posted within", q.window, kind="select", choices=BOARD_WINDOWS, id="boards-age"),
                 check("remote", "Remote jobs", q.remote, id="boards-remote"),
                 button("Update the links", "primary", type_="submit", icon_name="refresh"), class_="search__bar"),
              method="get", action="/search#boards", class_="search__form")
    links = (el("ul", [_board_item(b) for b in vm.boards], class_="boards") if vm.boards else
             el("p", "Add some job words to get the links.", class_="note"))
    return section("Search other job boards", form, links, el("p", PRIVACY, class_="note"), id="boards", eyebrow="Opens in your browser",
                   lede="LinkedIn, Indeed, Naukri, Glassdoor and others run their own search. These buttons open that search, "
                        "already filled in, in a new tab. You look and you apply there.")


def _choices(vm: SearchVM) -> Markup:
    picked = len([o for o in vm.options if o.key in vm.ats])
    boards = el("details", el("summary", icon("filter"), el("span", "Job boards: %d of %d" % (picked, len(vm.options))),
                              class_="search__summary"),
                ats_field(vm.options, vm.ats), class_="search__boards", open=not vm.links)
    return el("form", hidden("pick", "1"), _board_state(vm), el("div", window_field(vm.window, "search-window"),
                         button("Update the links", "primary", type_="submit", icon_name="refresh"), class_="search__bar"),
              boards, method="get", action="/search", class_="search__form")


def _engine(key: str, name: str, links: Sequence[SearchLink], window: str) -> Markup:
    span = links[0].window
    when = (tpl("Date filter: {w}.", w=window_label(span)) if span == window else
            tpl("Date filter: {w}, the closest {name} has to {asked}.", w=window_label(span).lower(), name=name,
                asked=window_label(window).lower()))
    seen: Dict[str, int] = {}
    items = []
    for lk in links:
        seen[lk.ats_key] = seen.get(lk.ats_key, 0) + 1
        text = ats_label(lk.ats_key) + (" %d" % seen[lk.ats_key] if seen[lk.ats_key] > 1 else "")
        aria = "%s on %s, %s (opens a new tab)" % (text, name, window_label(lk.window).lower())
        items.append(el("li", el("a", icon("external"), el("span", text, class_="btn__label"), href=lk.url, target="_blank",
                                 rel="noopener noreferrer", class_="btn btn--sm", aria_label=aria, title=lk.label)))
    return el("section", el("h3", name, class_="engine__name", id="engine-" + key), el("p", when, class_="engine__when"),
              el("ul", items, class_="engine__links"), class_="engine", aria_labelledby="engine-" + key)


def _links(vm: SearchVM) -> Markup:
    if not vm.available:
        return notice(Markup("Search links are not available in this install."), "info")
    if not vm.links:
        return empty("No search links for these choices.",
                     "Tick at least one job board, or add the job titles you want to your profile.",
                     link_button("/profile", "Open your profile", icon_name="profile"))
    groups: Dict[str, List[SearchLink]] = {}
    for lk in vm.links:
        groups.setdefault(lk.engine, []).append(lk)
    return el("div", [_engine(k, name, groups[k], vm.window) for k, name in ENGINES if k in groups], class_="engines")


def _paste(ctx: Ctx, vm: SearchVM) -> Markup:
    area = field("results", "Copied search results", "", kind="textarea", rows=8, required=True, wide=True,
                 maxlength=str(MAX_RESULTS), spellcheck="false", id="search-results",
                 hint="On the results page press Ctrl+A (or Cmd+A), copy, and paste here. Links to LinkedIn, Indeed, Naukri and "
                      "similar sites are skipped.")
    form = el("form", csrf(ctx), area,
              form_actions(button("Check these results", "primary", type_="submit", icon_name="search"),
                           el("span", "jobwatch checks each job on the company's own board; this can take a minute.",
                              class_="note")),
              method="post", action="/search/paste", class_="form search__paste", data_enhance=True)
    hint = (notice(Markup("Shortcut: on a results page, open the extension's popup and press ") + el("strong", "Send this results page")
                   + Markup(". It does the same as pasting."), "info") if vm.paired else
            el("p", "With the browser extension paired, one click in its popup sends a results page here. ",
               el("a", "Pair the extension", href="/settings#extension"), ".", class_="note"))
    return section("Paste results", form, hint, id="paste",
                   lede="Found something? Copy the whole results page and paste it here. jobwatch keeps the job links, opens "
                        "each on the employer's own job board, and adds the real postings to your jobs.")


def _result(r: PasteResult) -> Markup:
    figures = tally([Tally("Jobs found", fig(r.found), "/jobs?sort=newest&view=all" if r.found else ""),
                     Tally("New to you", fig(r.new), "/jobs?sort=newest" if r.new else ""),
                     Tally("Dead links", fig(len(r.dead), bool(r.dead))),
                     Tally("No posting date", fig(r.age_unknown))], "Result of the last paste")
    dead = None
    if r.dead:
        cols = (Column("Company"), Column("Role"), Column("Link", mono=True))
        rows = [(d.company or el("span", "not stated", class_="is-missing"), d.title or el("span", "not stated", class_="is-missing"),
                 el("span", d.url, class_="search__url")) for d in r.dead]
        dead = join([el("h3", "Links that no longer work", class_="search__sub"),
                     ledger(cols, rows, "Dead links from the last paste"),
                     el("p", "For each of these jobwatch also looked for the role on the company's own careers page; anything it "
                             "found there is counted above.", class_="note")])
    unknown = (el("p", tpl("{n} {what} no posting date on the company's board. They are kept; check the date on the posting.",
                           n=fig(r.age_unknown), what=_plural(r.age_unknown, "job has", "jobs have")), class_="note")
               if r.age_unknown else None)
    notes = el("ul", [el("li", n) for n in r.notes], class_="disc-notes", aria_label="Notes") if r.notes else None
    return section("Last pasted results", figures, unknown, dead, notes, id="paste-result",
                   eyebrow=("Checked at " + r.when) if r.when else "")


def render(ctx: Ctx, vm: SearchVM) -> Markup:
    head = page_head(TITLE, eyebrow="Find more jobs",
                     lede="Search engines know about postings that job boards do not list. Open a search, then paste what you "
                          "find and jobwatch checks every job on the company's own board.")
    search = section("Search the web", el("p", YOUR_BROWSER, class_="search__prose"), _choices(vm), _links(vm),
                     el("p", COARSE, class_="note"), id="links")
    body = join([head, _boards(vm), search, _paste(ctx, vm), _result(vm.result) if vm.result else None])
    return document(ctx, TITLE, body, active="/search", heading=False)
