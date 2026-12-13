#!/usr/bin/env python3
"""Preview the web UI on deterministic dummy data. No sweeps, no applying, no browser, no network.

    python scripts/ui_preview.py [--scenario full|empty|fresh] [--port N] [--dev]

Builds a throwaway JOBWATCH_HOME in a temp dir, seeds it through the normal Store/engine APIs (random.Random(7)), starts the real
web server with a stub scheduler and prints the URL. Ctrl+C (or SIGTERM) stops it and removes the temp dir.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent / "src", HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _mock  # noqa: E402

READY = "Preview ready: "


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Serve the jobwatch web UI on dummy data (offline).")
    ap.add_argument("--scenario", choices=_mock.SCENARIOS, default="full", help="full (default), empty (no jobs yet), fresh (no profile)")
    ap.add_argument("--port", type=int, default=8777, help="port to bind on 127.0.0.1; 0 picks a free one (default %(default)s)")
    ap.add_argument("--dev", action="store_true", help="also serve the component gallery at /_design")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    os.environ["JOBWATCH_NO_OS_NOTIFY"] = "1"
    if args.dev:
        os.environ["JOBWATCH_DEV"] = "1"
    home = Path(tempfile.mkdtemp(prefix="jobwatch-preview-"))
    os.environ["JOBWATCH_HOME"] = str(home)
    restore_net = _mock.install_offline_guard()
    srv = store = None
    try:
        from jobwatch.web.server import make_server
        with _mock.preview_patches():
            app, store = _mock.build_app(args.scenario, home)
            srv = make_server(app, args.port)
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            print(f"{READY}{url} (scenario {args.scenario}). Ctrl+C to stop.", flush=True)
            stop = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
            t.start()
            while not stop.wait(0.5):
                pass
            srv.shutdown()
            t.join(5)
    finally:
        if srv is not None:
            srv.server_close()
        if store is not None:
            store.close()
        restore_net()
        shutil.rmtree(home, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
