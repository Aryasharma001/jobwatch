"""SSE hub: framing, status/alert events, heartbeat, client cap, disconnects, prompt shutdown (nothing here may hang)."""
from __future__ import annotations

import json
import threading
import time
import unittest

from jobwatch import notify
from jobwatch.web.events import RETRY_MS, Hub, frame
from jobwatch.web.server import CSP

from tests.web.helpers import WebBase
from tests.web.netutil import fetch, open_stream, read_until, wait_for


class FakeFeed:
    """Stands in for the status function and the alert feed; every attribute is test-controlled."""

    def __init__(self):
        self.state = {"counts": {"needs_you": 0}, "scheduler": {"state": "waiting", "server_time": 1.0}, "server_time": 1.0}
        self.alerts = []
        self.fail = False

    def status(self):
        if self.fail:
            raise RuntimeError("status broke")
        self.state["server_time"] += 1.0                 # the clock moves on every call; that alone is not a change
        self.state["scheduler"]["server_time"] += 1.0
        return json.loads(json.dumps(self.state))

    def alerts_since(self, after):
        return [a for a in self.alerts if a["id"] > after]

    def latest(self):
        return max([a["id"] for a in self.alerts] or [0])

    def push(self, i, title="t"):
        self.alerts.append({"id": i, "title": title, "message": "m"})


class Sink:
    """A fake socket write: collects bytes, can be told to fail like a closed connection."""

    def __init__(self):
        self.data = b""
        self.broken = False
        self.lock = threading.Lock()

    def __call__(self, b):
        if self.broken:
            raise BrokenPipeError("gone")
        with self.lock:
            self.data += b

    def text(self):
        with self.lock:
            return self.data.decode()


def events(text):
    """Parse the data written so far into [(event, id, data)] (comments and retry lines excluded)."""
    out = []
    for block in text.split("\n\n"):
        ev, eid, data = None, None, None
        for line in block.split("\n"):
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("id: "):
                eid = int(line[4:])
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            out.append((ev, eid, data))
    return out


class HubCase(unittest.TestCase):
    def setUp(self):
        self.feed = FakeFeed()
        self.hubs = []
        self.threads = []

    def tearDown(self):
        for h in self.hubs:
            h.stop()
        for t in self.threads:
            t.join(3)
            self.assertFalse(t.is_alive(), "a pump thread is still running")

    def hub(self, **kw):
        kw = dict(dict(poll=0.03, heartbeat=0.25), **kw)
        h = Hub(self.feed.status, self.feed.alerts_since, self.feed.latest, **kw)
        self.hubs.append(h)
        return h

    def connect(self, hub, since=None, alive=None):
        c = hub.open(since)
        self.assertIsNotNone(c)
        sink = Sink()
        t = threading.Thread(target=hub.pump, args=(c, sink, alive), daemon=True)
        t.start()
        self.threads.append(t)
        return c, sink, t


class FramingAndStatus(HubCase):
    def test_frame_format(self):
        self.assertEqual(frame("status", {"a": 1}), b'event: status\ndata: {"a": 1}\n\n')
        self.assertEqual(frame("alert", {"id": 5}, 5), b'id: 5\nevent: alert\ndata: {"id": 5}\n\n')
        self.assertNotIn(b"\n", frame("status", {"t": "a\nb"}).split(b"data: ")[1][:-2], "newlines in data are escaped by JSON")

    def test_retry_first_then_status_immediately(self):
        h = self.hub()
        _, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: "event: status" in sink.text()))
        text = sink.text()
        self.assertTrue(text.startswith(f"retry: {RETRY_MS}\n\n"), text)
        self.assertEqual(RETRY_MS, 3000)
        ev = events(text)
        self.assertEqual(ev[0][0], "status")
        self.assertEqual(ev[0][2]["counts"], {"needs_you": 0})

    def test_status_is_pushed_only_on_change(self):
        h = self.hub()
        _, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: len(events(sink.text())) == 1))
        time.sleep(0.3)                                   # many polls, only the clock changed
        self.assertEqual(len(events(sink.text())), 1)
        self.feed.state["counts"]["needs_you"] = 3
        self.assertTrue(wait_for(lambda: len(events(sink.text())) == 2))
        self.assertEqual(events(sink.text())[1][2]["counts"]["needs_you"], 3)

    def test_second_client_gets_the_current_status_without_bothering_the_first(self):
        h = self.hub()
        _, a, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: len(events(a.text())) == 1))
        _, b, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: len(events(b.text())) == 1))
        time.sleep(0.15)
        self.assertEqual(len(events(a.text())), 1)

    def test_a_failing_status_call_does_not_kill_the_worker(self):
        h = self.hub()
        _, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: len(events(sink.text())) == 1))
        self.feed.fail = True
        time.sleep(0.15)
        self.feed.fail = False
        self.feed.state["counts"]["needs_you"] = 9
        self.assertTrue(wait_for(lambda: len(events(sink.text())) == 2))


