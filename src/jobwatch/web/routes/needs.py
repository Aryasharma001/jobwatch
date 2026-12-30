"""Needs you: GET /needs-you (the queue, best fit first like the engine's apply order, ten to a page, plus the strong jobs on
sites jobwatch cannot fill), POST /needs-you/<id> (save answers, remembered ones for every job and the others for this job alone,
then optionally apply again), POST /needs-you/questions (answers for questions many jobs wait on; every job they complete applies
again), POST /needs-you/next (the next waiting job into the visible assist lane, only on that explicit click) and POST
/needs-you/checks/<start|skip|stop> (the Clear checks sitting, jobwatch.sitting). With AI answers on, the jobs that wait only for
questions the AI model may still answer are not listed as needing you (one collapsed line names them)."""
from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, List

from ... import engine, sessionlane, sessions, sites, sitting
from ...ai import client as ai_client
from ...apply import answers as answers_mod
from ...apply.answers import label_regex
from ...apply import resolver
from ...apply.forms import Question
from ...apply.resolver import follow_up
from ...applyqueue import OPENED_NOTE, PERSON
from ...ext import queue as ext_queue
from ...ext import questions as asked_mod
from ...ext import reasons
from ...queuesets import QueueSets
from ..routing import Req, Resp, redirect, safe_next
from ..views import _again
from ..views._mvp import note_text
from ..views import needs as view
from . import _shared
from . import sessions as sessions_routes

PER_PAGE = 10
ALERT_LIMIT = 50
AI_LISTED = 30      # jobs named in the collapsed "being answered by your AI model" line
EXT_NOTE = "browser extension"


def _ext_job(job: dict) -> bool:
    """The last run of this job was the browser extension's (ext.outcome writes its notes as "browser extension: ...")."""
    return str(job.get("app_note") or "").startswith(EXT_NOTE)


def _ext_questions(app: Any, job: dict, answers: Any) -> list:
    """What the extension could not answer in its last run (ext.questions: the "needs you" rows of its answer summary, with each
    question's kind and choices, then any other label its note names), minus what the answers bank answers now."""
    per_job = answers_mod.answers_for_job(answers or {}, job)
    return [dict(q, required=True) for q in asked_mod.open_questions(app.store, job, per_job)]


def _questions(app: Any, job: dict, answers: Any):
    if _ext_job(job):
        qs = _ext_questions(app, job, answers)
        if qs or not app.applyable(job.get("source", "")):
            return qs, None
    return app._plan_for(job, answers)


def plan_first_page(app: Any, answers: Any) -> None:
    """Read the form plans of the jobs on the first page of Needs you, as needs_page does (App._plan_for keeps them two minutes),
    so another page that groups the questions (Before tonight) groups the ones Needs you shows. Never raises."""
    try:
        ids = engine.queue_sets(app.store).needs_you_ids[:PER_PAGE]
        jobs = [j for j in (app.store.get_job(i) for i in ids) if j]
        if jobs:
            with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
                list(ex.map(lambda j: _questions(app, j, answers), jobs))
    except Exception:
        pass


def _auto_mode() -> str:
    try:
        return engine.auto_mode(engine.load_profile())
    except Exception:
        return "off"


def _park(app: Any, job: dict, rows: dict) -> Any:
    """The job waits on its signed-in site, not on an answer: its note is the one the site's lane parks a job with when the
    site's window was signed out (`signin`) or showed a security check (`pause`). `rows`: the sites' state rows by key, read
    once for the page."""
    try:
        key = sessions.site_for_job(job)
        if not key:
            return None
        signed_out, challenge = sessionlane.parked_notes(key)
        note = str(job.get("app_note") or "")
        kind = "signin" if note == signed_out else "pause" if note == challenge else ""
        if not kind:
            return None
        if not rows:
            rows.update({r.key: r for r in sessions_routes.state_vm(app.store).rows})
        row = rows.get(key)
        until = ""
        if kind == "pause" and sessions.paused(app.store, key):
            until = sessions_routes._clock(sessions.get(app.store, key)["paused_until"])
        return view.Park(kind, key, sessions.label_of(key), row.state if row else sessions.get(app.store, key)["state"],
                         bool(row and row.signing_in), until)
    except Exception:
        return None


