"""Local web UI: stdlib ThreadingHTTPServer bound to 127.0.0.1. POST + per-process CSRF token for every change.

This module is the HTTP plumbing only: Handler, Server, make_server, security headers, Host/Origin/CSRF checks and error mapping.
The application lives in app.py, routing in routing.py, static files in assets.py, live updates in events.py. Names that other
code imports from here (App, Req, Resp, make_server, ...) are re-exported.

Privacy: answers and personal details are never logged; the resume path is only checked for existence.
"""
from __future__ import annotations

import hmac
import select
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import diagnostics
from .app import App, domain_taxonomy, norm_question
from .assets import STATIC_DIR
from .routes import ext as ext_routes
from .routes.companies import MAX_LEADS
from .routes.jobs import JOB_ACTIONS, PER_PAGE, TIER_SETS, VERDICTS, VIEW_STATES
from .routes.needs import label_regex
from .routing import Req, Resp, Router, json_resp, redirect, safe_next
from .ui.context import Ctx
from .views import errors as errors_view

__all__ = ["ALLOWED_HOSTS", "App", "CSP", "Handler", "JOB_ACTIONS", "MAX_BODY", "MAX_LEADS", "PER_PAGE", "Req", "Resp", "Router",
           "STATIC_DIR", "Server", "TIER_SETS", "VERDICTS", "VIEW_STATES", "domain_taxonomy", "json_resp", "label_regex",
           "make_server", "norm_question", "redirect", "safe_next"]

MAX_BODY = 1_000_000
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
LOOPBACK_ORIGINS = ("127.0.0.1", "localhost", "::1")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


DRAIN_MAX = 4_000_000
DRAIN_TIMEOUT_S = 0.5


class _Counted:
    def __init__(self, raw):
        self._raw = raw
        self.n = 0

    def read(self, size=-1):
        data = self._raw.read(size)
        self.n += len(data)
        return data

    def __getattr__(self, name):
        return getattr(self._raw, name)


