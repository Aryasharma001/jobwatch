"""The question labels a server note names ("missing: A; B [why]"): read in linear time, so a hostile page that ends up in a
note cannot stall Needs you."""
from __future__ import annotations

import re
import time
import unittest

from jobwatch.ext import questions

_REFERENCE = re.compile(r"^\s*missing:\s*(.*?)\s*(?:\[([^\]]*)\])?\s*$", re.I | re.S)


def _reference(note):
    m = _REFERENCE.match(note) if note.lower().lstrip().startswith("missing:") else None
    return [x.strip() for x in m.group(1).split("; ")] if m and m.group(2) else []


NOTES = [
    "missing: Are you willing to work night shifts? [unknown question]",
    "missing: Night shifts?; Preferred pronouns [unknown question]",
    "  Missing:   Night shifts?  ;  Travel?   [unknown question]  \n",
    "missing: Night shifts? [a] Travel? [b]",
    "missing: Night shifts? [b [c]",
    "missing: Night shifts?; [x]",
    "missing: [x]",
    "missing: Night shifts? []",
    "missing: Night shifts?",
    "missing: Night shifts? [x] trailing",
    "missing: Night shifts? ]",
    "missing:",
    "MISSING: Travel? [unknown question]",
    "missed: Travel? [unknown question]",
    "filled: Travel? [unknown question]",
    "",
]


class NoteLabels(unittest.TestCase):
    def test_normal_notes_parse_as_before(self):
        for note in NOTES:
            with self.subTest(note=note):
                self.assertEqual(questions._note_labels(note), _reference(note))
        self.assertEqual(questions._note_labels(NOTES[1]), ["Night shifts?", "Preferred pronouns"])

    def test_adversarial_notes_are_read_quickly(self):
        for note in ("missing:" + " " * 5000, "missing: " + " " * 5000 + "x", "missing: x" + " " * 5000 + "[",
                     "missing: " + "[" * 5000, "missing: " + "[ " * 2500, "missing: " + " ;" * 2500,
                     "missing: " + "] [" * 1700, "missing: a" + " " * 5000 + "]"):
            with self.subTest(note=note[:20], size=len(note)):
                start = time.perf_counter()
                questions._note_labels(note)
                self.assertLess(time.perf_counter() - start, 0.25)