def _item(app: Any, job: dict, questions: list, err: Any, ext: Any, rows: Any = None) -> view.NeedItem:
    qs = tuple(view.Question(i, q["label"], q["kind"], tuple(q["options"]), bool(q["required"]),
                             _consent(q["label"], q["options"])) for i, q in enumerate(questions))
    return view.NeedItem(job_id=int(job["id"]), title=str(job.get("title") or ""), company=str(job.get("company") or ""),
                         location=str(job.get("location") or ""), tier=str(job.get("tier") or ""), score=job.get("score"),
                         note=note_text(job.get("app_note")), reason=str(job.get("apply_reason") or ""),
                         verdict=str(job.get("apply_verdict") or ""), url=str(job.get("url") or job.get("apply_url") or ""), questions=qs, error=str(err or ""),
                         can_apply=app.applyable(job.get("source", "")), ext=ext, resend=_ext_job(job) and ext.paired,
                         clicked=engine.submit_clicked(app.store, int(job["id"])),
                         park=_park(app, job, rows if rows is not None else {}))


def _learned(answers: Any) -> tuple:
    out = []
    for i, c in enumerate((answers or {}).get("pending_rules") or []):
        if not isinstance(c, dict):
            continue
        a = c.get("answer")
        text = ", ".join(map(str, a)) if isinstance(a, list) else str(a)
        out.append(view.Learned(i, str(c.get("label") or ""), text, tuple(map(str, c.get("options") or ())),
                                str(c.get("company") or ""), str(c.get("learned") or "")))
    return tuple(out)


def _pct(share: Any) -> Any:
    return None if share is None else int(round(share * 100))


def _why(app: Any) -> view.Why:
    try:
        s = reasons.summarize(app.store.attempts_since(reasons.since()))
    except Exception:
        return view.Why()
    return view.Why(s["attempts"], s["completed"], _pct(s["required_avg"]), _pct(s["all_avg"]), tuple(s["reasons"]),
                    tuple(s["vendors"]), tuple(s["questions"]))


def _page_number(req: Req) -> int:
    try:
        return max(1, int(req.q("page", "1")))
    except ValueError:
        return 1


def _alert_items(app: Any) -> tuple:
    try:
        rows = app.store.alert_jobs(ALERT_LIMIT)
    except Exception:
        return ()
    return tuple(view.AlertJob(job_id=int(r["id"]), title=str(r.get("title") or ""), company=str(r.get("company") or ""),
                               location=str(r.get("location") or ""), tier=str(r.get("tier") or ""), score=r.get("score"),
                               reason=str(r.get("apply_reason") or ""), link=engine._deep_link(r)) for r in rows)


def _fresh_plans(app: Any) -> dict:
    return _shared.fresh_plans(app)


ASKED_PER_PAGE = 20
ASKED_FLASH = "needs_asked_flash"    # stash: the flash of a grouped save, shown at the top of its section


def _ai_jobs(app: Any, sets: Any) -> list:
    """The jobs in Needs you the AI model is still answering (sitting.ai_pending, the set the nav badge and the dashboard
    leave out too), best fit first; [] when AI answers are off: Needs you is then as before."""
    ai = sitting.ai_pending(app.store, fallback=True, cached=_fresh_plans(app))
    return [i for i in sets.needs_you_ids if i in ai]


