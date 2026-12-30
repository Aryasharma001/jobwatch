"""HTTP helper: stdlib only, robust on locked-down work laptops. Baseline by lead; hardened + tested by the core agent.

Certificate fallback chain: truststore (OS store) -> default context -> certifi/system bundle -> curl (curl.exe on Windows uses the OS
certificate store). JOBWATCH_FORCE_CURL=1 forces curl (read on every request). set_insecure(True) is an explicit opt-in for read-only
public feeds.

Errors: HttpError(status) for HTTP >= 400 answers; it is raised immediately for 4xx (except 408/429, which are retried) and after the
retries are used up for 5xx. Network failures (DNS, refused, timeout) are retried with backoff and the last exception is re-raised.
A certificate failure switches to curl once (sticky for the process) and is otherwise raised without retrying.

Metering: inside `with metering(Meter())` (per thread) every request adds its host's requests, bytes on the wire, seconds and
HTTP 429/403 answers to the meter. A host that answers 429 there is held: it is not asked again while the meter lives (the rest
of a market sweep), and its Retry-After is recorded so the next sweep waits for it too. get_page() is a conditional GET.

Every hop (the first URL and each redirect, at most MAX_REDIRECTS, followed here and never by urllib or curl) must be http(s), must
not be an off-limits job site and must resolve only to public addresses (ALLOW_PRIVATE / allow_private() lift the last rule for
local fixture servers); a refused hop raises HttpError(BLOCKED) before it is requested. Bodies are capped at MAX_RESPONSE_BYTES,
after decompression too.
"""
from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zlib
from email.utils import parsedate_to_datetime
from typing import Dict, NamedTuple, Optional, Tuple
from urllib.parse import urljoin, urlparse, urlsplit

UA = "Mozilla/5.0 (compatible; jobwatch-personal/0.3)"
_state = {"curl": False, "insecure": False}
_ctx_cache: dict = {}
_host_lock = threading.Lock()
_host_last: dict = {}
MIN_SPACING = 0.2   # seconds between requests to the same host
# Vendors whose rate limit counts every tenant host together (acme.keka.com, globex.keka.com ...): one spacing per vendor.
SHARED_SPACING = {"keka.com": 0.5, "zohorecruit.in": 0.5, "zohorecruit.com": 0.5, "workable.com": 3.0}
BACKOFF = 1.5       # retry n waits BACKOFF * n seconds (tests shrink it)
MAX_RETRY_AFTER = 30.0
_NO_RETRY_4XX = lambda status: 400 <= status < 500 and status not in (408, 429)  # noqa: E731
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 20_000_000
ALLOW_PRIVATE = False
BLOCKED = 403
TOO_LARGE = 413
_REDIRECT_CODES = (301, 302, 303, 307, 308)
_BAD_URL_CHARS = re.compile(r"[\x00-\x20\x7f\\]")


class HttpError(Exception):
    def __init__(self, status: int, url: str = "", retry_after: Optional[float] = None, reason: str = "",
                 hold: Optional[float] = None):
        super().__init__(f"{reason or 'HTTP %d' % status} for {url}")
        self.status, self.url, self.retry_after, self.reason = status, url, retry_after, reason
        self.hold = hold        # the server's whole Retry-After in seconds (retry_after is capped for in-request waits)


HELD_REASON = "skipped: this site asked jobwatch to slow down earlier in this sweep"