class Handler(BaseHTTPRequestHandler):
    server_version = "jobwatch"
    sys_version = ""

    def setup(self):
        super().setup()
        self.rfile = _Counted(self.rfile)

    def _drain_body(self) -> None:
        """Read what the client is still sending before answering, so a refused upload gets its status instead of a reset."""
        try:
            left = min(int(self.headers.get("Content-Length") or 0) - self.rfile.n, DRAIN_MAX)
        except ValueError:
            return
        if left <= 0:
            return
        previous = self.connection.gettimeout()
        try:
            self.connection.settimeout(DRAIN_TIMEOUT_S)
            while left > 0:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(previous)
            except OSError:
                pass

    def log_message(self, *a):  # silent: URLs can carry search terms
        pass

    def do_GET(self):
        self._serve("GET")

    def do_HEAD(self):
        self._serve("HEAD")

    def do_POST(self):
        self._serve("POST")

    def do_OPTIONS(self):
        self._serve("OPTIONS")

    def _headers(self, r: Resp) -> None:
        self.send_header("Content-Type", r.ctype)
        if r.stream is None:
            self.send_header("Content-Length", str(len(r.body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in r.headers.items():
            self.send_header(k, v)
        self.end_headers()

    def _write(self, data: bytes) -> None:
        self.wfile.write(data)
        self.wfile.flush()

    def _peer_alive(self) -> bool:
        """False once the client has closed its end (a streaming response never reads, so peek for EOF)."""
        try:
            if not select.select([self.connection], [], [], 0)[0]:
                return True
            return self.connection.recv(1, socket.MSG_PEEK) != b""
        except (OSError, ValueError):
            return False

    def _send(self, r: Resp):
        try:
            if self.command == "POST":
                self._drain_body()
            self.send_response(r.status)
            self._headers(r)
            if self.command == "HEAD":
                pass                                # headers only (Content-Length is the size a GET would send)
            elif r.stream is not None:
                self.close_connection = True        # no Content-Length: the end of the stream is the end of the connection
                r.stream(self._write)
            else:
                self.wfile.write(r.body)
        finally:
            if r.close is not None:
                r.close()

    def _serve(self, method: str):
        app: App = self.server.app  # type: ignore[attr-defined]
        self.rfile.n = 0
        try:
            hostport = self.headers.get("Host") or ""
            host = hostport[:hostport.find("]") + 1] if hostport.startswith("[") else hostport.rsplit(":", 1)[0]
            if host not in ALLOWED_HOSTS:
                return self._send(Resp(403, "Forbidden host", "text/plain"))
            parts = urlsplit(self.path)
            if parts.path.startswith("/api/ext/") or parts.path == "/api/ext":
                return self._send(ext_routes.serve(app, method, parts.path, parse_qs(parts.query, keep_blank_values=True),
                                                   self.headers, self.rfile, self.client_address, self._peer_alive))
            if method == "OPTIONS":
                return self.send_error(501, f"Unsupported method ({method!r})")
            form: dict = {}
            origin = self.headers.get("Origin")
            foreign = bool(origin) and origin != "null" and urlsplit(origin).hostname not in LOOPBACK_ORIGINS
            if foreign and method in ("GET", "HEAD") and parts.path == "/api/events":
                return self._send(Resp(403, "Forbidden origin", "text/plain"))
            if method == "POST":
                # Browsers send "Origin: null" on same-origin form posts when the page's referrer policy is no-referrer, so
                # "null" is tolerated here; the unguessable per-run CSRF token below is the real protection.
                if foreign:
                    return self._send(Resp(403, "Forbidden origin", "text/plain"))
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self._send(Resp(400, "Bad Content-Length", "text/plain"))
                if n < 0 or n > MAX_BODY:
                    return self._send(Resp(413, "Too large", "text/plain"))
                form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True)
                sent = (form.get("csrf") or [""])[0] or self.headers.get("X-CSRF-Token", "")
                if not hmac.compare_digest(str(sent), app.token):
                    return self._send(Resp(403, errors_view.error_page(app._ctx(), 403, errors_view.FORBIDDEN_FORM),
                                           headers={"Cache-Control": "no-store"}))
            query = parse_qs(parts.query, keep_blank_values=True)
            req = Req("GET" if method == "HEAD" else method, parts.path, query, form, self.headers)   # HEAD runs the GET route
            req.raw_target = parts.path + (("?" + parts.query) if parts.query else "")
            req.alive = self._peer_alive  # type: ignore[attr-defined]
            self._send(app.handle(req))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            diagnostics.log_exception("web", e)
            try:
                app.store.log_event("error", f"web: {type(e).__name__}")
            except Exception:
                pass
            try:
                # a bare Ctx: the store or the engine may be what failed, and this page must not need them
                self._send(Resp(500, errors_view.error_page(Ctx(token=app.token, asset=app.assets.url), 500, errors_view.SERVER_ERROR),
                                headers={"Cache-Control": "no-store"}))
            except Exception:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")    # on Windows that would let a second program share the port

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def _stop_events(self) -> None:
        app = getattr(self, "app", None)
        if app is not None:
            app.events.stop()

    def shutdown(self) -> None:
        self._stop_events()      # open event streams hold request threads; end them first
        super().shutdown()

    def server_close(self) -> None:
        self._stop_events()
        super().server_close()


PORT_WAIT_S = 10.0           # how long a busy preferred port is tried again before the next one
PORT_RETRY_S = 0.5


def make_server(app: App, port: int = 8765, host: str = "127.0.0.1", tries: int = 10, *, wait_s: float = PORT_WAIT_S,
                sleep=time.sleep, clock=time.monotonic) -> Server:
    """Bind 127.0.0.1 only. If the port is busy try the next few (not when port 0). While this process holds the instance lock
    (instance.held_here: no other jobwatch owns the data folder), the preferred port is tried again every PORT_RETRY_S for up to
    `wait_s` first: on Windows the exclusive bind of a jobwatch that just closed holds it while its connections linger, and the
    browser extension only talks to that port."""
    from .. import instance, paths
    last = None
    for p in ([0] if port == 0 else range(port, port + tries)):
        end = clock() + (wait_s if p == port and port != 0 and instance.held_here(paths.home()) else 0.0)
        while True:
            try:
                srv = Server(("127.0.0.1", p), Handler)
                srv.app = app  # type: ignore[attr-defined]
                return srv
            except OSError as e:
                last = e
            if clock() + PORT_RETRY_S > end:
                break
            sleep(PORT_RETRY_S)
    raise last  # type: ignore[misc]