def _checks(app: Any, ai_ids: Any = ()) -> view.Checks:
    """The Clear checks panel (jobwatch.sitting). `ai_ids`: jobs the AI model is still answering (not counted as waiting for an
    answer only the person can give)."""
    st = sitting.state(app.store) or {}
    on = st.get("current") is not None
    try:      # while a sitting is on: the jobs it still opens; else the jobs a new one would open
        hj = sitting.human_jobs(app.store, app.applyable, bool(st.get("again")) and on, set(st.get("seen") or ()) if on else (),
                                ai=ai_ids)
    except Exception:
        hj = {"open": [], "clicked": [], "asked": [], "opened": []}
    if not st:
        return view.Checks(ready=len(hj["open"]), clicked=len(hj["clicked"]), asked=len(hj["asked"]), opened=len(hj["opened"]))
    cur, last = st.get("current"), st.get("last") or {}
    job = app.store.get_job(int(cur)) if cur is not None else None
    current = view.AskedJob(int(cur), str(job.get("company") or ""), str(job.get("title") or "")) if job else None
    words = {"submitted": "sent", "unconfirmed": "sent, but the site showed no confirmation page: check your email",
             "left": "not sent, back in Needs you", "skipped": "skipped, back in Needs you",
             "other": "ended another way: see the job", "not_opened": "could not be opened",
             "opened": "closed without a confirmation: on its card press Mark applied if you sent it, else Reopen"}
    done = app.store.get_job(int(last["job_id"])) if last.get("job_id") is not None else None
    said = ("%s: %s." % (done.get("company") or done.get("title") or "The last job", words.get(last.get("outcome"), "done"))
            if done else "")
    return view.Checks(ready=len(hj["open"]), clicked=0 if on else len(hj["clicked"]), asked=len(hj["asked"]),
                       opened=len(hj["opened"]),
                       on=current is not None, current=current, stopped=bool(st.get("stopped")),
                       tally=tuple((str(k), int(v)) for k, v in (st.get("tally") or {}).items()), last=said)


