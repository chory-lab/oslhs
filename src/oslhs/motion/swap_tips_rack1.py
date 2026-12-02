"""
Swap tips on tip rack 1: eject the tips on the head into EJECT_COL, then pick up PICK_COL with the straight drive
that seated tip set 7 (2026-10-07 11:48): waypoint X/Y, ZP to the approach height (~tip z + 2), check X/Y drift,
blind push +12 mm @ 4 mm/s for 8 s, ZP straight up. No waggle, no server pickup_tips.

    python swap_tips_rack1.py EJECT_COL PICK_COL [--no-eject]
    python swap_tips_rack1.py --xy-test RACK COL [COL ...]     dry run of the precise X/Y approach at ZP 0

Since 2026-10-13 the pickup X/Y is reached with precise_xy() (pre-point 1 mm short, slow final approach, read back,
retry) and the head is only lowered once X and Y are within 0.03 mm.
"""

import os
import sys
import time
from collections import deque

pass  # (oslhs) removed: sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scale_cal"))

from application_services.client.pipettor_client import PipettorClient
from application_services.client.tagging import set_tag

from oslhs.motion.pickup_tip_rack1 import ensure_drives, g, move, pos, status
from oslhs.deck.tip_rack1_waypoints import machine_position as rack1_position
from oslhs.deck.tip_rack0_waypoints import machine_position as rack0_position
from oslhs.records.bbox import act

# RACKS = {0: rack0_position, 1: rack1_position}  # ORIGINAL: old waypoint modules (rack 1 there is at Y 130.98)
# CHANGED 2026-11-08: default to log.db TB (as server_pickup_test sets at start). A recovery script that used the old
# modules sent the head to Y 130.98 (the deep-well row) and ZP stopped at 29.98 on something there.
def _tb_rack(rack):
    def machine_position(col: int, row: int = 0) -> dict:
        pass  # (oslhs) removed: sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "protocols"))
        from oslhs.deck.deck_db import DeckLayout
        if not (0 <= col < 12 and 0 <= row < 8):
            raise ValueError(f"tip rack {rack}: col 0-11 / row 0-7, got col {col} row {row}")
        x, y, zp = DeckLayout("TB", fallback=False).tip_column(rack, col)
        return {"X": x, "Y": round(y + row * 9.0, 3), "ZP": min(zp, 91.5)}
    return machine_position


RACKS = {0: _tb_rack(0), 1: _tb_rack(1)}

EJECT_X_OFFSET, EJECT_ZP = -1.5, 43.5        # as eject_tip_rack1.py / festo_backend.drop_tips
PUSH_MM, PUSH_SPEED, PUSH_S = 12.0, 4.0, 8
SEATED_ZP = 96.5
MAX_DRIFT = 0.2               # after the ZP descent (was 0.3; 0.1 on 2026-10-13 stopped pickups on the normal -0.06..-0.15 mm X shift during the descent)

# Precise X/Y approach (2026-10-13). edcon cancels a move as soon as the drive reports "target position reached",
# i.e. once the axis is inside the drive's position window (>= 0.14 mm on X/Y), so the head can stop up to that far
# from the waypoint, and a small correction move that starts inside the window does nothing. So: fast move to a
# point PRE_MM short of the target (same side every time, which also takes out backlash), slow final approach,
# read back; if either axis is off by more than XY_TOL, back off to the pre-point and approach again.
# Dry runs 2026-10-13 (ZP 0, rack 1 cols 4-6): X lands ~0.1 mm past the target, repeatably, at 5 and at 1 mm/s, so
# each retry aims off by the last error. Read-back steps are ~0.03 mm, and at some columns X only rests at
# discrete points ~0.2 mm apart (col 5: -0.125 or +0.085..+0.115), so 0.03 is the aim and the best landing up to
# XY_ACCEPT is accepted (failed pickups were 0.18-0.44 mm off-centre).
PRE_MM, FAST_SPEED, FINAL_SPEED = 1.0, 100.0, 5.0
# XY_TOL = 0.03  # ORIGINAL
XY_TOL = 0.04                 # CHANGED 2026-11-06 (user): one encoder step (~0.029 mm) + margin; 0.03 chased single steps
XY_ACCEPT = 0.10
# ADDED 2026-11-06 (user, pickup_tol_qlearn.py): per-axis tolerances (tol_x, tol_y) mm for precise_xy's landing AND
# correct_after_descent's check; each axis is also accepted up to max(XY_ACCEPT, its tol). None = as before
# (XY_TOL / XY_ACCEPT / POST_DESCENT_TOL on both axes).
XY_TOL_XY = None
XY_TRIES = 4
XY_MAX_CORRECTION = 1.0       # mm; a landing further off than this aborts precise_xy (2026-10-16)
XY_GAIN = 0.5                # fraction of the last landing error the next try aims off by
XY_SETTLE_S = 0.15            # settle before reading X/Y back (0.3 until 2026-10-14)
POST_DESCENT_SETTLE_S = 0.2   # after lowering to the approach height, before checking X/Y
# POST_DESCENT_TOL = 0.05  # ORIGINAL
POST_DESCENT_TOL = 0.08  # CHANGED 2026-11-06 (user);       # correct X/Y after lowering if either axis is further off than this


