"""Static files: traversal protection, CSS bundle order, ETag/304, gzip, content types, fingerprinted URLs."""
from __future__ import annotations

import gzip
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from jobwatch.web.assets import IMMUTABLE, LAYER_LINE, Assets, accepts_gzip, valid_rel

from tests.web.helpers import WebBase
from tests.web.netutil import fetch


def write(root: Path, rel: str, text: str, mtime=None) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


class AssetsUnit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jobwatch-static-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.a = Assets(self.root)

    def test_valid_rel(self):
        for ok in ("app.js", "js/modules/x.js", "icons.svg", "css/components/btn.css", "a-b_c.d.js"):
            self.assertTrue(valid_rel(ok), ok)
        for bad in ("", "..", "../x", "a/../b", "/etc/passwd", "a//b", ".hidden", "a/.hidden", "a\\b", "a/b/", "%2e%2e/x", "a\x00b",
                    "~/x", "a b", "x" * 300):
            self.assertFalse(valid_rel(bad), bad)

    def test_serves_subdirectories_with_content_types(self):
        write(self.root, "js/modules/x.js", "export const x = 1;\n")
        write(self.root, "icons.svg", "<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        write(self.root, "data.json", "{}")
        (self.root / "f.woff2").write_bytes(b"wOF2\x00\x01")
        for rel, ctype in (("js/modules/x.js", "text/javascript; charset=utf-8"), ("icons.svg", "image/svg+xml"),
                           ("data.json", "application/json; charset=utf-8"), ("f.woff2", "font/woff2")):
            r = self.a.serve(rel, {})
            self.assertEqual((r.status, r.ctype), (200, ctype), rel)
            self.assertEqual(r.headers["Cache-Control"], "no-cache")
        self.assertEqual(self.a.serve("js/modules/x.js", {}).body, b"export const x = 1;\n")

    def test_missing_and_unsafe_names_are_404(self):
        write(self.root, "ok.js", "1")
        for rel in ("nope.js", "js", "../x", "..", ".hidden", "a//b", "a\\b", ""):
            self.assertEqual(self.a.serve(rel, {}).status, 404, rel)
        (self.root / "dir").mkdir()
        self.assertEqual(self.a.serve("dir", {}).status, 404)

    def test_symlinks_may_not_escape_the_root(self):
        outside = Path(tempfile.mkdtemp(prefix="jobwatch-outside-"))
        self.addCleanup(shutil.rmtree, str(outside), True)
        (outside / "secret.txt").write_text("secret")
        write(self.root, "inside.js", "ok")
        try:
            os.symlink(outside / "secret.txt", self.root / "link.txt")
            os.symlink(outside, self.root / "linkdir")
            os.symlink(self.root / "inside.js", self.root / "alias.js")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        self.assertEqual(self.a.serve("link.txt", {}).status, 404)
        self.assertEqual(self.a.serve("linkdir/secret.txt", {}).status, 404)
        self.assertEqual(self.a.serve("alias.js", {}).body, b"ok", "a symlink that stays inside is fine")

    def test_bundle_is_layer_line_then_manifest_files_in_order(self):
        write(self.root, "css/manifest.txt", "# order matters\ntokens.css\n\n  base.css  \n# comment\ncomponents/btn.css\nmissing.css\n")
        write(self.root, "css/tokens.css", "/*t*/")
        write(self.root, "css/base.css", "/*b*/\n")
        write(self.root, "css/components/btn.css", "/*c*/")
        r = self.a.serve("app.css", {})
        self.assertEqual((r.status, r.ctype), (200, "text/css; charset=utf-8"))
        self.assertEqual(r.body.decode(), LAYER_LINE + "\n/*t*/\n/*b*/\n/*c*/\n")
        self.assertTrue(r.body.decode().splitlines()[0].startswith("@layer reset, tokens, base, layout, components, pages, utilities;"))

    def test_manifest_paths_may_be_relative_to_static(self):
        write(self.root, "css/manifest.txt", "css/tokens.css\n")
        write(self.root, "css/tokens.css", "/*t*/")
        self.assertIn("/*t*/", self.a.serve("app.css", {}).body.decode())

    def test_manifest_cannot_read_outside_the_root(self):
        write(self.root.parent, "outside-secret.css", "SECRET")
        self.addCleanup(lambda: (self.root.parent / "outside-secret.css").unlink())
        write(self.root, "css/manifest.txt", "../../outside-secret.css\n/etc/passwd\n")
        self.assertNotIn("SECRET", self.a.serve("app.css", {}).body.decode())

    def test_missing_manifest_gives_an_empty_bundle(self):
        r = self.a.serve("app.css", {})
        self.assertEqual((r.status, r.body.decode()), (200, LAYER_LINE + "\n"))
        self.assertRegex(self.a.url("app.css"), r"^/static/app\.css\?v=[0-9a-f]{8}$")

    def test_bundle_follows_edits_by_mtime(self):
        write(self.root, "css/manifest.txt", "a.css\n")
        f = write(self.root, "css/a.css", "/*one*/", mtime=1_000_000)
        first = self.a.serve("app.css", {})
        url1 = self.a.url("app.css")
        write(self.root, "css/a.css", "/*two*/", mtime=1_000_100)
        second = self.a.serve("app.css", {})
        self.assertIn(b"/*two*/", second.body)
        self.assertNotEqual(first.headers["ETag"], second.headers["ETag"])
        self.assertNotEqual(url1, self.a.url("app.css"))
        write(self.root, "css/manifest.txt", "a.css\nb.css\n", mtime=time.time() + 5)
        write(self.root, "css/b.css", "/*b*/")
        self.assertTrue(self.a.serve("app.css", {}).body.endswith(b"/*two*/\n/*b*/\n"))
        f.unlink()
        self.assertNotIn(b"two", self.a.serve("app.css", {}).body)

    def test_etag_and_304(self):
        write(self.root, "x.js", "console.log(1)")
        r = self.a.serve("x.js", {})
        etag = r.headers["ETag"]
        self.assertRegex(etag, r'^"[0-9a-f]{16}"$')
        for header in (etag, f"W/{etag}", f'"zzz", {etag}', "*"):
            n = self.a.serve("x.js", {"If-None-Match": header})
            self.assertEqual((n.status, n.body, n.headers["ETag"]), (304, b"", etag), header)
        self.assertEqual(self.a.serve("x.js", {"If-None-Match": '"stale"'}).status, 200)
        write(self.root, "x.js", "console.log(2)", mtime=time.time() + 10)
        self.assertEqual(self.a.serve("x.js", {"If-None-Match": etag}).status, 200, "changed content invalidates the ETag")

    def test_gzip_round_trip_and_separate_etag(self):
        text = "body { color: red; }\n" * 200
        write(self.root, "css/manifest.txt", "a.css\n")
        write(self.root, "css/a.css", text)
        plain = self.a.serve("app.css", {})
        gz = self.a.serve("app.css", {"Accept-Encoding": "br, gzip;q=0.8"})
        self.assertEqual(gz.headers["Content-Encoding"], "gzip")
        self.assertEqual(gz.headers["Vary"], "Accept-Encoding")
        self.assertEqual(gzip.decompress(gz.body), plain.body)
        self.assertLess(len(gz.body), len(plain.body))
        self.assertNotEqual(gz.headers["ETag"], plain.headers["ETag"])
        self.assertIs(self.a.serve("app.css", {"Accept-Encoding": "gzip"}).body, gz.body, "compressed bytes are cached")
        self.assertEqual(self.a.serve("app.css", {"Accept-Encoding": "gzip", "If-None-Match": gz.headers["ETag"]}).status, 304)
        self.assertNotIn("Content-Encoding", self.a.serve("app.css", {"Accept-Encoding": "gzip;q=0"}).headers)

    def test_binary_files_are_not_gzipped(self):
        (self.root / "f.woff2").write_bytes(b"x" * 500)
        self.assertNotIn("Content-Encoding", self.a.serve("f.woff2", {"Accept-Encoding": "gzip"}).headers)

    def test_accepts_gzip(self):
        for h, want in (("gzip", True), ("deflate, gzip", True), ("GZIP", True), ("gzip;q=0", False), ("gzip;q=0.5", True),
                        ("identity", False), ("", False), (None, False)):
            self.assertEqual(accepts_gzip(h), want, h)

    def test_url_fingerprint_is_the_content_hash(self):
        write(self.root, "js/main.js", "a")
        u = self.a.url("js/main.js")
        self.assertRegex(u, r"^/static/js/main\.js\?v=[0-9a-f]{8}$")
        self.assertEqual(self.a.url("js/main.js"), u)
        write(self.root, "js/main.js", "b", mtime=time.time() + 10)
        self.assertNotEqual(self.a.url("js/main.js"), u)
        self.assertEqual(self.a.url("/js/main.js").split("?")[0], "/static/js/main.js")
        self.assertEqual(self.a.url("nope.js"), "/static/nope.js", "unknown files get the plain url")
        self.assertEqual(self.a.url("../etc"), "/static/../etc")

    def test_the_current_version_is_kept_for_a_year_anything_else_revalidates(self):
        write(self.root, "css/manifest.txt", "a.css\n")
        write(self.root, "css/a.css", "/*a*/")
        write(self.root, "icons.svg", "<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        for name in ("app.css", "icons.svg"):
            v = self.a.url(name).split("v=")[1]
            r = self.a.serve(name, {}, v)
            self.assertEqual(r.headers["Cache-Control"], IMMUTABLE, name)
            self.assertEqual(self.a.serve(name, {"If-None-Match": r.headers["ETag"]}, v).headers["Cache-Control"], IMMUTABLE)
            for other in ("", "deadbeef", v.upper(), v + "0"):
                self.assertEqual(self.a.serve(name, {}, other).headers["Cache-Control"], "no-cache", (name, other))
        self.assertEqual(IMMUTABLE, "public, max-age=31536000, immutable")
        old = self.a.url("icons.svg").split("v=")[1]
        write(self.root, "icons.svg", "<svg xmlns='http://www.w3.org/2000/svg'><g/></svg>", mtime=time.time() + 10)
        self.assertEqual(self.a.serve("icons.svg", {}, old).headers["Cache-Control"], "no-cache", "an old version is not kept")

    def test_scripts_import_versioned_modules_and_a_change_anywhere_gives_new_urls(self):
        write(self.root, "js/main.js", 'import { a } from "./modules/a.js";\nimport "./modules/side.js";\nexport { a };\n')
        write(self.root, "js/modules/a.js", "import { b } from './b.js';\nexport const a = b;\n")
        write(self.root, "js/modules/b.js", "export const b = 1;\n")
        write(self.root, "js/modules/side.js", "export {};\n")
        before = {n: self.a.url(n) for n in ("js/main.js", "js/modules/a.js", "js/modules/b.js", "js/modules/side.js")}
        main = self.a.serve("js/main.js", {}).body.decode()
        a = self.a.serve("js/modules/a.js", {}).body.decode()
        self.assertIn('from "./modules/a.js?v=%s";' % before["js/modules/a.js"].split("v=")[1], main)
        self.assertIn('import "./modules/side.js?v=%s";' % before["js/modules/side.js"].split("v=")[1], main)
        self.assertIn("from './b.js?v=%s';" % before["js/modules/b.js"].split("v=")[1], a)
        self.assertEqual(self.a.serve("js/modules/b.js", {}).body, b"export const b = 1;\n",
                         "a file without imports is served as is")
        write(self.root, "js/modules/b.js", "export const b = 2;\n", mtime=time.time() + 10)
        after = {n: self.a.url(n) for n in before}
        for n in ("js/main.js", "js/modules/a.js", "js/modules/b.js"):
            self.assertNotEqual(after[n], before[n], "%s reaches the changed file" % n)
        self.assertEqual(after["js/modules/side.js"], before["js/modules/side.js"],
                         "a module that does not reach it keeps its url")
        self.assertIn("b.js?v=%s'" % after["js/modules/b.js"].split("v=")[1], self.a.serve("js/modules/a.js", {}).body.decode())
        v = after["js/modules/a.js"].split("v=")[1]
        self.assertEqual(self.a.serve("js/modules/a.js", {}, v).headers["Cache-Control"], IMMUTABLE)

    def test_import_cycles_end_and_unknown_or_outside_imports_are_left_alone(self):
        write(self.root, "js/a.js",
              'import { b } from "./b.js";\nimport "./missing.js";\nimport "../../outside.js";\nexport const a = 1;\n')
        write(self.root, "js/b.js",
              'import { a } from "./a.js";\nimport x from "https://cdn.example.com/x.js";\nexport const b = 2;\n')
        a, b = self.a.serve("js/a.js", {}).body.decode(), self.a.serve("js/b.js", {}).body.decode()
        self.assertRegex(a, r'from "\./b\.js\?v=[0-9a-f]{8}";')
        self.assertIn('import "./missing.js";', a)
        self.assertIn('import "../../outside.js";', a)
        self.assertRegex(b, r'from "\./a\.js\?v=[0-9a-f]{8}";')
        self.assertIn('"https://cdn.example.com/x.js"', b)
        ua, ub = self.a.url("js/a.js"), self.a.url("js/b.js")
        write(self.root, "js/b.js", 'import { a } from "./a.js";\nexport const b = 3;\n', mtime=time.time() + 10)
        self.assertNotEqual(self.a.url("js/a.js"), ua)
        self.assertNotEqual(self.a.url("js/b.js"), ub)


class AssetsHttp(WebBase):
    def setUp(self):
        super().setUp()
        from jobwatch.web.assets import Assets
        self.root = Path(tempfile.mkdtemp(prefix="jobwatch-static-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        write(self.root, "css/manifest.txt", "tokens.css\nbase.css\n")
        write(self.root, "css/tokens.css", ":root { --a: 1; }\n" * 50)
        write(self.root, "css/base.css", "body { margin: 0; }\n")
        write(self.root, "js/modules/m.js", "export default 1;\n")
        write(self.root, "icons.svg", "<svg xmlns='http://www.w3.org/2000/svg'><symbol id='i-x'/></svg>")
        self.app.assets = Assets(self.root)

    def test_bundle_over_http_with_gzip_and_304(self):
        s, h, body = fetch(self.port, "/static/app.css")
        self.assertEqual((s, h["content-type"]), (200, "text/css; charset=utf-8"))
        self.assertTrue(body.decode().startswith(LAYER_LINE + "\n:root"))
        self.assertTrue(body.decode().endswith("body { margin: 0; }\n"))
        self.assertEqual((h["cache-control"], int(h["content-length"])), ("no-cache", len(body)))
        s2, h2, body2 = fetch(self.port, "/static/app.css", {"Accept-Encoding": "gzip"})
        self.assertEqual((s2, h2["content-encoding"]), (200, "gzip"))
        self.assertEqual(gzip.decompress(body2), body)
        s3, h3, body3 = fetch(self.port, "/static/app.css", {"If-None-Match": h["etag"]})
        self.assertEqual((s3, body3, h3["etag"]), (304, b"", h["etag"]))
        self.assertIn("content-security-policy", h3)

    def test_subdirectory_files_over_http(self):
        s, h, body = fetch(self.port, "/static/js/modules/m.js")
        self.assertEqual((s, h["content-type"], body), (200, "text/javascript; charset=utf-8", b"export default 1;\n"))
        self.assertEqual(fetch(self.port, "/static/icons.svg")[1]["content-type"], "image/svg+xml")
        self.assertEqual(fetch(self.port, "/static/js/modules/m.js?v=abc123")[0], 200, "the ?v= query is ignored")

    def test_traversal_attempts_are_404(self):
        outside = self.root.parent / "outside.txt"
        outside.write_text("SECRET")
        self.addCleanup(outside.unlink)
        paths = ["/static/../outside.txt", "/static/..%2foutside.txt", "/static/%2e%2e/outside.txt", "/static/js/../../outside.txt",
                 "/static/..\\outside.txt", "/static//etc/passwd", "/static/%2fetc/passwd", "/static/.hidden", "/static/js/.x",
                 "/static/js/%2e%2e/%2e%2e/outside.txt", "/static/", "/static/js", "/static/css/../../outside.txt",
                 "/static/....//outside.txt", "/static/%00", "/static/js/modules/", "/static/\\\\host\\share"]
        for p in paths:
            s, _, body = fetch(self.port, p)
            self.assertEqual(s, 404, p)
            self.assertNotIn(b"SECRET", body, p)

    def test_context_asset_matches_the_served_hash(self):
        url = self.app._ctx().asset("app.css")
        s, h, _ = fetch(self.port, url)
        self.assertEqual(s, 200)
        self.assertEqual(url.split("v=")[1], h["etag"].strip('"')[:8])

    def test_real_static_dir_serves_the_kit_and_not_the_legacy_files(self):
        from jobwatch.web.assets import Assets
        self.app.assets = Assets()
        for p, ctype in (("/static/app.css", "text/css; charset=utf-8"), ("/static/js/main.js", "text/javascript; charset=utf-8"),
                         ("/static/icons.svg", "image/svg+xml"), ("/static/favicon.svg", "image/svg+xml")):
            s, h, body = fetch(self.port, p)
            self.assertEqual((s, h["content-type"].split(";")[0]), (200, ctype.split(";")[0]), p)
            self.assertTrue(body)
        for p in ("/static/style.css", "/static/app.js"):         # the legacy renderer's files are gone
            self.assertEqual(fetch(self.port, p)[0], 404, p)

    def test_hashed_urls_are_immutable_over_http(self):
        for name in ("app.css", "js/modules/m.js", "icons.svg"):
            url = self.app.assets.url(name)
            s, h, _ = fetch(self.port, url)
            self.assertEqual((s, h["cache-control"]), (200, IMMUTABLE), url)
            s, h, _ = fetch(self.port, url, {"If-None-Match": h["etag"]})
            self.assertEqual((s, h["cache-control"]), (304, IMMUTABLE), url)
            for other in (url.split("?")[0], url.split("?")[0] + "?v=00000000"):
                self.assertEqual(fetch(self.port, other)[1]["cache-control"], "no-cache", other)

    def test_real_scripts_import_the_versions_url_gives(self):
        import re
        from jobwatch.web.assets import Assets
        self.app.assets = Assets()
        seen, stack = set(), ["js/main.js"]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            s, h, body = fetch(self.port, self.app.assets.url(name))
            self.assertEqual((s, h["cache-control"]), (200, IMMUTABLE), name)
            for spec, version in re.findall(r'(?:from|import)\s*"(\.\.?/[^"?]+\.js)\?v=([0-9a-f]{8})"', body.decode()):
                target = os.path.normpath(os.path.join(os.path.dirname(name), spec)).replace(os.sep, "/")
                self.assertEqual(self.app.assets.url(target), "/static/%s?v=%s" % (target, version), (name, spec))
                stack.append(target)
            self.assertNotRegex(body.decode(), r'(?:from|import)\s*"\.\.?/[^"?]+\.js"', "%s has an unversioned import" % name)
        self.assertIn("js/modules/dom.js", seen)
        self.assertIn("js/modules/progress.js", seen)


if __name__ == "__main__":
    unittest.main()
