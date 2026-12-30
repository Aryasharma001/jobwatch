"""ui/shell.py document() and ui/gallery.py: full pages through the lint, the section 7 hooks, hostile data."""
from __future__ import annotations

import re
import unittest

from jobwatch.web.ui import gallery, shell
from jobwatch.web.ui.components import section
from jobwatch.web.ui.context import Ctx
from jobwatch.web.ui.html import Markup, el

from .lint import assert_clean_page, assert_no_injection, hostile, lint


def page(**ctx_over) -> str:
    opts = dict(token="tok123", path="/jobs", needs_count=0, last_alert_id=41)
    opts.update(ctx_over)
    c = Ctx(**opts)
    return shell.document(c, "Jobs", section("Results", el("p", "Body")))


class ShellTest(unittest.TestCase):
    def test_clean_page(self):
        assert_clean_page(page())
        assert_clean_page(page(flash="Saved.", flash_kind="ok", needs_count=4))

    def test_head_contract(self):
        out = page()
        self.assertTrue(out.startswith("<!doctype html>\n<html lang=\"en\" data-theme=\"auto\">"))
        for needle in ("<title>Jobs - jobwatch</title>", '<meta name="csrf" content="tok123">', '<meta name="last-alert" content="41">',
                       '<meta name="color-scheme" content="light dark">', '<script src="/static/js/theme-boot.js"></script>',
                       '<link rel="stylesheet" href="/static/app.css">', '<script type="module" src="/static/js/main.js"></script>'):
            self.assertIn(needle, out)
        self.assertLess(out.index("theme-boot.js"), out.index("app.css"))

    def test_favicon_is_the_served_svg_not_an_empty_data_url(self):
        out = page()
        self.assertIn('<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">', out)
        self.assertNotIn("data:,", out)
        out = shell.document(Ctx(asset=lambda n: "/static/" + n + "?v=abc"), "T", Markup(""))
        self.assertIn('<link rel="icon" href="/static/favicon.svg?v=abc" type="image/svg+xml">', out)

    def test_asset_urls_come_from_ctx(self):
        out = shell.document(Ctx(asset=lambda n: "/static/" + n + "?v=abc"), "T", Markup(""))
        self.assertIn('href="/static/app.css?v=abc"', out)
        self.assertIn('src="/static/js/main.js?v=abc"', out)

    def test_body_hooks(self):
        out = page(needs_count=3)
        body = out[out.index("<body>"):]
        self.assertTrue(body.startswith('<body>\n<a class="skip" href="#main">Skip to content</a>'))
        for hook in ('<nav class="rail" aria-label="Main">', 'id="main"', 'data-region="main"', 'id="toasts"', 'aria-live="polite"',
                     'id="sound-bar"', "data-theme-toggle", "data-theme-label", "data-sound-toggle", "data-sound-label",
                     "data-sound-test", '<dialog id="palette"', "data-palette-input", "data-palette-list", 'id="palette-list"',
                     '<dialog id="shortcuts"', '<dialog id="confirm"', "data-confirm-text", "data-confirm-yes",
                     "data-confirm-cancel", "data-live", "data-live-dot", "data-live-text", "data-countdown",
                     "data-assist-prompt"):
            self.assertIn(hook, out, hook)
        self.assertEqual(out.count("data-live "), 1, "exactly one live block per page")
        self.assertRegex(out, r'<div id="sound-bar" class="sound-bar" hidden>')
        self.assertRegex(out, r'<section id="assist-prompt" class="assist-prompt" data-assist-prompt aria-live="polite" hidden')
        self.assertNotIn("data-needs-count", out, "no Needs you badge any more")

    def test_theme_toggle_says_it_is_the_theme(self):
        out = page()
        self.assertRegex(out, r'data-theme-toggle aria-label="Theme: System\. Change theme"')
        self.assertIn('<span class="tool__label" data-theme-label>Theme: System</span>', out)
        self.assertNotRegex(out, r'data-theme-label>Auto<', "the bare word Auto reads as the apply mode")

    def test_active_nav(self):
        out = page(path="/applications")
        self.assertEqual(out.count('aria-current="page"'), 1)
        self.assertIn('href="/applications" class="rail__link" title="Applied" aria-current="page"', out)
        self.assertEqual([href for href, *_rest in shell.NAV], ["/", "/companies", "/applications", "/profile", "/settings"])
        for path, href in (("/", "/"), ("/?family=backend", "/"), ("/job/12", "/"), ("/companies", "/companies"),
                           ("/applications", "/applications"), ("/applied.csv", ""), ("/profile", "/profile"),
                           ("/settings/extension/pair", "/settings"), ("/setup", "/settings"), ("/diagnostics", "/settings"),
                           ("/nope", ""), ("/needs-you", ""), ("/last-night", "")):
            self.assertEqual(shell.active_href(path), href, path)
        jobs = shell.document(Ctx(path="/job/3"), "Job", Markup(""))
        self.assertIn('href="/" class="rail__link" title="Jobs" aria-current="page"', jobs)
        self.assertNotIn("rail__link--more", jobs, "five places, no More menu")

    def test_heading_flag(self):
        self.assertEqual(lint(shell.document(Ctx(), "T", Markup(""), heading=False)).count("expected exactly one <h1>, found 0"), 1)
        self.assertIn('<h1 class="page-head__title">T</h1>', shell.document(Ctx(), "T", Markup("")))

    def test_hostile_context(self):
        h = hostile
        c = Ctx(token=h("tok"), path=h("path"), flash=h("flash"), flash_kind=h("kind"), needs_count=2,
                status={"scheduler": {"state": "checking", "what": h("what"), "progress": [h("a"), 2]},
                        "applying": {"current": None}, "network": {"ok": False, "message": h("net")}})
        out = shell.document(c, h("title"), Markup(el("p", h("body"))))
        assert_no_injection(out)
        assert_clean_page(out)
        self.assertIn("<title>title &lt;script&gt;", out)


class GalleryTest(unittest.TestCase):
    def test_gallery_is_a_clean_page(self):
        out = gallery.gallery(Ctx(token="t", path="/_design"))
        self.assertIsInstance(out, str)
        assert_clean_page(out)
        self.assertEqual(out.count("data-live "), 1)
        for name in ("fit--strong", "stamp--signal", "wire__row--new", "ledger", "funnel", "briefing", "empty", "sweep--error",
                     "flash--warn", "chip-bar", "choices--grid", "index", "dialog"):
            self.assertIn(name, out)

    def test_gallery_links_only_to_example_domains(self):
        out = gallery.gallery(Ctx())
        hosts = set(re.findall(r'href="https?://([^/"]+)', out))
        self.assertEqual(hosts, {"example.com"})

if __name__ == "__main__":
    unittest.main()