class Alerts(HubCase):
    def test_only_new_alerts_by_default(self):
        self.feed.push(1)
        self.feed.push(2)
        h = self.hub()
        _, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: len(events(sink.text())) == 1))
        self.feed.push(3, "fresh")
        self.assertTrue(wait_for(lambda: any(e[0] == "alert" for e in events(sink.text()))))
        alerts = [e for e in events(sink.text()) if e[0] == "alert"]
        self.assertEqual([(a[1], a[2]["title"]) for a in alerts], [(3, "fresh")])

    def test_since_replays_missed_alerts_in_order(self):
        for i in (1, 2, 3, 4):
            self.feed.push(i)
        h = self.hub()
        _, sink, _ = self.connect(h, since=2)
        self.assertTrue(wait_for(lambda: len([e for e in events(sink.text()) if e[0] == "alert"]) == 2))
        self.assertEqual([e[1] for e in events(sink.text()) if e[0] == "alert"], [3, 4])
        self.assertIn("id: 3\nevent: alert", sink.text())
        time.sleep(0.15)
        self.assertEqual(len([e for e in events(sink.text()) if e[0] == "alert"]), 2, "no duplicates")

    def test_each_alert_is_sent_once_to_every_client(self):
        h = self.hub()
        _, a, _ = self.connect(h)
        _, b, _ = self.connect(h)
        self.feed.push(1)
        for s in (a, b):
            self.assertTrue(wait_for(lambda: any(e[0] == "alert" for e in events(s.text()))))
        time.sleep(0.15)
        for s in (a, b):
            self.assertEqual(len([e for e in events(s.text()) if e[0] == "alert"]), 1)


class Heartbeat(HubCase):
    def test_comment_heartbeat_at_the_injected_interval(self):
        h = self.hub(heartbeat=0.2)
        _, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: sink.text().count(": hb\n\n") >= 2, timeout=3))
        for block in filter(None, sink.text().split("\n\n")):
            self.assertTrue(block.startswith(("retry:", "event:", ": hb")), block)

    def test_no_heartbeat_before_the_interval(self):
        h = self.hub(heartbeat=30.0)
        _, sink, _ = self.connect(h)
        time.sleep(0.3)
        self.assertNotIn(": hb", sink.text())


class ClientsAndShutdown(HubCase):
    def test_client_cap(self):
        h = self.hub(max_clients=2)
        c1, _, _ = self.connect(h)
        self.connect(h)
        self.assertIsNone(h.open(None))
        self.assertEqual(h.client_count, 2)
        h.close(c1)
        self.assertEqual(h.client_count, 1)
        self.assertIsNotNone(h.open(None), "a freed slot can be taken")

    def test_broken_pipe_ends_the_pump_and_frees_the_slot(self):
        h = self.hub()
        _, sink, t = self.connect(h)
        self.assertTrue(wait_for(lambda: "event: status" in sink.text()))
        sink.broken = True
        self.feed.state["counts"]["needs_you"] = 1
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(h.client_count, 0)

    def test_alive_probe_frees_a_vanished_client_without_traffic(self):
        h = self.hub(heartbeat=30.0)
        gone = threading.Event()
        _, _, t = self.connect(h, alive=lambda: not gone.is_set())
        gone.set()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(h.client_count, 0)

    def test_worker_thread_ends_with_the_last_client(self):
        h = self.hub()
        c, _, t = self.connect(h)
        h.close(c)
        t.join(3)
        self.assertTrue(wait_for(lambda: h._worker is None, timeout=3))
        self.assertTrue(wait_for(lambda: not any(x.name == "jobwatch-events" for x in threading.enumerate()), timeout=3))

    def test_stop_ends_every_client_and_the_worker_quickly(self):
        h = self.hub(heartbeat=30.0, poll=1.0)
        for _ in range(3):
            self.connect(h)
        started = time.time()
        h.stop()
        for t in self.threads:
            t.join(2)
            self.assertFalse(t.is_alive())
        self.assertLess(time.time() - started, 2.5)
        self.assertEqual(h.client_count, 0)
        self.assertIsNone(h._worker)

    def test_hub_is_usable_again_after_stop(self):
        h = self.hub()
        self.connect(h)
        h.stop()
        c, sink, _ = self.connect(h)
        self.assertTrue(wait_for(lambda: "event: status" in sink.text()))

    def test_stop_without_clients_is_a_noop(self):
        h = self.hub()
        h.stop()
        h.stop()


