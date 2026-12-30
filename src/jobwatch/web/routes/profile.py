"""Profile and answers: GET/POST /profile, POST /profile/domains, POST /profile/resume-variants, POST /profile/once, and the
remembered answers: POST /answers/rules/<i>/delete, /answers/places/<i>/delete and /answers/learned/<i>/(approve|discard)
(answers the extension saw you type, waiting for your OK). HTTP in, HTTP out; rendering lives in views/profile.py.

Privacy: answers and personal details are never logged; the resume path is only checked for existence.
"""
from __future__ import annotations

import datetime
import os
import re
from typing import Any, List, Tuple

from ... import engine
from ...apply import answers as answers_mod
from ...apply import pay, places, resolver, resume_infer, workauth
from .. import app as webapp
from . import _mvp, _shared
from ..routing import Req, Resp, clean_path, redirect, safe_next, split_list
from ..views import _once
from ..views import profile as profile_view
from ..views._profile_fields import ANSWER_BOOL, ANSWER_MORE, ANSWER_TEXT, WORK_MODES, answers_form, domains_form, profile_form

NO_STORE = {"Cache-Control": "no-store"}
ONCE_STASH = "once_result"
MAX_PAY_DIGITS = 12


def resume_state(path: Any) -> str:
    """ok | missing | empty for a resume path; only existence is checked, the file is never read."""
    p = clean_path(path)
    if not p:
        return "empty"
    try:
        return "ok" if os.path.isfile(os.path.expanduser(p)) else "missing"
    except (OSError, ValueError):
        return "missing"


def clean_more(key: str, raw: str) -> Tuple[str, List[str]]:
    """One optional answer as typed -> (value to store, what was dropped). Country lists are stored under their usual names, pay
    lines as "CODE amount", work status as "Country: status", the start date as YYYY-MM-DD; anything that does not fit is dropped,
    never guessed."""
    raw = raw.strip()
    if key in ("work_authorised_in", "needs_sponsorship_in"):
        names, bad = [], []
        for part in split_list(raw)[:30]:
            k = places.country_key(part)
            if k is None:
                bad.append(part[:40])
            elif places.country_name(k) not in names:
                names.append(places.country_name(k))
        return ", ".join(names), bad
    if key in ("expected_pay_other", "min_pay"):
        good, bad = places.pay_lines(raw[:600])
        return "\n".join(f"{c} {a}" for c, a in list(good.items())[:10]), [b[:40] for b in bad]
    if key == "work_status":
        good, bad = workauth.parse_lines(raw[:1200])
        return workauth.format_lines(good), [b[:40] for b in bad]
    if key == "available_from":
        try:
            return (datetime.date.fromisoformat(raw).isoformat() if raw else ""), []
        except ValueError:
            return "", [raw[:40]]
    if key == "postal_code":
        return (raw, []) if not raw or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{1,11}", raw) else ("", [raw[:40]])
    if key == "graduation_month":
        return (raw, []) if raw in [str(i) for i in range(1, 13)] else ("", [raw[:40]] if raw else [])
    if key in ("languages", "former_employers"):
        return ", ".join(x[:80] for x in split_list(raw)[:30]), []
    if key in ("projects", "about_me", "why_looking"):
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", raw.replace("\r\n", "\n"))[:2000], []
    return raw[:120], []


def _low_pay_warning(a: Any) -> str:
    """Names the currencies whose expected pay is under the minimum pay: pay questions in them are left for the user."""
    home = places.HOME_CURRENCY.get(places.country_key(str(a.get("country") or "")) or "")
    expected = dict(places.pay_lines(a.get("expected_pay_other"))[0])
    if home and home not in expected and str(a.get("expected_ctc") or "").strip():
        expected[home] = str(a.get("expected_ctc"))
    low = []
    for code, minimum in places.pay_lines(a.get("min_pay"))[0].items():
        number = pay.parse_number(expected.get(code), code) if code in expected else None
        if number is not None and number < float(minimum):
            low.append(code)
    return (" Your expected pay is under your minimum pay in " + ", ".join(low) + ", so pay questions in " +
            ("that currency" if len(low) == 1 else "those currencies") + " are left for you.") if low else ""


