"""Pieces the four places share: a fold (a closed group the page keeps out of the way), the one tag of a job, the Copy answers
button and the line that says what Setup still needs."""
from __future__ import annotations

import re
from typing import Any, Optional, Sequence, Tuple

from ..ui.components import icon, link_button, notice, stamp
from ..ui.html import Markup, el

TAG_VARIANT = {"Auto apply": "ok", "Manual": "muted", "Checking": "", "Waiting for Setup": "stretch"}
CHECKING_WHY = "jobwatch reads the description first, then decides whether Auto may apply."
PAUSED_WHY = "Paused: it goes when you resume."
AUTO_WAITS = "Auto is waiting for Setup: finish it to start applying."
_SHOT_RX = re.compile(r"screenshot: [^;\n<>\"]*?\.(?:png|jpe?g)", re.I)
_PATH_RX = re.compile(r"(?:\b[A-Za-z]:\\|(?<![\w.:/])/(?=[^\s/]+/[^\s/]+/))[^\s;,\"'<>()]*")


def note_text(note: Any) -> str:
    """A status note as a page shows it: a screenshot path becomes "screenshot taken" and any other path on this computer "a
    file on this computer", so no page shows the account's folders."""
    text = _SHOT_RX.sub("screenshot taken", str(note or ""))
    return _PATH_RX.sub("a file on this computer", text)


def setup_waits(missing: Sequence[str]) -> str:
    """What an Auto profile with Setup incomplete does (engine.setup_gap: nothing is applied), and what Setup still needs."""
    return AUTO_WAITS + (" Still needed: %s." % ", ".join(missing) if missing else "")
BUCKETS: Sequence[Tuple[str, str]] = (("applied", "Applied with proof"), ("sent_unconfirmed", "Sent, no confirmation seen"),
                                      ("waiting", "Waiting for you"), ("manual", "Manual"), ("failed", "Failed"))


def fold(title: str, note: str, *body: object, id: Optional[str] = None, open_: bool = False) -> Markup:
    """details.fold: a quiet heading row that opens the rest."""
    summary = el("summary", icon("chevron-right"), el("span", el("span", title, class_="fold__title"),
                                                      el("span", note, class_="fold__note") if note else None,
                                                      class_="fold__text"), class_="fold__summary")
    return el("details", summary, el("div", list(body), class_="fold__body"), class_="fold", id=id, open=open_)


def tag(text: str, why: str = "") -> Markup:
    """The one tag of a match: Auto apply, Needs N answers, Checking, Waiting for Setup or Manual."""
    return stamp(text, TAG_VARIANT.get(text, "stretch" if text.startswith("Needs") else ""), title=why)


def copy_button(text: str, label: str = "Copy answers", id: Optional[str] = None) -> Markup:
    """A button that puts `text` on the clipboard (modules/copy.js); the text is also there to select by hand."""
    return el("span", el("button", el("span", label, class_="btn__label"), type="button", class_="btn btn--secondary btn--sm",
                         data_copy=True),
              el("textarea", text, readonly=True, rows="4", class_="control copy__text", aria_label=label), class_="copy", id=id)


def setup_needed(missing: Sequence[str], mode: str = "review") -> Optional[Markup]:
    """What Setup still needs. In Auto mode nothing is applied until it is complete; in Review mode Auto cannot be switched on."""
    if not missing:
        return None
    text = (setup_waits(missing) + " " if mode == "auto" else
            "Setup is not finished: %s. Until it is, Auto cannot be switched on; Review fills forms and you press Submit. "
            % ", ".join(missing))
    return notice(Markup("") + text + link_button("/setup", "Finish Setup", "primary", "sm"), "warn")
