"""The page shell (spec section 7): head, skip link, rail, stage with main#main, toasts, sound bar and the three dialogs.

Hooks emitted: <meta name="csrf">, <meta name="last-alert">, nav.rail a[href] (aria-current="page" on the active one),
[data-needs-count], the [data-live] sweep block (see components/sweep.py), main#main[data-region="main"], #toasts
(aria-live polite), #sound-bar (hidden), [data-theme-toggle] > [data-theme-label], [data-sound-toggle] > [data-sound-label],
[data-sound-test], dialog#palette > input[data-palette-input] + ul[data-palette-list], dialog#shortcuts,
dialog#confirm > [data-confirm-text] + [data-confirm-yes]. The shortcuts button opens its dialog natively through
commandfor/command (invoker commands), so it needs no script.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

from .components.buttons import post_form
from .components.feedback import flash
from .components.icons import icon
from .components.layout import page_head
from .components.stamps import count_badge
from .components.sweep import sweep
from .context import Ctx
from .html import Markup, classes, el, join, tpl

# (href, label, icon, in the bottom bar): the four places; every other page is listed under Settings, Advanced (MORE_PAGES)
NAV: Sequence[Tuple[str, str, str, bool]] = (
    ("/", "Today", "dashboard", True),
    ("/matches", "Matches", "jobs", True),
    ("/applications", "Applications", "applications", True),
    ("/settings", "Settings", "settings", True),
)
# (href, label, what it is) of the pages kept outside the navigation, in Settings, Advanced
MORE_PAGES: Sequence[Tuple[str, str, str]] = (
    ("/setup", "Setup", "Your browser, resume, target roles and the facts forms ask for."),
    ("/needs-you", "Needs you", "Every question and check that waits for you."),
    ("/jobs", "All jobs", "Every job found, with filters."),
    ("/dashboard", "Full dashboard", "Every number in one place."),
    ("/companies", "Companies", "Your watchlist and the companies jobwatch checks."),
    ("/last-night", "Last night", "What happened during the last applying period."),
    ("/before-tonight", "Before tonight", "What to answer before the next applying period."),
    ("/search", "Search", "Job board searches and pasted links."),
    ("/profile", "Profile & answers", "Everything jobwatch knows about you, and your saved answers."),
    ("/welcome", "How it works", "What jobwatch does, step by step."),
)
# the place each other page belongs to
ALIASES = {"/job": "/matches", "/jobs": "/matches", "/leads": "/matches", "/search": "/matches", "/needs-you": "/applications",
           "/dashboard": "/", "/start": "/", "/last-night": "/", "/before-tonight": "/", "/companies": "/settings",
           "/profile": "/settings", "/onboarding": "/settings", "/setup": "/settings", "/welcome": "/settings",
           "/ai-answers": "/settings", "/diagnostics": "/settings"}

SHORTCUTS = (
    (("j", "↓"), "Next item"), (("k", "↑"), "Previous item"), (("Enter",), "Open the selected item"),
    (("s",), "Save or unsave the selected job"), (("d",), "Mark the selected job not interested, or restore it"), (("/",), "Search"),
    (("?",), "Show these shortcuts"), (("Ctrl K", "⌘ K"), "Command palette"), (("Esc",), "Close a dialog"),
)

_HEAD = """<!doctype html>
<html lang="en" data-theme="auto">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - jobwatch</title>
<meta name="color-scheme" content="light dark">
<meta name="csrf" content="{token}">
<meta name="last-alert" content="{last_alert}">
<link rel="icon" href="{icon}" type="image/svg+xml">
<script src="/static/js/theme-boot.js"></script>
<link rel="stylesheet" href="{css}">
<script type="module" src="{js}"></script>
</head>
"""


def active_href(path: str) -> str:
    """Nav href to highlight for a request path: exact match, then the longest prefix, then known aliases."""
    p = (path or "/").split("?", 1)[0].split("#", 1)[0] or "/"
    if p == "/":
        return "/"
    best = ""
    for href, _label, _icon, _main in NAV:
        if href != "/" and (p == href or p.startswith(href + "/")) and len(href) > len(best):
            best = href
    if best:
        return best
    for prefix, href in ALIASES.items():
        if p == prefix or p.startswith(prefix + "/"):
            return href
    return ""


def _link(href: str, label: str, glyph: str, current: bool, needs: int, cls: str) -> Markup:
    badge = count_badge(needs, hook="needs") if href == "/applications" else None     # Waiting for you is in Applications
    return el("a", icon(glyph), el("span", label, class_="rail__label"), badge, href=href, class_=cls, title=label,
              aria_current="page" if current else None)


def rail(ctx: Ctx, active: str) -> Markup:
    items = []
    for href, label, glyph, main in NAV:
        items.append(el("li", _link(href, label, glyph, href == active, ctx.needs_count, "rail__link"),
                        class_=classes("rail__item", not main and "rail__item--extra")))
    tools = el("div",
               el("button", icon("sun", extra_class="tool__sun"), icon("moon", extra_class="tool__moon"),
                  el("span", "Theme: System", class_="tool__label", data_theme_label=True),
                  type="button", class_="tool", data_theme_toggle=True, aria_label="Theme: System. Change theme",
                  title="Colour theme of this page: system, light or dark"),
               el("button", icon("sound", extra_class="tool__on"), icon("sound-off", extra_class="tool__off"),
                  el("span", "Sound: on", class_="tool__label", data_sound_label=True),
                  type="button", class_="tool", data_sound_toggle=True, aria_pressed="true", title="Alert sound"),
               el("button", icon("play"), el("span", "Test sound", class_="tool__label"),
                  type="button", class_="tool", data_sound_test=True, title="Play a test alert"),
               el("button", icon("help"), el("span", "Shortcuts", class_="tool__label"),
                  type="button", class_="tool", commandfor="shortcuts", command="show-modal", title="Keyboard shortcuts"),
               class_="rail__tools")
    mark = el("a", el("span", "jobwatch", class_="rail__word"), el("span", "jw", class_="rail__mono", aria_hidden="true"),
              el("span", class_="rail__dot", aria_hidden="true"), href="/", class_="rail__mark")
    return el("nav", mark, el("ul", items, class_="rail__nav"),
              el("div", sweep(ctx.status, "rail"), tools, class_="rail__foot"),
              class_="rail", aria_label="Main")


def _kbd(keys: Sequence[str]) -> Markup:
    return join((el("kbd", k) for k in keys), Markup(' <span class="keys__or">or</span> '))


def dialogs() -> Markup:
    close = el("form", el("button", icon("x"), el("span", "Close", class_="visually-hidden"), class_="btn btn--ghost btn--icon",
                          value="close", title="Close"), method="dialog", class_="dialog__close")
    palette = el("dialog",
                 el("div",
                    el("label", "Jump to a page or run a command", for_="palette-input", class_="visually-hidden"),
                    el("div", icon("search"),
                       el("input", id="palette-input", type="text", class_="palette__input", data_palette_input=True,
                          autocomplete="off", spellcheck="false", placeholder="Jump to a page or run a command",
                          role="combobox", aria_controls="palette-list", aria_expanded="true", aria_autocomplete="list"),
                       class_="palette__bar"),
                    el("ul", id="palette-list", class_="palette__list", data_palette_list=True, role="listbox",
                       aria_label="Commands"),
                    el("p", el("kbd", "↑"), " ", el("kbd", "↓"), " move ", el("kbd", "Enter"), " run ",
                       el("kbd", "Esc"), " close", class_="dialog__foot"),
                    class_="palette"),
                 id="palette", class_="dialog dialog--palette", aria_label="Command palette")
    rows = [join([el("dt", _kbd(keys)), el("dd", what)]) for keys, what in SHORTCUTS]
    shortcuts = el("dialog",
                   el("div", el("h2", "Keyboard shortcuts", id="shortcuts-title", class_="dialog__title"), close,
                      class_="dialog__head"),
                   el("dl", rows, class_="keys"),
                   id="shortcuts", class_="dialog", aria_labelledby="shortcuts-title")
    confirm = el("dialog",
                 el("form",
                    el("h2", "Please confirm", id="confirm-title", class_="dialog__title"),
                    el("p", "Are you sure?", class_="dialog__text", data_confirm_text=True),
                    el("div", el("button", "Cancel", class_="btn", value="cancel", data_confirm_cancel=True),
                       el("button", "Yes, continue", class_="btn btn--primary", value="yes", data_confirm_yes=True),
                       class_="dialog__actions"),
                    method="dialog"),
                 id="confirm", class_="dialog dialog--confirm", aria_labelledby="confirm-title")
    return join([palette, shortcuts, confirm])


def _undo(ctx: Ctx) -> Optional[Markup]:
    if not ctx.flash_undo:
        return None
    action, fields = ctx.flash_undo
    return post_form(ctx, action, "Undo", kind="ghost", icon_name="refresh", fields=fields)


def document(ctx: Ctx, title: str, body: Markup, active: Optional[str] = None, heading: bool = True) -> Markup:
    """Full HTML page. heading=True renders page_head(title) as the h1; pass False when body brings its own page_head()."""
    current = active_href(ctx.path if active is None else active) if active != "" else ""     # a page path maps to its place
    head = tpl(_HEAD, title=title, token=ctx.token, last_alert=str(int(ctx.last_alert_id or 0)),
               css=ctx.asset("app.css"), js=ctx.asset("js/main.js"), icon=ctx.asset("favicon.svg"))
    main = el("main", flash(ctx.flash, ctx.flash_kind, _undo(ctx)), page_head(title) if heading else None, body,
              id="main", class_="main", data_region="main", tabindex="-1")
    sound_bar = el("div", icon("sound"),
                   el("p", "Browsers keep a tab silent until you click it. Click anywhere on this page once to hear alerts."),
                   id="sound-bar", class_="sound-bar", hidden=True)
    app = el("div", rail(ctx, current), el("div", sound_bar, main, class_="stage"), class_="app")
    toasts = el("div", id="toasts", class_="toasts", aria_live="polite")
    skip = el("a", "Skip to content", class_="skip", href="#main")
    return Markup(head + tpl("<body>\n{skip}\n{app}\n{toasts}\n{dialogs}\n</body>\n</html>\n",
                             skip=skip, app=app, toasts=toasts, dialogs=dialogs()))