def profile_get(app: Any, req: Req) -> Resp:
    profile = engine.load_profile()
    answers = app._answers()
    labels = webapp.domain_taxonomy()[1]
    rules = list(answers.get("rules") or [])
    vm = profile_view.ProfileVM(
        form=profile_form(profile, _mvp.stack_words(app.store, profile), _mvp.skills(app.store, profile)),
        answers=answers_form(answers, resume_state(answers.get("resume_path"))),
        domains=domains_form(getattr(profile, "domains", None) or [], labels, getattr(profile, "domain_mode", "prefer"),
                             getattr(profile, "domains_auto", True)),
        rules=profile_view.rules_from(rules), rules_total=len(rules), once=once_vm(app, answers),
        learned=profile_view.learned_from(answers.get("pending_rules") or []),
        places=profile_view.places_from(answers.get("place_choices") or []),
        variants=tuple(profile_view.Variant(str(v.get("label") or ""), str(v.get("path") or ""),
                                            tuple(f for f in v.get("families") or () if isinstance(f, str)),
                                            tuple(k for k in v.get("keywords") or () if isinstance(k, str)),
                                            resume_state(v.get("path")), i)
                       for i, v in enumerate(answers_mod.saved_variants(answers))))
    return Resp(200, profile_view.render(app._ctx(req.path), vm), headers=NO_STORE)


def save_profile_form(app: Any, req: Req, back: str) -> Resp:
    """POST /profile: validate, save profile and answers, re-score and re-detect when needed, flash."""
    profile = engine.load_profile()
    try:
        yoe = float(req.f("yoe", str(profile.yoe)).strip())
        if not 0 <= yoe <= 60:
            raise ValueError
    except ValueError:
        app.flash("Years of experience should be a number between 0 and 60.", "warn")
        return redirect(back)
    profile.yoe = yoe
    profile.current_title = req.f("current_title").strip()[:120]
    profile.families = engine.clean_families(req.fl("families"))
    profile.locations = split_list(req.f("locations"))[:20] or ["India"]
    profile.allow_remote = bool(req.f("allow_remote"))
    profile.allow_intern = bool(req.f("allow_intern"))
    profile.exclude_words = [w.lower() for w in split_list(req.f("exclude_words"))][:30]
    if "past_employers" in req.form:
        profile.past_employers = [x[:80] for x in split_list(req.f("past_employers"))][:20]
    if "stack_words" in req.form:
        _mvp.set_stack_words(app.store, profile, _mvp.split_words(req.f("stack_words")))
    if "skills" in req.form:
        _mvp.set_skills(app.store, profile, _mvp.split_words(req.f("skills"))[:_mvp.SKILLS_MAX])
    before = engine.load_profile()
    engine.save_profile(profile)
    if any(getattr(before, k, None) != getattr(profile, k, None) for k in
           ("yoe", "families", "locations", "allow_remote", "allow_intern", "exclude_words", "stack_words", "skills")):
        engine.rescore_async(app.store, profile)
    if (before.past_employers, before.current_title) != (profile.past_employers, profile.current_title):
        refresh = getattr(engine, "refresh_domains", None)
        if refresh is not None:
            try:
                refresh(app.store, profile)
            except Exception:
                pass
    warn = ""
    if req.f("ans_present"):
        api = engine.apply_api()
        with answers_mod.LOCK:
            a = api.load_answers() or {}
            for key, _l, _p in ANSWER_TEXT:
                if "ans_" + key in req.form:
                    a[key] = req.f("ans_" + key).strip()[:300]
            if "ans_notice_days" in req.form and a["notice_days"]:
                days = resolver.notice_days(a["notice_days"])
                if days is None:
                    warn += (" Your notice period is kept as you typed it, but only forms with a text box can use it: "
                             "write it as 60 days, 8 weeks or 2 months so choice lists are answered too.")
                else:
                    a["notice_days"] = "%g" % days
            if "ans_resume_path" in req.form:
                a["resume_path"] = clean_path(req.f("ans_resume_path"))
                if a["resume_path"] and not os.path.isfile(os.path.expanduser(a["resume_path"])):
                    warn += " Your resume file was not found at that path, so applications cannot upload it yet."
            if "ans_linkedin_pdf" in req.form:
                a["linkedin_pdf"] = clean_path(req.f("ans_linkedin_pdf"))
                if a["linkedin_pdf"] and not os.path.isfile(os.path.expanduser(a["linkedin_pdf"])):
                    warn += " Your LinkedIn PDF was not found at that path."
            if "ans_cover_letter_path" in req.form:
                a["cover_letter_path"] = clean_path(req.f("ans_cover_letter_path"))
            dropped: List[str] = []
            for key, _l, _p, _h in ANSWER_MORE:
                if "ans_" + key in req.form:
                    a[key], bad = clean_more(key, req.f("ans_" + key))
                    dropped += bad
            if dropped:
                warn += " Not saved (not recognised): " + "; ".join(dropped[:5]) + "."
            warn += _low_pay_warning(a)
            if "ans_authorized_to_work" in req.form:   # full form (not the short onboarding one)
                for key, _l in ANSWER_BOOL:
                    v = req.f("ans_" + key)
                    a[key] = True if v == "yes" else False if v == "no" else None
                a["consent"] = bool(req.f("ans_consent"))
                picked = req.fl("ans_preferred_work_mode")
                a["preferred_work_mode"] = [c.value for c in WORK_MODES if c.value in picked]
            a["yoe"] = yoe
            a["current_title"] = profile.current_title
            api.save_answers(a)
        app.plan_cache.clear()
    app.flash("Saved." + warn, "warn" if warn else "ok")
    return redirect(back)


