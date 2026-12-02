"""
Import the flat server's daily motion files (flat-server/data/motion/<date>.sqlite) into log.db's drive_log
(ADDED 2026-11-06).

Each file's samples (one row per kept I/O cycle per axis) are replayed in time order through the same LogDbSink the
server uses live, so imported rows follow the same rules: one row per 10 ms tick with all drives side by side, only
while the gantry moves (+ one closing row when motion stops), ZP torque from the file's torque table. Rows carry
source = '<date>.sqlite'.

A file already imported is skipped; --redo re-imports (its rows are deleted first). Today's file is imported only up
to the moment the import starts (the live recorder covers the rest once the flat server runs with the log.db sink).

    python logdb_import_motion.py                 # every daily file not imported yet
    python logdb_import_motion.py --redo 2026-11-05
"""

import argparse
import glob
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs.config import MOTION_DIR as MOTION, GANTRY_SRC as SINK_DIR  # (oslhs) paths
pass  # (oslhs) removed: sys.path.insert(0, HERE)
from oslhs.records import logdb  # noqa: E402


def load_sink():
    import importlib.util
    spec = importlib.util.spec_from_file_location("logdb_sink", os.path.join(SINK_DIR, "festo_gantry", "logdb_sink.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.LogDbSink


def import_file(path, cutoff, LogDbSink, eps=0.0005):
    name = os.path.basename(path)
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    torque = []
    if "torque" in tables:
        torque = src.execute("SELECT t, torque_nm FROM torque WHERE axis='ZP' AND t < ? ORDER BY t", (cutoff,)).fetchall()
    sink = LogDbSink(logdb.__file__, source=name)
    last_pos, ti, n = {}, 0, 0
    cur = src.execute("SELECT t, axis, pos_mm, target_mm, vel_raw, op_id, zsw1, pos_zsw1, fault_code, warn_code, tag "
                      "FROM samples WHERE t < ? ORDER BY t", (cutoff,))
    while True:
        chunk = cur.fetchmany(50_000)
        if not chunk:
            break
        for t, axis, pos, tgt, vel, op_id, zsw1, pzsw1, fault, warn, tag in chunk:
            while ti < len(torque) and torque[ti][0] <= t:
                sink.torque("ZP", torque[ti][1])
                ti += 1
            lp = last_pos.get(axis)
            moving = bool(op_id is not None or (vel or 0) != 0 or (lp is not None and pos is not None
                                                                     and abs(pos - lp) > eps))
            last_pos[axis] = pos
            sink.feed(t, axis, {"pos_mm": pos, "target_mm": tgt, "vel_raw": vel, "moving": int(moving),
                                "op_id": op_id, "status_word": zsw1, "pos_status_word": pzsw1,
                                "fault_code": fault, "warn_code": warn}, moving, tag)
        n += len(chunk)
        sink.flush()
    if sink.tick is not None:
        sink._close_tick()
    sink.flush()
    sink.close()
    src.close()
    if sink.errors:
        raise RuntimeError(f"{sink.errors} write errors")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--redo", nargs="*", default=[], metavar="DATE", help="re-import these days (YYYY-MM-DD)")
    a = ap.parse_args()
    LogDbSink = load_sink()
    cutoff = time.time()
    db = logdb.init()
    done = {r[0] for r in db.execute("SELECT DISTINCT source FROM drive_log WHERE source != 'live'")}
    files = sorted(glob.glob(os.path.join(MOTION, "*.sqlite")))
    t0 = time.time()
    for f in files:
        name = os.path.basename(f)
        if name in done and name[:-7] not in a.redo:
            continue
        with db:
            db.execute("DELETE FROM drive_log WHERE source = ?", (name,))
        t1 = time.time()
        try:
            n = import_file(f, cutoff, LogDbSink)
            rows = db.execute("SELECT count(*) FROM drive_log WHERE source = ?", (name,)).fetchone()[0]
            print(f"{name}: {n} samples -> {rows} drive_log rows ({time.time() - t1:.0f} s)", flush=True)
        except Exception as e:
            print(f"{name}: FAILED {type(e).__name__}: {e}", flush=True)
    print(f"done in {time.time() - t0:.0f} s; drive_log rows: "
          f"{db.execute('SELECT count(*) FROM drive_log').fetchone()[0]}")


if __name__ == "__main__":
    main()
