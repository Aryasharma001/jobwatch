"""Shared helpers for the apply tests. Everything uses a temp JOBWATCH_HOME and neutral fake data."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class HomeTestCase(unittest.TestCase):
    """Points JOBWATCH_HOME at a throwaway directory for the duration of each test."""

    def setUp(self):
        self._home = tempfile.mkdtemp(prefix="jobwatch-test-")
        self._old = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self._home
        self.home = Path(self._home)
        self.resume = self.home / "resume.pdf"
        self.resume.write_bytes(b"%PDF-1.4 fake")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old
        shutil.rmtree(self._home, ignore_errors=True)

    def answers(self, **over):
        from jobwatch.apply.answers import default_answers
        a = default_answers()
        a.update(first_name="Test", last_name="User", email="test@example.com", phone="+911234567890", linkedin="https://example.com/in/test",
                 resume_path=str(self.resume), city="Bengaluru", country="India", yoe=4, notice_days="30", expected_ctc="2400000",
                 current_ctc="1800000", how_heard="LinkedIn", university="Example University", graduation_year="2020",
                 degree="B.Tech Computer Science", authorized_to_work=True, needs_sponsorship=False, willing_to_relocate=False,
                 willing_onsite=True, worked_here_before=False, adult=True, consent=True,
                 skill_years="distributed systems: 5")   # the fixtures' "3+ years with distributed systems?" (never the total)
        a.update(over)
        return a