def correct_after_descent(x, y, label=""):
    """After lowering: settle, read X/Y, and if either axis is more than POST_DESCENT_TOL off (the descent knocks the
    head 0.03-0.5 mm), bring it back with precise_xy at this height. Pushes that started >= ~0.13 mm off centre caught
    the rims (2026-10-14: 5/5), <= ~0.1 mm seated. Returns (ok, dx, dy, corrected)."""
    global LAST_DESCENT
    time.sleep(POST_DESCENT_SETTLE_S)
    p = pos()
    dx, dy = p["X"] - x, p["Y"] - y
    # ADDED 2026-11-09 (user: every pickup field filled): the error BEFORE any correction and the number of
    # correcting X/Y moves, for the test scripts (the return value is the error after the correction)
    LAST_DESCENT = {"pre_dx": dx, "pre_dy": dy, "moves": 0, "post_dx": dx, "post_dy": dy}
    tx, ty = XY_TOL_XY or (POST_DESCENT_TOL, POST_DESCENT_TOL)          # ADDED 2026-11-06: per-axis (XY_TOL_XY)
    # if abs(dx) <= POST_DESCENT_TOL and abs(dy) <= POST_DESCENT_TOL:  # ORIGINAL
    if abs(dx) <= tx and abs(dy) <= ty:
        return True, dx, dy, False
    print(f"   after descent {label}: X {dx:+.3f} Y {dy:+.3f} -> correcting at ZP {p['ZP']:.3f}")
    # ok, dx, dy, _ = precise_xy(x, y, f"{label} (after descent)")  # ORIGINAL
    ok, dx, dy, moves = precise_xy(x, y, f"{label} (after descent)")   # CHANGED 2026-11-09: keep the move count
    LAST_DESCENT.update(moves=moves, post_dx=dx, post_dy=dy)
    return ok, dx, dy, True


LAST_DESCENT = {}             # ADDED 2026-11-09: correct_after_descent(): pre_dx/pre_dy, moves, post_dx/post_dy
LAST_PICKUP = {}              # filled by pickup(): approach and descent errors, end ZP (for test scripts)
RUN_TAG = "manual"            # motion-recorder tag prefix; test scripts set e.g. "pickuptest/<stamp>/n=7"


def _tag(rack, col, step):
    """Tag the following gRPC calls for the flat server's motion recorder (data/motion/<date>.sqlite)."""
    tag = f"{RUN_TAG}/r{rack}c{col}/{step}"
    set_tag(tag)
    return tag


def eject(col, rack=1):
    m = RACKS[rack](col)
    _tag(rack, col, "eject")
    ensure_drives()
    move({"ZP": 0.0}, 20.0)
    print(f"over rack {rack} col {col} (eject):", move({"X": round(m["X"] + EJECT_X_OFFSET, 3), "Y": m["Y"]}, 100.0))
    print("eject height:", move({"ZP": EJECT_ZP}, 30.0))
    r = PipettorClient("localhost", "50051").eject_tips()
    print(f"eject: code={getattr(r, 'code', r)} {getattr(r, 'message', '')!r}")
    act("EJECT", f"tips into rack {rack} col {col} (X {m['X'] + EJECT_X_OFFSET:.3f} Y {m['Y']:.3f} ZP {EJECT_ZP}): "
                 f"{getattr(r, 'message', r)}")
    time.sleep(0.5)
    print("ZP up:", move({"ZP": 0.0}, 30.0))
    return r


# ADDED 2026-10-15: optional X/Y motion profile for the fast (FAST_SPEED) moves only, e.g. {"acc_pct": 50,
# "dec_pct": 50}: acceleration / deceleration as % of the drive maximum (server: FestoAxis._move_profiled). In the
# 2026-10-15 16:40 X/Y damping test, 50 % cut the overshoot at the end of a 100 mm transit from 0.40 to 0.15 mm and
# stopped Y from being shaken while X moved, for ~0.7 s more per 100 mm. The slow final landings (FINAL_SPEED) are
# left unchanged. None (default) = the original moves.
XY_FAST_PROFILE = None


