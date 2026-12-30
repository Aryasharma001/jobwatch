"""The jobwatch extension in the UI: the install steps and the one-click Connect (Setup, step 1), and the Settings section
(connect, the code to type into the extension's popup, revoke). The pairing code is shown once, right after it was made; the
token never reaches HTML.

Forms: POST /settings/extension/pair and /settings/extension/revoke. Hooks: [data-ext-connect] on the Connect form (assist.js
pairs in one click when the extension is on the page; without it the form posts and the code is shown), [data-ext-status] where
assist.js writes what happened.
"""
from __future__ import annotations

from dataclasses import dataclass

from ...ext.pairing import CODE_TTL_S
from ..ui.components import button, csrf, hidden, meta_list, post_form, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el

DISCLOSURE = ("The extension acts only on the application tabs it opens when you press Assisted apply. There it reads the form's "
              "fields, types in your answers from this app, and tells jobwatch when you press Submit and what the confirmation "
              "page says. It never presses Submit. It talks only to jobwatch on this computer, never to another server.")
BROWSERS = "It works in Chrome and Edge."
EXT_PORT = 8765                 # extension/manifest.json: the only jobwatch address its page bridge runs on
PORT_NOTE = ("The jobwatch extension works only when jobwatch runs on port %(ext)d. This page is on port %(port)s, so the "
             "posting opens in a new tab and your answers show here to copy.")
INSTALL_STEPS = (
    ("Open ", el("code", "chrome://extensions"), " in a new Chrome tab (type it in the address bar)."),
    ("Turn on ", el("strong", "Developer mode"), " (the switch at the top right)."),
    ("Click ", el("strong", "Load unpacked"), " and choose the ", el("code", "extension"),
     " folder inside your jobwatch folder."),
    ("Come back to this tab, reload it, and press ", el("strong", "Connect"), "."),
)


@dataclass(frozen=True)
class ExtensionVM:
    paired: bool = False
    origin: str = ""              # the pinned chrome-extension:// origin
    paired_at: str = ""
    code: str = ""                # only on the first page after minting
    code_until: str = ""          # "14:15"
    health: str = ""              # engine.ext_health text: "Extension last seen 4 min ago"
    port_note: str = ""           # PORT_NOTE when this page is not on EXT_PORT


def port_line(note: str) -> Markup:
    return el("p", note, class_="note ext-port", role="note") if note else Markup("")


def _when(iso: str) -> str:
    return str(iso or "")[:16].replace("T", " ")


def install_steps() -> Markup:
    return el("ol", [el("li", *step) for step in INSTALL_STEPS], class_="ext-steps")


def connect_form(ctx: Ctx, vm: ExtensionVM, back: str) -> Markup:
    """Connect: one click with the extension on the page (assist.js), else a plain POST that shows a code to type in its popup."""
    label = "Connect again" if vm.paired else "Connect"
    return el("form", csrf(ctx), hidden("next", back),
              button(label, kind="secondary" if vm.paired else "primary", type_="submit", icon_name="play"),
              el("p", "", class_="ext-status note", data_ext_status=True, role="status"),
              method="post", action="/settings/extension/pair", class_="inline-form ext-connect", data_ext_connect=True)


def code_box(vm: ExtensionVM) -> Markup:
    if not vm.code:
        return Markup("")
    until = " (until %s)" % vm.code_until if vm.code_until else ""
    steps = el("ol", el("li", "Open the jobwatch extension's popup in Chrome (the puzzle piece, then jobwatch)."),
               el("li", "Type this code there."),
               el("li", "The code works once, for %d minutes%s." % (CODE_TTL_S // 60, until)), class_="ext-code__steps")
    return el("div", el("p", "Connection code", class_="ext-code__label", id="ext-code-label"),
              el("p", vm.code, class_="ext-code__value", aria_labelledby="ext-code-label"), steps,
              class_="ext-code", role="status")


def state_list(vm: ExtensionVM) -> Markup:
    if not vm.paired:
        return meta_list([("Status", stamp("Not connected", "muted"))])
    rows = [("Status", stamp("Connected", "ok")), ("Since", el("span", _when(vm.paired_at) or "unknown", class_="mono")),
            ("Extension", el("span", vm.origin or "unknown", class_="mono ext-origin"))]
    if vm.health:
        rows.append(("Last heard", el("span", vm.health)))
    return meta_list(rows)


def settings_section(ctx: Ctx, vm: ExtensionVM) -> Markup:
    revoke = (post_form(ctx, "/settings/extension/revoke", "Disconnect", "/settings", kind="danger", size="md", icon_name="x",
                        confirm="Disconnect the extension? Assisted apply then opens the posting and shows your answers to copy, "
                                "until you connect it again.") if vm.paired else None)
    return section("jobwatch extension", state_list(vm), port_line(vm.port_note), code_box(vm),
                   el("div", connect_form(ctx, vm, "/settings#extension"), revoke, class_="actions"),
                   el("details", el("summary", "How to add it to Chrome"), install_steps(), class_="ext-install"),
                   el("p", DISCLOSURE, class_="settings__prose"), el("p", BROWSERS, class_="note"),
                   id="extension", eyebrow="Optional",
                   lede="With the extension, Assisted apply opens the application in a new tab next to jobwatch and types your "
                        "details in. You check them and press Submit yourself.")
