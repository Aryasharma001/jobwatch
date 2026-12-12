"""HTTP helper: stdlib only, robust on locked-down work laptops. Baseline by lead; hardened + tested by the core agent.

Certificate fallback chain: truststore (OS store) -> default context -> certifi/system bundle -> curl (curl.exe on Windows uses the OS
certificate store). JOBWATCH_FORCE_CURL=1 forces curl (read on every request). set_insecure(True) is an explicit opt-in for read-only
public feeds.

Errors: HttpError(status) for HTTP >= 400 answers; it is raised immediately for 4xx (except 408/429, which are retried) and after the
retries are used up for 5xx. Network failures (DNS, refused, timeout) are retried with backoff and the last exception is re-raised.
A certificate failure switches to curl once (sticky for the process) and is otherwise raised without retrying.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zlib
from typing import Optional, Tuple
from urllib.parse import urlparse

UA = "Mozilla/5.0 (compatible; jobwatch-personal/0.3)"
_state = {"curl": False, "insecure": False}
_ctx_cache: dict = {}
_host_lock = threading.Lock()
_host_last: dict = {}
MIN_SPACING = 0.2   # seconds between requests to the same host
BACKOFF = 1.5       # retry n waits BACKOFF * n seconds (tests shrink it)
MAX_RETRY_AFTER = 30.0
_NO_RETRY_4XX = lambda status: 400 <= status < 500 and status not in (408, 429)  # noqa: E731


class HttpError(Exception):
    def __init__(self, status: int, url: str = "", retry_after: Optional[float] = None):
        super().__init__(f"HTTP {status} for {url}")
        self.status, self.url, self.retry_after = status, url, retry_after


def set_insecure(flag: bool) -> None:
    _state["insecure"] = bool(flag)
    _ctx_cache.clear()


def _force_curl() -> bool:
    return _state["curl"] or bool(os.environ.get("JOBWATCH_FORCE_CURL"))


def _ssl_ctx():
    key = bool(_state["insecure"])
    if key in _ctx_cache:
        return _ctx_cache[key]
    ctx = _build_ctx(key)
    _ctx_cache[key] = ctx
    return ctx


def _build_ctx(insecure: bool):
    if insecure:
        return ssl._create_unverified_context()
    try:
        import truststore  # type: ignore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
        return ctx
    cands = [os.environ.get("SSL_CERT_FILE", "")]
    try:
        import certifi  # type: ignore
        cands.append(certifi.where())
    except ImportError:
        pass
    cands += ["/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"]
    for c in cands:
        if c and os.path.exists(c):
            return ssl.create_default_context(cafile=c)
    return ctx


def _curl_bin():
    return shutil.which("curl.exe" if os.name == "nt" else "curl")


def _is_ssl(e: BaseException) -> bool:
    return (isinstance(e, ssl.SSLError) or (isinstance(e, urllib.error.URLError) and isinstance(e.reason, ssl.SSLError))
            or "CERTIFICATE_VERIFY" in str(e) or "SSL certificate problem" in str(e))


def _space(url: str) -> None:
    host = urlparse(url).netloc.lower()
    with _host_lock:
        now = time.time()
        wait = _host_last.get(host, 0) + MIN_SPACING - now
        _host_last[host] = max(now, _host_last.get(host, 0) + MIN_SPACING)
    if wait > 0:
        time.sleep(wait)


def _via_curl(url, data, timeout, headers):
    exe = _curl_bin()
    if not exe:
        raise RuntimeError("curl not found")
    cmd = [exe, "-sS", "-L", "--compressed", "-m", str(int(timeout)), "-A", UA, "-H", "Accept: application/json, */*;q=0.5",
           "-w", "\n%{http_code}"]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    if _state["insecure"]:
        cmd.append("-k")
    inp = None
    if data is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        inp = data
    cmd.append(url)
    r = subprocess.run(cmd, input=inp, capture_output=True, timeout=timeout + 15)
    if r.returncode != 0:
        raise RuntimeError("curl: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    body, _, code = r.stdout.rpartition(b"\n")
    code = int(code or 0)
    if code >= 400:
        raise HttpError(code, url)
    return body.decode("utf-8", "replace")


def _retry_after(headers) -> Optional[float]:
    try:
        v = headers.get("Retry-After") if headers is not None else None
        return min(float(v), MAX_RETRY_AFTER) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None  # an HTTP-date form: fall back to the normal backoff


def _via_urllib(url, data, timeout, headers):
    h = {"User-Agent": UA, "Accept": "application/json, application/xml, text/*;q=0.8, */*;q=0.5", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
            raw = r.read()
            enc = (r.headers.get("Content-Encoding") or "").lower()
            if enc == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            elif enc == "deflate":
                raw = zlib.decompress(raw)
            return raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
    except urllib.error.HTTPError as e:
        ra = _retry_after(e.headers)
        e.close()
        raise HttpError(e.code, url, ra) from None


def _request(url, data, timeout, retries, headers):
    err: Optional[BaseException] = None
    attempt, retries, switched = 0, max(0, int(retries)), False
    while True:
        _space(url)
        wait = None
        try:
            return _via_curl(url, data, timeout, headers) if _force_curl() else _via_urllib(url, data, timeout, headers)
        except HttpError as e:
            if _NO_RETRY_4XX(e.status):
                raise
            err, wait = e, e.retry_after
        except Exception as e:
            if _is_ssl(e):
                if not _force_curl() and not switched and _curl_bin():
                    _state["curl"], switched = True, True  # Python cannot verify certificates here; curl uses the OS store
                    continue
                raise
            err = e
        if attempt >= retries:
            raise err
        attempt += 1
        time.sleep(wait if wait is not None else BACKOFF * attempt)


def http_get(url: str, timeout: float = 30, retries: int = 3, headers: Optional[dict] = None) -> str:
    return _request(url, None, timeout, retries, headers)


def http_post_json(url: str, payload: dict, timeout: float = 30, retries: int = 3) -> str:
    return _request(url, json.dumps(payload).encode(), timeout, retries, None)


def get_json(url: str, **kw):
    return json.loads(http_get(url, **kw))


def post_json(url: str, payload: dict, **kw):
    return json.loads(http_post_json(url, payload, **kw))


PREFLIGHT_URL = "https://api.lever.co/v0/postings/palantir?mode=json&limit=1"


def preflight(url: Optional[str] = None) -> Tuple[bool, str]:
    """(ok, human-readable diagnosis). Fetches one small public URL (`url` is only for tests)."""
    test = url or PREFLIGHT_URL
    try:
        http_get(test, timeout=25, retries=1)
        return True, "network ok" + (" (using curl)" if _force_curl() else "")
    except Exception as e:
        if _is_ssl(e):
            return False, ("HTTPS certificate check failed (typical on work laptops that inspect HTTPS). Try: pip install truststore, "
                           "or start with --insecure (read-only public job feeds only).")
        return False, f"cannot reach job feeds: {type(e).__name__}: {str(e)[:120]}. Check internet/VPN/proxy."