def _xy(x, y, speed):
    try:
        # g.move_to(deque([{"X": {"position": round(x, 3), "velocity": speed, "position_type": "absolute"}},   # ORIGINAL
        #                  {"Y": {"position": round(y, 3), "velocity": speed, "position_type": "absolute"}}]))  # ORIGINAL
        # ADDED 2026-10-15: same move, plus XY_FAST_PROFILE when this is a fast move and a profile is set
        profile = XY_FAST_PROFILE if speed >= FAST_SPEED else None
        g.move_to(deque([{"X": {"position": round(x, 3), "velocity": speed, "position_type": "absolute"}},
                         {"Y": {"position": round(y, 3), "velocity": speed, "position_type": "absolute"}}]),
                  profile=profile)
    except RuntimeError as e:
        print(f"   X/Y move to {x:.3f}, {y:.3f} stopped: {str(e)[:60]}")
    time.sleep(XY_SETTLE_S)              # let the drives settle before reading back
    return pos()


XY_LOG = []   # ADDED 2026-10-29: the latest precise_xy call's landings, one dict per try (read it after the call)

# ADDED 2026-11-08 (user: after the X drive hand tuning, land with one move instead of the pre-point + 5 mm/s creep):
# {"speed": mm/s, "profile": {"acc_pct": .., "dec_pct": ..}} = every precise_xy landing (first try and retries) is one
# move straight to the (aimed) target at that speed and profile; no PRE_MM pre-point, no FINAL_SPEED approach. The
# read-back, XY_TOL aim, XY_ACCEPT limit, retries and aim-off stay. None (default) = the original pre-point + creep.
DIRECT_LANDING = None


def _xy_direct(x, y):
    """One landing move in DIRECT_LANDING mode; same timeout / read-back as _xy."""
    try:
        g.move_to(deque([{"X": {"position": round(x, 3), "velocity": DIRECT_LANDING["speed"], "position_type": "absolute"}},
                         {"Y": {"position": round(y, 3), "velocity": DIRECT_LANDING["speed"], "position_type": "absolute"}}]),
                  profile=dict(DIRECT_LANDING["profile"]))
    except RuntimeError as e:
        print(f"   X/Y direct landing to {x:.3f}, {y:.3f} stopped: {str(e)[:60]}")
    time.sleep(XY_SETTLE_S)
    return pos()


