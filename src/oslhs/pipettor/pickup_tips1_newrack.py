"""2026-11-17 new tips1 rack (user: "pickup tips from tips1.col0" + "for zp seating depth for pickups, use the average
seating depth which was used before and use the fast short motion profile for pickups and optimized motion for all
other movements"): pipette_locations_test --pickup-only / --eject-only on the new TB tips1 waypoints (ids 302/303),
seat depth pinned at the previous average 94.619 (SEAT_ZP_AVG before the new rack; the new rows would give 94.660),
fast short push (--push short, default), X/Y at the optimized profile (sw.XY_FAST_PROFILE = DAMPED_PROFILE v150/a25/d25).
Shaker clamps locked first (rule); camera tip check skipped; no cover moves (--covers 0,2).
    py -3.11 -u pickup_tips1_newrack.py pickup|eject COL [--dry-run]"""
import os, sys
pass  # (oslhs) removed: sys.path[:0] =[HERE, os.path.join(HERE, "scale_cal")]
from oslhs.motion import pipette_locations_test as plt
from oslhs.pipettor import commands as R  # (oslhs) was: import resazurin_photometric_run
print(f"SEAT_ZP_AVG from the db now {plt.SEAT_ZP_AVG}; pinned to 94.619 (previous average)", flush=True)
plt.SEAT_ZP_AVG = 94.619
plt.camera_check = lambda run, label, expected: plt.bb(f"  - {label}: camera tip check skipped (stale references)")
what, col = sys.argv[1], sys.argv[2]
dry = "--dry-run" in sys.argv
# ADDED 2026-11-17 20:5x (user: "drive in for 5 seconds as opposed to 2"): --push-s N = short-push time limit (default 2)
if "--push-s" in sys.argv:
    plt.SHORT_PUSH_S = int(sys.argv[sys.argv.index("--push-s") + 1])   # int: the MoveTo timeout takes whole seconds
# ADDED 2026-11-18 (user: "Can you do a 6 second time limit?" -> "Do that"): --push-zp Z = short-push target (default
# 98.5); deeper than the tips go (e.g. 100.5) so the push holds at the ZP torque limit for the whole --push-s
if "--push-zp" in sys.argv:
    plt.SHORT_PUSH_ZP = float(sys.argv[sys.argv.index("--push-zp") + 1])
    assert 96.5 <= plt.SHORT_PUSH_ZP <= 101.0, plt.SHORT_PUSH_ZP
print(f"push: to ZP {plt.SHORT_PUSH_ZP} for {plt.SHORT_PUSH_S} s", flush=True)

# ADDED 2026-11-18 (user: "we should go to the actual target at ZP 0 and just do a single post-descent correction"):
# replaces precise_xy (1 mm pre-point approach + retries chasing 0.04 mm) everywhere in pipette_locations_test:
#   at ZP 0: one direct move to the target, no pre-point, no check loop (the descent only goes to 91.5, above the rims);
#   below ZP 0 (after the descent): settle 0.2 s, read back; within XY_ACCEPT (0.10) -> no move; else ONE direct slow
#   move to the target, read back, and fail the step (no push) if still outside XY_ACCEPT.
# --old-xy restores precise_xy.
import time
SETTLE_S = 0.2


def single_xy(x, y, label=""):
    p = plt.pos()
    if p["ZP"] < 1.0:
        plt._xy(x, y, plt.TIP_XY_SPEED)
        p = plt.pos()
        dx, dy = p["X"] - x, p["Y"] - y
        print(f"   direct X/Y {label}: -> X {p['X']:.3f} ({dx:+.3f}) Y {p['Y']:.3f} ({dy:+.3f})", flush=True)
        return {"dx": round(dx, 4), "dy": round(dy, 4), "moves": 1, "mode": "direct at ZP 0"}
    time.sleep(SETTLE_S)
    p = plt.pos()
    dx, dy = p["X"] - x, p["Y"] - y
    d = {"dx0": round(dx, 4), "dy0": round(dy, 4)}
    if abs(dx) <= plt.XY_ACCEPT and abs(dy) <= plt.XY_ACCEPT:
        print(f"   post-descent X/Y {label}: {dx:+.3f}/{dy:+.3f} within {plt.XY_ACCEPT}: no correction", flush=True)
        d.update(dx=d["dx0"], dy=d["dy0"], moves=0)
        return d
    plt._xy(x, y, plt.sw.FINAL_SPEED)
    p = plt.pos()
    dx1, dy1 = p["X"] - x, p["Y"] - y
    print(f"   post-descent X/Y {label}: {dx:+.3f}/{dy:+.3f} -> one correction -> {dx1:+.3f}/{dy1:+.3f}", flush=True)
    d.update(dx=round(dx1, 4), dy=round(dy1, 4), moves=1)
    if abs(dx1) > plt.XY_ACCEPT or abs(dy1) > plt.XY_ACCEPT:
        d["error"] = f"X/Y {dx1:+.3f}/{dy1:+.3f} mm off after one correction (> {plt.XY_ACCEPT}), not pushing"
    return d


if "--old-xy" not in sys.argv:
    plt._precise = single_xy
    print("X/Y: direct move at ZP 0, at most one correction after the descent", flush=True)
if not dry:
    print("lock shakers:", R.lock_shakers(), flush=True)
# ADDED 2026-11-18: deck state (deck_state.py): guards before motion, updates only after pick_tips / eject_tips return
from oslhs.records import deck_state as DS
if not dry:
    if what == "eject":
        DS.require_ejectable(1, int(col))
    else:
        DS.require_pickable(1, int(col))
_pick0, _eject0 = plt.pick_tips, plt.eject_tips


def _pick(run, a, rack, col_):
    try:
        r = _pick0(run, a, rack, col_)
    except BaseException:
        if not dry and getattr(run, "tips_on", False):
            DS.on_pickup(rack, col_, seat_zp=getattr(run, "seat_zp", None), status="uncertain")
        raise
    if not dry:
        DS.on_pickup(rack, col_, seat_zp=run.seat_zp)
    return r


def _eject(run):
    rack, col_ = run.tip
    r = _eject0(run)
    if not dry:
        DS.on_eject(rack, col_)
    return r


plt.pick_tips, plt.eject_tips = _pick, _eject
sys.argv = ["pipette_locations_test.py", "--plate", "1", "--tip-rack", "1", "--tip-col", col, "--covers", "0,2",
            "--push", "short", "--eject-only" if what == "eject" else "--pickup-only"] + (["--dry-run"] if dry else [])
plt.main()