def _asked_groups(app: Any, answers: Any, req: Req, ai: Any = None) -> dict:
    """The NeedsVM fields of "Questions blocking N jobs": page `qpage` of the groups (ASKED_PER_PAGE, the one blocking most
    jobs first) and the totals over every page. `ask=<key>` (links from other pages) opens the page holding that question.
    `ai`: the jobs the AI model is still answering; a question only they ask is left out."""
    groups = _shared.question_groups(app, answers or {})
    if ai:
        groups = [g for g in groups if not set(g.job_ids) <= ai]
    pages = max(1, -(-len(groups) // ASKED_PER_PAGE))
    try:
        page = min(max(1, int(req.q("qpage", "1"))), pages)
    except ValueError:
        page = 1
    at = next((i for i, g in enumerate(groups) if g.key == req.q("ask")), None) if req.q("ask") else None
    if at is not None:
        page = at // ASKED_PER_PAGE + 1
    out = []
    for g in groups[(page - 1) * ASKED_PER_PAGE:page * ASKED_PER_PAGE]:
        jobs = []
        for jid in g.job_ids:
            j = app.store.get_job(jid) or {}
            jobs.append(view.AskedJob(jid, str(j.get("company") or ""), str(j.get("title") or "")))
        out.append(view.AskedGroup(g.key, g.label, g.kind, tuple(g.options), g.sensitive, g.consent, tuple(jobs)))
    return dict(asked=tuple(out), asked_page=page, asked_pages=pages, asked_total=len(groups),
                asked_jobs=len({j for g in groups for j in g.job_ids}), asked_flash=_shared.take(app, ASKED_FLASH) or "")


def needs_page(app: Any, req: Req) -> Resp:
    """The jobs waiting for you (queuesets.needs_you_ids, best fit first), ten to a page, optionally one category. Form plans
    are built only for the rows on the page. Below them, the strong jobs on sites jobwatch cannot fill: apply yourself."""
    try:
        sets = engine.queue_sets(app.store)
    except Exception:
        sets = QueueSets()
    answers = app._answers()
    ai_ids = _ai_jobs(app, sets)
    by_ai = set(ai_ids)
    cat_of = {int(r["job_id"]): view.needs_category(r.get("note"), r.get("apply_reason")) for r in sets.rows
              if r["chip"] == "NEEDS_HUMAN" and int(r["job_id"]) not in by_ai}
    counts = Counter(cat_of.values())
    category = req.q("category")
    category = category if counts.get(category) else ""
    waiting = [i for i in sets.needs_you_ids if i not in by_ai]
    ids = [i for i in waiting if not category or cat_of.get(i) == category]
    pages = max(1, -(-len(ids) // PER_PAGE))
    page = min(_page_number(req), pages)
    jobs = [j for j in (app.store.get_job(i) for i in ids[(page - 1) * PER_PAGE:page * PER_PAGE]) if j]
    items: List[view.NeedItem] = []
    rows: dict = {}
    paired, queued = bool(_shared.ext_status(app.store).get("paired")), _shared.ext_queued(app.store)
    if jobs:
        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
            for j, (qs, err) in zip(jobs, ex.map(lambda j: _questions(app, j, answers), jobs)):
                items.append(_item(app, j, qs or [], err, _shared.ext_state(j, paired, queued), rows))
    asked = _asked_groups(app, answers, req, by_ai)
    ai_jobs = tuple(view.AskedJob(i, str(j.get("company") or ""), str(j.get("title") or ""))
                    for i, j in ((i, app.store.get_job(i)) for i in ai_ids[:AI_LISTED]) if j)
    q = _shared.queue_counts(app.store)
    code, line = _shared.queue_blocker(app.store)
    queues = view.Queues(auto_waiting=q["auto_queued"], auto_running=q["auto_running"], lane_waiting=q["lane_queued"],
                         lane_running=q["lane_running"], needs=max(0, q["needs"] - len(by_ai)),
                         next_job_id=q["next_job_id"], auto_cap=q["auto_cap"], needs_cap=q["needs_cap"], stalled=q["stalled"])
    vm = view.NeedsVM(tuple(items), _auto_mode(), queues, _learned(answers), _why(app), page=page, pages=pages, total=len(ids),
                      category=category, categories=tuple((k, counts[k]) for k, _t, _b in view.NEEDS_CATEGORIES if counts.get(k)),
                      all_total=len(waiting), alerts=_alert_items(app), status_line=line, status_code=code,
                      next_url=req.raw_target, ext_health=_shared.ext_banner(app.store),
                      sites_summary=view.sites_summary(sites.site_levels(sessions=sessions_routes.states(app.store))),
                      sessions=sessions_routes.pending_vm(app.store), checks=_checks(app, by_ai), ai_jobs=ai_jobs,
                      ai_total=len(ai_ids), ai_out=ai_client.out_sentence(app.store), **asked)
    return Resp(200, view.render(app._ctx(req.path), vm), headers={"Cache-Control": "no-store"})


def needs_next(app: Any, req: Req) -> Resp:
    jid = _shared.queue_counts(app.store)["next_job_id"]
    j = app.store.get_job(jid) if jid is not None else None
    if not j:
        app.flash("Nothing is waiting for you right now.", "info")
    elif not app.applyable(j.get("source", "")):
        app.flash("jobwatch cannot fill applications on %s's site. Use Open posting and apply there."
                  % (j.get("company") or "this job"), "warn")
    elif engine.APPLY.submit(app.store, int(j["id"]), origin="ui"):
        app.flash("Opening %s in the browser window. Finish it there and click Submit." % (j.get("title") or "the next job"), "ok")
    else:
        app.flash("That application is already open or queued.", "info")
    return redirect("/needs-you")


def checks_post(app: Any, req: Req, action: str) -> Resp:
    """POST /needs-you/checks/<start|skip|stop> (start: apply_again; all: next): the Clear checks sitting (jobwatch.sitting)."""
    back = safe_next(req.f("next", "/needs-you"))
    if action == "start":
        did = sitting.start(app.store, app.applyable, again=bool(req.f(_again.FIELD)))
        st = sitting.state(app.store) or {}
        job = app.store.get_job(int(st["current"])) if did == "started" and st.get("current") is not None else None
        if job:
            app.flash("Opening %s in jobwatch's window. Do the check there and press Submit on the site; the next job opens "
                      "after that." % (job.get("title") or "the first job"), "ok")
        elif did == "busy":
            app.flash("Clear checks is already on.", "info")
        else:
            app.flash("No job is waiting for you in Clear checks right now.", "info")
    elif action == "skip":
        app.flash("Skipped: that form closes without being sent and the next job opens in a moment." if sitting.skip(app.store)
                  else "No job is open in Clear checks.", "info")
    else:
        app.flash("Clear checks stopped: nothing more opens. A form that is open stays open until you finish or close it."
                  if sitting.stop(app.store) else "Clear checks is not on.", "info")
    return redirect(back)


def _requeue(app: Any, jobs: list, why: dict, **kw: Any) -> dict:
    """engine.requeue_answered, with `why` filled in when it takes one."""
    fn = engine.requeue_answered
    if engine._accepts(fn, "why"):
        kw["why"] = why
    return fn(app.store, jobs, **kw)


def _why_words(why: dict, ids: Any, default: str = "other") -> str:
    """Why requeue_answered left these jobs (engine.REQUEUE_WHY), counted per reason, most first."""
    counts = Counter(why.get(i, default) for i in ids)
    words = getattr(engine, "REQUEUE_WHY", {})
    return "; ".join("%d because %s" % (n, words.get(k, words.get("other", "it could not be sent now")))
                     for k, n in counts.most_common())


def _consent(label: str, options: Any = ()) -> bool:
    """A consent or declaration (resolver.learn_block): never remembered, answered for its job only."""
    try:
        return resolver.learn_block(Question(label=str(label), required=True, kind="text",
                                             options=[str(o) for o in options or ()])) == asked_mod.CONSENT
    except Exception:
        return True


def _job_rule(label: str, answer: Any, kind: Any) -> dict:
    """An answer for one job only, for that whole label (resolver._whole_label)."""
    return {"match": label_regex(label), "answer": answer, "kind": kind or None, "exact": True}


def _keep_for_jobs(app: Any, api: Any, by_job: dict) -> dict:
    """Save answers for single jobs (answers.keep_job_rules; the answers of jobs that are done are dropped meanwhile). -> the
    rules that could not be saved, by job id ({} when all were): they can go with that job's next run only."""
    by_job = {jid: rules for jid, rules in by_job.items() if rules}
    if not by_job:
        return {}
    try:
        keep = asked_mod.kept_job_ids(engine.queue_sets(app.store))
    except Exception:
        keep = None
    try:
        answers_mod.keep_job_rules(by_job, keep, api.load_answers, api.save_answers)
    except Exception:
        return by_job
    return {}


def needs_submit(app: Any, req: Req, jid: str) -> Resp:
    """POST /needs-you/<id>: remembered answers become rules for every job (add_rule), the others are kept for this job alone
    (_keep_for_jobs). Then Save answers (view.SAVE_ONLY) only sends the job when that answered its last question in Auto mode;
    Save answers and apply now sends it back to the extension, out unattended in Auto mode when nothing is left, else to the
    visible assist lane."""
    jid_n = int(jid)
    j = app.store.get_job(jid_n)
    if not j:
        return app.not_found()
    api = engine.apply_api()
    own = []
    unsaved = remembered = 0
    try:
        n = min(200, int(req.f("n", "0")))
    except ValueError:
        n = 0
    for i in range(n):
        label, kind = req.f(f"label_{i}"), req.f(f"kind_{i}", "text")
        if not label:
            continue
        if req.f(f"skip_{i}"):
            answer: Any = "__skip__"
        else:
            raw = [x for x in req.fl(f"q_{i}") if x != ""]
            if not raw:
                continue
            if kind in ("bool", "checkbox"):
                answer = raw[0].lower().startswith("y")
            elif kind == "multiselect":
                answer = raw
            else:
                answer = raw[0].strip()
        rule = dict(_job_rule(label, answer, kind), kind=kind)
        if req.f(f"remember_{i}") and not follow_up(label) and not _consent(label, req.fl(f"options_{i}")):
            try:
                api.add_rule(rule["match"], answer, kind or None, exact=True)
                remembered += 1
            except Exception:
                unsaved += 1
                own.append(rule)
        else:
            own.append(rule)
    plan = _fresh_plans(app).get(jid_n)
    ephemeral = _keep_for_jobs(app, api, {jid_n: own} if j.get("state") != "dismissed" else {}).get(jid_n, [])
    app.plan_cache.clear()
    lost = (" %d answer(s) could not be saved for later jobs." % unsaved) if unsaved else ""
    auto = _auto_mode() == "auto"
    again = bool(req.f(_again.FIELD))
    opened = str(j.get("app_note") or "") == OPENED_NOTE
    if j.get("state") == "dismissed":
        app.flash("You marked this job not interested. Restore it first if you want to apply.", "warn")
    elif not again and engine.submit_clicked(app.store, jid_n):
        dropped = " %d answer(s) could not be saved for this job." % len(ephemeral) if ephemeral else ""
        app.flash(_again.CLICKED_TEXT + ". The job stays in Needs you: tick %s to apply again." % _again.LABEL + dropped + lost,
                  "warn")
    elif req.f(view.SAVE_ONLY):
        _save_only(app, j, plan, ephemeral, lost, auto and not opened)
    elif opened:                    # maybe sent unseen: never an automatic path, only the visible window again
        _try_again(app, jid_n, ephemeral, lost)
    elif _ext_job(j) and _shared.ext_status(app.store).get("paired"):
        if not ext_queue.add(app.store, jid_n):
            app.flash("The extension cannot take this job. Open the posting and apply there.", "warn")
        else:
            left = (" %d answer(s) could not be saved, so the extension cannot use them: type them on the page."
                    % len(ephemeral)) if ephemeral else ""
            app.flash("Saved. The job is back with the extension, which fills the form again with your answers." + left + lost,
                      "warn" if left or lost else "ok")
    elif auto and not asked_mod.open_questions(app.store, j, asked_mod.with_rules(app._answers(), ephemeral), None):
        res = engine.requeue_answered(app.store, [(jid_n, ephemeral)], **({"apply_again": [jid_n]} if again else {}))
        if res["queued"]:
            engine.hold_unparking(app.store, [jid_n], on=False)
            engine.unpark_answered(app.store)
            app.flash("Thanks. Applying to this job now, next to the others." + lost, "warn" if lost else "ok")
        elif res["waiting"]:
            engine.hold_unparking(app.store, [jid_n], on=False)
            _kick_soon(app)
            app.flash("Thanks. Your answers are saved. This job goes out on its own as soon as the apply queue has room." + lost,
                      "warn" if lost else "ok")
        elif res["skipped"]:
            why = (app.store.get_job(jid_n) or {}).get("app_note")
            app.flash("This job was not applied to: %s." % why + lost, "warn")
        else:
            _try_again(app, jid_n, ephemeral, lost)
    else:
        _try_again(app, jid_n, ephemeral, lost)
    if remembered and not req.f(view.SAVE_ONLY):
        engine.unpark_answered(app.store)      # the other jobs a remembered answer completes go out too (Auto mode)
    return redirect("/needs-you")


def _save_only(app: Any, job: dict, plan: Any, unkept: list, lost: str, auto: bool) -> None:
    """Save answers, open nothing: the job stays in Needs you, unless that answered its last question in Auto mode; then it goes
    out like a job answered on the grouped form (engine.requeue_answered). Jobs a remembered answer completes go out too."""
    jid = int(job["id"])
    if unkept:
        app.flash("%d answer(s) could not be saved for this job: type them again." % len(unkept) + lost, "warn")
        return
    engine.hold_unparking(app.store, [jid], on=False)
    left = asked_mod.open_questions(app.store, job, app._answers(), plan)
    why: dict = {}
    res = _requeue(app, [(jid, [])], why) if auto and not left else None
    if left:
        app.flash("Saved. This job stays in Needs you until its other %d question(s) are answered; what you answered is kept."
                  % len(left) + lost, "warn" if lost else "ok")
    elif res is None:
        app.flash("Saved. Every question of this job is answered now: press Apply now when you want to apply." + lost,
                  "warn" if lost else "ok")
    elif res["queued"]:
        app.flash("Saved. Every question of this job is answered, so it is applying now, next to the others." + lost,
                  "warn" if lost else "ok")
    elif res["waiting"]:
        _kick_soon(app)
        app.flash("Saved. Every question of this job is answered: it goes out on its own as soon as the apply queue has room."
                  + lost, "warn" if lost else "ok")
    elif res["skipped"]:
        app.flash("Saved. This job was not applied to: %s." % (app.store.get_job(jid) or {}).get("app_note") + lost, "warn")
    else:
        app.flash("Saved. Every question is answered, but this job stays in Needs you: %s. Press Apply now on it to open the "
                  "form." % _why_words(why, [jid]) + lost, "warn")
    engine.unpark_answered(app.store)


def _try_again(app: Any, jid: int, rules: list, lost: str) -> None:
    """The job in the visible assist lane: it fills the form and you click Submit."""
    if engine.APPLY.submit(app.store, jid, auto_submit=False, extra_rules=rules, origin=PERSON):
        app.flash("Thanks. Trying the application again now; watch the status at the top." + lost, "warn" if lost else "ok")
    else:
        app.flash("That application is already running.", "info")


def _kick_soon(app: Any) -> None:
    """Ask for a queueing pass in the background, so an answered job that waits goes out as soon as the running pass ends."""
    try:
        engine.kick_auto_apply(app.store, reason="answered job waiting", wait=0)
    except Exception:
        pass


def _typed(kind: str, raw: list, options: tuple) -> Any:
    """The answer as a rule keeps it (as on the per-job form), or None when it is not one of the question's choices."""
    if kind in ("bool", "checkbox"):
        v = raw[0].strip().lower()
        return v == "yes" if v in ("yes", "no") else None
    if kind == "multiselect":
        return raw if not options or all(x in options for x in raw) else None
    if kind == "select" and options:
        return raw[0] if raw[0] in options else None
    v = raw[0].strip()
    return v if 0 < len(v) <= 2000 else None


def _remember(app: Any, api: Any, g: Any, answer: Any) -> None:
    """One saved rule for the question's first wording, then one more for each other wording the resolver does not answer with it."""
    kind = g.kind or None
    api.add_rule(label_regex(g.labels[0]), answer, kind, exact=True)
    done = {g.labels[0]}
    for jid, label in g.members:
        if label in done:
            continue
        done.add(label)
        company = str((app.store.get_job(jid) or {}).get("company") or "")
        if not asked_mod.answerable({"label": label, "kind": g.kind, "options": list(g.options)}, api.load_answers() or {}, company):
            api.add_rule(label_regex(label), answer, kind, exact=True)


def needs_questions(app: Any, req: Req) -> Resp:
    """POST /needs-you/questions: one answer per grouped question (fields g, a_<key>, rem_<key>, skip_<key> = job ids; any
    subset). Saved through add_rule when remember is ticked and no job is skipped for it, else kept for each job not skipped
    for any question of this form (_keep_for_jobs, until that job is done); then every such job whose stored questions are all
    answered now goes out again through engine.requeue_answered, and the page comes back at the same questions page (`next`)."""
    api = engine.apply_api()
    plans = _fresh_plans(app)
    groups = {g.key: g for g in _shared.question_groups(app, app._answers())}
    saved, answered, unsaved, bad, touched, not_kept, skipped = 0, 0, [], [], set(), [], set()
    own: dict = {}
    for key in dict.fromkeys(req.fl("g")):
        g = groups.get(key)
        raw = [x for x in req.fl("a_" + key) if x != ""]
        if g is None or not raw:
            continue
        answer = _typed(g.kind, raw, tuple(g.options))
        if answer is None:
            bad.append(g.label)
            continue
        skip = {int(x) for x in req.fl("skip_" + key) if x.isdigit()} & set(g.job_ids)
        jobs = [j for j in g.job_ids if j not in skip]
        skipped |= skip
        keep = bool(req.f("rem_" + key)) and not g.consent
        if keep and skip:
            keep = False         # a remembered rule would answer the skipped job too
            not_kept.append(g.label)
        if keep:
            try:
                _remember(app, api, g, answer)
                saved += 1
            except Exception:
                unsaved.append(g.label)
                keep = False
        if not keep:
            for jid, label in g.members:
                if jid in jobs:
                    own.setdefault(jid, []).append(_job_rule(label, answer, g.kind))
        answered += 1 if keep or jobs else 0
        touched.update(jobs)
    extra = _keep_for_jobs(app, api, {jid: rules for jid, rules in own.items() if jid not in skipped})
    app.plan_cache.clear()
    fresh, ready, left = app._answers(), [], 0
    for jid in sorted(touched - skipped):
        job = app.store.get_job(jid)
        if not job:
            continue
        if asked_mod.open_questions(app.store, job, asked_mod.with_rules(fresh, extra.get(jid, [])), plans.get(jid)):
            left += 1
        else:
            ready.append((jid, extra.get(jid, [])))
    why: dict = {}
    res = _requeue(app, ready, why) if ready else {"queued": [], "waiting": [], "kept": [], "skipped": []}
    engine.hold_unparking(app.store, skipped)
    engine.hold_unparking(app.store, touched - skipped, on=False)
    engine.unpark_answered(app.store)
    if res["waiting"]:
        _kick_soon(app)
    parts = []
    if answered:
        parts.append("Saved %d answer(s)%s." % (answered, " (%d remembered for later jobs)" % saved if saved else ""))
    if res["queued"]:
        parts.append("%d job(s) are applying again." % len(res["queued"]))
    if res["waiting"]:
        parts.append("%d job(s) go out on their own soon: %s." % (len(res["waiting"]), _why_words(why, res["waiting"], "room")))
    if res["skipped"]:
        parts.append("%d job(s) were not applied to: the title holds a word you now exclude or you are not interested in the "
                     "company any more (see each job's note)." % len(res["skipped"]))
    if res["kept"]:
        parts.append("%d job(s) stay in Needs you: %s." % (len(res["kept"]), _why_words(why, res["kept"])))
    if left:
        parts.append("%d job(s) still miss an answer and stay in Needs you; what you answered for them is kept." % left)
    if not_kept:
        parts.append("Not remembered for later jobs because you skipped a job for it: %s. Used only for the other jobs."
                     % "; ".join(not_kept))
    if skipped:
        names = []
        for jid in sorted(skipped)[:5]:
            j = app.store.get_job(jid) or {}
            names.append("%s (%s)" % (j.get("company") or "job %d" % jid, j.get("title") or "untitled"))
        more = " and %d more" % (len(skipped) - 5) if len(skipped) > 5 else ""
        one = len(skipped) == 1
        parts.append("You skipped %s, so %s in Needs you: %s%s. The answers on this form that were not remembered were not "
                     "applied to %s either: answer %s on its own form."
                     % ("1 job" if one else "%d jobs" % len(skipped), "it stays" if one else "they stay", "; ".join(names), more,
                        "it" if one else "them", "it" if one else "each"))
    if unsaved:
        parts.append("Could not remember for later jobs, so kept for the jobs listed only: %s." % "; ".join(unsaved))
    if extra:
        parts.append("Could not save the answers for %d job(s): they go with that job's next run only." % len(extra))
    if bad:
        parts.append("Not one of the choices, not saved: %s." % "; ".join(bad))
    if not parts:
        parts.append("Nothing was answered.")
    msg = " ".join(parts)
    app.flash(msg, "warn" if unsaved or extra or bad or res["kept"] or res["skipped"] or not_kept else
              "ok" if answered or res["queued"] else "info")
    _shared.stash(app, ASKED_FLASH, msg)
    back = safe_next(req.f("next", "/needs-you")).split("#", 1)[0]
    return redirect((back if back.split("?", 1)[0] == "/needs-you" else "/needs-you") + "#" + view.ASKED_ID)


def needs_learned(app: Any, req: Req, index: str, action: str) -> Resp:
    done = engine.apply_api().resolve_pending(int(index), action == "approve")
    if not done:
        app.flash("That learned answer is no longer waiting.", "info")
    elif action == "approve":
        app.plan_cache.clear()
        app.flash("Saved. It will be used for the same question on any site.", "ok")
    else:
        app.flash("Discarded.", "info")
    return redirect("/needs-you")


def rule_delete(app: Any, req: Req, index: str) -> Resp:
    """POST /answers/rules/<i>/delete (match = the pattern shown there): forget one remembered answer."""
    api = engine.apply_api()
    if answers_mod.delete_rule(int(index), req.f("match"), api.load_answers, api.save_answers):
        app.plan_cache.clear()
        app.flash("Forgotten. jobwatch asks you again the next time this question comes up.", "ok")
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


ROUTES = [
    ("POST", re.compile(r"/answers/rules/(\d+)/delete"), rule_delete),
    ("POST", re.compile(r"/answers/places/(\d+)/delete"), place_delete),
    ("POST", re.compile(r"/needs-you/learned/(\d+)/(approve|discard)"), needs_learned),
    ("GET", "/needs-you", needs_page),
    ("POST", "/needs-you/next", needs_next),
    ("POST", re.compile(r"/needs-you/checks/(start|skip|stop)"), checks_post),
    ("POST", "/needs-you/questions", needs_questions),
    ("POST", re.compile(r"/needs-you/(\d+)"), needs_submit),
]