def precise_xy(x, y, label=""):
    """Bring X/Y to (x, y), approaching from -PRE_MM in both axes; aim for XY_TOL, accept up to XY_ACCEPT.
    Runs at any ZP height (2026-10-14): the caller makes sure the PRE_MM pre-point is clear at that height.
    Returns (ok, dx, dy, tries). Every landing (commanded point, read-back, error) is in XY_LOG afterwards."""
    global XY_LOG
    XY_LOG = []
    tx, ty = XY_TOL_XY or (XY_TOL, XY_TOL)                             # ADDED 2026-11-06: per-axis (XY_TOL_XY)
    ax, ay = max(XY_ACCEPT, tx), max(XY_ACCEPT, ty)
    direct = DIRECT_LANDING is not None                                # ADDED 2026-11-08
    # _xy(x - PRE_MM, y - PRE_MM, FAST_SPEED)  # ORIGINAL (always)
    if not direct:
        _xy(x - PRE_MM, y - PRE_MM, FAST_SPEED)
    cx, cy = x, y                        # commanded point; the landing error is repeatable, so aim off by it
    best = None                          # (worst-axis error, cx, cy)
    for attempt in range(1, XY_TRIES + 1):
        # p = _xy(cx, cy, FINAL_SPEED)  # ORIGINAL
        p = _xy_direct(cx, cy) if direct else _xy(cx, cy, FINAL_SPEED)
        dx, dy = p["X"] - x, p["Y"] - y
        XY_LOG.append({"try": attempt, "cmd_x": round(cx, 4), "cmd_y": round(cy, 4), "x": p["X"], "y": p["Y"],
                       "dx": round(dx, 4), "dy": round(dy, 4), "t": time.time()})          # ADDED 2026-10-29
        print(f"   precise X/Y {label} try {attempt}: cmd X {cx:.3f} Y {cy:.3f} -> X {p['X']:.3f} ({dx:+.3f}) "
              f"Y {p['Y']:.3f} ({dy:+.3f})")
        # 2026-10-16: an off-target landing this large means the move did not run (drives stopped / not ready);
        # stop instead of aiming off by it (the stopped run of 09:41 walked the X command out to 645 mm)
        if max(abs(dx), abs(dy)) > XY_MAX_CORRECTION:
            raise RuntimeError(f"precise X/Y {label}: landed {dx:+.3f}/{dy:+.3f} mm off target, move did not run")
        if best is None or max(abs(dx), abs(dy)) < best[0]:
            best = (max(abs(dx), abs(dy)), cx, cy)
        # if abs(dx) <= XY_TOL and abs(dy) <= XY_TOL:  # ORIGINAL
        if abs(dx) <= tx and abs(dy) <= ty:
            break
        # Aim off by half the landing error (2026-10-14): a full correction swings back and forth where the
        # landing error flips sign (X at tips0 cols 6/7: +0.16, -0.23, +0.19, -0.17); half still converges
        # where the error is repeatable.
        # cx = cx - (XY_GAIN * dx if abs(dx) > XY_TOL else 0)  # ORIGINAL
        # cy = cy - (XY_GAIN * dy if abs(dy) > XY_TOL else 0)  # ORIGINAL
        cx = cx - (XY_GAIN * dx if abs(dx) > tx else 0)
        cy = cy - (XY_GAIN * dy if abs(dy) > ty else 0)
        # _xy(x - PRE_MM, y - PRE_MM, FINAL_SPEED)  # ORIGINAL (always)
        if not direct:
            _xy(x - PRE_MM, y - PRE_MM, FINAL_SPEED)
    else:                                # never within XY_TOL: go back to the best commanded point
        # _xy(x - PRE_MM, y - PRE_MM, FINAL_SPEED)  # ORIGINAL
        # p = _xy(best[1], best[2], FINAL_SPEED)    # ORIGINAL
        if direct:
            p = _xy_direct(best[1], best[2])
        else:
            _xy(x - PRE_MM, y - PRE_MM, FINAL_SPEED)
            p = _xy(best[1], best[2], FINAL_SPEED)
        dx, dy = p["X"] - x, p["Y"] - y
        XY_LOG.append({"try": XY_TRIES + 1, "cmd_x": round(best[1], 4), "cmd_y": round(best[2], 4), "x": p["X"],
                       "y": p["Y"], "dx": round(dx, 4), "dy": round(dy, 4), "t": time.time(),
                       "note": "best point again"})                                         # ADDED 2026-10-29
        print(f"   precise X/Y {label} best point again: X {p['X']:.3f} ({dx:+.3f}) Y {p['Y']:.3f} ({dy:+.3f})")
    # ok = abs(dx) <= XY_ACCEPT and abs(dy) <= XY_ACCEPT  # ORIGINAL
    ok = abs(dx) <= ax and abs(dy) <= ay                 # CHANGED 2026-11-06: = the original unless XY_TOL_XY is set
    act("XY", f"precise approach {label} target X {x:.3f} Y {y:.3f}: X {dx:+.3f} Y {dy:+.3f} mm after {attempt} "
              f"tr{'y' if attempt == 1 else 'ies'} -> {'OK' if ok else 'NOT within ' + str(XY_ACCEPT) + ' mm'}")
    return ok, dx, dy, attempt


WAGGLE_SPEED = 5.0            # mm/s
RETURN_TOL_MM = 0.05


def waggle(r):
    """4-corner square of radius r (corners r from center) around the current X/Y, then back to center
    (re-checked up to 3x). Moves that stall on the tips are tolerated."""
    p0 = pos()
    x0, y0 = p0["X"], p0["Y"]
    d = r / 2 ** 0.5
    for axis, target in [("X", x0 + d), ("Y", y0 + d), ("X", x0 - d), ("Y", y0 - d), ("X", x0 + d)]:
        try:
            g.move_to(deque([{axis: {"position": round(target, 3), "velocity": WAGGLE_SPEED,
                                     "position_type": "absolute"}}]))
        except RuntimeError as e:
            print(f"   waggle move {axis} -> {target:.3f} stopped short: {str(e)[:50]}")
    for attempt in range(3):
        for axis, target in (("X", x0), ("Y", y0)):
            try:
                g.move_to(deque([{axis: {"position": round(target, 3), "velocity": WAGGLE_SPEED,
                                         "position_type": "absolute"}}]))
            except RuntimeError:
                pass
        time.sleep(0.2)
        p = pos()
        ex, ey = p["X"] - x0, p["Y"] - y0
        if abs(ex) <= RETURN_TOL_MM and abs(ey) <= RETURN_TOL_MM:
            break
    print(f"waggle r={r} mm around X {x0:.3f} Y {y0:.3f}: back at X {p['X']:.3f} Y {p['Y']:.3f} "
          f"(error {ex:+.3f}, {ey:+.3f} mm), ZP {p['ZP']:.3f}")
    return ex, ey