def profile_post(app: Any, req: Req) -> Resp:
    return save_profile_form(app, req, "/profile")


def domains_post(app: Any, req: Req) -> Resp:
    nxt = safe_next(req.f("next", "/profile"))
    keys, labels = webapp.domain_taxonomy()
    profile = engine.load_profile()
    action, key = req.f("action"), req.f("domain")
    if action in ("add", "remove"):
        if key not in keys:
            app.flash("Pick a domain from the list.", "warn")
            return redirect(nxt)
        cur = [k for k in profile.domains if k != key]
        profile.domains = cur + [key] if action == "add" else cur
        profile.domains_auto = False      # a manual choice must survive the next automatic re-detection
        engine.save_profile(profile)
        engine.rescore_async(app.store, profile)
        app.flash("%s %s. Detection is now off so your choice stays; turn it back on in Profile, Your background."
                  % ("Added" if action == "add" else "Removed", labels.get(key, key)), "ok")
    elif action == "redetect":
        refresh = getattr(engine, "refresh_domains", None)
        if refresh is None:
            app.flash("Industry detection is not available in this install.", "warn")
            return redirect(nxt)
        try:
            found = list(refresh(app.store, profile, force=True) or [])
        except Exception:
            found = []
        app.flash("Detected: " + ", ".join(labels.get(k, k) for k in found) + "." if found else
                  "No industry stood out yet. That is fine: matching works without one.", "ok")
    elif action == "mode":
        mode = req.f("domain_mode")
        if mode in ("prefer", "focus", "off"):
            profile.domain_mode = mode
        if req.f("auto_present"):
            profile.domains_auto = bool(req.f("domains_auto"))
        engine.save_profile(profile)
        engine.rescore_async(app.store, profile)
        app.flash("Saved.", "ok")
    else:
        return app.not_found()
    return redirect(nxt)


