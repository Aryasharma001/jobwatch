#!/usr/bin/env python3
"""Headless-Chrome screenshots of every page of the preview server (dummy data, offline). Never part of the unittest suite.

    python scripts/ui_shots.py --out DIR [--scenario full] [--pages /,/jobs] [--widths 1440,900,390] [--themes light,dark]

Starts scripts/ui_preview.py as a child process on a free port, runs one Chrome per screenshot (fresh --user-data-dir in a temp
dir) and stops the child by pid at the end. Chrome is found via JOBWATCH_CHROME or the usual macOS/Windows/Linux locations.
Theme: forced both ways (`?theme=light|dark` in the URL plus --blink-settings=preferredColorScheme; --dark-method flag|query|both, default both).
Full-page height: a tall window (--height); if the capture fails with --headless=new it is retried with legacy --headless.
"""
from __future__ import annotations

import argparse
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
PREVIEW = HERE / "ui_preview.py"
DEFAULT_WIDTHS = (1440, 900, 390)
DEFAULT_THEMES = ("light", "dark")
BASE_PAGES = ("/", "/welcome", "/start", "/onboarding", "/jobs", "/job/{job}", "/needs-you", "/applications", "/companies",
              "/search", "/profile", "/settings")
FRESH_PAGES = ("/welcome", "/onboarding", "/jobs", "/needs-you", "/applications", "/companies", "/search", "/profile", "/settings")
CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge")
CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class ShotError(RuntimeError):
    pass


def find_chrome(env=None) -> Optional[str]:
    env = os.environ if env is None else env
    given = env.get("JOBWATCH_CHROME")
    if given:
        return given if os.path.isfile(given) else (shutil.which(given) or None)
    for p in CHROME_PATHS:
        if os.path.isfile(p):
            return p
    for n in CHROME_NAMES:
        found = shutil.which(n)
        if found:
            return found
    return None


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Screenshot every jobwatch page on dummy data with headless Chrome.")
    ap.add_argument("--out", required=True, help="directory for the PNG files (created)")
    ap.add_argument("--scenario", choices=("full", "empty", "fresh"), default="full")
    ap.add_argument("--pages", default="", help="comma separated paths, e.g. /,/jobs,/job/{job} ({job} = first job id); default: all pages")
    ap.add_argument("--widths", default=",".join(map(str, DEFAULT_WIDTHS)), help="comma separated window widths (default %(default)s)")
    ap.add_argument("--themes", default=",".join(DEFAULT_THEMES), help="light, dark or both (default %(default)s)")
    ap.add_argument("--height", type=int, default=3000, help="window height; tall so the whole page is in the shot (default %(default)s)")
    ap.add_argument("--dark-method", choices=("flag", "query", "both"), default="both",
                    help="how dark is requested: Chrome blink setting, ?theme=dark in the URL, or both (default %(default)s)")
    ap.add_argument("--budget", type=int, default=0, help="--virtual-time-budget in ms (default off: the live-update stream keeps virtual time from ever settling)")
    ap.add_argument("--timeout", type=float, default=90, help="seconds per Chrome run (default %(default)s)")
    ap.add_argument("--dev", action="store_true", help="also shoot the component gallery /_design")
    args = ap.parse_args(argv)
    args.widths = _ints(args.widths, ap, "--widths")
    args.themes = [t.strip() for t in args.themes.split(",") if t.strip()]
    if not args.themes or any(t not in DEFAULT_THEMES for t in args.themes):
        ap.error("--themes must be light, dark or light,dark")
    args.pages = [p.strip() for p in args.pages.split(",") if p.strip()]
    return args


