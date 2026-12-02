r"""Check PNU mailbox reads and I/O listeners of an applied-motion checkout against one simulated CMMT-ST drive.

    uv run --project C:\Users\ChoryLab\oslhs\rigsim --with-editable C:\Users\ChoryLab\am-wt-telemetry ^
        python scripts/check_mailbox_telemetry.py --label telemetry --ip 127.0.12.11
    uv run --project C:\Users\ChoryLab\oslhs\rigsim --with-editable C:\Users\ChoryLab\am-wt-base ^
        python scripts/check_mailbox_telemetry.py --label base --ip 127.0.12.12

The simulated drive answers mailbox requests after --mailbox-delay seconds (a real CMMT needs a few ms). While the
axis makes six moves, two threads read through the mailbox at about 50 Hz each: the actual torque (PNU 11070) and the
negative software limit (PNU 834, a constant). Every read that returns None or a value that is not the PNU's own is
counted. If the checkout has EdconAxis.add_io_listener, a listener counts I/O cycles and position changes.

Prints one JSON line. The drive is served on a loopback address only; nothing reaches real hardware.
"""

import argparse
import json
import os
import tempfile
import threading
import time

import applied_motion.backends.edcon_axis as edcon_axis
from applied_motion.backends.edcon_axis import EdconAxis

from rigsim.cmmt import CmmtDrive, DriveQuirks, Mechanics
from rigsim.modbus import serve
from rigsim.profiles import DUMP, FAS
from rigsim.trace import Trace


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="")
    ap.add_argument("--ip", default="127.0.12.11")
    ap.add_argument("--mailbox-delay", type=float, default=0.002, help="s until the drive finishes a mailbox request")
    ap.add_argument("--targets", default="120,140,120,100,150,100")
    a = ap.parse_args()
    assert a.ip.startswith("127."), "loopback only"

    trace = Trace(os.path.join(tempfile.mkdtemp(), "trace.sqlite"), {"label": a.label})
    params = {**FAS["X"], **DUMP["X"]}
    drive = CmmtDrive("X", trace, params, Mechanics(min_stop_mm=-0.5, max_stop_mm=501.0),
                      quirks=DriveQuirks(mailbox_delay_s=a.mailbox_delay), start_mm=100.0, referenced=True)
    srv = serve(drive, a.ip, 502, trace)
    out = {"label": a.label, "applied_motion": edcon_axis.__file__, "mailbox_delay_s": a.mailbox_delay}
    try:
        try:
            axis = EdconAxis(name="X", ip=a.ip)
        except Exception as exc:  # e.g. a PNU read in the constructor returned None
            out["construct_error"] = f"{type(exc).__name__}: {exc}"
            print(json.dumps(out))
            return
        com = axis.com
        neg_limit = com.read_pnu(834)
        stats = {"torque": [0, 0, 0], "limit": [0, 0, 0]}  # reads, None, wrong value
        stop = threading.Event()

        def reader(key, pnu, ok):
            while not stop.is_set():
                v = com.read_pnu(pnu)
                s = stats[key]
                s[0] += 1
                if v is None:
                    s[1] += 1
                elif not ok(v):
                    s[2] += 1
                time.sleep(0.02)

        cycles = {"n": 0, "pos_changes": 0, "last": None}
        if hasattr(axis, "add_io_listener"):
            def listener(in_data, out_data):
                cycles["n"] += 1
                xist = int.from_bytes(in_data[10:14], "little", signed=True)
                if xist != cycles["last"]:
                    cycles["pos_changes"] += 1
                    cycles["last"] = xist
            axis.add_io_listener(listener)
        # torque is a small float near idle (0.005 N m); the limit is a large constant integer
        threads = [threading.Thread(target=reader, args=("torque", 11070, lambda v: isinstance(v, float) and abs(v) < 10)),
                   threading.Thread(target=reader, args=("limit", 834, lambda v: v == neg_limit))]
        for t in threads:
            t.start()
        moves = []
        for target in (float(x) for x in a.targets.split(",")):
            moves.append(bool(axis.move(target, 100.0)))
        stop.set()
        for t in threads:
            t.join()
        out.update(moves_ok=all(moves), final_mm=round(drive.pos, 3), reads=stats,
                   io_listener=({"cycles": cycles["n"], "pos_changes": cycles["pos_changes"]}
                                if hasattr(axis, "add_io_listener") else "n/a"),
                   read_torque=(axis.read_torque() if hasattr(axis, "read_torque") else "n/a"))
        axis.close()
    finally:
        srv.shutdown()
        srv.server_close()
        trace.close()
    print(json.dumps(out))


if __name__ == "__main__":
    main()
