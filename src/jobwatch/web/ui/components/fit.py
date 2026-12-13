"""The fit meter: ten ticks, round(score/10) of them on, tier colour, numeric score in mono. No hooks."""
from __future__ import annotations

from typing import Optional

from ..html import Markup, el

FIT_TIERS = ("strong", "stretch", "other")
TIER_WORDS = {"strong": "strong", "stretch": "stretch", "other": "other", "excluded": "not engineering"}


def ticks_on(score: Optional[float]) -> int:
    """Half-up rounding of score/10, clamped to 0..10 (Python's round() would turn 85 into 8)."""
    if score is None:
        return 0
    s = max(0.0, min(100.0, float(score)))
    return int(s / 10 + 0.5)


def fit_meter(score: Optional[float], tier: str = "other") -> Markup:
    """<span class="fit fit--tier" role="img" aria-label="Fit 87 of 100, strong"> ticks + score."""
    css_tier = tier if tier in FIT_TIERS else "other"
    word = TIER_WORDS.get(tier, tier or "other")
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
