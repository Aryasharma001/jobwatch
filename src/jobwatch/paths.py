"""Where user data lives. Override with JOBWATCH_HOME (tests must always set it to a temp dir). Owner: lead."""
from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    p = Path(os.environ.get("JOBWATCH_HOME", str(Path.home() / ".jobwatch")))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "jobwatch.db"


def profile_path() -> Path:
    return home() / "profile.json"


def answers_path() -> Path:
    return home() / "answers.json"


def tracker_csv_path() -> Path:
    return home() / "applications.csv"


def screenshots_dir() -> Path:
    d = home() / "screenshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def browser_profile_dir() -> Path:
    d = home() / "browser"
    d.mkdir(parents=True, exist_ok=True)
    return d


def linkedin_profile_dir() -> Path:
    d = home() / "linkedin-browser"
    d.mkdir(parents=True, exist_ok=True)
    return d
