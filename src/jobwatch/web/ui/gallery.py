"""Design gallery: every component and variant on one page, rendered through the real shell. Fictional data only."""
from __future__ import annotations

from .components import (AlertItem, ChipLink, Choice, Column, FunnelStep, ICON_NAMES, Row, SweepView, WireJob, actions,
                         alert_feed, briefing, button, check, chip, chip_bar, choices, domain_chips, empty, external_link,
                         field, fieldset, fig, fit_meter, flash, form_actions, funnel, icon, ledger, link_button, meta_list,
                         meter, notice, page_head, page_index, path_check, post_form, progress_bar, prose, search_field, section, sparkline, stamp,
                         stat, state_stamp, stats, status_stamp, sweep, tally, Tally, tier_stamp, verdict_note, verdict_stamp, wire)
from .components.stamps import STAMP_VARIANTS, STATUS_LABELS
from .context import Ctx
from .html import Markup, el, join, tpl
from .shell import document
from ..views import _resume

SWATCHES = ("paper", "surface", "sunken", "rule", "rule-strong", "ink", "ink-2", "ink-3", "signal", "signal-wash",
            "fit-strong", "fit-stretch", "fit-other")
TYPE_SCALE = (("t-display", "Page title, display serif"), ("t-xl", "1.75rem section lead"), ("t-l", "1.375rem heading"),
              ("t-m", "1.125rem subheading"), ("t-body", "0.9375rem body text, the reading size"),
              ("t-s", "0.8125rem secondary text"), ("t-xs", "0.75rem fine print"), ("t-label", "Mono label, small caps"))


def _tokens() -> Markup:
    sw = [el("li", el("span", class_="swatch__chip swatch--" + name), el("code", "--" + name), class_="swatch") for name in SWATCHES]
    scale = [el("li", el("span", text, class_=cls), el("code", cls), class_="type-row") for cls, text in TYPE_SCALE]
    return join([section("Colour", el("ul", sw, class_="swatches"), level=3, id="g-colour",
                         lede="Paper and ink, hairlines, and one signal colour that only ever means look here."),
                 section("Type", el("ul", scale, class_="type-scale"), level=3, id="g-type"),
                 section("Icons", el("ul", [el("li", icon(n), el("code", n), class_="icon-cell") for n in ICON_NAMES],
                                     class_="icon-grid"), level=3, id="g-icons")])


def _controls(ctx: Ctx) -> Markup:
    btns = actions(button("Primary", "primary"), button("Secondary"), button("Ghost", "ghost"), button("Danger", "danger"),
                   button("With icon", "primary", icon_name="refresh"), button("Disabled", disabled=True),
                   button("Search", "ghost", icon_name="search", icon_only=True))
    small = actions(button("Small primary", "primary", "sm"), button("Small", size="sm", icon_name="plus"),
                    link_button("/jobs", "Link button", "ghost", "sm", icon_name="chevron-right"),
                    external_link("https://example.com/careers/123", "Open posting"),
                    post_form(ctx, "/settings/test-alert", "Send a test alert", "/_design", icon_name="bell",
                              confirm="Send a test alert now?"))
    stamps_row = el("p", [stamp(v.capitalize(), v) for v in STAMP_VARIANTS], stamp("Plain"), class_="row")
    tiers = el("p", tier_stamp("strong", 91), tier_stamp("stretch", 64), tier_stamp("other", 38), tier_stamp("excluded"),
               verdict_stamp("auto"), verdict_stamp("assist"), verdict_stamp("alert", "Workday forms stay with you"), class_="row")
    status_row = el("p", [status_stamp(s) for s in STATUS_LABELS], state_stamp("saved"), state_stamp("applied_manually"),
                    state_stamp("dismissed"), class_="row")
    meters = el("ul", [el("li", fit_meter(s, t)) for s, t in ((100, "strong"), (87, "strong"), (64, "stretch"), (45, "stretch"),
                                                             (21, "other"), (0, "other"), (None, "other"))], class_="fit-list")
    chips_row = el("p", chip("Senior"), chip("Backend"), chip("remote"), chip("asks 5+ yrs"), chip("Fintech", "Matches your background", True),
                   class_="row")
    bar = chip_bar([ChipLink("/applications", "All", True, 41), ChipLink("/applications?status=SUBMITTED", "Submitted", count=12),
                    ChipLink("/applications?status=UNCONFIRMED", "Not confirmed", count=3), ChipLink("/applications?status=ERROR", "Error", count=0)],
                   "Filter by status")
    domains = domain_chips(ctx, ["fintech", "health"], {"fintech": "Fintech & payments", "health": "Health care"}, "/_design")
    return join([section("Buttons", btns, small, level=3, id="g-buttons"),
                 section("Stamps", stamps_row, tiers, status_row, level=3, id="g-stamps"),
                 section("Fit meter", meters, level=3, id="g-fit", lede="Ten ticks; half of a tick rounds up. The number is the score out of 100."),
                 section("Chips", chips_row, bar, domains, level=3, id="g-chips"),
                 section("Verdicts", verdict_note("assist", "Greenhouse form with one free-text question."),
                         verdict_note("alert", "This site does not allow automated filling."), level=3, id="g-verdict")])