class Meter:
    """Per-host counters of one sweep (thread-safe): requests, bytes, seconds, 429 and 403 answers, and the held hosts."""

    def __init__(self, holds: Optional[Dict[str, float]] = None):
        self._lock = threading.Lock()
        self.hosts: Dict[str, dict] = {}
        self.held: Dict[str, float] = dict(holds or {})     # host -> seconds its Retry-After asked for (0: none given)

    def _host(self, host: str) -> dict:
        return self.hosts.setdefault(host, {"requests": 0, "bytes": 0, "seconds": 0.0, "429": 0, "403": 0, "skipped": 0})

    def note(self, host: str, *, nbytes: int = 0, seconds: float = 0.0, status: Optional[int] = None) -> None:
        with self._lock:
            h = self._host(host)
            h["requests"] += 1
            h["bytes"] += max(0, int(nbytes))
            h["seconds"] += max(0.0, float(seconds))
            if status in (429, 403):
                h[str(status)] += 1

    def hold(self, host: str, seconds: Optional[float] = None) -> None:
        with self._lock:
            self.held[host] = max(self.held.get(host, 0.0), float(seconds or 0.0))

    def is_held(self, host: str) -> bool:
        with self._lock:
            if host in self.held:
                self._host(host)["skipped"] += 1
                return True
            return False

    def snapshot(self) -> dict:
        with self._lock:
            hosts = {h: dict(v) for h, v in self.hosts.items()}
            return {"hosts": hosts, "held": dict(self.held), "requests": sum(v["requests"] for v in hosts.values()),
                    "bytes": sum(v["bytes"] for v in hosts.values()), "http_429": sum(v["429"] for v in hosts.values()),
                    "http_403": sum(v["403"] for v in hosts.values())}


_tls = threading.local()


@contextlib.contextmanager
def metering(meter: Optional[Meter]):
    """Count this thread's requests in `meter` (None: no metering) until the block ends."""
    old = getattr(_tls, "meter", None)
    _tls.meter = meter
    try:
        yield meter
    finally:
        _tls.meter = old


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


@contextlib.contextmanager
def allow_private():
    """Let requests reach loopback/private addresses (tests with local fixture servers)."""
    global ALLOW_PRIVATE
    old, ALLOW_PRIVATE = ALLOW_PRIVATE, True
    try:
        yield
    finally:
        ALLOW_PRIVATE = old


def _public(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%", 1)[0])
    return a.is_global and not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved
                                or a.is_unspecified)


def _proxied(scheme: str, host: str) -> bool:
    return bool(urllib.request.getproxies().get(scheme)) and not urllib.request.proxy_bypass(host)


def _check_target(url: str, what: str) -> None:
    """Raise HttpError(BLOCKED) unless `url` may be requested; `what` names the hop in the error ('target' or 'redirect')."""
    from .sources._common import off_limits_site
    blocked = HttpError(BLOCKED, url, reason="blocked " + what)
    try:
        p = urlsplit(url)
        host, port = p.hostname or "", p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        raise blocked from None
    if p.scheme not in ("http", "https") or not host or "@" in p.netloc or "%" in host or _BAD_URL_CHARS.search(url) \
            or off_limits_site(host):
        raise blocked
    if ALLOW_PRIVATE:
        return
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        if _proxied(p.scheme, host):
            return  # only the proxy can resolve it, and the proxy makes the connection
        raise
    if not infos or not all(_public(str(i[4][0])) for i in infos):
        raise blocked


def _next_hop(url: str, location: str, code: int, data, headers):
    """(url, body, caller headers) for following a redirect: only 307/308 keep the body, and the caller's headers (API keys)
    never go to another host."""
    nxt = urljoin(url, location.strip())
    same = urlsplit(nxt).hostname == urlsplit(url).hostname
    return nxt, (data if code in (307, 308) else None), (headers if same else None)


def _too_large(url: str) -> HttpError:
    return HttpError(TOO_LARGE, url, reason="response too large")


def _inflate(raw: bytes, wbits: int, url: str) -> bytes:
    d = zlib.decompressobj(wbits)
    out = d.decompress(raw, MAX_RESPONSE_BYTES)
    if d.unconsumed_tail:
        raise _too_large(url)
    if not d.eof:           # the stream was cut short in transit: an error (retried), never a silently shorter page
        raise http.client.IncompleteRead(out)
    return out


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


def _pace_key(url: str) -> Tuple[str, float]:
    """(spacing key, seconds): a SHARED_SPACING vendor's hosts share one key; any other host is spaced on its own."""
    parts = urlparse(url)
    name = (parts.hostname or "").lower()
    for domain, gap in SHARED_SPACING.items():
        if name == domain or name.endswith("." + domain):
            return "*." + domain, max(gap, MIN_SPACING)
    return parts.netloc.lower(), MIN_SPACING


