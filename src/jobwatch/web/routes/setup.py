"""Setup (first run, one page): GET/POST /setup, POST /setup/resume (the file, read for the facts it holds), POST
/setup/browser (check it again, or install what is missing when the person presses Fix). A new profile starts in Review mode;
Auto stays refused until Setup is complete (_mvp.setup_missing)."""
from __future__ import annotations

import base64
import binascii
import importlib
import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
from datetime import date
from typing import Any, Dict, List, Optional

from ... import engine, paths
from ...apply import resolver
from ..routing import Req, Resp, clean_path, redirect, split_list, to_float
from ..views import setup as view
from . import _mvp
from .profile import kick_apply

PREFILL_KEY = "setup_prefill"       # settings: what the last resume read found, shown in empty fields until Setup is saved
MAX_FILE = 700_000                  # the server takes 1 MB a request; base64 makes a file a third larger
FILE_TYPES = (".pdf", ".docx", ".doc", ".rtf", ".txt", ".odt")
YES_NO = {"yes": True, "no": False}
SKILL_NAMES = {"go": "Go", "sql": "SQL", "c++": "C++", "c#": "C#", "aws": "AWS", "gcp": "GCP", "css": "CSS", "html": "HTML",
               "node.js": "Node.js", "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "graphql": "GraphQL",
               "javascript": "JavaScript", "typescript": "TypeScript", "kubernetes": "Kubernetes", ".net": ".NET"}


def browser_state() -> str:
    """"ok", "playwright" (not installed) or "browser" (installed, no Chrome or Chromium found)."""
    if not engine.browser_missing():
        return "ok"
    return "browser" if engine.playwright_installed() else "playwright"


