r"""Time applied-motion's EdconAxis.move() against one simulated CMMT-ST and count power-stage drops.

Run from the rigsim project against any applied-motion checkout (branch, worktree, PR), e.g.:

    uv run --project C:\Users\ChoryLab\oslhs\rigsim --with-editable C:\Users\ChoryLab\festo-dev-applied-motion ^
        python C:\Users\ChoryLab\oslhs\rigsim\scripts\measure_axis_moves.py --label fix1

Prints one JSON line: which applied_motion file was imported, the time of each move, the mean, and how many times
the drive's power stage went off during the moves (each edcon enable_powerstage() toggles ON low for 0.1 s).
The drive is served on a loopback address only (default 127.0.12.1); nothing reaches real hardware.
"""

import argparse
import json
import os
import sqlite3
import tempfile
import time

import applied_motion.backends.edcon_axis as edcon_axis
from applied_motion.backends.edcon_axis import EdconAxis

from rigsim.cmmt import CmmtDrive, Mechanics
from rigsim.modbus import serve
from rigsim.profiles import DUMP, FAS
from rigsim.trace import Trace


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="")
    ap.add_argument("--ip", default="127.0.12.1")
    ap.add_argument("--targets", default="120,140,120,100,150,100", help="mm, absolute; start is 100 mm")
    ap.add_argument("--velocity", type=float, default=100.0)
    ap.add_argument("--events", action="store_true", help="also list power_on / power_off / mdi_start events")
    a = ap.parse_args()
    assert a.ip.startswith("127."), "loopback only"

    db = os.path.join(tempfile.mkdtemp(), "trace.sqlite")
    trace = Trace(db, {"label": a.label})
    drive = CmmtDrive("X", trace, {**FAS["X"], **DUMP["X"]}, Mechanics(min_stop_mm=-0.5, max_stop_mm=501.0),
                      start_mm=100.0, referenced=True)
    srv = serve(drive, a.ip, 502, trace)
    try:
        axis = EdconAxis(name="X", ip=a.ip)
        t_ready = trace.now()
        times = []
        for target in (float(x) for x in a.targets.split(",")):
            t0 = time.perf_counter()
            ok = axis.move(target, a.velocity)
            times.append(round(time.perf_counter() - t0, 3))
            if not ok or abs(drive.pos - target) > 0.7:
                raise SystemExit(f"move to {target} failed: ok={ok} pos={drive.pos}")
        t_done = trace.now()
        if hasattr(axis, "close"):
            axis.close()
    finally:
        srv.shutdown()
        srv.server_close()
        trace.close()
    c = sqlite3.connect(db)
    drops = c.execute("SELECT count(*) FROM events WHERE kind = 'power_off' AND t > ? AND t < ?",
                      (t_ready, t_done)).fetchone()[0]
    detail = [(round(t - t_ready, 3), d) for t, d in
              c.execute("SELECT t, detail FROM events WHERE kind IN ('power_off', 'power_on', 'mdi_start') AND t > ? "
                        "AND t < ? ORDER BY t", (t_ready, t_done))] if a.events else None
    print(json.dumps({"label": a.label, "applied_motion": edcon_axis.__file__, "move_s": times,
                      "mean_s": round(sum(times) / len(times), 3), "power_off_during_moves": drops, **({"events": detail} if detail else {})}))


if __name__ == "__main__":
    main()