def _figures() -> Markup:
    spark = sparkline([3, 5, 4, 8, 6, 9, 14], "New strong fits per day, last 7 days: 3, 5, 4, 8, 6, 9, 14")
    row = stats(stat("New today", 14, "strong and stretch fits", "/jobs?since=1", spark, count_key="new_today"),
                stat("Strong fits", 52, "waiting for a look", "/jobs?tier=strong", count_key="strong_total"),
                stat("Needs you", 3, "answers only you can give", "/needs-you", count_key="needs_you", signal=True),
                stat("Applied today", "4/10", "daily cap from your profile", count_key="applied"))
    steps = funnel([FunnelStep("Found", 220, "/jobs?tier=all"), FunnelStep("Strong", 52, "/jobs?tier=strong"),
                    FunnelStep("Queued", 12), FunnelStep("Submitted", 5, "/applications?status=SUBMITTED")])
    brief = briefing(tpl("Since you last looked, {a} new strong fits arrived and {b} things need you.", a=fig(14), b=fig(3, True)),
                     [link_button("/jobs?tier=strong", "Review strong fits", "primary"), link_button("/needs-you", "Answer 3 questions")],
                     note="Last check 4 minutes ago. Nothing was submitted without a confirmation.")
    queues = tally([Tally("Auto queue", tpl("{w} waiting, {r} running", w=fig(4), r=fig(1)), "/applications?status=QUEUED"),
                    Tally("Needs you", fig(3, True), "/needs-you", signal=True), Tally("Discovery", "last run 14:05, 6 added")],
                   "Queues")
    return join([section("Briefing", brief, level=3, id="g-briefing"),
                 section("Stats and sparkline", row, level=3, id="g-stats"),
                 section("Tally", queues, level=3, id="g-tally"),
                 section("Funnel", steps, level=3, id="g-funnel")])


