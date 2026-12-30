"""Server-Sent Events hub for GET /api/events.

Wire format (text/event-stream): `retry: 3000` first; `event: status` with the same JSON as /api/status immediately on connect
and whenever it changes; `id: N` + `event: alert` for each new alert (resume with the Last-Event-ID header or ?since=N); a
`: hb` comment when nothing was sent for `heartbeat` seconds. `?notify=1`: the page shows alerts as Chrome notifications
(Hub.notifying; the Windows popup is then left out).

One worker thread (started with the first client, gone with the last) polls the status every `poll` seconds and the alert feed,
and hands ready-made frames to per-client queues. Each client is served by its own request thread (`pump`), which only reads its
queue and writes the socket. `stop()` closes every client and joins the worker, so shutdown never hangs.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from typing import Callable, Dict, List, Optional

RETRY_MS = 3000
MAX_CLIENTS = 8
_QUEUE_LIMIT = 200
_STOP = object()


def frame(event: str, data, event_id: Optional[int] = None) -> bytes:
    """One SSE message. `data` is JSON-encoded onto a single line (json.dumps never emits a raw newline)."""
    head = f"id: {int(event_id)}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")


def _stable(obj):
    """The status minus the clock, so 'changed' means something other than time passing."""
    if isinstance(obj, dict):
        return {k: _stable(v) for k, v in obj.items() if k != "server_time"}
    if isinstance(obj, list):
        return [_stable(v) for v in obj]
    return obj


class Client:
    def __init__(self, alert_id: int, notify: bool = False):
        self.q: "queue.Queue" = queue.Queue(maxsize=_QUEUE_LIMIT)
        self.alert_id = alert_id
        self.notify = notify         # this page shows alerts as Chrome notifications (?notify=1)
        self.initial = True          # still owed the first status frame
        self.closed = threading.Event()

    def push(self, data) -> None:
        try:
            self.q.put_nowait(data)
        except queue.Full:
            pass                     # a stalled reader loses frames instead of growing memory


class Hub:
    def __init__(self, status_fn: Callable[[], dict], alerts_since: Callable[[int], List[dict]], latest_id: Callable[[], int], *,
                 poll: float = 1.0, heartbeat: float = 15.0, max_clients: int = MAX_CLIENTS):
        self._status, self._alerts_since, self._latest = status_fn, alerts_since, latest_id
        self.poll, self.heartbeat, self.max_clients = poll, heartbeat, max_clients
        self._lock = threading.Lock()
        self._clients: List[Client] = []
        self._worker: Optional[threading.Thread] = None
        self._wake = threading.Event()
        self._stopping = False
        self._last_key: Optional[str] = None

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def notifying(self) -> bool:
        """A connected page shows alerts as Chrome notifications (notify.serve_at's `pages`)."""
        with self._lock:
            return any(c.notify and not c.closed.is_set() for c in self._clients)

    # ----------------------------------------------------------------------------------------------- clients
    def open(self, since: Optional[int] = None, notify: bool = False) -> Optional[Client]:
        """Register a client; None when the hub is full or stopping. `since` = last alert id the client has (None = only new ones)."""
        start = self._latest() if since is None else max(0, int(since))
        with self._lock:
            if self._stopping or len(self._clients) >= self.max_clients:
                return None
            c = Client(start, notify)
            self._clients.append(c)
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="jobwatch-events", daemon=True)
                self._worker.start()
        self._wake.set()
        return c

    def close(self, c: Client) -> None:
        c.closed.set()
        with self._lock:
            if c in self._clients:
                self._clients.remove(c)

    def pump(self, c: Client, write: Callable[[bytes], None], alive: Optional[Callable[[], bool]] = None) -> None:
        """Serve one client until it disconnects or the hub stops. `write` raises OSError when the peer is gone; `alive()` is an
        optional cheap probe used between frames so a vanished client frees its slot quickly."""
        tick = max(0.01, min(1.0, self.heartbeat))
        try:
            write(f"retry: {RETRY_MS}\n\n".encode("ascii"))
            last = time.monotonic()
            while not c.closed.is_set():
                try:
                    item = c.q.get(timeout=tick)
                except queue.Empty:
                    item = None
                if item is _STOP or c.closed.is_set():
                    break
                if item is not None:
                    write(item)
                    last = time.monotonic()
                elif time.monotonic() - last >= self.heartbeat:
                    write(b": hb\n\n")
                    last = time.monotonic()
                if alive is not None and not alive():
                    break
        except (OSError, ValueError):
            pass                     # BrokenPipe / ConnectionReset / closed file: the client left
        finally:
            self.close(c)

    # ------------------------------------------------------------------------------------------------- worker
    def _run(self) -> None:
        while True:
            self._wake.wait(self.poll)
            self._wake.clear()
            with self._lock:
                clients = list(self._clients)
                if self._stopping or not clients:
                    self._worker, self._last_key = None, None
                    return
            try:
                self._tick(clients)
            except Exception:
                pass                 # never let the worker die on a bad status call

    def _tick(self, clients: List[Client]) -> None:
        st = self._status()
        key = json.dumps(_stable(st), sort_keys=True, default=str)
        changed, self._last_key = key != self._last_key, key
        msg = frame("status", st) if (changed or any(c.initial for c in clients)) else b""
        feeds: Dict[int, List[dict]] = {}
        for c in clients:
            if msg and (changed or c.initial):
                c.push(msg)
                c.initial = False
            if c.alert_id not in feeds:
                feeds[c.alert_id] = self._alerts_since(c.alert_id)
            for a in feeds[c.alert_id]:
                c.push(frame("alert", a, a.get("id")))
                c.alert_id = max(c.alert_id, int(a.get("id") or 0))

    def stop(self, timeout: float = 3.0) -> None:
        """Close every client and end the worker. Safe to call repeatedly; the hub accepts clients again afterwards."""
        with self._lock:
            self._stopping = True
            clients, self._clients = self._clients, []
            worker = self._worker
        for c in clients:
            c.closed.set()
            c.push(_STOP)
        self._wake.set()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout)
        with self._lock:
            self._stopping = False
            self._worker = None if worker is None or not worker.is_alive() else self._worker