def _ints(text: str, ap: argparse.ArgumentParser, flag: str) -> List[int]:
    try:
        out = [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        out = []
    if not out or any(w < 200 for w in out):
        ap.error(f"{flag} must be comma separated pixel widths of at least 200")
    return out


# ------------------------------------------------------------------------------------------------- pages
def default_pages(scenario: str, dev: bool = False) -> List[str]:
    pages = list(FRESH_PAGES if scenario == "fresh" else BASE_PAGES)
    if scenario != "full":
        pages = [p for p in pages if "{job}" not in p]
    return pages + (["/_design"] if dev else [])


def first_job_id(html: str) -> Optional[str]:
    m = re.search(r'href="/job/(\d+)', html)
    return m.group(1) if m else None


def resolve_pages(pages: Sequence[str], job_id: Optional[str]) -> List[str]:
    """Fill in {job}; a page that needs a job is dropped when there is none."""
    out = []
    for p in pages:
        if "{job}" in p:
            if not job_id:
                continue
            p = p.replace("{job}", job_id)
        out.append(p if p.startswith("/") else "/" + p)
    return out


def slug(path: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")
    return s or "home"


def shot_name(scenario: str, path: str, theme: str, width: int) -> str:
    return f"{scenario}_{slug(path)}_{theme}_{width}.png"


# ------------------------------------------------------------------------------------------------ chrome
def chrome_cmd(chrome: str, url: str, out: Path, width: int, height: int, theme: str, user_dir: str, *, dark_method: str = "flag",
               budget: int = 4000, headless: str = "new") -> List[str]:
    dark = theme == "dark"
    if dark_method in ("query", "both"):
        url += ("&" if "?" in url else "?") + ("theme=dark" if dark else "theme=light")
    cmd = [chrome, "--headless=new" if headless == "new" else "--headless", "--hide-scrollbars", f"--screenshot={out}",
           f"--window-size={width},{height}", "--force-device-scale-factor=1", f"--user-data-dir={user_dir}",
           "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
           ]
    if budget > 0:
        cmd.append(f"--virtual-time-budget={budget}")
    if dark_method in ("flag", "both"):       # always set: headless Chrome otherwise follows the machine's appearance
        cmd.append(f"--blink-settings=preferredColorScheme={1 if dark else 0}")
    return cmd + [url]


def run_chrome(cmd: Sequence[str], out: Path, timeout: float) -> bool:
    """Run one capture; True when a non-empty PNG exists afterwards. Chrome can linger after writing the file (open event
    streams), so poll for the file, give it a moment to finish writing, then stop Chrome ourselves."""
    try:
        out.unlink()
    except OSError:
        pass
    proc = subprocess.Popen(list(cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline, size = time.time() + timeout, -1
    try:
        while time.time() < deadline:
            done = proc.poll() is not None
            now = out.stat().st_size if out.is_file() else 0
            if now > 0 and (done or now == size):
                break
            size = now
            if done:
                break
            time.sleep(0.5)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return out.is_file() and out.stat().st_size > 0


def shoot(chrome: str, url: str, out: Path, width: int, height: int, theme: str, args: argparse.Namespace) -> None:
    for mode in ("new", "old"):                      # legacy headless is the fallback when --headless=new yields nothing
        user_dir = tempfile.mkdtemp(prefix="jobwatch-chrome-")
        try:
            cmd = chrome_cmd(chrome, url, out, width, height, theme, user_dir, dark_method=args.dark_method, budget=args.budget,
                             headless=mode)
            if run_chrome(cmd, out, args.timeout):
                return
        finally:
            shutil.rmtree(user_dir, ignore_errors=True)
    raise ShotError(f"Chrome produced no screenshot for {url} ({theme}, {width}px)")


# ----------------------------------------------------------------------------------------- preview server
def start_preview(scenario: str, *, dev: bool = False, wait: float = 60.0) -> Tuple[subprocess.Popen, str]:
    """Start scripts/ui_preview.py on a free port; returns (process, base url ending in /)."""
    env = dict(os.environ, JOBWATCH_NO_OS_NOTIFY="1", PYTHONUNBUFFERED="1")
    cmd = [sys.executable, str(PREVIEW), "--scenario", scenario, "--port", "0"] + (["--dev"] if dev else [])
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    lines: "queue.Queue" = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(ln) for ln in iter(proc.stdout.readline, "")] or lines.put(None),
                              daemon=True)
    reader.start()
    proc._reader = reader                         # type: ignore[attr-defined]  (joined in stop_preview)
    deadline, seen = time.time() + wait, []
    try:
        while time.time() < deadline:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if line is None:
                break
            seen.append(line.rstrip())
            m = re.search(r"http://127\.0\.0\.1:\d+/", line)
            if m:
                return proc, m.group(0)
    except BaseException:
        stop_preview(proc)
        raise
    stop_preview(proc)
    raise ShotError("the preview server did not start:\n" + "\n".join(seen[-10:]))


def stop_preview(proc: subprocess.Popen, grace: float = 8.0) -> None:
    """Stop the child we started (by pid): SIGTERM, then kill."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
    reader = getattr(proc, "_reader", None)
    if reader is not None:
        reader.join(5)                              # EOF arrives once the child has exited
    if proc.stdout and not (reader and reader.is_alive()):
        proc.stdout.close()


def fetch(url: str, timeout: float = 15) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as r:      # the local preview server only
        return r.read().decode("utf-8", "replace")


# ----------------------------------------------------------------------------------------------------- main
def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    chrome = find_chrome()
    if not chrome:
        print("No Chrome found. Set JOBWATCH_CHROME to the Chrome/Chromium/Edge executable and run again.", file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    proc, base = start_preview(args.scenario, dev=args.dev)
    written, failed = [], []
    try:
        wanted = args.pages or default_pages(args.scenario, args.dev)
        job_id = first_job_id(fetch(base + "jobs?tier=all")) if any("{job}" in p for p in wanted) else None
        for path in resolve_pages(wanted, job_id):
            for theme in args.themes:
                for width in args.widths:
                    out = out_dir / shot_name(args.scenario, path, theme, width)
                    try:
                        shoot(chrome, base.rstrip("/") + path, out, width, args.height, theme, args)
                        written.append(out)
                        print(f"ok   {out.name}", flush=True)
                    except ShotError as e:
                        failed.append(out.name)
                        print(f"FAIL {out.name}: {e}", file=sys.stderr, flush=True)
    finally:
        stop_preview(proc)
    print(f"{len(written)} screenshot(s) in {out_dir}" + (f", {len(failed)} failed" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
