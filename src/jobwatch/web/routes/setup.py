"""Setup (first run, one page): GET/POST /setup and POST /setup/resume (the file, read on this computer for the facts it holds:
name, contact, years, title, city, the 3 to 8 core stack words and every skill it lists). Step 1, the jobwatch extension, is
optional; its Connect posts to /settings/extension/pair (routes/settings.py)."""
from __future__ import annotations

import base64
import binascii
import re
from datetime import date
from typing import Any, Dict

from ... import engine, paths
from ...apply import resolver
from ..routing import Req, Resp, clean_path, redirect, split_list, to_float
from ..views import setup as view
from . import _mvp, _shared
from .settings import PAIR_CODE

PREFILL_KEY = "setup_prefill"       # settings: what the last resume read found, shown in empty fields until Setup is saved
MAX_FILE = 700_000                  # the server takes 1 MB a request; base64 makes a file a third larger
FILE_TYPES = (".pdf", ".docx", ".doc", ".rtf", ".txt", ".odt")
YES_NO = {"yes": True, "no": False}
SKILL_NAMES = {"go": "Go", "sql": "SQL", "c++": "C++", "c#": "C#", "aws": "AWS", "gcp": "GCP", "css": "CSS", "html": "HTML",
               "node.js": "Node.js", "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "graphql": "GraphQL",
               "javascript": "JavaScript", "typescript": "TypeScript", "kubernetes": "Kubernetes", ".net": ".NET"}


def setup_get(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    answers = _mvp.load_answers()
    try:
        prefill = app.store.get_setting(PREFILL_KEY, {}) or {}
    except Exception:
        prefill = {}
    vm = view.setup_vm(profile, answers, _mvp.stack_words(app.store, profile), prefill, engine.profile_exists(),
                       _mvp.setup_missing(app.store, profile, answers), skills=_mvp.skills(app.store, profile),
                       extension=_shared.extension_vm(app.store, _shared.take(app, PAIR_CODE), _shared.port_note(req)))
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
    words = _mvp.split_words(req.f("stack_words"))
    _mvp.set_stack_words(app.store, profile, words)
    if "skills" in req.form:
        _mvp.set_skills(app.store, profile, _mvp.split_words(req.f("skills"))[:_mvp.SKILLS_MAX])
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
    missing = _mvp.setup_missing(app.store, profile, _mvp.load_answers())
    text = "Saved." + (" Still to fill: %s." % ", ".join(missing) if missing else " Setup is complete.")
    app.flash(" ".join([text] + warn), "warn" if warn else "ok")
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
    ranked = sorted(facts.skills.values(), key=lambda s: (-(s.years or 0), -s.confidence, s.name))
    if ranked:
        out["stack_words"] = ", ".join(_skill_name(s.name) for s in ranked[:_mvp.STACK_MAX])
        out["skills"] = ", ".join(_skill_name(s.name) for s in list(facts.skills.values())[:_mvp.SKILLS_MAX])   # resume order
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


ROUTES = [
    ("GET", "/setup", setup_get),
    ("POST", "/setup", setup_post),
    ("POST", "/setup/resume", resume_post),
]
