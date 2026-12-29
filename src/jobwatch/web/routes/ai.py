"""AI answers settings (docs/AI_ANSWERS.md): GET /settings/ai, POST /settings/ai/switch and POST
/settings/ai/key/<1|2>/save|test|models|remove. HTTP in, HTTP out: each calls jobwatch.ai and flashes one plain sentence, which
never holds a key (ai.keys.check and ai.client build their sentences from provider names and models only).

The live model list read by Load models is kept by client.model_list in the store setting "ai_models" {provider: {ids,
modes, at}} for the model field's suggestions (marked when a model takes JSON output); nothing on this page reaches the
network on a GET. The page carries client.out_sentence when every key ran out (views/_ai.out_banner).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Tuple

from ...ai import client, keys, providers
from ..routing import Req, Resp, redirect
from ..views import _ai as view
from .profile import NO_STORE

MODELS_KEY = client.MODELS_KEY
ANSWERS_HREF = "/ai-answers"
ACTIONS = ("save", "test", "models", "remove")


def _limits_text(p: Mapping[str, Any]) -> str:
    lim = p.get("limits") or {}
    parts = []
    for k, unit in (("rpm", "requests a minute"), ("rpd", "requests a day"), ("tpm", "tokens a minute"), ("tpd", "tokens a day")):
        if lim.get(k):
            about = "about " if k == "rpd" and lim.get("rpd_estimate") else ""
            parts.append("{}{:,} {}".format(about, int(lim[k]), unit))
    text = (", ".join(parts) + ". ") if parts else ""
    when = str(lim.get("checked") or "")
    again = " Checked %s." % when if when and when != providers.checked() else ""
    return (text + str(lim.get("note") or "") + again).strip()


def _cached_models(store: Any) -> Dict[str, List[Tuple[str, bool]]]:
    """{provider: [(model id, takes JSON output)]} from the live list Load models kept."""
    try:
        raw = store.get_setting(MODELS_KEY, {}) or {}
    except Exception:
        return {}
    out: Dict[str, List[Tuple[str, bool]]] = {}
    for k, v in raw.items():
        if isinstance(v, Mapping):
            modes = v.get("modes") if isinstance(v.get("modes"), Mapping) else {}
            out[str(k)] = [(str(i), modes.get(i, "prompt") != "prompt") for i in (v.get("ids") or [])]
    return out


def _has_route(app: Any, path: str) -> bool:
    try:
        return any(m == "GET" and p == path for m, p, _fn in app.router.routes())
    except Exception:
        return False


def page_vm(app: Any) -> view.AIVM:
    rows = []
    try:
        for key in providers.keys():
            p = providers.get(key) or {}
            rows.append(view.ProviderRow(key=key, label=str(p.get("label") or key), recommended=bool(p.get("recommended")),
                                         limits=_limits_text(p), privacy=str(p.get("privacy") or ""),
                                         key_page=str(p.get("key_page") or ""), help_page=str(p.get("help_page") or ""),
                                         signup_note=str(p.get("signup_note") or ""),
                                         default_model=str(p.get("default_model") or "")))
        checked = providers.checked()
    except (OSError, ValueError):
        checked = ""
    saved = keys.load()
    status = {s["slot"]: s for s in client.status(app.store)}
    cached = _cached_models(app.store)
    slots = []
    for slot in (1, 2):
        if slot > len(saved):
            slots.append(view.KeyRow(slot, models=tuple(providers.model_ids(providers.get("groq") or {}))))
            continue
        e, s = saved[slot - 1], status.get(slot, {})
        p = providers.get(e["provider"]) or {}
        known = providers.model_ids(p)
        live = cached.get(e["provider"], [])
        json_ids = tuple(i for i in known if providers.json_mode(p, i) != "prompt") + tuple(i for i, j in live if j)
        slots.append(view.KeyRow(slot=slot, saved=True, provider=e["provider"], label=str(p.get("label") or e["provider"]),
                                 masked=keys.masked(e["key"]) or "(no key)", model=e["model"], account_id=e["account_id"],
                                 base_url=e["base_url"], daily_cap=int(e["daily_cap"]), on=bool(e["on"]),
                                 requests=int(s.get("requests") or 0), tokens=int(s.get("tokens") or 0),
                                 state=str(s.get("state") or ""), sentence=str(s.get("sentence") or ""),
                                 models=tuple(dict.fromkeys(known + [i for i, _j in live])), json_models=json_ids,
                                 privacy=str(p.get("privacy") or ""), key_page=str(p.get("key_page") or "")))
    return view.AIVM(on=keys.enabled(), keys=tuple(slots), providers=tuple(rows), checked=checked,
                     answers_href=ANSWERS_HREF if _has_route(app, ANSWERS_HREF) else "", out=client.out_sentence(app.store))


def ai_get(app: Any, req: Req) -> Resp:
    return Resp(200, view.render(app._ctx(req.path), page_vm(app)), headers=NO_STORE)


def save_switch(app: Any, req: Req) -> Resp:
    on = req.f("ai_on", "1") != "0"
    try:
        keys.set_enabled(on)
    except OSError as e:
        app.flash("Could not save ai.json in your data folder (%s)." % type(e).__name__, "warn")
        return redirect(view.HREF + "#" + view.ANCHOR)
    app.flash("AI answers are on." if on else "AI answers are off: nothing is sent to any model.", "ok")
    return redirect(view.HREF + "#" + view.ANCHOR)


def _save(app: Any, req: Req, slot: int) -> str:
    entry = {"provider": req.f("provider"), "key": req.f("key"), "account_id": req.f("account_id"), "model": req.f("model"),
             "base_url": req.f("base_url"), "daily_cap": req.f("daily_cap").strip(),
             "on": req.f("on") == "1" if req.f("on_form") else True}
    try:
        saved = keys.save_entry(slot, entry)
    except ValueError as e:
        app.flash("Not saved: %s" % (str(e)[:300] or "those values are not allowed."), "warn")
        return "#ai-key-%d" % slot
    except OSError as e:
        app.flash("Could not save ai.json in your data folder (%s)." % type(e).__name__, "warn")
        return "#ai-key-%d" % slot
    client.clear(app.store, saved["provider"])
    at = next((i + 1 for i, e in enumerate(keys.load()) if e["provider"] == saved["provider"]), slot)
    app.flash("Saved key %d: %s, model %s, at most %d requests a day. Press Test this key to check it." % (
        at, providers.label(saved["provider"]), saved["model"], saved["daily_cap"]), "ok")
    return "#ai-key-%d" % at


def _models(app: Any, entry: Mapping[str, Any]) -> None:
    rows, sentence = client.model_list(entry, app.store)
    if not sentence and rows:
        n, js = len(rows), sum(1 for r in rows if r["json"])
        app.flash("%s lists %d %s for this key; %d %s JSON output (marked in the list). Choose one under Model (it suggests "
                  "them as you type) and save." % (providers.label(entry["provider"]), n, "model" if n == 1 else "models",
                                                   js, "takes" if js == 1 else "take"), "ok")
    else:
        app.flash(sentence or "No model list came back.", "warn")


def key_action(app: Any, req: Req, raw_slot: str, action: str) -> Resp:
    slot = int(raw_slot)
    if action == "save":
        return redirect(view.HREF + _save(app, req, slot))
    back = redirect(view.HREF + "#ai-key-%d" % slot)
    saved = keys.load()
    if slot > len(saved):
        app.flash("No key %d is saved." % slot, "info")
        return back
    entry = saved[slot - 1]
    label = providers.label(entry["provider"])
    if action == "test":
        ok, sentence = client.test_key(entry, app.store)
        app.flash(sentence, "ok" if ok else "warn")
    elif action == "models":
        _models(app, entry)
    else:
        try:
            keys.remove(slot)
        except OSError as e:
            app.flash("Could not save ai.json in your data folder (%s)." % type(e).__name__, "warn")
            return back
        app.flash("Removed key %d (%s). jobwatch no longer uses it. The key still works at %s until you delete it there." % (
            slot, label, label), "ok")
    return back


ROUTES = [
    ("GET", view.HREF, ai_get),
    ("POST", view.HREF + "/switch", save_switch),
    ("POST", re.compile(r"/settings/ai/key/([12])/(%s)" % "|".join(ACTIONS)), key_action),
]
