"""Figures: stat, inline SVG sparkline and funnel, and the dashboard briefing sentence.

Hooks: stat(count_key=K) puts data-count="K" on the value (live.js keeps new_today | strong_total | needs_you | total | applied fresh).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from ..html import Markup, classes, el, join


def _num(value: float) -> str:
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def sparkline(values: Sequence[float], label: str, width: int = 96, height: int = 24) -> Markup:
    """<svg class="spark" role="img"> polyline with a dot on the last value. Fewer than two values render a flat rule."""
    pts = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    pad = 2.0
    if len(pts) < 2:
        pts = (pts or [0.0]) * 2
    lo, hi = min(pts), max(pts)
    span = hi - lo or 1.0
    step = (width - 2 * pad) / (len(pts) - 1)
    coords = []
    for i, v in enumerate(pts):
        y = height - pad - (v - lo) / span * (height - 2 * pad) if hi != lo else height / 2
        coords.append((pad + i * step, y))
    points = " ".join("%s,%s" % (_num(x), _num(y)) for x, y in coords)
    last_x, last_y = coords[-1]
    return el("svg", el("title", label), el("polyline", points=points, class_="spark__line"),
              el("circle", cx=_num(last_x), cy=_num(last_y), r="2", class_="spark__dot"),
              class_="spark", role="img", viewBox="0 0 %d %d" % (width, height), width=str(width), height=str(height))


def stat(label: str, value: object, hint: str = "", href: str = "", spark: Optional[Markup] = None,
         count_key: str = "", signal: bool = False) -> Markup:
    """Label (mono small-caps), value (display serif, tabular), hint line, optional sparkline. Linked when href is set."""
    body = [el("span", label, class_="stat__label"),
            el("span", "" if value is None else str(value), class_="stat__value", data_count=count_key or None),
            spark,
            el("span", hint, class_="stat__hint") if hint else None]
    cls = classes("stat", signal and "stat--signal", href and "stat--link")
    if href:
        return el("a", body, href=href, class_=cls)
    return el("div", body, class_=cls)


def stats(*items: Markup) -> Markup:
    """A ruled row of stats."""
    return el("div", list(items), class_="stats")


@dataclass(frozen=True)
class FunnelStep:
    label: str
    count: int
    href: str = ""


def funnel(steps: Sequence[FunnelStep], title: str = "From found to submitted") -> Markup:
    """Ruled list of steps with an inline SVG of proportional bars beside it (found > strong > queued > submitted)."""
    counts = [max(0, int(s.count)) for s in steps]
    top = max(counts) if counts else 0
    rows, bars = [], []
    for i, (step, n) in enumerate(zip(steps, counts)):
        name = el("a", step.label, href=step.href) if step.href else el("span", step.label)
        rows.append(el("li", name, el("span", str(n), class_="funnel__count"), class_="funnel__step"))
        w = (n / top * 100.0) if top else 0.0
        y = i * 10 + 3
        bars.append(el("rect", x="0", y=str(y), width="100", height="4", class_="funnel__track"))
        if n:
            bars.append(el("rect", x="0", y=str(y), width=_num(max(w, 0.8)), height="4",
                           class_=classes("funnel__bar", i == len(steps) - 1 and "funnel__bar--last")))
    summary = ", ".join("%s %d" % (s.label, n) for s, n in zip(steps, counts)) or "No data yet"
    chart = el("svg", el("title", "%s: %s" % (title, summary)), bars, class_="funnel__chart", role="img",
               viewBox="0 0 100 %d" % max(10, 10 * len(steps)), preserveAspectRatio="none")
    return el("figure", el("figcaption", title, class_="funnel__title"), el("ol", rows, class_="funnel__steps"), chart,
              class_="funnel")


def fig(value: object, signal: bool = False) -> Markup:
    """A figure inside running text: mono, tabular; signal=True for things that need the user."""
    return el("strong", "" if value is None else str(value), class_=classes("fig", signal and "fig--signal"))


def briefing(sentence: Markup, actions: Sequence[Markup] = (), note: str = "") -> Markup:
    """One serif sentence built from real data (use tpl() + fig()), an optional note and 1-2 primary actions."""
    return el("div", el("p", sentence, class_="briefing__text"),
              el("p", note, class_="briefing__note") if note else None,
              el("div", join(actions), class_="briefing__actions") if actions else None,
              class_="briefing")
