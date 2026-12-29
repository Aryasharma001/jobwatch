"""One OpenAI-compatible client for the owner's AI keys (stdlib urllib, no SDK), with the limits of the free tiers.

ask_json(store, system, user, schema, *, max_tokens=1200, deadline=None) -> AskResult(ok, data, provider, model, error,
    wait_until, calls)
    POST <base>/chat/completions with the first usable key, then the second. response_format json_schema where the model
    supports it, else json_object or nothing, with the schema spelled out in the system prompt; the reply's JSON object is
    data. The length limit goes under the provider's own name (max_completion_tokens on Groq) and is max_tokens plus the
    model's reasoning allowance (at most MAX_LENGTH); the model's extras (reasoning_effort ...) ride along. A reply cut off
    by the limit is asked once more with a doubled limit; a 400 that names an extra is asked once more without the extras.
    Never raises.
available(store) -> bool      AI answers on and a saved key that is not stopped by a key or model problem (daily limits and
                              cooling do not change it: ask_json then says when to try again in wait_until)
ready(store) -> bool          AI answers on and a saved key usable right now (on, not stopped, not cooling, not at the
                              owner's daily cap, not at the provider's daily limit)
status(store) -> [dict]       per saved key: slot, provider, label, masked, model, requests, cap, state, until, sentence
test_key(entry, store=None) -> (ok, sentence)   one tiny request
models(entry) -> (ids, sentence)                the provider's live /models list (OpenRouter: free ids only)
token_limit(store) -> int | None                tokens per minute of the first usable key's provider
clear(store, provider)                          forget a key or model problem (the owner saved the key again)
model_list(entry, store=None) -> (rows, sentence)  like models, rows {id, json, mode}; with store the list is kept
out_sentence(store) -> str      when every saved key ran out or stopped: the sentence asking for another key ("" otherwise)

Usage per provider lives in the store setting "ai_usage": {provider: {day (UTC), requests, tokens, cooling_until,
exhausted_until, fails, last_error, broken}}. A request is counted before it is sent (OpenRouter counts failed ones too). Per
key: the owner's daily cap (UTC day), requests and tokens per minute paced here, a 429 told apart as per minute (cool down
briefly) or per day (exhausted until its reset; the other key is used), 401/403 and 404 stop the key until the owner saves it
again, network errors and 5xx cool it down with a growing backoff, at most MAX_CALLS requests per ask_json.

The key goes only into the Authorization header of a request to its own provider: never into a message, an event, a log line
or an exception (urllib errors are caught here and turned into plain sentences); redirects are never followed. The insecure
certificate switch of the job feeds never applies here.
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Deque, Dict, List, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from .. import net
from . import keys, providers

USAGE_KEY = "ai_usage"
MODELS_KEY = "ai_models"     # {provider: {ids, modes {id: json mode}, at}}: the live list Load models read last
OUT_KEY = "ai_out_alert"     # True while the alert that every key ran out has been raised
OUT_LINK = "/settings/ai"
_CREDIT_WORDS = ("insufficient_quota", "current quota", "insufficient credits", "out of credits", "no credits",
                 "credit balance", "billing", "payment required")
TIMEOUT_S = 60.0
TEST_TIMEOUT_S = 20.0
MODELS_TIMEOUT_S = 20.0
MAX_CALLS = 4
MIN_REQUEST_S = 0.5          # with a deadline: no request starts with less time than this left
LATE = "No AI answer came in time; jobwatch asks again later."
MAX_LENGTH = 6000            # the longest reply length limit asked for (reasoning allowance and cut-off retry included)
SHORT_WAIT_S = 20.0          # the longest ask_json waits (pacing, a per-minute limit) before it tries the other key instead
DAY_LIMIT_S = 60.0           # a limit that resets later than this is a daily one
COOL_BASE_S = 30.0
COOL_MAX_S = 1800.0
MAX_BODY = 8_000_000
MAX_ERROR_BODY = 65536
MAX_MODELS = 300
_NOT_CHAT = re.compile(r"whisper|tts|guard|embed|orpheus|playai|moderation|rerank|transcrib|image|vision-only", re.I)
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-]{24,}")
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_TRY_AGAIN = re.compile(r"try again in\s+([0-9hms.]+)", re.I)
_MINUTE_WORDS = ("per minute", "per-min", "perminute", "(rpm)", "(tpm)", "rate-limited upstream", "temporarily rate-limited")
_DAY_WORDS = ("per day", "per-day", "perday", "daily", "(rpd)", "(tpd)", "quota", "allocation", "neurons")

_ulock = threading.Lock()
_plock = threading.Lock()
_recent: Dict[str, Deque[Tuple[float, int]]] = {}
_ctx_cache: Dict[str, Any] = {}


class AskResult(NamedTuple):
    ok: bool
    data: Optional[Dict[str, Any]]
    provider: str
    model: str
    error: str
    wait_until: Optional[float]
    calls: int


class _Reply(NamedTuple):
    kind: str                  # ok | minute | day | key | model | format | request | down | network
    sentence: str = ""
    data: Optional[Dict[str, Any]] = None
    wait: float = 0.0          # seconds (minute and day kinds)
    tokens: int = 0


def _clock() -> float:
    return time.time()


def _sleep(s: float) -> None:
    time.sleep(s)


# ------------------------------------------------------------------------------------------------------------ usage
def _day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def next_reset(now: float) -> float:
    """The next UTC midnight: when the daily caps start again (Groq, OpenRouter and Cloudflare count UTC days)."""
    d = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return d.timestamp()


def _blank(now: float) -> Dict[str, Any]:
    return {"day": _day(now), "requests": 0, "tokens": 0, "cooling_until": 0.0, "exhausted_until": 0.0, "fails": 0,
            "last_error": "", "broken": "", "stop": "", "learned": {}}


def _record(usage: Mapping[str, Any], provider: str, now: float) -> Dict[str, Any]:
    r = dict(_blank(now), **(usage.get(provider) if isinstance(usage.get(provider), Mapping) else {}))
    if r.get("day") != _day(now):
        r.update(day=_day(now), requests=0, tokens=0)
    return r


def _usage(store: Any) -> Dict[str, Any]:
    try:
        u = store.get_setting(USAGE_KEY, {})
    except Exception:
        return {}
    return dict(u) if isinstance(u, Mapping) else {}


def _get(store: Any, provider: str, now: float) -> Dict[str, Any]:
    return _record(_usage(store), provider, now)


def _update(store: Any, provider: str, now: float, **changes: Any) -> Dict[str, Any]:
    """Apply `changes` to the provider's usage record ("+requests"/"+tokens"/"+fails" add) and save it."""
    with _ulock:
        u = _usage(store)
        r = _record(u, provider, now)
        for k, v in changes.items():
            if k.startswith("+"):
                r[k[1:]] = int(r.get(k[1:]) or 0) + int(v)
            else:
                r[k] = v
        u[provider] = r
        try:
            store.set_setting(USAGE_KEY, u)
        except Exception:
            pass
        return r


