"""Error pages (403, 404, 500) and a generic message page in the Ledger shell. No hooks.

They render from the Ctx alone and never touch the store, so the server can show a styled page even when the database or the
engine is broken: a bare `Ctx(token=..., asset=...)` is enough (the rail then shows the idle sweep state and no counts).
"""
from __future__ import annotations

from ..ui.components import link_button, page_head
from ..ui.context import Ctx
from ..ui.html import Markup, el, join
from ..ui.shell import document

NOT_FOUND = "That page does not exist."
FORBIDDEN_FORM = "This form has expired or did not come from jobwatch. Reload the page and try again."
SERVER_ERROR = "Something went wrong on our side. The details are in Settings, Recent events."


def message_page(ctx: Ctx, title: str, message: str, eyebrow: str = "", back_href: str = "/",
                 back_label: str = "Back to the dashboard") -> Markup:
    """A page with one heading, one message and one way back."""
    body = join([page_head(title, eyebrow=eyebrow),
                 el("div", el("p", message), class_="prose"),
                 el("div", link_button(back_href, back_label, icon_name="dashboard"), class_="actions")])
    return document(ctx, title, body, active="", heading=False)


def error_page(ctx: Ctx, code: int, message: str) -> Markup:
    """"Error <code>" with the message and a link back to the dashboard (the legacy error page's content)."""
    return message_page(ctx, "Error %d" % int(code), message, eyebrow="HTTP %d" % int(code))