def pickup(col, rack=1, waggle_r=0.0):
    m = RACKS[rack](col)
    approach = round(m["ZP"] - 0.1, 3)
    base = _tag(rack, col, "approach_xy").rsplit("/", 1)[0]
    LAST_PICKUP.clear()
    LAST_PICKUP["tag"] = base
    ensure_drives()
    move({"ZP": 0.0}, 20.0)
    ok, ax, ay, tries = precise_xy(m["X"], m["Y"], f"rack {rack} col {col} (pickup)")
    if not ok:
        move({"ZP": 0.0}, 20.0)
        sys.exit(f"X/Y not within {XY_ACCEPT} mm of rack {rack} col {col} after {XY_TRIES} tries -- not lowering.")
    print(f"over rack {rack} col {col} (pickup):", pos())
    _tag(rack, col, "descent")
    g.move_to(deque([{"ZP": {"position": approach, "velocity": 60.0, "position_type": "absolute"}}]))
    time.sleep(0.3)
    p = pos()
    dx, dy = p["X"] - m["X"], p["Y"] - m["Y"]
    print(f"approach ZP {approach}: {p}  drift X {dx:+.3f} Y {dy:+.3f}")
    if abs(dx) > MAX_DRIFT or abs(dy) > MAX_DRIFT or abs(p["ZP"] - approach) > 0.3:
        ensure_drives()
        move({"ZP": 0.0}, 20.0)
        sys.exit("Pushed off target / stopped short on the way down (rim catch?) -- raised, no push.")
    if waggle_r > 0:
        _tag(rack, col, "waggle")
        ensure_drives()
        wx, wy = waggle(waggle_r)
        act("WAGGLE", f"rack {rack} col {col}: 4-corner r={waggle_r} mm at ZP {approach}, back to center "
                      f"(error X {wx:+.3f} Y {wy:+.3f} mm)")
    _tag(rack, col, "push")
    try:
        g.move_to(deque([{"ZP": {"position": PUSH_MM, "velocity": PUSH_SPEED, "position_type": "relative"}}]),
                  timeout=PUSH_S)
    except RuntimeError as e:
        print("push ended on its time limit (expected):", str(e)[:60])
    end = pos()["ZP"]
    seated = end >= SEATED_ZP
    print(f"end of push: ZP {end:.3f} -> {'SEATED' if seated else 'NOT seated (expected ~97.5-98.3)'}")
    LAST_PICKUP.update(rack=rack, col=col, target_x=m["X"], target_y=m["Y"], approach_dx=round(ax, 3),
                       approach_dy=round(ay, 3), approach_tries=tries, descent_dx=round(dx, 3), descent_dy=round(dy, 3),
                       end_zp=round(end, 3), seated=seated)
    act("PICKUP", f"rack {rack} col {col} (X {m['X']:.3f} Y {m['Y']:.3f}, approach ZP {approach}, drift X {dx:+.3f} "
                  f"Y {dy:+.3f}): end of push ZP {end:.3f} -> {'SEATED' if seated else 'NOT SEATED'}")
    _tag(rack, col, "raise")
    ensure_drives()
    g.move_to(deque([{"ZP": {"position": 0.0, "velocity": 20.0, "position_type": "absolute"}}]))
    time.sleep(0.3)
    print("raised:", pos(), status())
    return seated, end


def xy_test(rack, cols):
    """Dry run with ZP at the top: precise approach to each column's pickup X/Y, no descent."""
    ensure_drives()
    move({"ZP": 0.0}, 20.0)
    for col in cols:
        m = RACKS[rack](col)
        precise_xy(m["X"], m["Y"], f"rack {rack} col {col} (dry run, ZP 0)")


def main():
    if "--xy-test" in sys.argv:          # python swap_tips_rack1.py --xy-test RACK COL [COL ...]
        nums = [int(a) for a in sys.argv[1:] if not a.startswith("--")]
        xy_test(nums[0], nums[1:])
        return
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    eject_col, pick_col = int(args[0]), int(args[1])
    print("start", pos(), status())
    if "--no-eject" not in sys.argv:
        eject(eject_col)
    ok, _ = pickup(pick_col)
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