def variants_post(app: Any, req: Req) -> Resp:
    """Add a resume variant (label, file, families, title words) or remove the one at `index` while it still has that label."""
    back = "/profile#resume-variants"
    action, api = req.f("action"), engine.apply_api()
    if action not in ("add", "remove"):
        return app.not_found()
    with answers_mod.LOCK:
        a = api.load_answers() or {}
        current = answers_mod.saved_variants(a)
        if action == "add":
            v, why = answers_mod.new_resume_variant(current, req.f("variant_label"), clean_path(req.f("variant_path")),
                                                    req.fl("variant_families"), split_list(req.f("variant_keywords")))
            if v is None:
                app.flash(why, "warn")
                return redirect(back)
            current.append(v)
            msg = f"Added {v['label']}."
        else:
            try:
                index = int(req.f("index"))
            except ValueError:
                index = -1
            if not 0 <= index < len(current) or str(current[index].get("label") or "") != req.f("label"):
                app.flash("That resume was already removed or changed. Nothing was removed.", "warn")
                return redirect(back)
            msg = f"Removed {current.pop(index).get('label') or 'that resume'}."
        if current:
            a["resume_variants"] = current
        else:
            a.pop("resume_variants", None)
        api.save_answers(a)
    app.plan_cache.clear()
    app.flash(msg, "ok")
    return redirect(back)


def once_vm(app: Any, answers: Any) -> _once.OnceVM:
    """The two answers as saved, plus what the last save refused (shown once, on the next page that has the form)."""
    a = answers if isinstance(answers, dict) else {}
    last = _shared.take(app, ONCE_STASH) or {}
    return _once.OnceVM(skill_years=str(a.get("skill_years") or ""), current_fixed_ctc=str(a.get("current_fixed_ctc") or ""),
                        rejected=tuple(last.get("rejected") or ()), ctc_error=str(last.get("ctc_error") or ""))


_OTHER_DIGIT = re.compile(r"(?![0-9])\d")         # a digit of another script: years are written 0 to 9


def _skill_reason(line: str) -> str:
    if _OTHER_DIGIT.search(line):
        return "write the years with the digits 0 to 9"
    if resume_infer.parse_skill_years(line)[0]:
        return "this skill is already given above"
    numbers = re.findall(r"\d+(?:\.\d+)?", line)
    if len(numbers) == 1 and float(numbers[0]) > 60:
        return "years must be from 0 to 60"
    return "write it as skill: years, such as Python: 4"


def skill_lines(raw: str) -> Tuple[List[str], List[Tuple[str, str]]]:
    """(lines kept as typed, [(line, why it was refused)]): a line is kept when resume_infer.parse_skill_years accepts it after
    the lines kept before it, so what is saved parses with no line refused."""
    kept: List[str] = []
    refused: List[Tuple[str, str]] = []
    for line in re.split(r"[\n;]", str(raw or ""))[:200]:
        line = line.strip()
        if not line:
            continue
        if _OTHER_DIGIT.search(line) or resume_infer.parse_skill_years("\n".join(kept + [line]))[1]:
            refused.append((line[:40], _skill_reason(line)))
        else:
            kept.append(line)
    return kept, refused


