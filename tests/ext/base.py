"""Shared scaffolding for the extension-bridge tests: a real server, a fake clock and a paired-extension client."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from jobwatch import engine
from jobwatch.ext import guard, pairing
from jobwatch.models import Profile

from tests.web.helpers import WebBase
from tests.web.netutil import fetch

EXT = "chrome-extension://" + "abcdefghijklmnop" * 2
OTHER_EXT = "chrome-extension://" + "p" * 32
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t
        self.slept = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s
        self.slept += s


def fixture_answers() -> Dict[str, Any]:
    return json.loads((FIXTURES / "sample_answers.json").read_text(encoding="utf-8"))


class ExtBase(WebBase):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.st = guard.state_for(self.app)
        self.st.clock, self.st.sleep = self.clock, self.clock.sleep
        self.apply.answers = fixture_answers()
        self.token = ""

    def set_mode(self, mode: str) -> None:
        """An old profile's mode switch; the bridge ignores it, and the switch may be gone from the engine."""
        p = Profile(current_title="Engineer")
        if hasattr(engine, "set_auto_mode"):
            engine.set_auto_mode(p, mode)
        engine.save_profile(p)

    def ext(self, method: str, path: str, body: Any = None, *, token: Optional[str] = None, origin: Optional[str] = EXT,
            headers: Optional[Dict[str, str]] = None, raw: Optional[bytes] = None) -> Tuple[int, Dict[str, str], Any]:
        h: Dict[str, str] = {}
        if origin is not None:
            h["Origin"] = origin
        tok = self.token if token is None else token
        if tok:
            h["Authorization"] = "Bearer " + tok
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        s, hd, b = fetch(self.port, path, h, method=method, body=data)
        try:
            parsed = json.loads(b.decode("utf-8")) if b else None
        except ValueError:
            parsed = b.decode("utf-8", "replace")
        return s, hd, parsed

    def pair(self, origin: str = EXT) -> str:
        code = pairing.mint_code(self.store, clock=self.clock)
        s, _h, b = self.ext("POST", "/api/ext/pair", {"code": code}, token="", origin=origin)
        self.assertEqual(s, 200, b)
        self.token = b["token"]
        return self.token