def _status() -> Markup:
    views = (SweepView("waiting", "Next check in 04:12", "Waiting for the next check", "04:12", "Next check at 14:05. Whole-market sweep in 41:00", "Last check: 3 new jobs"),
             SweepView("checking", "Checking 120 / 312", "Checking the whole market now...", "120 / 312", "Looking for new jobs.", "Last market sweep: 2,140 jobs"),
             SweepView("applying", "Applying...", "Applying: Platform Engineer at Acme Corp", "", "working in your browser (2 more waiting)", ""),
             SweepView("paused", "Paused", "Automatic checking is paused", "", "Press Check now on the dashboard.", ""),
             SweepView("error", "No connection", "No connection: name resolution failed", "", "", ""))
    rail_copies = el("div", [sweep(None, "rail", hooks=False, view=v) for v in views], class_="gallery-rail")
    return join([section("Sweep status, rail", rail_copies, level=3, id="g-sweep-rail"),
                 section("Sweep status, panel", sweep(None, "panel", hooks=False, view=views[1]), level=3, id="g-sweep-panel"),
                 section("Flash and notice", flash("Saved. jobwatch will use these answers from the next application.", "ok"),
                         flash("A sweep is already running.", "info"), flash("Network problem: the board did not answer.", "warn"),
                         notice(tpl("{n} more software jobs are hidden. {a}.", n=fig(38),
                                    a=el("a", "Show all software jobs", href="/jobs?tier=all"))), level=3, id="g-flash"),
                 section("Alerts", alert_feed([AlertItem(2, "14:05", "Senior Backend Engineer at Acme Corp", "Strong fit 91", "/job/2", True),
                                               AlertItem(1, "13:40", "Data Engineer at Northwind Labs", "Stretch 66")]),
                         alert_feed([], label="Empty feed"), level=3, id="g-alerts"),
                 section("Empty state", empty("No jobs match these filters yet.",
                                              "The first check stores the market quietly. Try every software job, or check now.",
                                              link_button("/jobs?tier=all", "Show every software job", "primary")),
                         level=3, id="g-empty")])


def _forms(ctx: Ctx) -> Markup:
    form = el("form",
              fieldset("About you",
                       field("current_title", "Your current role or title", "Software Engineer", placeholder="e.g. Software Engineer"),
                       field("yoe", "Years of experience", "4", kind="number", required=True, min="0", max="60", step="0.5",
                             hint="Half years are fine."),
                       field("email", "Email", "not-an-email", kind="email", error="Enter an address like you@example.com."),
                       field("level", "Level", "senior", kind="select", choices=[("", "any level"), ("mid", "Mid"), ("senior", "Senior")]),
                       field("leads", "Leads", "", kind="textarea", rows=3, placeholder="Cloud Developer at Acme Corp", wide=True),
                       lede="Stored only on this computer."),
              fieldset("Applying",
                       choices("Auto-apply", "auto_mode", [Choice("off", "Off", "Alerts only. You apply yourself."),
                                                           Choice("review", "Review", "jobwatch fills the form; you click Submit."),
                                                           Choice("auto", "Auto", "Submits only when every required answer is known.")],
                               "review"),
                       choices("Areas", "families", [Choice("backend", "Backend"), Choice("data", "Data engineering"),
                                                     Choice("ml", "Machine learning / AI"), Choice("mobile", "Mobile")],
                               ["backend", "data"], kind="checkbox"),
                       check("allow_remote", "Include remote jobs", True, hint="Remote roles in your country."),
                       search_field("q", "", "Search jobs", id="g-search"),
                       field("ans_resume_path", "Full path to your resume (PDF)", "/Users/you/resume.pdf", wide=True,
                             data_check_path=True, describedby="g-path-status"),
                       path_check("missing", "jobwatch only checks that the file exists.", id="g-path-status")),
              el("div", el("p", "Sweep progress", class_="field__label"), progress_bar("Sweep progress", 120, 312),
                 el("p", "Daily cap", class_="field__label"), meter("Applications today", 4, 10, high=8), class_="gallery-bars"),
              form_actions(button("Save", "primary", type_="submit"), button("Cancel", "ghost")),
              method="post", action="/_design", class_="form")
    return join([section("Fields and forms", form, level=3, id="g-forms"), _resume_states(ctx)])


