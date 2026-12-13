"""WCAG 2.2 AA contrast for the Ledger tokens, light and dark, computed from tokens.css (OKLCH -> sRGB in the test)."""
from __future__ import annotations

import math
import re
import unittest
from pathlib import Path
from typing import Dict, Tuple

TOKENS = Path(__file__).resolve().parents[3] / "src" / "jobwatch" / "web" / "static" / "css" / "tokens.css"
OKLCH = r"oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*\)"
LIGHT_DARK = re.compile(r"--([a-z0-9-]+):\s*light-dark\(\s*" + OKLCH + r"\s*,\s*" + OKLCH + r"\s*\)")
Color = Tuple[float, float, float]

TEXT_BG = ("paper", "surface", "sunken", "signal-wash")
TEXT_FG = ("ink", "ink-2", "ink-3", "signal", "fit-strong", "fit-stretch")
UI_BG = ("paper", "surface", "sunken")


def _lch(groups: Tuple[str, ...]) -> Color:
    l, pct, c, h = groups
    return (float(l) / 100 if pct else float(l), float(c), float(h))


def _linear_srgb(l: float, c: float, h: float) -> Tuple[float, float, float]:
    a, b = c * math.cos(math.radians(h)), c * math.sin(math.radians(h))
    l_ = l + 0.3963377774 * a + 0.2158037573 * b
    m_ = l - 0.1055613458 * a - 0.0638541728 * b
    s_ = l - 0.0894841775 * a - 1.2914855480 * b
    lc, mc, sc = l_ ** 3, m_ ** 3, s_ ** 3
    return (4.0767416621 * lc - 3.3077115913 * mc + 0.2309699292 * sc,
            -1.2684380046 * lc + 2.6097574011 * mc - 0.3413193965 * sc,
            -0.0041960863 * lc - 0.7034186147 * mc + 1.7076147010 * sc)


def to_linear_srgb(color: Color) -> Tuple[float, float, float]:
    """OKLCH to linear sRGB, gamut-mapped like CSS Color 4: keep lightness and hue, reduce chroma until it fits."""
    l, c, h = color
    rgb = _linear_srgb(l, c, h)
    if all(-1e-6 <= v <= 1 + 1e-6 for v in rgb):
        return tuple(min(1.0, max(0.0, v)) for v in rgb)
    lo, hi = 0.0, c
    for _ in range(40):
        mid = (lo + hi) / 2
        if all(-1e-6 <= v <= 1 + 1e-6 for v in _linear_srgb(l, mid, h)):
            lo = mid
        else:
            hi = mid
    return tuple(min(1.0, max(0.0, v)) for v in _linear_srgb(l, lo, h))


def luminance(color: Color) -> float:
    r, g, b = to_linear_srgb(color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: Color, b: Color) -> float:
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def load() -> Dict[str, Dict[str, Color]]:
    text = TOKENS.read_text(encoding="utf-8")
    out: Dict[str, Dict[str, Color]] = {"light": {}, "dark": {}}
    for m in LIGHT_DARK.finditer(text):
        g = m.groups()
        out["light"][g[0]] = _lch(g[1:5])
        out["dark"][g[0]] = _lch(g[5:9])
    return out


class ContrastTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = load()

    def test_conversion_sanity(self):
        self.assertAlmostEqual(luminance((1.0, 0, 0)), 1.0, places=3)
        self.assertAlmostEqual(luminance((0.0, 0, 0)), 0.0, places=6)
        self.assertAlmostEqual(contrast((1.0, 0, 0), (0.0, 0, 0)), 21.0, places=1)
        # oklch(62.8% .2577 29.23) is sRGB red: luminance .2126
        self.assertAlmostEqual(luminance((0.62796, 0.25768, 29.2339)), 0.2126, places=2)

    def test_all_tokens_parsed(self):
        for scheme in ("light", "dark"):
            for name in TEXT_BG + TEXT_FG + ("rule", "rule-strong"):
                self.assertIn(name, self.t[scheme], (scheme, name))

    def test_body_text_pairs(self):
        for scheme, t in self.t.items():
            for fg in TEXT_FG:
                for bg in TEXT_BG:
                    with self.subTest(scheme=scheme, fg=fg, bg=bg):
                        self.assertGreaterEqual(contrast(t[fg], t[bg]), 4.5)

    def test_inverted_text(self):
        for scheme, t in self.t.items():
            with self.subTest(scheme=scheme):
                self.assertGreaterEqual(contrast(t["paper"], t["ink"]), 4.5)      # primary button, selected chip
                self.assertGreaterEqual(contrast(t["paper"], t["signal"]), 4.5)   # needs-you count badge

    def test_ui_boundaries_and_focus(self):
        for scheme, t in self.t.items():
            for fg in ("rule-strong", "signal", "fit-strong", "fit-stretch", "ink-3", "ink"):
                for bg in UI_BG:
                    with self.subTest(scheme=scheme, fg=fg, bg=bg):
                        self.assertGreaterEqual(contrast(t[fg], t[bg]), 3.0)
            self.assertGreaterEqual(contrast(t["signal"], t["signal-wash"]), 3.0)

    def test_fallback_block_matches_light_values(self):
        text = TOKENS.read_text(encoding="utf-8")
        block = text[text.index("@supports not"):]
        for name, (l, c, h) in self.t["light"].items():
            m = re.search(r"--%s:\s*%s;" % (re.escape(name), OKLCH), block)
            self.assertIsNotNone(m, name)
            self.assertEqual(_lch(m.groups()), (l, c, h), name)


if __name__ == "__main__":
    unittest.main()
