"""The store's connection behind its lock (db._Locked): the SQLite library may be built for one thread per connection at a
time (THREADSAFE=2, as on macOS), where a second thread inside SQLite at the same moment can crash the whole process. A
child process reads the connection directly (as some tests do) while a thread uses the store's own methods; it must end
cleanly. Without the wrapper this crashed (SIGSEGV) or hung within a second or so on this Mac."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jobwatch

SRC = str(Path(jobwatch.__file__).resolve().parent.parent)
RACE = r"""
import sys, threading, time
from jobwatch import db
store = db.Store(sys.argv[1])
stop = time.monotonic() + 3.0
errors = []

def worker():
    i = 0
    while time.monotonic() < stop:
        try:
            store.set_setting("race_key", str(i))
            store.get_setting("race_key")
        except Exception as e:
            errors.append(type(e).__name__)
        i += 1

t = threading.Thread(target=worker, daemon=True)
t.start()
n = 0
while time.monotonic() < stop:
    try:
        store._conn.execute("SELECT value FROM settings WHERE key=?", ("race_key",)).fetchone()
        for _row in store._conn.execute("SELECT key FROM settings"):
            pass
    except Exception as e:
        errors.append(type(e).__name__)
    n += 1
t.join()
store.close()
print("finished", n, sorted(set(errors)))
"""


class ConnectionBehindTheLock(unittest.TestCase):
    def test_reading_the_connection_while_a_thread_uses_the_store_never_crashes(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, PYTHONPATH=SRC + os.pathsep + os.environ.get("PYTHONPATH", ""))
            try:
                r = subprocess.run([sys.executable, "-c", RACE, os.path.join(d, "jobs.db")], capture_output=True, text=True,
                                   env=env, timeout=60)
            except subprocess.TimeoutExpired:
                self.fail("the race hung for 60 seconds")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("finished", r.stdout)
        self.assertTrue(r.stdout.strip().endswith("[]"), r.stdout)        # no errors either

    def test_the_wrapper_keeps_the_connection_s_behaviour(self):
        from jobwatch import db
        with tempfile.TemporaryDirectory() as d:
            s = db.Store(os.path.join(d, "jobs.db"))
            try:
                cur = s._conn.execute("SELECT 1 AS one")
                self.assertEqual(cur.fetchone()["one"], 1)                 # row_factory set through the wrapper
                s._conn.execute("CREATE TABLE t (x INTEGER)")
                self.assertEqual(s._conn.executemany("INSERT INTO t VALUES (?)", [(1,), (2,)]).rowcount, 2)
                self.assertEqual([r[0] for r in s._conn.execute("SELECT x FROM t ORDER BY x")], [1, 2])
                self.assertEqual(s._conn.execute("INSERT INTO t VALUES (3)").lastrowid, 3)
                import sqlite3
                self.assertIs(s._conn.row_factory, sqlite3.Row)                    # attributes come back as they are
                self.assertIsInstance(cur.connection, db._Locked)                 # a cursor's connection stays behind the lock
                with s._conn:                                                      # the connection's own context manager
                    s._conn.execute("INSERT INTO t VALUES (4)")
                self.assertEqual(s._conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 4)
            finally:
                s.close()


if __name__ == "__main__":
    unittest.main()