def setup_get(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    answers = _mvp.load_answers()
    try:
        prefill = app.store.get_setting(PREFILL_KEY, {}) or {}
    except Exception:
        prefill = {}
    vm = view.setup_vm(profile, answers, _mvp.stack_words(app.store, profile), prefill, engine.profile_exists(),
                       browser_state(), getattr(app, "setup_fix", None), _mvp.setup_missing(app.store, profile, answers))
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def _yes_no(v: str) -> Any:
    return YES_NO.get(str(v or "").strip().lower())


def setup_post(app: Any, req: Req) -> Resp:
    new = not engine.profile_exists()
    profile = engine.load_profile() if not new else engine.Profile()
    yoe = to_float(req.f("yoe", str(profile.yoe)), -1, -1, 60)
    if yoe < 0:
        app.flash("Years of experience should be a number between 0 and 60.", "warn")
        return redirect("/setup#looking")
    profile.yoe = yoe
    profile.current_title = req.f("current_title").strip()[:120]
    profile.families = engine.clean_families(req.fl("families"))
    profile.locations = split_list(req.f("locations"))[:20]
    profile.allow_remote = bool(req.f("allow_remote"))
    if new:
        engine.set_auto_mode(profile, "review")                 # a new profile starts in Review: jobwatch fills, you submit
    words = _mvp.split_words(req.f("stack_words"))
    _mvp.set_stack_words(app.store, profile, words)
    engine.save_profile(profile)
    warn = []
    if words and not _mvp.STACK_MIN <= len(words) <= _mvp.STACK_MAX:
        warn.append("Pick %d to %d stack words (you gave %d)." % (_mvp.STACK_MIN, _mvp.STACK_MAX, len(words)))
    values: Dict[str, Any] = {k: req.f(k).strip()[:200] for k in ("first_name", "last_name", "email", "phone", "current_ctc",
                                                                   "expected_ctc")}
    for k in ("authorized_to_work", "needs_sponsorship", "willing_to_relocate", "willing_onsite"):
        values[k] = _yes_no(req.f(k))
    notice = req.f("notice_days").strip()
    days = resolver.notice_days(notice) if notice else None
    values["notice_days"] = ("%g" % days) if days is not None else notice[:60]
    if notice and days is None:
        warn.append("Write the notice period as 60 days, 8 weeks or 2 months.")
    start = req.f("available_from").strip()
    try:
        values["available_from"] = date.fromisoformat(start).isoformat() if start else ""
    except ValueError:
        values["available_from"] = ""
        warn.append("Write the start date as 2027-02-01.")
    path = clean_path(req.f("resume_path"))
    if path or "resume_path" in req.form:
        values["resume_path"] = path
    values.update(yoe=yoe, current_title=profile.current_title)
    _mvp.save_answers(values)
    app.plan_cache.clear()
    app.store.set_setting(PREFILL_KEY, {})
    engine.rescore_async(app.store, profile)
    if new:
        app.store.set_setting("welcome_seen", True)
        if app.scheduler:
            app.scheduler.run_now("watch")
            app.scheduler.run_now("market")
    kicked = kick_apply(app, profile, "setup saved")
    missing = _mvp.setup_missing(app.store, profile, _mvp.load_answers())
    text = "Saved." + (" Still needed for Auto mode: %s." % ", ".join(missing) if missing else " Setup is complete.")
    app.flash(" ".join([text] + warn) + kicked, "warn" if warn else "ok")
    return redirect("/" if new and not warn else "/setup")


# ---------------------------------------------------------------------------------------------------------------- resume
def _skill_name(key: str) -> str:
    return SKILL_NAMES.get(key, key if any(c.isupper() for c in key) else key.title())


def resume_prefill(path: str) -> Dict[str, Any]:
    """What the resume at `path` says, as Setup's field names (only what it found)."""
    from ...apply import resume_infer
    facts = resume_infer.extract_facts(resume_infer.read_resume_text(path))
    out: Dict[str, Any] = {}
    if facts.name and facts.name.value:
        parts = str(facts.name.value).split()
        if len(parts) >= 2:
            out["first_name"], out["last_name"] = parts[0], " ".join(parts[1:])
    if facts.emails:
        out["email"] = str(facts.emails[0].value)
    if facts.phones:
        out["phone"] = str(facts.phones[0].value)
    if facts.years_experience and facts.years_experience.value is not None:
        out["yoe"] = facts.years_experience.value
    if facts.roles and facts.roles[0].title:
        out["current_title"] = facts.roles[0].title
    if facts.city and facts.city.value:
        out["locations"] = str(facts.city.value)
    skills = sorted(facts.skills.values(), key=lambda s: (-(s.years or 0), -s.confidence, s.name))
    if skills:
        out["stack_words"] = ", ".join(_skill_name(s.name) for s in skills[:_mvp.STACK_MAX])
    return out


def _saved_file(name: str, data: bytes) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")[-80:] or "resume.pdf"
    if not safe.lower().endswith(FILE_TYPES):
        raise ValueError("Choose a PDF, Word, RTF or text file.")
    folder = paths.home() / "resume"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / safe
    target.write_bytes(data)
    return str(target)


def resume_post(app: Any, req: Req) -> Resp:
    encoded = req.f("resume_b64")
    try:
        if encoded:
            data = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
            if len(data) > MAX_FILE:
                raise ValueError("That file is larger than %d KB. Save a smaller PDF, or type its path below."
                                 % (MAX_FILE // 1000))
            path = _saved_file(req.f("resume_name") or "resume.pdf", data)
        else:
            path = clean_path(req.f("resume_path"))
            if not path:
                raise ValueError("Choose your resume file first.")
    except (binascii.Error, ValueError) as e:
        app.flash(str(e) if isinstance(e, ValueError) and str(e) and "base64" not in str(e).lower()
                  else "That file could not be read. Try again, or type its path below.", "warn")
        return redirect("/setup#resume")
    except OSError as e:
        app.flash("Could not save the file (%s)." % type(e).__name__, "warn")
        return redirect("/setup#resume")
    _mvp.save_answers({"resume_path": path})
    try:
        found = resume_prefill(path)
    except Exception:
        found = {}
    app.store.set_setting(PREFILL_KEY, found)
    if found:
        app.flash("Your resume is saved. jobwatch filled in %d %s from it below: check them, then save." %
                  (len(found), "field" if len(found) == 1 else "fields"), "ok")
    else:
        app.flash("Your resume is saved. jobwatch could not read facts from it; fill in the fields below.", "info")
    return redirect("/setup#looking")


# ---------------------------------------------------------------------------------------------------------------- browser
PIP = ("Playwright for Python", "about 40 MB", [sys.executable, "-m", "pip", "install", "playwright"])
CHROMIUM = ("its Chromium browser", "about 150 MB", [sys.executable, "-m", "playwright", "install", "chromium"])
RESTART_TEXT = "Playwright went to your user folder, which this running jobwatch does not see yet: restart jobwatch to use it."


def allowed_steps() -> Dict[str, Any]:
    """The only commands Fix may run, by the command line the person is shown and confirms: {line: (name, argv)}."""
    return {" ".join(argv): (name, argv) for name, _size, argv in (PIP, CHROMIUM)}


def _chrome_found() -> bool:
    try:
        return any(os.path.isfile(p) for p in engine._browser_paths())
    except Exception:
        return False


def fix_plan(state: str) -> Optional[Dict[str, Any]]:
    """What Fix would install for this browser state, said exactly: {"question", "commands" (the command lines), "steps"};
    None when nothing is missing. Chromium only when no Chrome is on this computer (jobwatch drives your own Chrome)."""
    if state == "playwright":
        steps = [PIP] + ([] if _chrome_found() else [CHROMIUM])
    elif state == "browser":
        steps = [CHROMIUM]
    else:
        return None
    what = " and ".join("%s (%s)" % (name, size) for name, size, _argv in steps)
    return {"question": "Install %s?" % what, "commands": [" ".join(argv) for _n, _s, argv in steps],
            "steps": [(name, argv) for name, _size, argv in steps]}


def _start_fix(app: Any, plan: Dict[str, Any]) -> None:
    steps = plan["steps"]
    state: Dict[str, Any] = {"running": True, "step": 1, "total": len(steps), "label": steps[0][0], "ok": None, "text": "",
                             "commands": plan["commands"], "started": time.strftime("%H:%M")}
    app.setup_fix = state

    def run() -> None:
        restart = False
        for i, (name, argv) in enumerate(steps, 1):
            state.update(step=i, label=name)
            try:
                done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
            except Exception as e:
                state.update(running=False, ok=False, text="%s: %s" % (name, type(e).__name__))
                return
            if done.returncode != 0:
                tail: List[str] = (done.stderr or done.stdout or "").strip().splitlines()[-2:]
                state.update(running=False, ok=False, text="%s: %s" % (name, " ".join(tail)[:300] or "it stopped with an error"))
                return
            if argv == PIP[2]:          # pip falls back to a user install, which this process may not see until it restarts
                importlib.invalidate_caches()
                restart = importlib.util.find_spec("playwright") is None
        state.update(running=False, ok=True, text=RESTART_TEXT if restart else "")
    threading.Thread(target=run, name="jobwatch-setup-fix", daemon=True).start()


def browser_post(app: Any, req: Req) -> Resp:
    """Check again; Fix (action=ask) only says what it would install; Install (action=fix with confirm=yes and the commands it
    showed, after Fix) runs exactly those, each one of allowed_steps. Nothing is ever installed without that second press."""
    state, action = browser_state(), req.f("action")
    current = getattr(app, "setup_fix", None) or {}
    plan = fix_plan(state)
    if action == "ask" and plan and not current.get("running"):
        app.setup_fix = {"asked": True, "question": plan["question"], "commands": plan["commands"]}
    elif action == "fix":
        cmds, allowed = req.fl("cmd"), allowed_steps()
        confirmed = (bool(cmds) and cmds == list(current.get("commands") or ()) and len(set(cmds)) == len(cmds)
                     and all(c in allowed for c in cmds))
        if plan and current.get("asked") and req.f("confirm") == "yes" and confirmed and not current.get("running"):
            _start_fix(app, {"commands": cmds, "steps": [allowed[c] for c in cmds]})     # exactly what was shown and confirmed
        elif not current.get("running"):
            app.flash("Nothing was installed. Press Fix, read what it installs, then press Install.", "info")
    elif action == "cancel" and not current.get("running"):
        app.setup_fix = None
    elif state == "ok":
        app.setup_fix = None
        app.flash("Your browser is ready: jobwatch can fill forms on this computer.", "ok")
    return redirect("/setup#browser")


ROUTES = [
    ("GET", "/setup", setup_get),
    ("POST", "/setup", setup_post),
    ("POST", "/setup/resume", resume_post),
    ("POST", "/setup/browser", browser_post),
]
