"""
Low-volume check: channel 1 (code ch0, row H) fired alone at -20 mbar at opening times the model
extrapolation gives for ~10 uL (30 ms alone, 35 ms with all 8 open), weighed on the scale.

One weighing has ~18 uL of noise, so each set fires SHOTS shots in a row into the same tip (weighed after
every shot) and the per-shot volume is the set's total / shots. Then a clear. Sets alternate 30 / 35 ms.

Guards (on top of rig.py's): the tip never holds more than FILL_CAP_UL measured; a single shot of more
than SHOT_CAP_UL stops the set; only channel 1 opens during the shots.

    python lowvol.py [shots] [sets per OT]      (default 6 shots, 2 sets each of 30 and 35 ms)
Head must be over the reservoir (X 175.409, Y 313.919); it is lowered to ZP 60.475 first.
"""

from oslhs import config  # (oslhs) paths
import os
import statistics
import sys
import time
from collections import deque

from application_services.client.gantry_client import GantryClient

from oslhs.scale_cal.rig import AXES, LOCATION_ORDER, WATER_DENSITY, Rig

RESERVOIR = {"X": 201.239, "Y": 312.749, "ZP": 63.348}   # set by hand 2026-10-12 (-10 mbar campaign); before: X 175.559 Y 305.400 ZP 62.672 (waypoint "scale0, reservoir")
PRESSURE = -20
CHANNEL = 0          # user channel 1 (H)
OTS_MS = (30, 35)
FILL_CAP_UL = 200
SHOT_CAP_UL = 60
N_BLANK = 4


def lower_into_reservoir():
    g = GantryClient("localhost", "50051", AXES)
    st = {a.axis: (a.referenced, a.operation_enabled, a.current_fault_name) for a in g.get_status().axes}
    p = dict(zip(LOCATION_ORDER, [c.position for c in g.get_location().coordinates]))
    print("start", {k: round(v, 3) for k, v in p.items()}, st)
    if abs(p["X"] - RESERVOIR["X"]) > 0.5 or abs(p["Y"] - RESERVOIR["Y"]) > 0.5:
        sys.exit("Not over the reservoir -- not moving.")
    if not all(r and e and not f for r, e, f in st.values()):
        if not all(r for r, _, _ in st.values()):
            sys.exit("An axis is not referenced -- not moving.")
        g.home(force=False)   # all referenced: acknowledges faults and enables, no motion
    if p["ZP"] < RESERVOIR["ZP"] - 0.3:
        g.move_to(deque([{"ZP": {"position": RESERVOIR["ZP"], "velocity": 15.0, "position_type": "absolute"}}]))
    p = dict(zip(LOCATION_ORDER, [c.position for c in g.get_location().coordinates]))
    if abs(p["ZP"] - RESERVOIR["ZP"]) > 0.3:
        sys.exit(f"ZP not at the reservoir height: {p}")
    print("in reservoir", {k: round(v, 3) for k, v in p.items()})
    from oslhs.records.bbox import act
    act("MOVE", f"tips lowered into the reservoir: {({k: round(v, 3) for k, v in p.items()})}")


def main():
    shots = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    sets = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    lower_into_reservoir()
    out = os.path.join(config.RUNS_DIR,
                       time.strftime("%Y-%m-%d_%H%M%S") + "_lowvol_ch1_20mbar")
    results = {ot: [] for ot in OTS_MS}
    with Rig(out, lift_mm=50.0) as rig:
        print("purge:", round(rig.clear(-1, "purge") / WATER_DENSITY, 1), "uL returned")
        blanks = [rig.blank(-1) for _ in range(N_BLANK)]
        print("blanks (uL):", [round(b / WATER_DENSITY, 1) for b in blanks])
        cycle = 0
        for s in range(sets):
            for ot in OTS_MS:
                vols, label = [], f"ch1_{ot}ms"
                for i in range(shots):
                    v = -rig.fire(PRESSURE, {CHANNEL: ot}, cycle, "aspirate", label) / WATER_DENSITY
                    vols.append(v)
                    print(f"  set {s} {ot} ms shot {i + 1}: {v:6.1f} uL (tip holds ~{sum(vols):.0f} uL)")
                    if v > SHOT_CAP_UL or sum(vols) > FILL_CAP_UL - SHOT_CAP_UL:
                        print("  fill/shot guard reached -- ending this set")
                        break
                back = rig.clear(cycle, label) / WATER_DENSITY
                per = sum(vols) / len(vols)
                results[ot].append((len(vols), sum(vols), per))
                print(f"set {s} {ot} ms: {len(vols)} shots, total {sum(vols):.1f} uL -> {per:.1f} uL/shot; "
                      f"clear returned {back:.1f} uL; cumulative {rig.cumulative_mg():+.0f} mg")
                cycle += 1
    print("\n===== RESULT: channel 1 alone, -20 mbar =====")
    for ot, rs in results.items():
        n = sum(r[0] for r in rs)
        tot = sum(r[1] for r in rs)
        per_set = [round(r[2], 1) for r in rs]
        print(f"{ot} ms: {tot / n:.1f} uL per shot over {n} shots (per set {per_set}; "
              f"+-{18 * len(rs) ** 0.5 / n:.1f} uL from scale noise)")
    print(f"blank sd {statistics.stdev(blanks) / WATER_DENSITY:.1f} uL; data {out}")


if __name__ == "__main__":
    main()