def _log(store: Any, level: str, message: str) -> None:
    try:
        store.log_event(level, message)
    except Exception:
        pass


def _clock_text(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


def _state(entry: Mapping[str, Any], r: Mapping[str, Any], now: float) -> Tuple[str, Optional[float], str]:
    """(state, until, sentence): off | broken | capped | exhausted | cooling | ready."""
    name = providers.label(entry["provider"])
    if not entry.get("on", True):
        return "off", None, "Switched off: jobwatch does not use this key."
    if r.get("broken"):
        return "broken", None, str(r["broken"])
    if int(r.get("requests") or 0) >= int(entry["daily_cap"]):
        until = next_reset(now)
        return "capped", until, ("Reached your daily limit of %d requests. It starts again at %s." % (entry["daily_cap"],
                                                                                                     _clock_text(until)))
    if float(r.get("exhausted_until") or 0) > now:
        until = float(r["exhausted_until"])
        return "exhausted", until, "%s says this key reached its daily limit. jobwatch uses it again at %s." % (
            name, _clock_text(until))
    if float(r.get("cooling_until") or 0) > now:
        until = float(r["cooling_until"])
        why = str(r.get("last_error") or "%s asked jobwatch to slow down." % name)
        return "cooling", until, "%s jobwatch tries again at %s." % (why.rstrip(".") + ".", _clock_text(until))
    return "ready", None, "Ready."


# ---------------------------------------------------------------------------------------------------------- pacing
def _pace_wait(provider: Mapping[str, Any], tokens: int, now: float) -> float:
    """Seconds to wait so this request stays under the provider's requests and tokens per minute (0 = send now)."""
    lim = provider.get("limits") or {}
    rpm, tpm = lim.get("rpm"), lim.get("tpm")
    with _plock:
        dq = _recent.setdefault(provider["key"], deque())
        while dq and dq[0][0] <= now - 60:
            dq.popleft()
        wait = 0.0
        if rpm and len(dq) >= rpm:
            wait = dq[len(dq) - rpm][0] + 60 - now
        if tpm and tokens <= tpm:
            used = sum(t for _at, t in dq)
            for at, t in dq:
                if used + tokens <= tpm:
                    break
                used -= t
                wait = max(wait, at + 60 - now)
        return max(0.0, wait)


def _paced(provider: Mapping[str, Any], tokens: int, now: float) -> None:
    with _plock:
        _recent.setdefault(provider["key"], deque()).append((now, int(tokens)))


def _settle(provider: Mapping[str, Any], estimate: int, actual: int) -> None:
    """Replace the newest token estimate with what the provider counted."""
    with _plock:
        dq = _recent.get(provider["key"])
        if dq and actual > 0 and dq[-1][1] == estimate:
            dq[-1] = (dq[-1][0], int(actual))


# ------------------------------------------------------------------------------------------------------------ http
def _ctx() -> ssl.SSLContext:
    if "ctx" not in _ctx_cache:
        _ctx_cache["ctx"] = net._build_ctx(False)
    return _ctx_cache["ctx"]


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class _Refused(Exception):
    pass


def _http(url: str, key: str, payload: Optional[dict], timeout: float,
          extra: Optional[Mapping[str, str]] = None) -> Tuple[int, Any, str]:
    """(status, headers, body text) for any HTTP answer; network failures raise. https only, except to this computer.
    `extra`: the provider's own optional headers (providers.headers), never one that carries a key or a referrer."""
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    if not (u.scheme == "https" or (u.scheme == "http" and _loopback(host))) or "@" in u.netloc:
        raise _Refused()
    handlers: List[Any] = [net._NoRedirect, urllib.request.HTTPSHandler(context=_ctx())]
    if _loopback(host):
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    headers = {"User-Agent": net.UA, "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    headers.update({k: v for k, v in (extra or {}).items() if k.lower() not in providers.FORBIDDEN_HEADERS})
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                return 413, r.headers, ""
            return r.status, r.headers, raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(MAX_ERROR_BODY)
        except Exception:
            raw = b""
        hdrs = e.headers
        e.close()
        return e.code, hdrs, raw.decode("utf-8", "replace")


def _clean(text: Any, entry: Mapping[str, Any]) -> str:
    """Provider text made safe to show: the key and account id and anything that looks like a token removed, one line."""
    s = " ".join(str(text or "").split())
    for v in (entry.get("key"), entry.get("account_id")):
        if v and len(str(v)) >= 4:
            s = s.replace(str(v), "")
    return _LONG_TOKEN.sub("…", s)[:200]


def _network_sentence(e: BaseException, name: str, base: str, timeout: float) -> str:
    if isinstance(e, _Refused):
        return "jobwatch only talks to %s over https (or to this computer). Check the address." % name
    reason = getattr(e, "reason", e)
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason).lower():
        n = max(1, int(round(timeout)))
        return "%s did not answer within %d second%s. Check your internet connection and try again." % (
            name, n, "" if n == 1 else "s")
    if isinstance(reason, ssl.SSLError) or net._is_ssl(e):
        return ("The HTTPS certificate check for %s failed (typical on work laptops that inspect HTTPS). Try: pip install "
                "truststore." % name)
    if isinstance(reason, ConnectionRefusedError) and _loopback((urlsplit(base).hostname or "").lower()):
        return "Nothing answers at %s. Start Ollama or LM Studio's server with a model loaded, then try again." % base
    return "Could not reach %s (%s). Check your internet connection, VPN or proxy." % (name, type(reason).__name__)


def _seconds(v: Any) -> Optional[float]:
    """Seconds from a Retry-After value (seconds or an HTTP date) or a duration such as 2m59.56s, 14h12m, 520ms."""
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return max(0.0, float(s))
    except ValueError:
        pass
    parts = _DURATION.findall(s)
    if parts and "".join(n + u for n, u in parts) == s.replace(" ", ""):
        mult = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
        return sum(float(n) * mult[u] for n, u in parts)
    try:
        return max(0.0, parsedate_to_datetime(s).timestamp() - _clock())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _error_text(body: str) -> str:
    try:
        d = json.loads(body)
    except ValueError:
        return body[:500]
    err = d.get("error") if isinstance(d, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("code") or "")
    if isinstance(d, dict) and isinstance(d.get("errors"), list) and d["errors"]:
        first = d["errors"][0]
        return str(first.get("message") if isinstance(first, dict) else first)
    return str(err or (d.get("message") if isinstance(d, dict) else "") or "")


def _limit(headers: Any, body: str, now: float) -> Tuple[str, float]:
    """A 429 as ("minute", seconds to wait) or ("day", seconds until it resets)."""
    h = {str(k).lower(): v for k, v in (headers.items() if headers is not None else ())}
    text = _error_text(body).lower()
    ra = _seconds(h.get("retry-after"))
    ms = _seconds(h.get("retry-after-ms"))
    if ra is None and ms is not None:
        ra = ms / 1000.0
    again = _TRY_AGAIN.search(text)
    hint = _seconds(again.group(1).rstrip(".")) if again else None
    reset_req = _seconds(h.get("x-ratelimit-reset-requests"))
    remaining = str(h.get("x-ratelimit-remaining-requests") or "").strip()
    epoch = h.get("x-ratelimit-reset")
    until_epoch = None
    try:
        if epoch:
            v = float(epoch)
            until_epoch = v / 1000.0 if v > 1e11 else v
    except ValueError:
        pass
    soon = until_epoch - now if until_epoch and until_epoch > now else None
    if any(w in text for w in _MINUTE_WORDS):
        return "minute", min(ra or hint or soon or 20.0, 60.0)
    if any(w in text for w in _DAY_WORDS):
        wait = hint or ra or (until_epoch - now if until_epoch else None)
        return "day", wait if wait and wait > DAY_LIMIT_S else next_reset(now) - now
    if ra is not None and ra > DAY_LIMIT_S:
        return "day", ra
    if remaining == "0" and reset_req and reset_req > DAY_LIMIT_S:
        return "day", reset_req
    if until_epoch and until_epoch - now > DAY_LIMIT_S:
        return "day", until_epoch - now
    return "minute", min(ra or hint or soon or 20.0, 60.0)


def _parse_object(content: Any) -> Optional[Dict[str, Any]]:
    s = str(content or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", s)
    for cand in (s, s[s.find("{"): s.rfind("}") + 1] if "{" in s else ""):
        try:
            v = json.loads(cand)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def _schema_prompt(schema: Mapping[str, Any]) -> str:
    return "Reply with only a JSON object matching this schema: " + json.dumps(schema, separators=(",", ":"))


def _body(entry: Mapping[str, Any], system: str, user: str, schema: Mapping[str, Any], limit: int, mode: str,
          extras: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The chat request: the reply length limit under the provider's own name for it (providers.length_param), then the
    model's extras (providers.extras, never one of the fields set here)."""
    p = providers.get(entry["provider"]) or {}
    sys_text = system if mode == "json_schema" else (system.rstrip() + "\n\n" + _schema_prompt(schema)).strip()
    body: Dict[str, Any] = {"model": entry["model"], "messages": [{"role": "system", "content": sys_text},
                                                                 {"role": "user", "content": user}],
                            providers.length_param(p): int(limit), "temperature": 0}
    body.update({k: v for k, v in (extras or {}).items() if k not in body and k not in providers.RESERVED})
    if mode == "json_schema":
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "answers", "strict": schema.get("additionalProperties") is False, "schema": dict(schema)}}
    elif mode == "json_object":
        body["response_format"] = {"type": "json_object"}
    return body


def _classify(entry: Mapping[str, Any], status: int, headers: Any, text: str, now: float, mode: str,
              extras: Optional[Mapping[str, Any]] = None) -> _Reply:
    """A non-200 answer as a _Reply with a plain sentence. A 400/422 that names one of the extras sent is kind "extras"."""
    p = providers.get(entry["provider"]) or {}
    name, model = p.get("label", entry["provider"]), entry["model"]
    msg = _clean(_error_text(text), entry)
    low = (text or "").lower()
    if status in (400, 422) and any(k.lower() in low for k in (extras or {})):
        return _Reply("extras", "%s did not accept a setting jobwatch sends for %s." % (name, model))
    out = "%s says this key has no credits left. Add credits there, or save another key in Settings, AI answers." % name
    if status == 402:
        hdrs = {str(k).lower(): v for k, v in (headers.items() if headers is not None else ())}
        if "in_flight" in low or hdrs.get("retry-after"):
            return _Reply("minute", "%s asked jobwatch to wait while its spending check settles." % name,
                          wait=min(_seconds(hdrs.get("retry-after")) or 20.0, 60.0))
        return _Reply("credits", out)
    timed = any(w in low for w in _MINUTE_WORDS + _DAY_WORDS[:3])
    if status in (403, 429) and any(w in low for w in _CREDIT_WORDS) and not timed:
        return _Reply("credits", out)
    if status == 403 and ("budget" in low or "credit" in low):
        return _Reply("credits", "%s says this key used up its budget. Raise it there, or save another key in Settings, AI "
                                 "answers." % name)
    if status == 429:
        kind, wait = _limit(headers, text, now)
        return _Reply(kind, ("%s says this key reached its daily limit." % name if kind == "day"
                             else "%s asked jobwatch to slow down." % name), wait=wait)
    if status in (401, 403):
        page = p.get("key_page") or ""
        return _Reply("key", "%s did not accept the key (HTTP %d). Copy the whole key again%s, paste it and save it." % (
            name, status, " from " + page if page else ""))
    if status == 404 and mode != "prompt" and any(w in low for w in ("requested parameters", "response_format",
                                                                         "structured output", "json_schema")):
        return _Reply("format", "%s has no endpoint for %s that takes this request format." % (name, model))
    if status == 404 and ("data policy" in low or "privacy" in low):
        return _Reply("model", "%s has no endpoint for %s that fits your privacy settings there. Allow more providers in "
                               "%s's privacy settings, or choose another model, and save it." % (name, model, name))
    if status == 404:
        return _Reply("model", "%s does not offer the model %s to this key. Choose another model (Load models lists them) and "
                               "save it." % (name, model))
    if status in (400, 422) and mode != "prompt":
        return _Reply("format", "%s did not accept the request format." % name)
    if status in (400, 413, 422):
        return _Reply("request", "%s did not accept the request (HTTP %d)%s." % (name, status, ": " + msg if msg else ""))
    if 300 <= status < 400:
        return _Reply("request", "%s answered with a redirect, which jobwatch does not follow. Check the address." % name)
    if status >= 500 or status == 408:
        return _Reply("down", "%s had a problem of its own (HTTP %d)." % (name, status))
    return _Reply("request", "%s answered HTTP %d%s." % (name, status, ": " + msg if msg else ""))


def _chat(entry: Mapping[str, Any], system: str, user: str, schema: Mapping[str, Any], limit: int, mode: str,
          now: float, timeout: Optional[float] = None, extras: Optional[Mapping[str, Any]] = None) -> _Reply:
    timeout = timeout or TIMEOUT_S
    p = providers.get(entry["provider"]) or {}
    name, base = p.get("label", entry["provider"]), providers.base_url(entry)
    try:
        status, headers, text = _http(base + "/chat/completions", entry.get("key") or "",
                                      _body(entry, system, user, schema, limit, mode, extras), timeout, providers.headers(p))
    except Exception as e:
        return _Reply("network", _network_sentence(e, name, base, timeout))
    if status != 200:
        return _classify(entry, status, headers, text, now, mode, extras)
    try:
        d = json.loads(text)
        err = d.get("error") if isinstance(d, dict) and "choices" not in d else None
        if isinstance(err, dict) and int(err.get("code") or 0) >= 400:
            return _classify(entry, int(err["code"]), headers, text, now, mode, extras)
        choice = d["choices"][0]
        content = (choice.get("message") or {}).get("content")
        finish = str(choice.get("finish_reason") or "")
        tokens = int(((d.get("usage") or {}).get("total_tokens")) or 0)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return _Reply("format_reply", "%s answered, but not with a chat reply. Check the address." % name)
    obj = _parse_object(content)
    if obj is None or any(k not in obj for k in (schema.get("required") or []) if isinstance(k, str)):
        if finish == "length":
            return _Reply("cut_off", "%s answered, but the answer was cut off at %d tokens." % (name, limit), tokens=tokens)
        return _Reply("bad_json", "%s answered, but the answer was not the JSON object jobwatch asked for." % name,
                      tokens=tokens)
    return _Reply("ok", data=obj, tokens=tokens)


# ------------------------------------------------------------------------------------------------------------ public
def _fail(error: str, calls: int = 0, wait: Optional[float] = None, provider: str = "", model: str = "") -> AskResult:
    return AskResult(False, None, provider, model, error, wait, calls)


def ask_json(store: Any, system: str, user: str, schema: Mapping[str, Any], *, max_tokens: int = 1200,
             deadline: Optional[float] = None) -> AskResult:
    """`deadline` (a time.time() value): no request starts after it, each request's timeout is cut to the time left, no wait
    runs past it; a call that ran out of time returns ok False, error LATE and wait_until None. None: no deadline."""
    try:
        return _ask(store, str(system or ""), str(user or ""), dict(schema or {}), int(max_tokens),
                    None if deadline is None else float(deadline))
    except Exception as e:
        return _fail("AI answers failed (%s)." % type(e).__name__)


def _ask(store: Any, system: str, user: str, schema: Dict[str, Any], max_tokens: int,
         deadline: Optional[float] = None) -> AskResult:
    def fits(wait: float) -> bool:
        return deadline is None or _clock() + wait + MIN_REQUEST_S < deadline

    if not keys.enabled():
        return _fail("AI answers are off in Settings.")
    entries = keys.load()
    if not entries:
        return _fail("No AI key is saved. Add one in Settings, AI answers.")
    prompt_tokens = (len(system) + len(user) + len(json.dumps(schema))) // 4
    calls, errors, waits = 0, [], []
    last = ("", "")
    for entry in entries:
        p = providers.get(entry["provider"])
        if p is None:
            continue
        prov, name = p["key"], p["label"]
        last = (prov, entry["model"])
        mode = _mode(store, p, entry["model"])
        extras = providers.extras(p, entry["model"])
        learned = _get(store, prov, _clock()).get("learned") or {}
        if learned.get("model") == entry["model"]:              # what worked last time for this key and model
            mode = str(learned.get("mode")) if learned.get("mode") in providers.JSON_MODES else mode
            extras = extras if learned.get("extras", True) else {}
        first = (mode, bool(extras))
        limit = min(MAX_LENGTH, max_tokens + providers.reasoning_allowance(p, entry["model"]))
        tries, grown = 0, False
        while calls < MAX_CALLS:
            if not fits(0):
                return _fail(LATE, calls, None, *last)
            estimate = prompt_tokens + limit // 2
            now = _clock()
            state, until, sentence = _state(entry, _get(store, prov, now), now)
            if state != "ready":
                if until:
                    waits.append(until)
                if state != "off":
                    errors.append("%s: %s" % (name, sentence))
                break
            wait = _pace_wait(p, estimate, now)
            if wait > SHORT_WAIT_S or not fits(wait):
                _update(store, prov, now, cooling_until=now + wait, last_error="jobwatch keeps to %s's per-minute limit." % name)
                waits.append(now + wait)
                errors.append("%s: busy for %d more seconds (its per-minute limit)." % (name, int(wait)))
                break
            if wait > 0:
                _sleep(wait)
                now = _clock()
            _update(store, prov, now, **{"+requests": 1})
            _paced(p, estimate, now)
            calls += 1
            tries += 1
            r = _chat(entry, system, user, schema, limit, mode, now, extras=extras,
                      timeout=None if deadline is None else max(0.1, min(TIMEOUT_S, deadline - _clock())))
            if r.kind == "network" and deadline is not None and _clock() >= deadline - 0.05:
                return _fail(LATE, calls, None, *last)          # cut off by the deadline, not the provider's fault
            if r.tokens:
                _settle(p, estimate, r.tokens)
                _update(store, prov, now, **{"+tokens": r.tokens})
            if r.kind == "ok":
                changes: Dict[str, Any] = {"cooling_until": 0.0, "fails": 0, "last_error": ""}
                if (mode, bool(extras)) != first:
                    changes["learned"] = {"model": entry["model"], "mode": mode, "extras": bool(extras)}
                _update(store, prov, now, **changes)
                _notice_out(store)
                return AskResult(True, r.data, prov, entry["model"], "", None, calls)
            if r.kind == "format":
                mode = "prompt"
                continue
            if r.kind == "extras" and extras:
                extras = {}
                continue
            if r.kind == "cut_off" and not grown and limit < MAX_LENGTH:
                limit, grown = min(MAX_LENGTH, limit * 2), True
                continue
            if r.kind in ("bad_json", "format_reply", "cut_off"):
                _update(store, prov, now, last_error=r.sentence)
                if tries < 2 and r.kind == "bad_json":
                    continue
                errors.append(r.sentence)
                break
            if r.kind == "minute":
                if r.wait <= SHORT_WAIT_S and tries < 2 and fits(r.wait):
                    _sleep(r.wait)
                    continue
                _update(store, prov, now, cooling_until=now + r.wait, last_error=r.sentence)
                waits.append(now + r.wait)
                errors.append(r.sentence)
                break
            if r.kind == "day":
                _update(store, prov, now, exhausted_until=now + r.wait, last_error=r.sentence)
                waits.append(now + r.wait)
                errors.append(r.sentence)
                _log(store, "info", "AI answers: %s reached its daily limit; jobwatch uses it again at %s." % (
                    name, _clock_text(now + r.wait)))
                break
            if r.kind in ("key", "model", "credits"):
                _update(store, prov, now, broken=r.sentence, last_error=r.sentence, stop=r.kind)
                errors.append(r.sentence)
                _log(store, "warn", "AI answers: jobwatch stopped using the %s key until you save it again in Settings, AI "
                                    "answers (%s)." % (name, {"key": "the key was not accepted", "credits": "no credits left"}
                                                       .get(r.kind, "the model is not offered")))
                break
            if r.kind in ("down", "network"):
                rec = _update(store, prov, now, **{"+fails": 1})
                cool = min(COOL_MAX_S, COOL_BASE_S * 2 ** max(0, int(rec["fails"]) - 1))
                _update(store, prov, now, cooling_until=now + cool, last_error=r.sentence)
                waits.append(now + cool)
                errors.append(r.sentence)
                break
            _update(store, prov, now, last_error=r.sentence)
            errors.append(r.sentence)
            break
    _notice_out(store)
    return _fail(" ".join(dict.fromkeys(errors)) or "No AI key could answer.", calls, min(waits) if waits else None, *last)


def clear(store: Any, provider: str) -> None:
    """Forget a key or model problem, cooling, a daily stop and the request format learned for the model (the owner saved the
    key again); today's count stays."""
    try:
        _update(store, str(provider), _clock(), broken="", last_error="", cooling_until=0.0, exhausted_until=0.0, fails=0,
                learned={}, stop="")
        _notice_out(store)
    except Exception:
        pass


def available(store: Any) -> bool:
    try:
        if not keys.enabled():
            return False
        now = _clock()
        u = _usage(store)
        return any(e["on"] and not _record(u, e["provider"], now).get("broken") for e in keys.load())
    except Exception:
        return False


def ready(store: Any) -> bool:
    try:
        if not keys.enabled():
            return False
        now = _clock()
        u = _usage(store)
        return any(_state(e, _record(u, e["provider"], now), now)[0] == "ready" for e in keys.load())
    except Exception:
        return False


def status(store: Any) -> List[Dict[str, Any]]:
    out = []
    try:
        now = _clock()
        u = _usage(store)
        for i, e in enumerate(keys.load()):
            r = _record(u, e["provider"], now)
            state, until, sentence = _state(e, r, now)
            out.append({"slot": i + 1, "provider": e["provider"], "label": providers.label(e["provider"]),
                        "masked": keys.masked(e["key"]), "model": e["model"], "requests": int(r["requests"]),
                        "cap": int(e["daily_cap"]), "tokens": int(r["tokens"]), "state": state, "until": until,
                        "sentence": sentence, "on": bool(e["on"])})
    except Exception:
        return out
    return out


def token_limit(store: Any) -> Optional[int]:
    for row in status(store):
        if row["state"] == "ready":
            p = providers.get(row["provider"]) or {}
            return (p.get("limits") or {}).get("tpm")
    return None


def test_key(entry: Mapping[str, Any], store: Any = None) -> Tuple[bool, str]:
    """One tiny request with this key and model -> (works, a plain sentence). With `store` the request is counted, and a key
    or model problem stops the key (a success clears it)."""
    try:
        p = providers.get(entry.get("provider"))
        if p is None:
            return False, "Choose a provider first."
        name, now = p["label"], _clock()
        if store is not None:
            _update(store, p["key"], now, **{"+requests": 1})
        r = _chat(dict(entry), "Reply with the JSON object {\"ok\": true}.", "Say ok.", {"type": "object"}, 16, "prompt",
                  now, TEST_TIMEOUT_S)
        if store is not None and r.tokens:
            _update(store, p["key"], now, **{"+tokens": r.tokens})
        if r.kind in ("ok", "bad_json", "cut_off"):
            if store is not None:
                _update(store, p["key"], now, broken="", last_error="", fails=0, cooling_until=0.0, stop="")
                _notice_out(store)
            return True, "%s answered with %s. This key works." % (name, entry.get("model"))
        if r.kind in ("minute", "day"):
            if store is not None and r.kind == "day":
                _update(store, p["key"], now, broken="", exhausted_until=now + r.wait, last_error=r.sentence)
            return True, ("%s accepted the key, but it reached its %s limit, so jobwatch waits before it uses it." % (
                name, "daily" if r.kind == "day" else "per-minute"))
        if store is not None and r.kind in ("key", "model", "credits"):
            _update(store, p["key"], now, broken=r.sentence, last_error=r.sentence, stop=r.kind)
            _notice_out(store)
        return False, r.sentence
    except Exception as e:
        return False, "The test failed (%s)." % type(e).__name__


def _live_mode(params: Any) -> str:
    sp = set(params or [])
    return "json_schema" if "structured_outputs" in sp else "json_object" if "response_format" in sp else "prompt"


def _mode(store: Any, p: Mapping[str, Any], model: str) -> str:
    """How to ask `model` for JSON: the data file's mode for a model it lists, else the mode the live list gave it (Load
    models), else the provider's default."""
    if providers.has_model(p, model):
        return providers.json_mode(p, model)
    try:
        live = ((store.get_setting(MODELS_KEY, {}) or {}).get(p["key"]) or {}).get("modes") or {}
    except Exception:
        live = {}
    mode = live.get(model) if isinstance(live, Mapping) else None
    return str(mode) if mode in providers.JSON_MODES else providers.json_mode(p, model)


def model_list(entry: Mapping[str, Any], store: Any = None) -> Tuple[List[Dict[str, Any]], str]:
    """([{id, json, mode}], sentence): the provider's live /models list (OpenRouter: free models only; known models first;
    json: the model takes a JSON output format, from its supported_parameters when the list gives them), or the models
    jobwatch knows with a sentence saying why the live list could not be read. With `store` a live list is kept
    (MODELS_KEY) for the model field's suggestions and the JSON mode of a model the data file does not list."""
    p = providers.get(entry.get("provider"))
    if p is None:
        return [], "Choose a provider first."
    name, known = p["label"], providers.model_ids(p)

    def row(i: str, mode: str) -> Dict[str, Any]:
        return {"id": i, "json": mode != "prompt", "mode": mode}
    fallback_rows = [row(i, providers.json_mode(p, i)) for i in known]
    base = providers.base_url(entry)
    fallback = (" These are the models jobwatch knows." if known else "")
    try:
        status_, _h, text = _http(base + "/models", str(entry.get("key") or ""), None, MODELS_TIMEOUT_S, providers.headers(p))
    except Exception as e:
        return fallback_rows, _network_sentence(e, name, base, MODELS_TIMEOUT_S) + fallback
    if status_ != 200:
        return fallback_rows, _classify(entry, status_, _h, text, _clock(), "prompt").sentence + fallback
    try:
        listed = [r for r in json.loads(text).get("data") or [] if isinstance(r, dict) and r.get("id")]
    except (ValueError, AttributeError, KeyError, TypeError):
        return fallback_rows, "%s's model list could not be read.%s" % (name, fallback)
    modes: Dict[str, str] = {}
    for r in listed:
        i = str(r["id"])
        if p.get("free_suffix") and not (i.endswith(p["free_suffix"]) or i in set(p.get("free_ids") or [])):
            continue
        if _NOT_CHAT.search(i) or i in modes:
            continue
        given = "supported_parameters" in r and not providers.has_model(p, i)
        modes[i] = _live_mode(r.get("supported_parameters")) if given else providers.json_mode(p, i)
    ids = [i for i in known if i in modes] + sorted(i for i in modes if i not in known)
    if not ids:
        return fallback_rows, "%s lists no model jobwatch can use.%s" % (name, fallback)
    ids = ids[:MAX_MODELS]
    if store is not None:
        try:
            cache = dict(store.get_setting(MODELS_KEY, {}) or {})
            cache[p["key"]] = {"ids": ids, "modes": {i: modes[i] for i in ids},
                               "at": datetime.now().isoformat(timespec="seconds")}
            store.set_setting(MODELS_KEY, cache)
        except Exception:
            pass
    return [row(i, modes[i]) for i in ids], ""


def models(entry: Mapping[str, Any]) -> Tuple[List[str], str]:
    """(model ids, sentence): model_list without the JSON marks."""
    rows, sentence = model_list(entry)
    return [r["id"] for r in rows], sentence


# ------------------------------------------------------------------------------------------------------- ran out
def out_reasons(store: Any) -> List[Tuple[str, str, bool]]:
    """[(provider label, why, ran out)] when AI answers are on, a key is saved and none can answer for longer than a
    cool-down: every key that is on is at a daily limit, at the owner's cap or stopped. [] otherwise."""
    try:
        if not keys.enabled():
            return []
        entries = keys.load()
        now, u = _clock(), _usage(store)
        out: List[Tuple[str, str, bool]] = []
        for e in entries:
            r = _record(u, e["provider"], now)
            state, until, _sentence = _state(e, r, now)
            name = providers.label(e["provider"]).split(" (", 1)[0]
            if state in ("ready", "cooling"):
                return []
            if state == "exhausted":
                out.append((name, "daily free limit until %s" % _clock_text(until or now), True))
            elif state == "capped":
                out.append((name, "your daily limit until %s" % _clock_text(until or now), True))
            elif state == "broken":
                why = {"credits": ("no credits left", True), "key": ("key not accepted", False),
                       "model": ("model not offered", False)}.get(str(r.get("stop") or ""), ("stopped", False))
                out.append((name,) + why)
        return out
    except Exception:
        return []


def out_sentence(store: Any) -> str:
    reasons = out_reasons(store)
    if not reasons:
        return ""
    what = "Your AI key%s %s" % ("s" if len(reasons) > 1 else "", "ran out" if all(r[2] for r in reasons) else "cannot answer")
    return ("%s (%s). Add another key in Settings, AI answers. Until then jobwatch answers only from your own facts."
            % (what, "; ".join("%s: %s" % (n, w) for n, w, _r in reasons)))


def _notice_out(store: Any) -> None:
    """One alert when the keys stop being able to answer, none again until a key answered in between."""
    try:
        text = out_sentence(store)
        raised = bool(store.get_setting(OUT_KEY, False))
        if text and not raised:
            store.set_setting(OUT_KEY, True)
            _log(store, "warn", "AI answers: " + text)
            from .. import notify
            notify.notify(text.split(" (", 1)[0], text, True, "Your AI key ran out.", link=OUT_LINK, kind="ai")
        elif not text and raised:
            store.set_setting(OUT_KEY, False)
    except Exception:
        pass
