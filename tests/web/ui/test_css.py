"""CSS bundle and icon sprite checks: manifest, layers, class coverage, !important, Ledger rules, sprite completeness."""
from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Set

from jobwatch.web.ui import gallery, shell
from jobwatch.web.ui.components import ICON_NAMES
from jobwatch.web.ui.context import Ctx
from jobwatch.web.ui.html import Markup

from .test_components import all_hostile_renders

STATIC = Path(__file__).resolve().parents[3] / "src" / "jobwatch" / "web" / "static"
CSS = STATIC / "css"
LAYERS = "@layer reset, tokens, base, layout, components, pages, utilities;"
# classes created at runtime by static/js (toast.js, live.js, palette): they must be styled too
JS_CLASSES = ("toast", "toast--loud", "toast--soft", "toast--ok", "toast--info", "toast--warn", "toast__title", "toast__msg",
              "toast__link", "toast__close", "toast__undo", "toast__undo-btn", "alert", "alert--loud", "alert--soft", "alert__when", "alert__title", "alert__msg",
              "palette__item", "palette__label", "palette__hint", "palette__empty", "pathcheck", "stamp--ok", "stamp--signal",
              "stamp--muted", "sweep--waiting", "sweep--checking", "sweep--applying", "sweep--paused", "sweep--error",
              "assist-prompt__item", "assist-prompt__text", "btn--primary", "btn--ghost", "btn--sm", "inline-form", "actions")


