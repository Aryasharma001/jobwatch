"""Stamps (rectangular mono small-caps chips) for tier, verdict, application status and job state, plus count badges.

Variants: .stamp--strong | stretch | other | signal | ok | muted. Hooks: count_badge(hook="needs") emits [data-needs-count].
"""
from __future__ import annotations

from typing import Optional

from ..html import Markup, classes, el

STAMP_VARIANTS = ("strong", "stretch", "other", "signal", "ok", "muted")

TIER_LABELS = {"strong": "Strong fit", "stretch": "Stretch", "other": "Other SDE job", "excluded": "Not engineering"}
# Inside the strong tier (score 70-100) the label says how good the fit is. Stretch is 40-69.
FIT_BANDS = ((90, "Excellent fit"), (80, "Strong fit"), (70, "Good fit"))
STRETCH_NOTE = "applied automatically unless your profile says strong fits only"
AUTO_TITLE = "jobwatch can fill this form"   # the Auto chip: what jobwatch can do, not a promise that it applies
TIER_VARIANT = {"strong": "strong", "stretch": "stretch", "other": "other", "excluded": "muted"}

VERDICT_LABELS = {"auto": "Auto", "assist": "You click Submit", "alert": "Apply yourself"}
VERDICT_VARIANT = {"auto": "ok", "assist": "", "alert": "signal"}
VERDICT_NOTES = {"auto": "jobwatch can fill and submit this form when every required answer is known.",
                 "assist": "jobwatch fills the form in your browser; you read it and click Submit.",
                 "alert": "jobwatch cannot fill this site. You get the alert and the link, and you apply yourself."}

STATUS_LABELS = {"QUEUED": "Queued", "STALLED": "Stalled", "NEEDS_HUMAN": "Needs you", "FILLED": "Filled, not sent",
                 "SUBMITTED": "Submitted", "UNCONFIRMED": "Not confirmed", "ERROR": "Error", "NO_BROWSER": "No browser",
                 "SKIPPED": "Skipped", "NOT_INTERESTED": "Not interested"}
STATUS_VARIANT = {"QUEUED": "muted", "STALLED": "stretch", "NEEDS_HUMAN": "signal", "FILLED": "signal", "SUBMITTED": "ok", "UNCONFIRMED": "stretch",
                  "ERROR": "signal", "NO_BROWSER": "stretch", "SKIPPED": "muted", "NOT_INTERESTED": "muted"}

STATE_LABELS = {"new": "New", "seen": "Seen", "saved": "Saved", "applied_manually": "Applied", "dismissed": "Not interested"}
STATE_VARIANT = {"new": "signal", "seen": "muted", "saved": "", "applied_manually": "ok", "dismissed": "muted"}


def stamp(text: str, variant: str = "", title: str = "", extra_class: str = "") -> Markup:
    """<span class="stamp stamp--variant">TEXT</span>. Empty text renders nothing."""
    if not text:
        return Markup("")
    if variant and variant not in STAMP_VARIANTS:
        raise ValueError("unknown stamp variant: %r" % variant)
    return el("span", text, class_=classes("stamp", variant and "stamp--" + variant, extra_class), title=title or None)


def fit_label(tier: str, score: Optional[float] = None) -> str:
    """The fit word for a tier and score: strong-tier jobs are Excellent fit (90+), Strong fit (80-89) or Good fit (70-79); the
    other tiers keep their tier label."""
    if tier == "strong" and isinstance(score, (int, float)) and not isinstance(score, bool):
        for floor, label in FIT_BANDS:
            if score >= floor:
                return label
        return FIT_BANDS[-1][1]
    return TIER_LABELS.get(tier, tier or "")


def tier_stamp(tier: str, score: Optional[float] = None) -> Markup:
    """Fit label, with the score appended for scored tiers ("Excellent fit 91"). Stretch says when it is applied automatically."""
    label = fit_label(tier, score)
    if isinstance(score, (int, float)) and not isinstance(score, bool) and tier in ("strong", "stretch", "other"):
        label = "%s %d" % (label, int(score))
    return stamp(label, TIER_VARIANT.get(tier, "muted"), title=STRETCH_NOTE.capitalize() if tier == "stretch" else "")


def verdict_stamp(verdict: str, reason: str = "") -> Markup:
    """How applying works for this job (auto / assist / alert). Unknown verdicts render nothing."""
    if verdict not in VERDICT_LABELS:
        return Markup("")
    return stamp(VERDICT_LABELS[verdict], VERDICT_VARIANT[verdict], title=AUTO_TITLE + (": " + reason if reason else "")
                 if verdict == "auto" else reason)


def verdict_note(verdict: str, reason: str = "") -> Markup:
    """Block form for the job detail: stamp, what it means, and the stored reason."""
    if verdict not in VERDICT_LABELS:
        return Markup("")
    reason_line = el("p", reason, class_="verdict__reason") if reason else None
    return el("div", verdict_stamp(verdict), el("p", VERDICT_NOTES[verdict], class_="verdict__text"), reason_line,
              class_=classes("verdict", "verdict--" + verdict))


PRACTICE_LABEL = "Practice fill"                         # a FILLED row of practice mode: nothing was sent
FILLED_WAITING_LABEL = "Filled, waiting for you to submit"
MARKED_LABEL = "Marked applied by you"                   # a SUBMITTED row jobwatch did not submit: never "confirmed"


def status_label(status: str, note: str = "") -> str:
    """The words of one application row (status and note) by its counts bucket: a practice fill, a form waiting for your Submit
    click and a job you marked as applied each have their own; the other statuses STATUS_LABELS."""
    from .... import counts
    bucket = counts.bucket_of({"status": status, "note": note}) if status in ("FILLED", "SUBMITTED") else ""
    return {"practice": PRACTICE_LABEL, "filled_waiting": FILLED_WAITING_LABEL,
            "marked_by_you": MARKED_LABEL}.get(bucket) or STATUS_LABELS.get(status, status)


def status_stamp(status: str, note: Optional[str] = None) -> Markup:
    """Application status. UNCONFIRMED never reads as submitted. With the row's note (status_label): a practice fill reads
    "Practice fill" (muted: nothing was sent), a SUBMITTED row you marked "Marked applied by you"."""
    if not status:
        return Markup("")
    if note is None:
        return stamp(STATUS_LABELS.get(status, status), STATUS_VARIANT.get(status, "muted"))
    label = status_label(status, note)
    return stamp(label, "muted" if label == PRACTICE_LABEL else STATUS_VARIANT.get(status, "muted"))


def state_stamp(state: str) -> Markup:
    """Job state the user set (saved, applied, not interested). New/seen are shown by the wire margin bar instead."""
    if state not in ("saved", "applied_manually", "dismissed"):
        return Markup("")
    return stamp(STATE_LABELS[state], STATE_VARIANT[state])


def count_badge(n: int, hook: str = "") -> Markup:
    """Small signal count. hook="needs" adds data-needs-count (JS keeps it fresh); hidden when 0."""
    try:
        value = max(0, int(n))
    except (TypeError, ValueError):
        value = 0
    return el("span", str(value), class_="count", data_needs_count=hook == "needs" or None, hidden=value == 0)
