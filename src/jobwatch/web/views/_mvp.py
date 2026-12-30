"""Small pieces several pages share: the status note as a page shows it, the Copy answers button and the line that says what Setup
still needs."""
from __future__ import annotations

import re
from typing import Any, Optional, Sequence

from ..ui.components import link_button, notice
from ..ui.html import Markup, el

_SHOT_RX = re.compile(r"screenshot: [^;\n<>\"]*?\.(?:png|jpe?g)", re.I)
_PATH_RX = re.compile(r"(?:\b[A-Za-z]:\\|(?<![\w.:/])/(?=[^\s/]+/[^\s/]+/))[^\s;,\"'<>()]*")
# Old data from lanes jobwatch no longer has (sending applications without you, the job sites you logged in to in its own
# window, answers from your own model, the overnight runs) stays in the data folder but is never shown: these are its words.
_OLD_WORDS = re.compile(r"\bAI (?:model|key|answers?|provider)|\bauto[ -]?(?:mode|appl\w*|submit\w*)|\bfor Auto\b|"
                        r"\bautomat(?:ic|ically)\b|\bby (?:itself|themselves)\b|\bsign(?:ed|s)?[ -]?(?:in|out)\b|overnight|"
                        r"last night|\bawake\b|\bsitting\b|applying (?:hours|paused|resumed|again|looks stalled)|"
                        r"daily limit reached|\bpacing\b|apply watchdog|application\(s\) released", re.I)
_OLD_SITES = re.compile(r"\b(?:LinkedIn|Naukri|Indeed|Instahyre|Wellfound|Cutshort)\b", re.I)
OLD_LOG_KINDS = frozenset(("queued", "started", "released", "not_sent", "blocked", "skipped"))   # the old apply queue's steps
OLD_STATUSES = frozenset(("QUEUED", "STALLED", "NO_BROWSER", "SKIPPED"))                       # nothing works on these now


def old_event(message: Any) -> bool:
    """An events-log line of a lane jobwatch no longer has (Settings, Recent events leaves it out)."""
    text = str(message or "")
    return bool(_OLD_WORDS.search(text) or _OLD_SITES.search(text))


def old_log_entry(kind: Any, text: Any) -> bool:
    """An application-log entry of a lane jobwatch no longer has. A confirmation is the site's own words and always stays."""
    kind = str(kind or "")
    return kind in OLD_LOG_KINDS or (kind != "confirmation" and bool(_OLD_WORDS.search(str(text or ""))))


def note_text(note: Any) -> str:
    """A status note as a page shows it: a screenshot path becomes "screenshot taken" and any other path on this computer "a
    file on this computer", so no page shows the account's folders."""
    text = _SHOT_RX.sub("screenshot taken", str(note or ""))
    return _PATH_RX.sub("a file on this computer", text)


def copy_button(text: str, label: str = "Copy answers", id: Optional[str] = None) -> Markup:
    """A button that puts `text` on the clipboard (modules/copy.js); the text is also there to select by hand."""
    return el("span", el("button", el("span", label, class_="btn__label"), type="button", class_="btn btn--sm",
                         data_copy=True),
              el("textarea", text, readonly=True, rows="6", class_="control copy__text", aria_label=label), class_="copy", id=id)


def setup_needed(missing: Sequence[str]) -> Optional[Markup]:
    """What Setup still needs; those questions wait for you in each form until it is filled."""
    if not missing:
        return None
    text = "Setup is not finished: %s. Until it is, those questions wait for you in each form. " % ", ".join(missing)
    return notice(Markup("") + text + link_button("/setup", "Finish Setup", "primary", "sm"), "warn")