def _resume_states(ctx: Ctx) -> Markup:
    items = (_resume.Suggestion("rule:kafka", "Years of experience with Kafka", "3 years", 0.72,
                                "Built event pipelines on Kafka for 3 years at Acme Corp"),
             _resume.Suggestion("degree", "Highest degree", "B.Tech in Computer Science", 0.6,
                                "B.Tech, Computer Science, Northwind Institute of Technology, 2019"),
             _resume.Suggestion("city", "Current city", "Bengaluru", 0.91, "Test User, Bengaluru, India", False))
    return el("div",
              _resume.settings_section(ctx, _resume.ResumeVM(True, True, items), id="g-resume-list", level=3,
                                       title="Resume suggestions, waiting"),
              _resume.settings_section(ctx, _resume.ResumeVM(True, True, ()), id="g-resume-empty", level=3,
                                       title="Resume suggestions, nothing to confirm"),
              _resume.settings_section(ctx, _resume.ResumeVM(True, False), id="g-resume-none", level=3,
                                       title="Resume suggestions, no resume"),
              class_="stack")


def _data(ctx: Ctx) -> Markup:
    cols = [Column("When", mono=True), Column("Company"), Column("Role"), Column("Fit", numeric=True), Column("Status"),
            Column("Actions", hidden_label=True)]
    rows = [Row(["2026-12-12 14:05", "Acme Corp", el("a", "Senior Backend Engineer", href="/job/2"), "91", status_stamp("SUBMITTED"),
                 external_link("https://example.com/jobs/2", "Posting", kind="ghost")]),
            Row(["2026-12-12 09:12", "Northwind Labs", el("a", "Data Engineer", href="/job/7"), "66", status_stamp("NEEDS_HUMAN"), ""],
                attention=True),
            Row(["2026-12-11 18:40", "Globex Example Systems", el("a", "Platform Engineer", href="/job/9"), "58",
                 status_stamp("UNCONFIRMED"), ""])]
    jobs = [WireJob(2, "Senior Backend Engineer, Payments Platform", "Acme Corp", "Bengaluru", "greenhouse", 91, "strong", "2h",
                    "2026-12-12 14:05", True, "new", "auto", "", "", "https://example.com/jobs/2", (Markup(el("span", "Senior", class_="chip")),)),
            WireJob(7, "Data Engineer", "Northwind Labs", "", "lever", 66, "stretch", "1d", "", False, "saved", "assist",
                    "", "NEEDS_HUMAN", "https://example.com/jobs/7"),
            WireJob(9, "Platform Engineer", "Globex Example Systems", "Remote", "ashby", 38, "other", "34d", "", False,
                    "dismissed", "alert", "Workday", "", "")]
    facts = meta_list([("Company", "Acme Corp"), ("Location", "Bengaluru"), ("Posted", "2026-12-12"), ("Source", "greenhouse")])
    index = page_index([("g-tokens", "Tokens"), ("g-controls", "Controls"), ("g-figures", "Figures"),
                        ("g-status", "Status and feedback"), ("g-form-section", "Forms"), ("g-data", "Data")])
    return join([section("In-page index", index, level=3, id="g-index"),
                 section("Ledger table", ledger(cols, rows, "Recent applications"), level=3, id="g-ledger"),
                 section("Wire", wire(ctx, jobs, "/_design", selected_id=7), level=3, id="g-wire",
                         lede="New jobs carry the margin bar; the selected row is marked; actions show on hover and focus."),
                 section("Facts and prose", facts, prose("A reading block holds at most 62 characters per line, which keeps long "
                                                         "explanations calm.", "Second paragraph."), level=3, id="g-prose")])


def gallery(ctx: Ctx) -> str:
    """The full design gallery page (served at /_design when JOBWATCH_DEV=1)."""
    head = page_head("Design system", eyebrow="Ledger", lede="Every component of the jobwatch kit, in every variant, on real shell chrome.",
                     actions=[link_button("/", "Back to the dashboard", "ghost", icon_name="dashboard")])
    body = join([head,
                 section("Tokens", _tokens(), id="g-tokens"),
                 section("Controls", _controls(ctx), id="g-controls"),
                 section("Figures", _figures(), id="g-figures"),
                 section("Status and feedback", _status(), id="g-status"),
                 section("Forms", _forms(ctx), id="g-form-section"),
                 section("Data", _data(ctx), id="g-data")])
    return str(document(ctx, "Design system", body, active="", heading=False))
