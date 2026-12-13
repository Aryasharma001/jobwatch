from __future__ import annotations

import contextlib
import os
import socket
import tempfile
from pathlib import Path
from unittest import mock

from jobwatch import net

FIXTURES = Path(__file__).parent / "fixtures"
_tmp = tempfile.TemporaryDirectory(prefix="jobwatch-test-")
os.environ["JOBWATCH_HOME"] = _tmp.name


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@contextlib.contextmanager
def no_network():
    boom = AssertionError("a network request was made")
    with mock.patch.object(net, "_request", side_effect=boom) as req, \
            mock.patch.object(socket.socket, "connect", side_effect=boom), \
            mock.patch.object(socket, "create_connection", side_effect=boom), \
            mock.patch.object(socket, "getaddrinfo", side_effect=boom):
        yield req
