"""A paired extension calling the /api/ext bridge in process (routes.ext.serve): no socket and no web app, only the store."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple
from unittest import mock
from urllib.parse import parse_qs

from jobwatch.ext import guard, pairing
from jobwatch.web.routes import ext as ext_routes

from tests.ext.base import EXT, Clock, fixture_answers
from tests.web.helpers import Base


class Headers(dict):
    """Case-insensitive header lookup, as http.server gives the bridge."""

    def __init__(self, items: Dict[str, str]):
        super().__init__({k.lower(): v for k, v in items.items()})

    def get(self, key: str, default: Any = None) -> Any:
        return super().get(key.lower(), default)


class DirectBase(Base):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.app = SimpleNamespace(store=self.store, plan_cache={})
        self.st = guard.state_for(self.app)
        self.st.clock, self.st.sleep = self.clock, self.clock.sleep
        self.apply.answers = fixture_answers()
        code = pairing.mint_code(self.store, clock=self.clock)
        status, body = self.call("POST", "/api/ext/pair", {"code": code}, token="")
        self.assertEqual(status, 200, body)
        self.token = body["token"]

    def patch(self, target: Any, name: str, **kw: Any) -> Any:
        p = mock.patch.object(target, name, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def call(self, method: str, path: str, body: Any = None, *, token: Optional[str] = None,
             origin: Optional[str] = EXT) -> Tuple[int, Any]:
        path, _, qs = path.partition("?")
        h: Dict[str, str] = {}
        if origin is not None:
            h["Origin"] = origin
        tok = self.token if token is None else token
        if tok:
            h["Authorization"] = "Bearer " + tok
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode()
            h.update({"Content-Type": "application/json", "Content-Length": str(len(raw))})
        resp = ext_routes.serve(self.app, method, path, parse_qs(qs, keep_blank_values=True), Headers(h), io.BytesIO(raw),
                                ("127.0.0.1", 50000))
        text = resp.body.decode("utf-8") if resp.body else ""
        return resp.status, json.loads(text) if text else None
