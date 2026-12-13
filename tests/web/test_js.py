"""Runs the client-side JavaScript unit tests (node:test, no packages) when node is installed."""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

JS_TESTS = Path(__file__).resolve().parent / "js"
EXTENSION_TESTS = Path(__file__).resolve().parents[1] / "extension"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed; skipping client-side JS tests")
class JsTests(unittest.TestCase):
    def test_node_suite(self) -> None:
        files = sorted(str(p) for d in (JS_TESTS, EXTENSION_TESTS) for p in d.glob("*.test.mjs"))
        self.assertTrue(files, "no *.test.mjs files found")
        # Explicit file list: node 24 no longer expands a directory argument.
        proc = subprocess.run([NODE, "--test", *files], capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, f"node --test failed:\n{proc.stdout[-4000:]}\n{proc.stderr[-2000:]}")


if __name__ == "__main__":
    unittest.main()
