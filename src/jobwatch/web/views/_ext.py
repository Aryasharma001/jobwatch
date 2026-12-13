"""The browser extension in the UI: the per-job "Send to extension" control (Needs you, job detail) and the Settings section
(pair, revoke, what it reads). The pairing code is shown once, right after it was minted; the token never reaches HTML.

Forms: POST /job/<id>/extension and /job/<id>/extension/cancel (field next), POST /settings/extension/pair and
/settings/extension/revoke. All are form[data-enhance] except pairing, whose answer must be read in full.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..ui.components import button, meta_list, post_form, section, stamp
from ..ui.context import Ctx
from ..ui.html import Markup, el, join

WAITING = "Waiting for the extension"
DISCLOSURE = ("The extension only acts on jobs you send it from here. On those pages it reads the application form's fields, "
              "fills them with your answers from this app, and sends the form's questions and the outcome back here. On a search "
              "results page it reads the result links only when you press its Send this results page button. It talks only to "
              "jobwatch on this computer, never to another server.")
BROWSERS = "It works in Chrome and Edge only."


@dataclass(frozen=True)
class ExtState:
    paired: bool = False
    queued: bool = False          # the job id is in the extension's queue
    blocked: str = ""             # the job's site is never automated (its display name)


@dataclass(frozen=True)
class ExtensionVM:
    paired: bool = False
    origin: str = ""              # the pinned chrome-extension:// origin
    paired_at: str = ""
    code: str = ""                # only on the first page after minting
    code_until: str = ""          # "14:15"


def _when(iso: str) -> str:
    return str(iso or "")[:16].replace("T", " ")


def send_control(ctx: Ctx, job_id: int, st: ExtState, next_url: str) -> Markup:
    """Send to extension, Waiting + Cancel, or a disabled button with the reason."""
    base = "/job/%d/extension" % job_id
    if st.queued:
        return el("div", stamp(WAITING, "signal"),
                  post_form(ctx, base + "/cancel", "Cancel", next_url, kind="ghost", icon_name="x"),
                  class_="ext-send ext-send--queued")
    if st.blocked or not st.paired:
        why_id = "ext-why-%d" % job_id
        why = ("jobwatch never automates %s. Open the posting and apply there." % st.blocked if st.blocked else
               join([Markup("Pair the extension first, in "), el("a", "Settings, Browser extension", href="/settings#extension"),
                     Markup(".")]))
        return el("div", button("Send to extension", size="sm", icon_name="play", disabled=True, aria_describedby=why_id),
                  el("p", why, class_="ext-send__why", id=why_id), class_="ext-send ext-send--off")
    return el("div", post_form(ctx, base, "Send to extension", next_url, icon_name="play"), class_="ext-send")


def settings_section(ctx: Ctx, vm: ExtensionVM) -> Markup:
    if vm.paired:
        state = meta_list([("Status", stamp("Paired", "ok")), ("Since", el("span", _when(vm.paired_at) or "unknown", class_="mono")),
                           ("Extension", el("span", vm.origin or "unknown", class_="mono ext-origin"))])
        acts = el("div", post_form(ctx, "/settings/extension/pair", "Pair again", "/settings", size="md", icon_name="refresh",
                                   enhance=False),
                  post_form(ctx, "/settings/extension/revoke", "Revoke", "/settings", kind="danger", size="md", icon_name="x",
                            confirm="Revoke the extension? It stops working until you pair it again."),
                  class_="actions")
    else:
        state = meta_list([("Status", stamp("Not paired", "muted"))])
        acts = el("div", post_form(ctx, "/settings/extension/pair", "Pair extension", "/settings", kind="primary", size="md",
                                   icon_name="play", enhance=False), class_="actions")
    code = None
    if vm.code:
        steps = el("ol", el("li", "Open the jobwatch extension's popup in Chrome or Edge."),
                   el("li", "Enter this code there."),
                   el("li", "The code works once, for 10 minutes%s." % (" (until %s)" % vm.code_until if vm.code_until else "")),
                   class_="ext-code__steps")
        code = el("div", el("p", "Pairing code", class_="ext-code__label", id="ext-code-label"),
                  el("p", vm.code, class_="ext-code__value", aria_labelledby="ext-code-label"), steps,
                  class_="ext-code", role="status")
    return section("Browser extension", state, code, acts,
                   el("p", DISCLOSURE, class_="settings__prose"), el("p", BROWSERS, class_="note"),
                   id="extension", eyebrow="Optional",
                   lede="The extension fills application forms in your own browser for jobs you send it, and can hand a search "
                        "results page to jobwatch with one click.")
