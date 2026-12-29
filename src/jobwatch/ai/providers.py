"""The built-in AI providers, read from data/ai_providers.json (limits are data with a "checked" date, never code constants).

load() -> {key: provider dict} in file order (validated once; a broken file raises ValueError with a plain sentence),
get(key), keys() with the recommended provider first, base_url(entry), json_mode(provider, model), default_cap(provider),
length_param(provider) (the name of the reply length limit the provider documents), extras(provider, model) (request fields a
model needs, such as reasoning_effort) and reasoning_allowance(provider, model) (tokens added to the length limit for a model
that always reasons first).
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

DATA = Path(__file__).resolve().parent.parent / "data" / "ai_providers.json"
JSON_MODES = ("json_schema", "json_object", "prompt")
REQUIRED = ("key", "label", "base_url", "needs_key", "needs_account_id", "needs_base_url", "default_model", "json_mode",
            "models", "limits", "key_page", "signup_note", "privacy", "recommended")
LIMIT_KEYS = ("rpm", "rpd", "tpm", "tpd")
LENGTH_PARAMS = ("max_tokens", "max_completion_tokens")
RESERVED = ("model", "messages", "response_format", "temperature", "stream") + LENGTH_PARAMS
FORBIDDEN_HEADERS = ("authorization", "cookie", "http-referer", "referer", "host", "content-type", "content-length",
                     "user-agent", "accept")
CAP_SHARE = 0.8              # the default daily cap: this share of the provider's requests per day
_KEY_RX = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")
_lock = threading.Lock()
_cache: Dict[str, Any] = {}


def validate(data: Any) -> List[str]:
    """The problems of a providers document (empty when it is usable)."""
    out: List[str] = []
    rows = data.get("providers") if isinstance(data, Mapping) else None
    if not isinstance(rows, list) or not rows:
        return ["the file lists no providers"]
    seen = set()
    for i, p in enumerate(rows):
        where = "provider %d" % (i + 1)
        if not isinstance(p, Mapping):
            out.append(where + " is not an object")
            continue
        missing = [k for k in REQUIRED if k not in p]
        if missing:
            out.append("%s lacks %s" % (where, ", ".join(missing)))
            continue
        key = p["key"]
        if not isinstance(key, str) or not _KEY_RX.match(key) or key in seen:
            out.append("%s has a bad or repeated key" % where)
        seen.add(key)
        if p["json_mode"] not in JSON_MODES:
            out.append("%s has an unknown json_mode" % key)
        base = str(p["base_url"])
        if base and not base.startswith("https://") and not (p["key"] == "local" and base.startswith("http://127.0.0.1")):
            out.append("%s has a base_url that is not https" % key)
        if p["needs_account_id"] and "{account_id}" not in base:
            out.append("%s needs an account id but its base_url has no {account_id}" % key)
        lim = p["limits"]
        if not isinstance(lim, Mapping) or any(k not in lim for k in LIMIT_KEYS) or not lim.get("checked"):
            out.append("%s has incomplete limits" % key)
        else:
            for k in LIMIT_KEYS:
                v = lim[k]
                if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v <= 0):
                    out.append("%s has a bad %s" % (key, k))
        if p.get("length_param", "max_tokens") not in LENGTH_PARAMS:
            out.append("%s has an unknown length_param" % key)
        hdrs = p.get("headers", {})
        if not isinstance(hdrs, Mapping) or any(not isinstance(k, str) or not isinstance(v, str) or k.lower() in FORBIDDEN_HEADERS
                                                or "\n" in v or "\r" in v for k, v in hdrs.items()):
            out.append("%s has bad headers" % key)
        models = p["models"]
        if not isinstance(models, list) or any(not isinstance(m, Mapping) or not m.get("id")
                                               or m.get("json_mode", p["json_mode"]) not in JSON_MODES
                                               or not isinstance(m.get("extras", {}), Mapping)
                                               or any(k in RESERVED for k in m.get("extras", {}))
                                               or not isinstance(m.get("reasoning_allowance", 0), int)
                                               or isinstance(m.get("reasoning_allowance", 0), bool)
                                               or m.get("reasoning_allowance", 0) < 0 for m in models):
            out.append("%s has a bad model list" % key)
        if p["key_page"] and not str(p["key_page"]).startswith("https://"):
            out.append("%s has a key_page that is not https" % key)
    return out


def load() -> Dict[str, Dict[str, Any]]:
    """{key: provider} in file order, read and validated once per process."""
    with _lock:
        if "providers" not in _cache:
            data = json.loads(DATA.read_text(encoding="utf-8"))
            problems = validate(data)
            if problems:
                raise ValueError("The AI provider list is damaged: " + "; ".join(problems) + ".")
            _cache["checked"] = str(data.get("checked") or "")
            _cache["providers"] = {p["key"]: dict(p) for p in data["providers"]}
        return _cache["providers"]


def checked() -> str:
    load()
    return _cache["checked"]


def get(key: Any) -> Optional[Dict[str, Any]]:
    try:
        return load().get(str(key or ""))
    except (OSError, ValueError):
        return None


def keys() -> List[str]:
    """Provider keys, the recommended one first, then file order."""
    rows = load()
    return sorted(rows, key=lambda k: (not rows[k].get("recommended"), list(rows).index(k)))


def label(key: Any) -> str:
    p = get(key)
    return str(p["label"]) if p else str(key or "")


def model_ids(provider: Mapping[str, Any]) -> List[str]:
    return [str(m["id"]) for m in provider.get("models") or []]


def _model(provider: Mapping[str, Any], model: str) -> Mapping[str, Any]:
    return next((m for m in provider.get("models") or [] if m.get("id") == model), {})


def has_model(provider: Mapping[str, Any], model: str) -> bool:
    return bool(_model(provider, model))


def headers(provider: Mapping[str, Any]) -> Dict[str, str]:
    """The provider's optional request headers from the data file (none today: OpenRouter turns X-Title/HTTP-Referer into a
    public app page), never one that carries a key or a referrer."""
    return {str(k): str(v) for k, v in (provider.get("headers") or {}).items() if str(k).lower() not in FORBIDDEN_HEADERS}


def json_mode(provider: Mapping[str, Any], model: str) -> str:
    """How to ask this model for JSON: json_schema, json_object or prompt (the schema in the prompt only)."""
    return str(_model(provider, model).get("json_mode") or provider.get("json_mode") or "prompt")


def length_param(provider: Mapping[str, Any]) -> str:
    return str(provider.get("length_param") or "max_tokens")


def extras(provider: Mapping[str, Any], model: str) -> Dict[str, Any]:
    return dict(_model(provider, model).get("extras") or {})


def reasoning_allowance(provider: Mapping[str, Any], model: str) -> int:
    """The model's own allowance; for a model the file does not list, the provider's (OpenRouter's free models reason)."""
    m = _model(provider, model)
    return int((m.get("reasoning_allowance") if m else provider.get("reasoning_allowance")) or 0)


def default_cap(provider: Mapping[str, Any]) -> int:
    """CAP_SHARE of the provider's requests per day, else the provider's own default_cap, else 100."""
    rpd = (provider.get("limits") or {}).get("rpd")
    if rpd:
        return max(1, int(rpd * CAP_SHARE))
    return int(provider.get("default_cap") or 100)


def base_url(entry: Mapping[str, Any]) -> str:
    """The OpenAI-compatible base address for a saved key: the entry's own base_url for local/other, the provider's (with the
    account id filled in) for the rest. No trailing slash."""
    p = get(entry.get("provider")) or {}
    if p.get("needs_base_url"):
        base = str(entry.get("base_url") or p.get("base_url") or "")
    else:
        base = str(p.get("base_url") or "").replace("{account_id}", str(entry.get("account_id") or ""))
    return base.rstrip("/")
