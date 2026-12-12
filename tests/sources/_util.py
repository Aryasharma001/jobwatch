"""Test helpers: fixture loading and a temp JOBWATCH_HOME (tests must never touch the real home dir)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
_tmp = tempfile.TemporaryDirectory(prefix="jobwatch-test-")
os.environ["JOBWATCH_HOME"] = _tmp.name


def load(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text