def manifest() -> List[str]:
    return [ln.strip() for ln in (CSS / "manifest.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def bundle() -> str:
    return "\n".join((CSS / p).read_text(encoding="utf-8") for p in manifest())


def expected_layer(path: str) -> str:
    if path.startswith("components/"):
        return "components"
    if path.startswith("pages/"):
        return "pages"
    return {"print.css": "utilities"}.get(path, path[:-4])


def drop_block(text: str, opener: str) -> str:
    """Remove every block that starts with `opener` (brace-matched)."""
    while opener in text:
        start = text.index(opener)
        depth, i = 0, text.index("{", start)
        while True:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        text = text[:start] + text[i + 1:]
    return text


class _Classes(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: Set[str] = set()

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k == "class" and v:
                self.found.update(v.split())

    handle_startendtag = handle_starttag


def kit_classes() -> Set[str]:
    p = _Classes()
    p.feed(gallery.gallery(Ctx(token="t")))
    p.feed(shell.document(Ctx(path="/settings", flash="x", flash_kind="warn", needs_count=2), "T", Markup("")))
    for _name, out in all_hostile_renders():
        p.feed(out)
    return p.found


class ManifestTest(unittest.TestCase):
    def test_files_exist_once_and_all_listed(self):
        files = manifest()
        self.assertEqual(len(files), len(set(files)))
        for f in files:
            self.assertTrue((CSS / f).is_file(), f)
            self.assertNotIn("..", f)
        on_disk = {str(p.relative_to(CSS)) for p in CSS.rglob("*.css")}
        self.assertEqual(on_disk, set(files), "every css file is in the manifest")

    def test_layer_order_first_line(self):
        first = (CSS / manifest()[0]).read_text(encoding="utf-8").splitlines()[0].strip()
        self.assertEqual(first, LAYERS)

    def test_every_file_wraps_its_layer(self):
        declared = set(LAYERS[len("@layer "):-1].replace(" ", "").split(","))
        for f in manifest():
            text = strip_comments((CSS / f).read_text(encoding="utf-8"))
            with self.subTest(file=f):
                self.assertIn("@layer %s {" % expected_layer(f), text)
                for name in re.findall(r"@layer\s+([a-z-]+)\s*\{", text):
                    self.assertIn(name, declared)
                self.assertEqual(text.count("{"), text.count("}"), "balanced braces")

    def test_important_only_in_utilities_and_reduced_motion(self):
        for f in manifest():
            if f == "utilities.css":
                continue
            text = drop_block(strip_comments((CSS / f).read_text(encoding="utf-8")), "@media (prefers-reduced-motion: reduce)")
            self.assertNotIn("!important", text, f)
        util = drop_block(strip_comments((CSS / "utilities.css").read_text(encoding="utf-8")), "@media (prefers-reduced-motion")
        self.assertIn("!important", util)

    def test_reduced_motion_and_forced_colors_supported(self):
        b = bundle()
        self.assertIn("@media (prefers-reduced-motion: reduce)", b)
        self.assertIn("@media (forced-colors: active)", b)
        self.assertIn("@view-transition", b)
        self.assertIn("@starting-style", b)
        self.assertIn("light-dark(", b)
        self.assertIn("@container stage", b)
        self.assertIn("@media print", b)


class LedgerRulesTest(unittest.TestCase):
    def setUp(self):
        self.css = strip_comments(bundle())

    def test_no_external_resources(self):
        for bad in ("@import", "@font-face", "url(http", "url(//", "googleapis"):
            self.assertNotIn(bad, self.css)

    def test_radii_small(self):
        for value in re.findall(r"border-radius:\s*([^;]+);", self.css):
            for px in re.findall(r"(\d+(?:\.\d+)?)px", value):
                self.assertTrue(float(px) <= 6 or float(px) == 999, value)

    def test_shadows_only_the_overlay_token(self):
        for value in re.findall(r"box-shadow:\s*([^;]+);", self.css):
            self.assertEqual(value.strip(), "var(--shadow)")
        tokens = (CSS / "tokens.css").read_text(encoding="utf-8")
        self.assertIn("--shadow: 0 12px 32px oklch(20% .02 55 / .18);", tokens)

    def test_no_decorative_gradients_or_raw_colours(self):
        for f in manifest():
            if f in ("print.css", "tokens.css"):
                continue
            text = strip_comments((CSS / f).read_text(encoding="utf-8"))
            with self.subTest(file=f):
                if f != "components/field.css":          # the select caret is two hard-stop gradients
                    self.assertNotIn("gradient(", text)
                self.assertNotRegex(text, r"#[0-9a-fA-F]{3,8}\b")
                self.assertNotRegex(text, r"\b(rgb|rgba|hsl|hsla)\(")


def rule_body(text: str, selector: str) -> str:
    """The declarations of the first top-level-looking rule whose selector is exactly `selector` (brace-matched), or ''."""
    m = re.search(r"(?m)^\s*%s\s*\{" % re.escape(selector), text)
    if not m:
        return ""
    depth, i = 0, m.end() - 1
    start = i
    while True:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
        i += 1


class PolishRulesTest(unittest.TestCase):
    """Regressions found while polishing: each of these was visibly wrong in a screenshot before it was fixed."""

    def test_rail_tool_icon_pairs_are_toggled_in_the_components_layer(self):
        # .icon (components layer) makes every svg inline-block; a display:none in the earlier layout layer can never hide it,
        # which showed the sun and the moon (and sound on and off) side by side.
        layout = strip_comments((CSS / "layout.css").read_text(encoding="utf-8"))
        icon = strip_comments((CSS / "components" / "icon.css").read_text(encoding="utf-8"))
        for cls in ("tool__moon", "tool__off", "tool__sun", "tool__on"):
            self.assertNotIn(cls, layout)
            self.assertIn(cls, icon)

    def test_ledger_wrap_is_the_containing_block_of_its_hidden_labels(self):
        # absolutely positioned .visually-hidden spans in cells escaped the scrolling wrapper and widened the whole page
        body = rule_body(strip_comments((CSS / "components" / "ledger.css").read_text(encoding="utf-8")), ".ledger-wrap")
        self.assertRegex(body, r"position:\s*relative")
        self.assertRegex(body, r"overflow-x:\s*auto")

    def test_no_class_is_ruled_at_top_level_in_two_page_files(self):
        # .results was defined by the jobs page (a count row) and again by the companies page (a list) and the second leaked
        # into the first
        owner = {}
        for f in manifest():
            if not f.startswith("pages/") or f == "pages/gallery.css":
                continue
            text = strip_comments((CSS / f).read_text(encoding="utf-8"))
            for sel in re.findall(r"(?m)^  (\.[a-z][a-z0-9_-]*)\s*(?:\{|,)", text):
                if sel in owner and owner[sel] != f:
                    self.fail("%s is ruled in %s and %s" % (sel, owner[sel], f))
                owner[sel] = f

    def test_durations_come_from_tokens(self):
        times = re.compile(r"(?<![\w.-])\d*\.?\d+m?s\b")
        for f in manifest():
            if f in ("tokens.css", "utilities.css"):
                continue
            text = strip_comments((CSS / f).read_text(encoding="utf-8"))
            with self.subTest(file=f):
                self.assertEqual(times.findall(text), [], "use --dur, --dur-slow, --dur-panel, --dur-press or --dur-pulse")
        tokens = strip_comments((CSS / "tokens.css").read_text(encoding="utf-8"))
        for name in ("dur", "dur-slow", "dur-panel"):
            ms = int(re.search(r"--%s:\s*(\d+)ms;" % name, tokens).group(1))
            self.assertTrue(150 <= ms <= 220, "%s is %dms" % (name, ms))

    def test_reduced_motion_reaches_the_pseudo_elements_that_animate(self):
        text = strip_comments((CSS / "utilities.css").read_text(encoding="utf-8"))
        block = text[text.index("@media (prefers-reduced-motion: reduce)"):]
        for needle in ("*, *::before, *::after", "::backdrop {", "details::details-content {"):
            self.assertIn(needle, block)
        # kept apart from the universal rule: one selector a browser does not know would drop the whole rule
        self.assertNotIn("::details-content", block.split("}")[0])

    def test_disclosure_animation_is_progressive(self):
        text = strip_comments((CSS / "components" / "disclosure.css").read_text(encoding="utf-8"))
        self.assertIn("@supports selector(::details-content)", text)
        self.assertIn("allow-discrete", text)

    def test_wire_reflows_by_its_container_and_the_jobs_list_is_one(self):
        wire = strip_comments((CSS / "components" / "wire.css").read_text(encoding="utf-8"))
        self.assertIn("@container (max-width: 760px)", wire)
        self.assertNotIn("@container stage", wire)
        jobs = strip_comments((CSS / "pages" / "jobs.css").read_text(encoding="utf-8"))
        self.assertRegex(rule_body(jobs, ".jobs-md__list"), r"container:\s*joblist\s*/\s*inline-size")


class ClassCoverageTest(unittest.TestCase):
    def test_every_emitted_class_is_styled(self):
        css = strip_comments(bundle())
        missing = sorted(c for c in kit_classes() if not re.search(r"\.%s(?![\w-])" % re.escape(c), css))
        self.assertEqual(missing, [], "classes emitted by the kit with no rule in the bundle")

    def test_js_created_classes_are_styled(self):
        css = strip_comments(bundle())
        missing = [c for c in JS_CLASSES if not re.search(r"\.%s(?![\w-])" % re.escape(c), css)]
        self.assertEqual(missing, [])


class SpriteTest(unittest.TestCase):
    def test_sprite_has_every_icon_drawn_consistently(self):
        root = ET.parse(str(STATIC / "icons.svg")).getroot()
        ns = "{http://www.w3.org/2000/svg}"
        symbols = {s.get("id"): s for s in root.iter(ns + "symbol")}
        self.assertEqual(set(symbols), {"i-" + n for n in ICON_NAMES})
        for sid, s in symbols.items():
            with self.subTest(icon=sid):
                self.assertEqual(s.get("viewBox"), "0 0 16 16")
                self.assertEqual(s.get("stroke-width"), "1.5")
                self.assertEqual(s.get("stroke-linecap"), "round")
                self.assertEqual(s.get("stroke"), "currentColor")
                self.assertEqual(s.get("fill"), "none")
                self.assertTrue(list(s), "has shapes")
                for child in s.iter():
                    self.assertNotIn("style", child.attrib)
                    self.assertIn(child.get("fill"), (None, "none"))

    def test_icons_used_by_kit_exist(self):
        html = gallery.gallery(Ctx())
        for name in re.findall(r"icons\.svg#i-([a-z-]+)", html):
            self.assertIn(name, ICON_NAMES)


if __name__ == "__main__":
    unittest.main()
