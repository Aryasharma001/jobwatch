import os
import socket

from jobwatch import net

REAL_PROBE = net.probe
net.probe = lambda url, timeout=10: (200, url, "")

# The suite never reaches the network (the live tests, JOBWATCH_LIVE=1, are the one exception): Python sockets may connect to the
# loopback addresses only, and every browser jobwatch opens aborts other hosts (runner.OFFLINE_ENV).
if not os.environ.get("JOBWATCH_LIVE"):
    os.environ.setdefault("JOBWATCH_OFFLINE", "1")
    _LOOPBACK = ("127.0.0.1", "localhost", "::1", "0.0.0.0")
    _connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _local_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = str(address[0] if isinstance(address, tuple) else address)
            if host not in _LOOPBACK and not host.startswith("127."):
                raise OSError("the test suite never connects to %s (only loopback addresses)" % host)

    def _guarded_connect(self, address):
        _local_only(self, address)
        return _connect(self, address)

    def _guarded_connect_ex(self, address):
        _local_only(self, address)
        return _connect_ex(self, address)

    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex
