"""A fake OpenAI-compatible provider on 127.0.0.1 with scripted replies, the offline guard, and a base class that points the
built-in providers at it. Nothing here reaches the internet: every request any test sends is recorded by FakeProvider."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import _mock  # noqa: E402

from jobwatch import notify  # noqa: E402
from jobwatch.ai import client, keys, providers  # noqa: E402

KEY_A = "gsk_TESTKEYAAAAaaaa1111bbbb2222cccc3333"
KEY_B = "sk-or-TESTKEYBBBBzzzz9999yyyy8888xxxx77"
ACCOUNT = "0123456789abcdef0123456789abcdef"
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answers"],
          "properties": {"answers": {"type": "array", "items": {"type": "object"}}}}


def chat(obj: Any, finish: str = "stop", tokens: int = 321) -> Dict[str, Any]:
    content = obj if isinstance(obj, str) else json.dumps(obj)
    return {"id": "x", "object": "chat.completion", "choices": [{"index": 0, "finish_reason": finish,
                                                                  "message": {"role": "assistant", "content": content}}],
            "usage": {"total_tokens": tokens}}


OK = (200, {}, chat({"answers": [{"id": "q1", "value": "3", "quote": "3 years of Go"}]}))


class FakeProvider:
    """replies[path_prefix] is a list of (status, headers, body) consumed in order (the last one repeats); body may be a dict
    (sent as JSON), a str, or the string "SLEEP:<seconds>" to answer late."""

    def __init__(self) -> None:
        self.replies: Dict[str, List[tuple]] = {}
        self.requests: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _answer(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw.decode("utf-8", "replace")
                with outer.lock:
                    outer.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                           "body": body})
                    prefix = next((p for p in sorted(outer.replies, key=len, reverse=True) if self.path.startswith(p)), None)
                    queue = outer.replies.get(prefix) if prefix else None
                    status, headers, reply = (queue.pop(0) if len(queue) > 1 else queue[0]) if queue else (500, {}, "")
                if isinstance(reply, str) and reply.startswith("SLEEP:"):
                    time.sleep(float(reply[6:]))
                    status, reply = 200, chat({"answers": []})
                data = json.dumps(reply).encode() if isinstance(reply, (dict, list)) else str(reply).encode()
                try:
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def script(self, prefix: str, *replies: tuple) -> None:
        with self.lock:
            self.replies[prefix] = list(replies)

    def sent(self, prefix: str = "") -> List[Dict[str, Any]]:
        with self.lock:
            return [r for r in self.requests if r["path"].startswith(prefix)]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class AIBase(unittest.TestCase):
    """Own JOBWATCH_HOME and Store, the offline guard, a FakeProvider, and the built-in providers pointed at it:
    groq -> /groq/v1, openrouter -> /or/v1, cloudflare -> /cf/<account>/ai/v1."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="jobwatch-ai-test-")
        self._old_home = os.environ.get("JOBWATCH_HOME")
        os.environ["JOBWATCH_HOME"] = self.tmp
        from jobwatch.db import Store
        self.store = Store()
        self.fake = FakeProvider()
        self.restore_net = _mock.install_offline_guard()
        rows = copy.deepcopy(providers.load())
        rows["groq"]["base_url"] = self.fake.url + "/groq/v1"
        rows["openrouter"]["base_url"] = self.fake.url + "/or/v1"
        rows["cloudflare"]["base_url"] = self.fake.url + "/cf/{account_id}/ai/v1"
        self.rows = rows
        patches = [mock.patch.dict(providers._cache, {"providers": rows}),
                   mock.patch.object(client, "_sleep", side_effect=self.slept_for),
                   mock.patch.object(notify, "OS_ENABLED", False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.slept: List[float] = []
        client._recent.clear()
        notify.clear_feed()

    def slept_for(self, s: float) -> None:
        self.slept.append(round(float(s), 2))

    def tearDown(self) -> None:
        self.restore_net()
        self.fake.close()
        client._recent.clear()
        try:
            self.store.close()
        except Exception:
            pass
        if self._old_home is None:
            os.environ.pop("JOBWATCH_HOME", None)
        else:
            os.environ["JOBWATCH_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def two_keys(self, cap_a: Optional[int] = None) -> None:
        keys.save_entry(1, {"provider": "groq", "key": KEY_A, "daily_cap": cap_a})
        keys.save_entry(2, {"provider": "openrouter", "key": KEY_B})

    def ask(self, **kw: Any) -> client.AskResult:
        return client.ask_json(self.store, "Answer from the profile only.", "Q1: years of Go?", SCHEMA, **kw)

    def usage(self, provider: str) -> Dict[str, Any]:
        return (self.store.get_setting(client.USAGE_KEY, {}) or {}).get(provider) or {}