def _space(url: str) -> None:
    host, gap = _pace_key(url)
    with _host_lock:
        now = time.time()
        wait = _host_last.get(host, 0) + gap - now
        _host_last[host] = max(now, _host_last.get(host, 0) + gap)
    if wait > 0:
        time.sleep(wait)


def _run_curl(cmd, inp, timeout, url):
    """(returncode, stdout, stderr) with stdout capped just past MAX_RESPONSE_BYTES (curl is killed beyond that)."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    killer = threading.Timer(timeout + 15, p.kill)
    err: list = []

    def feed():
        try:
            p.stdin.write(inp or b"")
            p.stdin.close()
        except OSError:
            pass
    side = [threading.Thread(target=feed, daemon=True), threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)]
    killer.start()
    for t in side:
        t.start()
    out, over = bytearray(), False
    try:
        while True:
            chunk = p.stdout.read(65536)
            if not chunk:
                break
            out += chunk
            if len(out) > MAX_RESPONSE_BYTES + 8192:
                over = True
                p.kill()
                break
        p.wait()
    finally:
        killer.cancel()
        for t in side:
            t.join(5)
        p.stdout.close()
        p.stderr.close()
    if over:
        raise _too_large(url)
    return p.returncode, bytes(out), b"".join(err)


def _via_curl(url, data, timeout, headers, meta=None):
    exe = _curl_bin()
    if not exe:
        raise RuntimeError("curl not found")
    for hop in range(MAX_REDIRECTS + 1):
        _check_target(url, "redirect" if hop else "target")
        cmd = [exe, "-sS", "--max-redirs", "0", "--compressed", "-m", str(int(timeout)), "-A", UA,
               "-H", "Accept: application/json, */*;q=0.5", "-w", "\n%{http_code} %{redirect_url}"]
        for k, v in (headers or {}).items():
            cmd += ["-H", f"{k}: {v}"]
        if _state["insecure"]:
            cmd.append("-k")
        if data is not None:
            cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        cmd.append(url)
        rc, out, err = _run_curl(cmd, data, timeout, url)
        if rc != 0:
            raise RuntimeError("curl: " + err.decode("utf-8", "replace").strip()[:200])
        body, _, tail = out.rpartition(b"\n")
        code_s, _, loc = tail.decode("utf-8", "replace").partition(" ")
        code = int(code_s or 0)
        if code in _REDIRECT_CODES and loc.strip():
            url, data, headers = _next_hop(url, loc, code, data, headers)
            continue
        if code >= 400 or code == 304:
            raise HttpError(code, url)
        if len(body) > MAX_RESPONSE_BYTES:
            raise _too_large(url)
        if meta is not None:
            meta.update(bytes=len(body), url=url)
        return body.decode("utf-8", "replace")
    raise HttpError(BLOCKED, url, reason="too many redirects")


def _retry_after(headers, cap: Optional[float] = MAX_RETRY_AFTER) -> Optional[float]:
    """Retry-After in seconds (delta or HTTP-date), at most `cap` (None: the whole value); None when absent or unreadable."""
    v = headers.get("Retry-After") if headers is not None else None
    if v in (None, ""):
        return None
    try:
        s = float(v)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(str(v))
            s = when.timestamp() - time.time()
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    s = max(0.0, s)
    return min(s, cap) if cap is not None else s


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def _via_urllib(url, data, timeout, headers, meta=None):
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_ssl_ctx()))
    for hop in range(MAX_REDIRECTS + 1):
        _check_target(url, "redirect" if hop else "target")
        h = {"User-Agent": UA, "Accept": "application/json, application/xml, text/*;q=0.8, */*;q=0.5", "Accept-Encoding": "gzip"}
        h.update(headers or {})
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=h)
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise _too_large(url)
                if meta is not None:
                    meta.update(bytes=len(raw), url=url, etag=r.headers.get("ETag") or "",
                                last_modified=r.headers.get("Last-Modified") or "")
                enc = (r.headers.get("Content-Encoding") or "").lower()
                if enc == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = _inflate(raw, 16 + zlib.MAX_WBITS, url)
                elif enc == "deflate":
                    raw = _inflate(raw, zlib.MAX_WBITS, url)
                return raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.code in _REDIRECT_CODES and e.headers is not None else None
            ra, whole = _retry_after(e.headers), _retry_after(e.headers, cap=None)
            e.close()
            if not loc:
                raise HttpError(e.code, url, ra, hold=whole) from None
            url, data, headers = _next_hop(url, loc, e.code, data, headers)
    raise HttpError(BLOCKED, url, reason="too many redirects")


def _request(url, data, timeout, retries, headers, meta=None):
    err: Optional[BaseException] = None
    attempt, retries, switched = 0, max(0, int(retries)), False
    meter: Optional[Meter] = getattr(_tls, "meter", None)
    host = host_of(url)
    while True:
        if meter is not None and meter.is_held(host):
            raise HttpError(429, url, reason=HELD_REASON)
        _space(url)
        wait = None
        info: dict = {} if meta is None else meta
        started = time.time()
        try:
            body = (_via_curl(url, data, timeout, headers, info) if _force_curl()
                    else _via_urllib(url, data, timeout, headers, info))
            if meter is not None:
                meter.note(host, nbytes=info.get("bytes") or len(body), seconds=time.time() - started)
            return body
        except HttpError as e:
            if meter is not None:
                meter.note(host, seconds=time.time() - started, status=e.status)
                if e.status == 429:         # skip this host for the rest of the sweep; the caller records its Retry-After
                    meter.hold(host, e.hold)
                    raise
            if e.status == 304 or _NO_RETRY_4XX(e.status):
                raise
            err, wait = e, e.retry_after
        except Exception as e:
            if meter is not None:
                meter.note(host, seconds=time.time() - started)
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


class Page(NamedTuple):
    status: int             # 200, or 304 when the page did not change since `etag` / `last_modified`
    text: str
    etag: str = ""
    last_modified: str = ""
    url: str = ""           # the address the page was read from, after redirects


def get_page(url: str, etag: str = "", last_modified: str = "", timeout: float = 20, retries: int = 1) -> Page:
    """One conditional GET of an HTML page: If-None-Match / If-Modified-Since are sent when the server gave an ETag or a
    Last-Modified before; a 304 answer is Page(304, ""). Every other rule (target checks, spacing, size cap, metering) is
    http_get's. Raises HttpError for an error status."""
    headers = {"Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.5"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    info: dict = {}
    try:
        text = _request(url, None, timeout, retries, headers, info)
    except HttpError as e:
        if e.status == 304:
            return Page(304, "", etag, last_modified, url)
        raise
    return Page(200, text, str(info.get("etag") or ""), str(info.get("last_modified") or ""), str(info.get("url") or url))


PROBE_MAX_BYTES = 1_000_000


def probe(url: str, timeout: float = 10) -> Tuple[int, str, str]:
    """One GET, no retry, no redirect followed: (HTTP status, the redirect target or `url`, the first PROBE_MAX_BYTES of the body
    as text). Any status is answered, 4xx and 5xx included; the target check and the per-host spacing are the ones every other
    request uses. Raises HttpError(BLOCKED) for a refused target and the network error for anything that did not answer."""
    _check_target(url, "target")
    _space(url)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_ssl_ctx()))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html, */*;q=0.5"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, url, r.read(PROBE_MAX_BYTES).decode(r.headers.get_content_charset() or "utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(PROBE_MAX_BYTES).decode("utf-8", "replace")
        except Exception:
            body = ""
        where = e.headers.get("Location") if e.code in _REDIRECT_CODES and e.headers is not None else None
        e.close()
        return e.code, urljoin(url, where.strip()) if where else url, body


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
