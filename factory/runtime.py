"""VM runtime for local observations; never starts a model or mutates GitHub."""
import logging
import signal
import threading
import time
from contextlib import closing

from .board import atom, import_harness, setup
from .core import connect
from .dreaming import run_dream
from .inbox import setup as setup_inbox, sync_issues

LOG = logging.getLogger(__name__)


class Runtime:
    def __init__(self, db, runs, dream_interval):
        self.db = db
        self.runs = runs
        self.dream_interval = dream_interval
        self.seen = {}
        setup(db)
        setup_inbox(db)
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS runtime_state (
                id INTEGER PRIMARY KEY CHECK(id=1), heartbeat REAL NOT NULL,
                last_dream REAL, import_errors INTEGER NOT NULL
            )""")

    def tick(self, now):
        errors = 0
        live = set()
        for directory in self.runs.iterdir():
            if directory.is_symlink() or not atom(directory.name) or not directory.is_dir():
                continue
            path = directory / "board.jsonl"
            if path.is_symlink() or not path.is_file():
                continue
            live.add(path)
            try:
                stamp = path.stat()
                signature = (stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
                cached = self.seen.get(path)
                if cached is not None and cached[0] == signature:
                    errors += cached[1]
                    continue
                try:
                    import_harness(self.db, path)
                except ValueError:
                    LOG.warning("Skipped an invalid harness board")
                    errors += 1
                    self.seen[path] = (signature, 1)
                else:
                    self.seen[path] = (signature, 0)
            except OSError:
                LOG.warning("Could not read a harness board; will retry")
                errors += 1
        self.seen = {path: self.seen[path] for path in live if path in self.seen}
        sync_issues(self.db, now)
        last = self.db.execute("SELECT last_dream FROM runtime_state WHERE id=1").fetchone()
        last = last[0] if last else None
        if self.dream_interval and (last is None or now - last >= self.dream_interval):
            run_dream(self.db)
            last = now
        with self.db:
            self.db.execute(
                """INSERT INTO runtime_state VALUES (1, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat,
                   last_dream=excluded.last_dream, import_errors=excluded.import_errors""",
                (now, last, errors),
            )


def serve(database, runs, poll_seconds, dream_interval):
    if not 1 <= poll_seconds <= 300 or (dream_interval != 0 and dream_interval < 60):
        raise ValueError("poll must be 1–300s; Dreaming must be off (0) or at least 60s")
    if not runs.is_dir():
        raise ValueError("run log directory does not exist")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    with closing(connect(database)) as db:
        runtime = Runtime(db, runs, dream_interval)
        LOG.info("Factory observation loop started")
        while not stop.is_set():
            runtime.tick(time.time())
            stop.wait(poll_seconds)
        LOG.info("Factory observation loop stopped")