class OverHttp(WebBase):
    def setUp(self):
        super().setUp()
        self.app.events.poll, self.app.events.heartbeat = 0.05, 0.3
        self.socks = []
        notify.clear_feed()

    def tearDown(self):
        for s in self.socks:
            s.close()
        super().tearDown()

    def stream(self, path="/api/events", headers=None):
        s = open_stream(self.port, path, headers)
        self.socks.append(s)
        return s

    def test_headers_and_framing_on_the_wire(self):
        s = self.stream()
        buf = read_until(s, b"event: status\ndata: ")
        head, _, body = buf.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        h = {k.lower(): v for k, v in (ln.split(": ", 1) for ln in lines[1:])}
        self.assertTrue(lines[0].endswith("200 OK"), lines[0])
        self.assertEqual(h["content-type"], "text/event-stream; charset=utf-8")
        self.assertEqual(h["cache-control"], "no-store")
        for bad in ("content-length", "content-encoding", "transfer-encoding"):
            self.assertNotIn(bad, h)
        self.assertEqual(h["content-security-policy"], CSP)
        self.assertTrue(body.startswith(b"retry: 3000\n\n"), body)
        buf = read_until(s, b"\n\n", buf=body[len(b"retry: 3000\n\n"):])
        ev = events(buf.decode())
        self.assertEqual(ev[0][0], "status")
        self.assertIn("scheduler", ev[0][2])
        self.assertEqual(sorted(ev[0][2]), sorted(self.app.status()), "same shape as /api/status")

    def test_alert_event_and_heartbeat_over_http(self):
        s = self.stream()
        buf = read_until(s, b"event: status")
        e = notify.push_alert("Strong match", "Backend Engineer at Acme Corp", True, "/job/1", 1)
        buf = read_until(s, b"event: alert", buf)
        buf = read_until(s, b": hb\n\n", buf)
        alert = [x for x in events(buf.decode()) if x[0] == "alert"][0]
        self.assertEqual((alert[1], alert[2]["title"], alert[2]["link"]), (e["id"], "Strong match", "/job/1"))

    def test_last_event_id_header_and_since_query_replay(self):
        for i in range(3):
            notify.push_alert(f"a{i}", "m")
        first = notify.alerts_since(0)[0]["id"]
        for kw in ({"path": "/api/events?since=%d" % first}, {"path": "/api/events", "headers": {"Last-Event-ID": str(first)}}):
            s = self.stream(**kw)
            buf = read_until(s, b"a2")
            titles = [x[2]["title"] for x in events(buf.decode()) if x[0] == "alert"]
            self.assertEqual(titles, ["a1", "a2"], kw)

    def test_client_cap_returns_503(self):
        self.app.events.max_clients = 2
        for _ in range(2):
            read_until(self.stream(), b"event: status")
        s, h, body = fetch(self.port, "/api/events")
        self.assertEqual(s, 503)
        self.assertEqual(h["retry-after"], "5")
        self.assertEqual(self.app.events.client_count, 2)

    def test_disconnect_frees_the_slot(self):
        self.app.events.max_clients = 1
        s = self.stream()
        read_until(s, b"event: status")
        self.assertEqual(self.app.events.client_count, 1)
        s.close()
        self.assertTrue(wait_for(lambda: self.app.events.client_count == 0, timeout=5))
        s2 = self.stream()
        read_until(s2, b"event: status")

    def test_host_and_origin_checks_apply(self):
        self.assertEqual(fetch(self.port, "/api/events", host="evil.example")[0], 403)
        self.assertEqual(fetch(self.port, "/api/events", {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.app.events.client_count, 0)
        s = self.stream(headers={"Origin": f"http://127.0.0.1:{self.port}"})
        read_until(s, b"event: status")

    def test_post_to_events_is_404(self):
        self.assertEqual(self.post("/api/events")[0], 404)

    def test_server_shutdown_does_not_hang_with_open_streams(self):
        socks = [self.stream() for _ in range(3)]
        for s in socks:
            read_until(s, b"event: status")
        started = time.time()
        self.srv.shutdown()
        self.assertLess(time.time() - started, 3.0)
        for s in socks:                      # the streams were ended: the peer sees EOF
            s.settimeout(3)
            try:
                while s.recv(4096):
                    pass
            except OSError:
                pass
        self.assertEqual(self.app.events.client_count, 0)
        self.srv.server_close()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
