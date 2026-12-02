"""
Server tip pickup on tip rack 1 with an X/Y drift check before the waggle.

    python pickup_tip_rack1.py COL [--approach-offset MM]

1. Re-power drives if needed (only if all axes referenced; no motion).
2. ZP straight up to the top, X/Y to the column waypoint (tip_rack1_waypoints.py).
3. ZP down to the waypoint pickup height (+ --approach-offset; negative = higher).
4. Drift check: if X/Y was pushed off target on the way down, readjust (xy_drift.py).
   Stops here, leaving the head in place, if it can't get within 0.3 mm.
5. Server pickup_tips (its waggle centers on the corrected position, then push, back-off).
6. If ZP is left unpowered or low, re-power (no motion) and raise it straight up.
"""

import argparse
import os
import sys
import time
from collections import deque

pass  # (oslhs) removed: sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scale_cal"))

from application_services.client.gantry_client import GantryClient
from application_services.client.pipettor_client import PipettorClient

from oslhs.scale_cal.rig import AXES, LOCATION_ORDER
from oslhs.deck.tip_rack1_waypoints import machine_position
from oslhs.motion.xy_drift import correct_xy_drift

g = GantryClient("localhost", "50051", AXES)


def pos():
    return dict(zip(LOCATION_ORDER, [round(c.position, 3) for c in g.get_location().coordinates]))


def status():
    return {a.axis: (a.referenced, a.operation_enabled, a.current_fault_name) for a in g.get_status().axes}


def ensure_drives():
    s, p0 = status(), pos()
    if all(r and e and not f for r, e, f in s.values()):
        return
    if not all(r for r, _, _ in s.values()):
        sys.exit("An axis is not referenced -- re-enabling would home it. Not moving.")
    g.home(force=False)
    s, p1 = status(), pos()
    if any(abs(p1[k] - p0[k]) > 0.3 for k in p0):
        sys.exit("Unexpected motion during re-enable -- stopping.")
    if not all(r and e and not f for r, e, f in s.values()):
        sys.exit(f"Drives still not healthy {s} -- is the safety circuit closed?")
    print("re-enabled (no motion)", p1)


def move(targets, speed):
    g.move_to(deque([{a: {"position": t, "velocity": speed, "position_type": "absolute"}}
                     for a, t in targets.items()]))
    for _ in range(10):
        p = pos()
        if all(abs(p[a] - t) <= 0.1 for a, t in targets.items()):
            return p
        time.sleep(0.1)
    p = pos()
    if any(abs(p[a] - t) > 0.3 for a, t in targets.items()):
        sys.exit(f"not at target {targets}: {p}")
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("col", type=int)
    ap.add_argument("--approach-offset", type=float, default=0.0,
                    help="mm added to the waypoint ZP (negative = higher); default 0 (waypoint = tip z + 2)")
    args = ap.parse_args()
    m = machine_position(args.col)
    approach_zp = round(m["ZP"] + args.approach_offset, 3)

    print("start", pos(), status())
    ensure_drives()
    print("ZP straight up:", move({"ZP": 0.0}, 20.0))
    print(f"X/Y to tip rack 1 col {args.col}:", move({"X": m["X"], "Y": m["Y"]}, 100.0))
    g.move_to(deque([{"ZP": {"position": approach_zp, "velocity": 20.0, "position_type": "absolute"}}]))
    time.sleep(0.3)
    print(f"ZP to waggle-start height {approach_zp}:", pos())

    ok, dx, dy = correct_xy_drift(g, pos, m["X"], m["Y"])
    if not ok:
        sys.exit(f"Still off target by X {dx:+.3f} Y {dy:+.3f} mm after readjusting -- stopping before the "
                 f"pickup; head left in place.")

    t0 = time.time()
    r = PipettorClient("localhost", "50051").pickup_tips(1)
    print(f"server pickup: code={r.code} message={r.message!r} ({time.time() - t0:.1f}s)")
    p, s = pos(), status()
    print("after pickup", p, s)
    if not s["ZP"][1] or p["ZP"] > 5:
        print("ZP not powered/up after pickup -- re-powering and raising straight up")
        ensure_drives()
        print("raised:", move({"ZP": 0.0}, 20.0))
    print("final", pos(), status())


if __name__ == "__main__":
    main()
