"""Tiny raw HTTP helpers for the server tests (custom request headers, streaming reads with a deadline)."""
from __future__ import annotations

import http.client
import socket
import time
from typing import Dict, Optional, Tuple


def fetch(port: int, path: str, headers: Optional[Dict[str, str]] = None, method: str = "GET", body: Optional[bytes] = None,
          host: Optional[str] = None) -> Tuple[int, Dict[str, str], bytes]:
    """(status, lower-cased headers, raw body bytes). The Host header defaults to 127.0.0.1:port."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", host or f"127.0.0.1:{port}")
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def open_stream(port: int, path: str, headers: Optional[Dict[str, str]] = None, host: Optional[str] = None) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    lines = [f"GET {path} HTTP/1.1", f"Host: {host or '127.0.0.1:%d' % port}"] + [f"{k}: {v}" for k, v in (headers or {}).items()]
    s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    return s


def read_until(s: socket.socket, marker: bytes, buf: bytes = b"", timeout: float = 5.0) -> bytes:
    """Read from `s` until `marker` is in the data (returns everything read so far) or fail after `timeout` seconds."""
    end = time.time() + timeout
    while marker not in buf:
        left = end - time.time()
        if left <= 0:
            raise AssertionError(f"timed out waiting for {marker!r}; got {buf!r}")
        s.settimeout(left)
        try:
            chunk = s.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            raise AssertionError(f"connection closed while waiting for {marker!r}; got {buf!r}")
        buf += chunk
    return buf


def wait_for(cond, timeout: float = 5.0, step: float = 0.02) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())
