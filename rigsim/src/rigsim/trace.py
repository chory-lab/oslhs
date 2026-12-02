"""SQLite trace of everything the simulated devices see and do.

Tables
  frames   one row per Modbus request/reply: device, function code, address, register values in and out.
  events   decoded happenings: control-word edges, task starts/ends, power-stage on/off, faults, valve opens,
           pressure setpoints, mailbox reads/writes.
  samples  physical state of a device at a moment (JSON): position, velocity, torque, enabled, mode, pressure...
  meta     run metadata (scenario, stack under test, start time, simulator settings).

Writes go through a queue to one writer thread; a failed write is counted and printed, never raised into a
device handler (a trace problem must not change what the stack under test sees).
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY, t REAL, device TEXT, peer TEXT, fc INTEGER, address INTEGER, count INTEGER,
    req TEXT, resp TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, t REAL, device TEXT, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY, t REAL, device TEXT, state TEXT);
CREATE INDEX IF NOT EXISTS ix_events_dev ON events(device, t);
CREATE INDEX IF NOT EXISTS ix_samples_dev ON samples(device, t);
"""


class Trace:
    """Collects frames/events/samples into a SQLite file. Timestamps are seconds since the trace started
    (time.perf_counter based), so traces from different runs line up from zero."""

    def __init__(self, path: str | Path | None, meta: dict | None = None):
        self.path = Path(path) if path else None
        self.t0 = time.perf_counter()
        self.wall_t0 = time.time()
        self._q: queue.Queue = queue.Queue(maxsize=1_000_000)
        self.failed = 0
        self._stop = threading.Event()
        self._thread = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._thread = threading.Thread(target=self._run, name="rigsim-trace", daemon=True)
            self._thread.start()
        self.meta({"wall_t0": self.wall_t0, **(meta or {})})

    def now(self) -> float:
        return time.perf_counter() - self.t0

    # -- producers ------------------------------------------------------------------------------------------
    def frame(self, device, peer, fc, address, count, req, resp, error=None, t=None):
        self._put(("frames", (t if t is not None else self.now(), device, peer, fc, address, count,
                              _j(req), _j(resp), error)))

    def event(self, device, kind, detail=None, t=None):
        self._put(("events", (t if t is not None else self.now(), device, kind, _j(detail))))

    def sample(self, device, state: dict, t=None):
        self._put(("samples", (t if t is not None else self.now(), device, json.dumps(state))))

    def meta(self, values: dict):
        for k, v in values.items():
            self._put(("meta", (k, _j(v))))

    def _put(self, item):
        if self.path is None:
            return
        try:
            self._q.put_nowait(item)
        except queue.Full:
            self.failed += 1

    # -- writer ---------------------------------------------------------------------------------------------
    def _run(self):
        db = sqlite3.connect(self.path, check_same_thread=False)
        db.executescript(SCHEMA)
        sql = {
            "frames": "INSERT INTO frames(t,device,peer,fc,address,count,req,resp,error) VALUES (?,?,?,?,?,?,?,?,?)",
            "events": "INSERT INTO events(t,device,kind,detail) VALUES (?,?,?,?)",
            "samples": "INSERT INTO samples(t,device,state) VALUES (?,?,?)",
            "meta": "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
        }
        while True:
            batch = []
            try:
                batch.append(self._q.get(timeout=0.2))
                while len(batch) < 5000:
                    batch.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if batch:
                try:
                    with db:
                        for table, row in batch:
                            db.execute(sql[table], row)
                except Exception as e:  # never let tracing break the simulation
                    self.failed += len(batch)
                    print(f"rigsim trace write failed: {type(e).__name__}: {e}")
            elif self._stop.is_set():
                break
        db.close()

    def close(self, timeout: float = 10.0):
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout)


def _j(v):
    if v is None or isinstance(v, (str, int, float)):
        return v
    return json.dumps(v, default=str)