def once_post(app: Any, req: Req) -> Resp:
    """POST /profile/once: skill_years (only the lines parse_skill_years accepts, written with the digits 0 to 9, are saved, the
    others are shown back with the reason; when every line is refused the saved value is kept) and current_fixed_ctc (the
    digits 0 to 9 only; spaces and commas between them are dropped; empty clears it). Saved under the
    answers-file lock like every other answer."""
    back = safe_next(req.f("next", "/profile#" + _once.ANCHOR))
    kept, refused = skill_lines(req.f("skill_years")[:4000])
    pay_raw = re.sub(r"[\s,]", "", req.f("current_fixed_ctc"))
    pay_ok = pay_raw == "" or re.fullmatch(r"[0-9]{1,%d}" % MAX_PAY_DIGITS, pay_raw) is not None
    api = engine.apply_api()
    with answers_mod.LOCK:
        a = api.load_answers() or {}
        if "skill_years" in req.form:
            if kept:
                a["skill_years"] = "; ".join(kept)
            elif not refused:
                a.pop("skill_years", None)
        if "current_fixed_ctc" in req.form and pay_ok:
            if pay_raw:
                a["current_fixed_ctc"] = pay_raw
            else:
                a.pop("current_fixed_ctc", None)
        api.save_answers(a)
    app.plan_cache.clear()
    ctc_error = "" if pay_ok else "Not saved: write the yearly amount in digits only, such as 1800000."
    if refused or ctc_error:
        _shared.stash(app, ONCE_STASH, {"rejected": refused, "ctc_error": ctc_error})
    parts = ["Saved years for %d skill%s." % (len(kept), "" if len(kept) == 1 else "s") if kept else
             "Your saved years per skill are unchanged." if refused and "skill_years" in req.form else
             "No years per skill are saved."]
    if refused:
        parts.append("%d line%s not saved: the reason is under the field." % (len(refused), "" if len(refused) == 1 else "s"))
    parts.append(("Fixed pay saved." if pay_raw else "No fixed pay is saved.") if pay_ok else
                 "Your fixed pay was not saved: digits only.")
    app.flash(" ".join(parts), "warn" if refused or ctc_error else "ok")
    return redirect(back)


def rule_delete(app: Any, req: Req, index: str) -> Resp:
    """POST /answers/rules/<i>/delete (match = the pattern shown there): forget one remembered answer."""
    api = engine.apply_api()
    if answers_mod.delete_rule(int(index), req.f("match"), api.load_answers, api.save_answers):
        app.plan_cache.clear()
        app.flash("Forgotten. The next form that asks this question leaves it for you.", "ok")
    else:
        app.flash("That remembered answer has changed or is gone. Nothing was removed.", "info")
    return redirect(safe_next(req.f("next", "/profile#rules")))


def place_delete(app: Any, req: Req, index: str) -> Resp:
    """POST /answers/places/<i>/delete (host and query = the pick shown there): forget one remembered location pick."""
    api = engine.apply_api()
    if answers_mod.forget_place(int(index), req.f("host"), req.f("query"), api.load_answers, api.save_answers):
        app.plan_cache.clear()
        app.flash("Forgotten. jobwatch asks you again the next time this site shows several places for your city.", "ok")
    else:
        app.flash("That location pick has changed or is gone. Nothing was removed.", "info")
    return redirect(safe_next(req.f("next", "/profile#rules")))


def learned_post(app: Any, req: Req, index: str, action: str) -> Resp:
    """POST /answers/learned/<i>/(approve|discard): an answer the extension saw you type, which would change a saved one."""
    done = engine.apply_api().resolve_pending(int(index), action == "approve")
    if not done:
        app.flash("That learned answer is no longer waiting.", "info")
    elif action == "approve":
        app.plan_cache.clear()
        app.flash("Saved. It is used for the same question on any site.", "ok")
    else:
        app.flash("Discarded.", "info")
    return redirect("/profile#learned")


ROUTES = [
    ("POST", re.compile(r"/answers/rules/(\d+)/delete"), rule_delete),
    ("POST", re.compile(r"/answers/places/(\d+)/delete"), place_delete),
    ("POST", re.compile(r"/answers/learned/(\d+)/(approve|discard)"), learned_post),
    ("POST", "/profile/once", once_post),
    ("GET", "/profile", profile_get),
    ("POST", "/profile", profile_post),
    ("POST", "/profile/domains", domains_post),
    ("POST", "/profile/resume-variants", variants_post),
]
