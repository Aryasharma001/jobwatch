"""The fit meter: ten ticks, round(score/10) of them on, tier colour, numeric score in mono. No hooks."""
from __future__ import annotations

from typing import Optional

from ..html import Markup, el

FIT_TIERS = ("strong", "stretch", "other")
TIER_WORDS = {"strong": "strong", "stretch": "stretch", "other": "other", "excluded": "not engineering"}
FIT_WORDS = ((90, "excellent fit"), (80, "strong fit"), (70, "good fit"))


def fit_word(tier: str, score: Optional[float] = None) -> str:
    """Lower-case fit word for screen readers and the job page: the band of a strong-tier score, else the tier word."""
    if tier == "strong" and isinstance(score, (int, float)) and not isinstance(score, bool):
        return next((w for floor, w in FIT_WORDS if score >= floor), FIT_WORDS[-1][1])
    return TIER_WORDS.get(tier, tier or "other")


def ticks_on(score: Optional[float]) -> int:
    """Half-up rounding of score/10, clamped to 0..10 (Python's round() would turn 85 into 8)."""
    if score is None:
        return 0
    s = max(0.0, min(100.0, float(score)))
    return int(s / 10 + 0.5)


def fit_meter(score: Optional[float], tier: str = "other") -> Markup:
    """<span class="fit fit--tier" role="img" aria-label="Fit 87 of 100, strong"> ticks + score."""
    css_tier = tier if tier in FIT_TIERS else "other"
    word = fit_word(tier, score)
    valid = isinstance(score, (int, float)) and not isinstance(score, bool)
    if valid:
        value = int(max(0.0, min(100.0, float(score))) + 0.5)
        label = "Fit %d of 100, %s" % (value, word)
        shown = str(value)
    else:
        value, label, shown = None, "Fit not scored", "--"
    on = ticks_on(value)
    ticks = el("span", [el("span", class_="on" if i < on else None) for i in range(10)], class_="fit__ticks", aria_hidden="true")
    return el("span", ticks, el("span", shown, class_="fit__score", aria_hidden="true"),
              class_="fit fit--" + css_tier, role="img", aria_label=label)
