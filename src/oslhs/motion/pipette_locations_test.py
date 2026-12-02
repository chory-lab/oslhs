#Company: Chory Lab
"""Deep-well pipetting location / depth unit test (ADDED 2026-11-05, user: "take the cover off of a specified plate
(and place it on the adjacent deep well plate) and test the pipetting locations and depths for each column of the
plate ... grab tips and also move plates ... options to either pickup tips first then move plate or move plate then
pickup tips ... have zp go to the pipetting depth set from waypoints/calibration").

No liquid is moved: the tips go to each column's X/Y and down to its pipetting ZP, the position is read back and
recorded, and they come straight up again.

Plates (deep0 / deep1; deep2 / deep3 have no jogged pipetting waypoints yet, so they are refused):
    the cover of --plate P goes onto the adjacent plate (0 <-> 1), stacking on that plate's cover, and comes back at
    the end (--leave-cover-off keeps it there).

Waypoints (jog session local/jog_sessions/2026-10-30T13-27-40.jsonl, machine mm; the tip-rack *_waypoints.py files
still hold the pre-2026-10-30 layout and are NOT used):
    pipetting depth, row A nozzle with tips on (ZP larger = lower); other columns interpolated col 0 -> col 11:
        deep0  col0 X 104.279 Y 129.419 ZP 49.995   col11 X 203.130 Y 129.419 ZP 49.995   (13:51:25 / 13:50:41)
        deep1  col0 X 253.139 Y 129.419 ZP 49.995   col11 X 353.159 Y 129.419 ZP 44.996   (13:50:02 / 13:49:24)
    cover gripper (cover_gripper_test.py): deep0 X 33.270 Y 131.429, deep1 X 183.179 Y 131.430; pick ZG 33 (grip0,
        single cover), 25 (grip1S, top of a stack); release ZG 24 (grip1)
    tips (nozzles pushed into the tips by hand; the user ejected ~20 mm above each):
        tips0  col0 X 106.649 Y 10.529 ZP 96.728   col11 X 204.719 Y 10.529 ZP 93.727   (13:35:06 / 13:36:49)
        tips1  col0 X 256.469 Y 10.529 ZP 94.235   col11 X 355.859 Y  9.840 ZP 95.140   (13:38:10 / 13:45:31 update2)
    Tip pickup (as pickup_campaign.py, depths taken from those jogs): precise X/Y, ZP to the approach height
    (jogged ZP - TIP_APPROACH_ABOVE) at 60 mm/s, X/Y re-check, then the campaigns' "fast short" pickup
    (method_compare 'new': damped X/Y acc/dec 50 %, short push = 2 s blind drive to ZP 98.5 at 4 mm/s), ZP up at
    60 mm/s. Seated = deepest ZP >= jogged ZP - 0.5 (changed 2026-11-05 from 96.5, the old rack height). Eject: same X/Y, jogged ZP - 20.
    Default tip rack = the plate's own (deep0 -> tips0, deep1 -> tips1: same X range, so the head only travels in Y
    between the rack and the plate).

Sequence:
    setup     drives (re-enable without motion), health, ZP and ZG up
    --order plate-first (default):  cover P -> adjacent, then tips
    --order tips-first:             tips, then cover P -> adjacent (the gripper carries the cover with tips on the
                                    head; at ZP 0 the tip ends hang ~84 mm below the nozzle, world z ~139)
    columns   for each --cols column: precise X/Y at ZP 0, ZP down to the pipetting depth (+ --zp-offset), hold,
              read back, ZP up
    end       tips back into the column they came from, then the cover back onto P (unless --leave-cover-off),
              ZP and ZG up

Flags:
    --plate P            0 or 1 (required)
    --order O            plate-first (default) | tips-first
    --tip-col C          tip column to use (default 0); --tip-rack R overrides the rack (default = plate's)
    --cols C [C ...]     columns to visit (default 0..11)
    --zp-offset MM       added to every pipetting ZP (negative = shallower; default 0 = the waypoint depth)
    --hold S             seconds at depth (default 1.0)
    --covers P,A         covers on the plate and on the adjacent plate now (default 1,1); 0,2 = the cover is
                         already off and stacked on the adjacent plate (the run starts at the tip pickup)
    --leave-cover-off    don't put the cover back at the end
    --keep-tips          don't eject at the end (tips stay on the head)
    --pause              ask before the tip push and before the first column descent (Enter = go, q = stop)
    --dry-run            print every target and exit; no motion, no records

    python -u pipette_locations_test.py --plate 0 --dry-run
    python -u pipette_locations_test.py --plate 0                          # cover off, tips, 12 columns, back
    python -u pipette_locations_test.py --plate 1 --order tips-first --tip-col 3
    python -u pipette_locations_test.py --plate 0 --cols 0 11 --zp-offset -10 --pause    # first try, 10 mm high

Stops (and raises ZP, then ZG, never releasing a held cover) on: a move that misses its target or faults, X/Y that
cannot be landed within 0.10 mm before a descent, a tip push that does not seat, a gripper call that errors, a drive
that cannot be re-enabled.

Records (AGENTS.md): calibration.sqlite transfer_runs (part "pipette_locations") / transfer_steps / transfer_health /
transfer_events, piploc_columns (one row per column visit); scale_cal/data/<stamp>_pipette_locations/ blackbox.md,
manifest.md, REPORT.md. ntfy: start, incidents, end.
"""

import argparse
import json
import os
import sys
import time
import traceback
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path[:0] =[os.path.join(HERE, "scale_cal"), HERE, os.path.dirname(HERE)]   # parent ADDED 2026-11-05

from application_services.client.gripper_client import GripperClient  # noqa: E402
from application_services.client.pipettor_client import PipettorClient  # noqa: E402
from application_services.client.tagging import set_tag  # noqa: E402

from oslhs.motion import campaign_db as cdb  # noqa: E402
from oslhs.records import bbox  # noqa: E402
from oslhs.records.bbox import act  # noqa: E402
from oslhs.motion import swap_tips_rack1 as sw  # noqa: E402
from oslhs.motion.pickup_tip_rack1 import ensure_drives, g, pos  # noqa: E402

from oslhs.deck.deck_offset import DX, DY  # noqa: E402  ADDED 2026-11-05: re-home offset

PART = "pipette_locations"
TAG = "piploc"

# ---------------------------------------------------------------- waypoints (2026-10-30 jog session)
# PIPETTE_WAYPOINTS = {      # ORIGINAL: row A nozzle, tips on: X, Y, ZP (pipetting depth)
#     # CHANGED 2026-11-05: X/Y + the re-home offset (deck_offset.py); ZP as jogged
#     0: {0: (104.279 + DX, 129.419 + DY, 49.995), 11: (203.130 + DX, 129.419 + DY, 49.995)},
#     1: {0: (253.139 + DX, 129.419 + DY, 49.995), 11: (353.159 + DX, 129.419 + DY, 44.996)},
# }
# CHANGED 2026-11-05 13:12 (user re-jogged the tip racks, same jog session, 13:06:56 / 13:07:52 / 13:10:19 /
# 13:11:36): tips0 Y is +1.05 mm from the 10-30 jog, which is why the pushes of 13:01 / 13:05 stalled on the rims.
# TIP_WAYPOINTS = {0: {0: (106.649, 10.529, 96.728), 11: (204.719, 10.529, 93.727)},     # ORIGINAL (2026-10-30)
#                  1: {0: (256.469, 10.529, 94.235), 11: (355.859, 9.840, 95.140)}}
# TIP_WAYPOINTS = {0: {0: (106.589, 11.579, 94.004), 11: (205.019, 11.579, 94.012)},   # 13:06-13:11 (pre-re-home)
#                  1: {0: (256.559, 10.710, 93.815), 11: (355.350, 10.709, 94.816)}}
# CHANGED 2026-11-05 (user re-jogged after the re-home, 15:27:35 / 15:29:40 / 15:37:42 / 15:36:45): these are the
# reference for deck_offset.py
# TIP_WAYPOINTS = {          # ORIGINAL: nozzles pushed into the tips by hand: X, Y, ZP
#     0: {0: (13.319, 9.840, 94.104), 11: (111.719, 10.830, 92.860)},
#     1: {0: (163.289, 10.080, 93.724), 11: (261.749, 10.080, 92.716)},
# }
# COVER_XY = {0: (33.270 + DX, 131.429 + DY), 1: (183.179 + DX, 131.430 + DY)}     # ORIGINAL
# COVER_XY.update({2: (33.269 + DX, 251.730 + DY), 3: (183.179 + DX, 251.730 + DY)})   # ORIGINAL (ADDED 2026-11-05)
# for _p, _src in ((2, 0), (3, 1)):   # ORIGINAL: deep2 / deep3 columns derived from deep0 / deep1 by the cover offset
#     _dx, _dy = COVER_XY[_p][0] - COVER_XY[_src][0], COVER_XY[_p][1] - COVER_XY[_src][1]
#     PIPETTE_WAYPOINTS[_p] = {c: (x + _dx, y + _dy, z) for c, (x, y, z) in PIPETTE_WAYPOINTS[_src].items()}
# ZG_GRIP0, ZG_GRIP1S, ZG_GRIP1 = 33.0, 25.0, 24.0               # ORIGINAL: single pick, top-of-stack pick, every release
# SHAKER_XY = (177.779 + DX, 370.710 + DY)   # ORIGINAL (+ offset 2026-11-05; test_byonoy_lid_remove.SHAKER_PICK_XY)
# CHANGED 2026-11-10 (user: "gets all relevant waypoints from the waypoints table in log.db, not hardcoded points"):
# every position comes from log.db (protocols/deck_db.py, layout DECK_LAYOUT, default TB), read once at start:
#   deep<P>.col0.pipette / deep<P>.col11.pipette   X / Y / ZP of row A, tips on (other columns interpolated)
#   tips<R>.col0.seat / tips<R>.col11.seat          X / Y / ZP tip seats (other columns interpolated)
#   deep<P>.cover.grip                              cover X / Y, ZG single pick (grip0)
#   deep<P>.cover.grip_stacked / .release           ZG top-of-stack pick (grip1S) / every release (grip1)
#   shaker1.plate.grip                              X / Y over the shaker plate (--from-shaker)
pass  # (oslhs) removed: sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "protocols"))
from oslhs.deck.deck_db import DeckLayout  # noqa: E402
DECK = DeckLayout(os.environ.get("DECK_LAYOUT", "TB"), fallback=False)


def _xyz(name):
    p = DECK[name]
    return (p["X"], p["Y"], p["ZP"])


PIPETTE_WAYPOINTS = {p: {0: _xyz(f"deep{p}.col0.pipette"), 11: _xyz(f"deep{p}.col11.pipette")}
                     for p in range(4) if f"deep{p}.col0.pipette" in DECK}
# ADDED 2026-11-10 (user: test the shaker plate columns): --plate shaker0 / shaker1 = the black 96-well plates on the
# shakers, from log.db shaker<S>.col0.pipette / col11.pipette. Their covers are NOT moved by this script (the shaker
# cover depths differ from the deep-well ones); take the cover off before the run.
PIPETTE_WAYPOINTS.update({f"shaker{s}": {0: _xyz(f"shaker{s}.col0.pipette"), 11: _xyz(f"shaker{s}.col11.pipette")}
                          for s in (0, 1) if f"shaker{s}.col0.pipette" in DECK})


def site(plate):
    """ADDED 2026-11-10: printable site name; deep-well plates are ints 0..3, shaker plates 'shaker0' / 'shaker1'."""
    return plate if isinstance(plate, str) else f"deep{plate}"
TIP_WAYPOINTS = {r: {0: _xyz(f"tips{r}.col0.seat"), 11: _xyz(f"tips{r}.col11.seat")} for r in (0, 1)}
COVER_XY = {p: (DECK[f"deep{p}.cover.grip"]["X"], DECK[f"deep{p}.cover.grip"]["Y"])
            for p in range(4) if f"deep{p}.cover.grip" in DECK}


def _one_zg(action):
    vals = {DECK[f"deep{p}.cover.{action}"]["ZG"] for p in COVER_XY}
    if len(vals) != 1:
        raise SystemExit(f"log.db {DECK.deck_layout}: deep*.cover.{action} ZG differs between plates: {sorted(vals)}")
    return vals.pop()


ZG_GRIP0, ZG_GRIP1S, ZG_GRIP1 = _one_zg("grip"), _one_zg("grip_stacked"), _one_zg("release")
ADJACENT = {0: 1, 1: 0, 2: 3, 3: 2}   # 2 / 3 ADDED 2026-11-05
SHAKER_XY = (DECK["shaker1.plate.grip"]["X"], DECK["shaker1.plate.grip"]["Y"])

TIP_APPROACH_ABOVE = 6.5   # approach ZP = jogged - this (old layout: hover ~6 mm above the seat)
# CHANGED 2026-11-05 (user: use the pickup that has been working, "fast short"): method_compare.py's "new" method,
# as pickup_campaign.py ran it: damped X/Y (acc/dec 50 %) + precise_xy, descent at 60 mm/s, correct_after_descent,
# server_pickup_test.short_push (2 s blind drive to ZP 98.5 at 4 mm/s), raise at 60 mm/s, seated = deepest >= 96.5.
# TIP_PUSH_BEYOND = 1.5   # ORIGINAL (first version): push to jogged + 1.5 for 3 s, approach at 30 mm/s, seated >=
#                         # jogged - 0.5, undamped X/Y
SHORT_PUSH_ZP = 98.5       # method_compare.SHORT_PUSH_ZP
SHORT_PUSH_S = 2           # server_pickup_test.SHORT_BLIND_S
# SEATED_ZP = sw.SEATED_ZP   # ORIGINAL 96.5: the old rack height; the re-jogged racks seat ~2.5 mm higher
SEATED_BELOW_JOG = 0.5     # CHANGED 2026-11-05: seated = deepest ZP >= the column's jogged ZP - this
DESCENT_SPEED = 60.0       # mm/s down to the approach height and back up (as the campaigns)
# DAMPED_PROFILE = {"acc_pct": 50, "dec_pct": 50}   # ORIGINAL: method_compare.DAMPED_PROFILE at 100 mm/s
# CHANGED 2026-11-05 13:20 (user: "use the optimized motion profile"): v150/a25/d25, the fastest of the 2026-11-02
# timed approaches (xy_approach_trials: 4.24 s vs 5.25 s at v100/a50/d50 and 11.94 s undamped)
DAMPED_PROFILE = {"acc_pct": 25, "dec_pct": 25}
FAST_XY_SPEED = 150.0      # mm/s, precise_xy's fast move (swap_tips_rack1.FAST_SPEED)
EJECT_ABOVE = 20.0         # eject ZP = jogged - this (what the user did on 2026-10-30)

TRAVEL = 0.0               # ZP and ZG for every X/Y move
# Z_SPEED = 20.0           # ORIGINAL
# ZP_DOWN_SPEED = 20.0     # ORIGINAL
Z_SPEED = 60.0             # mm/s ZP / ZG (CHANGED 2026-11-05 13:20, user: not slow; the campaigns' ZP speed)
ZP_DOWN_SPEED = 60.0       # mm/s into the wells
# COVER_XY_SPEED = 50.0    # ORIGINAL: mm/s holding a cover (cover_gripper_test.XY_SPEED)
COVER_XY_SPEED = 150.0     # CHANGED 2026-11-05 15:5x (user: "use the optimized motion profile for all movements in x y")
TIP_XY_SPEED = 150.0       # mm/s with tips on (rack <-> plate; CHANGED 2026-11-05 from 100)
GRIP_SETTLE_S, RELEASE_SETTLE_S = 0.5, 1.0
TOL_MM = 0.2               # Z / plain X/Y moves must end this close
TOL_ZG_MM = 1.0            # ADDED 2026-11-10: ZG reads back in whole mm (as cover_gripper_test.TOL_ZG_MM)
XY_ACCEPT = sw.XY_ACCEPT   # 0.10 mm: precise X/Y before any descent

gripper = GripperClient("localhost", "50051")
pipettor = PipettorClient("localhost", "50051")


class Stop(Exception):
    pass


def _interp(table, col):
    a, b = table[0], table[11]
    f = col / 11.0
    return tuple(round(a[i] + f * (b[i] - a[i]), 3) for i in range(3))


def pipette_target(plate, col):
    return _interp(PIPETTE_WAYPOINTS[plate], col)


# ADDED 2026-11-05 16:0x (user: "fast short with the proper seat depth (average seat depth)"): every tip column uses
# the average of the four jogged tip ZPs as its seat depth (approach = it - TIP_APPROACH_ABOVE, seated >= it -
# SEATED_BELOW_JOG), not its own interpolated jog depth (the hand jogs scatter 92.7-94.1)
SEAT_ZP_AVG = round(sum(z for r in TIP_WAYPOINTS.values() for (_, _, z) in r.values()) / 4, 3)


def tip_target(rack, col):
    x, y, _ = _interp(TIP_WAYPOINTS[rack], col)      # ORIGINAL returned the interpolated jog ZP
    return x, y, SEAT_ZP_AVG


def bb(text=""):
    print(text, flush=True)
    bbox.write(text)


# ---------------------------------------------------------------- one recorded step
class Run:
    def __init__(self, stamp, out):
        self.stamp, self.out = stamp, out
        self.idx = 0
        self.n_ok = 0
        self.last_ok = None
        self.holding = False
        self.tips_on = False
        self.covers = {}
        self.seat_zp = None
        self.tip = None          # (rack, col)

    def step(self, name, axis, target, fn, check=True):
        """Run fn, read back, check the target, record (transfer_steps + blackbox). Raises Stop on a miss."""
        self.idx += 1
        tag = f"{TAG}/{self.stamp}/{self.idx:03d}_{name}"
        set_tag(tag)
        t0 = time.time()
        err, res, detail = None, None, {}
        try:
            res = fn()
        except Stop:
            raise
        except Exception as e:
            err = f"{type(e).__name__}: {e.details() if hasattr(e, 'details') else e}"
        try:
            p = pos()
        except Exception as e:
            p, err = {}, err or f"position read failed: {type(e).__name__}: {e}"
        if isinstance(res, dict):
            detail.update(res)
        if axis == "gripper" or axis == "pipettor":
            code = int(getattr(res, "code", -1)) if res is not None else None
            detail.update(code=code, message=getattr(res, "message", ""))
            if err is None and code not in (0, None):
                err = f"{name} returned code {code} {getattr(res, 'message', '')}"
        if err is None and check and p:
            # if axis in ("ZP", "ZG") and abs(p[axis] - target) > TOL_MM:   # ORIGINAL
            # CHANGED 2026-11-10: ZG reads back in whole mm (a pick at 33 read 32.0 and stopped the run), so ZG is
            # checked to its read-back resolution (TOL_ZG_MM); ZP and X/Y keep TOL_MM
            if axis in ("ZP", "ZG") and abs(p[axis] - target) > (TOL_ZG_MM if axis == "ZG" else TOL_MM):
                err = f"{axis} ended at {p[axis]} (target {target})"
            elif axis == "XY" and (abs(p["X"] - target[0]) > TOL_MM or abs(p["Y"] - target[1]) > TOL_MM):
                err = f"X/Y ended at {p['X']}, {p['Y']} (target {target[0]}, {target[1]})"
        if err is None and "error" in detail:
            err = detail["error"]
        ok = err is None
        t1 = time.time()
        tx, ty, tz = (target[0], target[1], None) if isinstance(target, tuple) else (None, None, target)
        cdb.transfer_step(dict(idx=self.idx, step=name, axis=axis, target_x=tx, target_y=ty, target_z=tz,
                               x=p.get("X"), y=p.get("Y"), zp=p.get("ZP"), zg=p.get("ZG"), t_start=t0, t_end=t1,
                               dur_s=round(t1 - t0, 3), ok=int(ok), skipped=0, error=err,
                               detail=json.dumps(detail, default=str), tag=tag))
        tgt = f"({target[0]}, {target[1]})" if isinstance(target, tuple) else target
        bb(f"  - `{time.strftime('%H:%M:%S', time.localtime(t0))}` {self.idx} {name} {axis} -> {tgt}: "
           f"{'ok' if ok else 'FAILED'} in {t1 - t0:.2f} s; X {p.get('X')} Y {p.get('Y')} ZP {p.get('ZP')} "
           f"ZG {p.get('ZG')}" + (f"; {json.dumps(detail, default=str)}" if detail else "") + (f"; {err}" if err else ""))
        set_tag(None)
        if not ok:
            raise Stop(f"step {self.idx} {name}: {err}")
        self.n_ok += 1
        self.last_ok = name
        return p


def _axis(axis, target, speed=Z_SPEED):
    g.move_to(deque([{axis: {"position": round(target, 3), "velocity": speed, "position_type": "absolute"}}]))
    for _ in range(10):
        if abs(pos()[axis] - target) <= 0.1:
            return
        time.sleep(0.1)


def _xy(x, y, speed):
    g.move_to(deque([{"X": {"position": round(x, 3), "velocity": speed, "position_type": "absolute"}},
                     {"Y": {"position": round(y, 3), "velocity": speed, "position_type": "absolute"}}]),
                profile=sw.XY_FAST_PROFILE)          # ADDED 2026-11-05: the optimized acc/dec on every X/Y move
    for _ in range(10):
        p = pos()
        if abs(p["X"] - x) <= 0.1 and abs(p["Y"] - y) <= 0.1:
            return
        time.sleep(0.1)


def _precise(x, y, label):
    """swap_tips_rack1.precise_xy; a landing outside XY_ACCEPT is a failed step (nothing is lowered)."""
    ok, dx, dy, tries = sw.precise_xy(x, y, label)
    d = {"dx": round(dx, 4), "dy": round(dy, 4), "tries": tries}
    if not ok:
        d["error"] = f"X/Y {dx:+.3f}/{dy:+.3f} mm off after {tries} tries (> {XY_ACCEPT})"
    return d


def raise_all(run):
    p = pos()
    if abs(p["ZP"] - TRAVEL) > 0.1:
        run.step("raise_zp", "ZP", TRAVEL, lambda: _axis("ZP", TRAVEL))
    if abs(p["ZG"] - TRAVEL) > 0.1:
        run.step("raise_zg", "ZG", TRAVEL, lambda: _axis("ZG", TRAVEL))


def pause(a, what):
    if not a.pause:
        return
    ans = input(f"\n>>> next: {what}. Enter = go, q = stop: ").strip().lower()
    cdb.transfer_event("pause", f"{what}: {ans or 'go'}")
    if ans == "q":
        raise Stop(f"operator stopped before {what}")


# ---------------------------------------------------------------- the parts
def move_cover(run, src, dst):
    n_src, n_dst = run.covers[src], run.covers[dst]
    if n_src < 1:
        raise Stop(f"no cover on deep{src} to move (tracked {run.covers})")
    if n_dst >= 2:
        raise Stop(f"deep{dst} already has {n_dst} covers (tracked {run.covers})")
    depth = ZG_GRIP0 if n_src == 1 else ZG_GRIP1S
    bb(f"\n### Cover deep{src} -> deep{dst} (pick ZG {depth}, release ZG {ZG_GRIP1}; covers {run.covers})\n")
    raise_all(run)
    run.step(f"cover{src}_open_gripper", "gripper", None, gripper.release)
    run.step(f"cover{src}_to_xy", "XY", COVER_XY[src], lambda: _xy(*COVER_XY[src], COVER_XY_SPEED))
    run.step(f"cover{src}_lower", "ZG", depth, lambda: _axis("ZG", depth))
    run.step(f"cover{src}_grip", "gripper", None, gripper.grip)
    time.sleep(GRIP_SETTLE_S)
    run.holding = True
    run.covers[src] -= 1
    run.step(f"cover{src}_lift", "ZG", TRAVEL, lambda: _axis("ZG", TRAVEL))
    run.step(f"cover_to_deep{dst}_xy", "XY", COVER_XY[dst], lambda: _xy(*COVER_XY[dst], COVER_XY_SPEED))
    run.step(f"cover_on_deep{dst}_lower", "ZG", ZG_GRIP1, lambda: _axis("ZG", ZG_GRIP1))
    run.step(f"cover_on_deep{dst}_release", "gripper", None, gripper.release)
    time.sleep(RELEASE_SETTLE_S)
    run.holding = False
    run.covers[dst] += 1
    run.step(f"cover_on_deep{dst}_raise", "ZG", TRAVEL, lambda: _axis("ZG", TRAVEL))
    cdb.transfer_event("covers", json.dumps(run.covers))


def pick_tips(run, a, rack, col):
    x, y, zj = tip_target(rack, col)
    # approach, push_to, seated_min = round(zj - TIP_APPROACH_ABOVE, 3), SHORT_PUSH_ZP, round(zj - SEATED_BELOW_JOG, 3)  # ORIGINAL
    # CHANGED 2026-11-10: the approach is the one server_pickup_test / swap_tips_rack1.RACKS use, min(seat ZP,
    # APPROACH_MAX_ZP 91.5). With seat 94.145 the old jogged - 6.5 gave 87.645, and the 2 s short push at 4 mm/s only
    # covers 8 mm, so both pickups of 2026-11-10 14:08 / 14:10 ran out of time at ZP 95.76 / 95.57 (tips half on).
    from oslhs.deck.tip_rack1_waypoints import APPROACH_MAX_ZP
    approach, push_to, seated_min = round(min(zj, APPROACH_MAX_ZP), 3), SHORT_PUSH_ZP, round(zj - SEATED_BELOW_JOG, 3)
    # CHANGED 2026-11-05 16:1x (user: "use the seat depth that was used for the random pickup unit test"): seated =
    # deepest ZP >= swap_tips_rack1.SEATED_ZP (96.5), as server_pickup_test.py; the approach stays jogged-avg - 6.5
    seated_min = sw.SEATED_ZP
    bb(f"\n### Tips: rack {rack} col {col} (X {x} Y {y}; jogged ZP {zj}: approach {approach} at {DESCENT_SPEED} "
       f"mm/s, short push to {push_to} for {SHORT_PUSH_S} s, seated >= {seated_min})\n")
    raise_all(run)
    run.step(f"tips_r{rack}c{col}_xy", "XY", (x, y), lambda: _precise(x, y, f"tips{rack} col {col}"), check=False)
    run.step(f"tips_r{rack}c{col}_approach", "ZP", approach, lambda: _axis("ZP", approach, DESCENT_SPEED))
    # CHANGED 2026-11-05 13:25 (user: "do not waggle at the lower zp before pickup, only when zp is high up"): X/Y is
    # only corrected at ZP 0 (precise_xy above); after the descent it is read back, never moved
    # run.step(f"tips_r{rack}c{col}_recheck_xy", "XY", (x, y),                                    # ORIGINAL
    #          lambda: dict(zip(("ok", "dx", "dy", "corrected"), sw.correct_after_descent(x, y, ...))), check=False)
    def readback():
        time.sleep(sw.POST_DESCENT_SETTLE_S)
        p = pos()
        d = {"dx": round(p["X"] - x, 4), "dy": round(p["Y"] - y, 4), "corrected": False}
        if abs(d["dx"]) > XY_ACCEPT or abs(d["dy"]) > XY_ACCEPT:
            d["error"] = f"X/Y {d['dx']:+.3f}/{d['dy']:+.3f} mm off after the descent (> {XY_ACCEPT}), not pushing"
        return d
    # run.step(f"tips_r{rack}c{col}_descent_xy_readback", "XY", (x, y), readback, check=False)   # 13:25 version
    # CHANGED 2026-11-05 16:0x (user: "run waggle at both zps"): precise_xy (the waggle) again at the approach ZP,
    # always, not only when off by more than POST_DESCENT_TOL
    run.step(f"tips_r{rack}c{col}_descent_xy", "XY", (x, y),
             lambda: _precise(x, y, f"tips{rack} col {col} at ZP {approach}"), check=False)
    pause(a, f"tip push at tips{rack} col {col}")

    def push():
        if a.push == "server":                # ADDED 2026-11-05 16:2x (user: "use the blind drive pickup instead of fast
            # short but keep waggle"): the server's blind drive (PipettorClient.pickup_tips: ZP +12 mm at 4 mm/s for
            # 5 s, back-off + ZP re-reference), as server_pickup_test.py --push server; deepest ZP from the recorder
            import sqlite3
            from oslhs.motion.pickup_force import DB_DIR, push_stats
            t0 = time.time()
            r = PipettorClient("localhost", "50051").pickup_tips(1)
            time.sleep(1.0)
            db = sqlite3.connect(f"file:{os.path.join(DB_DIR, time.strftime('%Y-%m-%d') + '.sqlite')}?mode=ro", uri=True)
            ps = push_stats(db, t0) or {}
            db.close()
            deepest = ps.get("deepest_zp", pos()["ZP"])
            d = {"deepest_zp": deepest, "push": f"server blind drive: {getattr(r, 'message', r)}",
                 "push_s": ps.get("push_s"), "end_zp": ps.get("end_zp"), "fault": ps.get("fault"),
                 "seated_min": seated_min}
            if deepest < seated_min:
                d["error"] = f"not seated: deepest ZP {deepest} < {seated_min}"
            return d
        from oslhs.motion import push as spt  # (oslhs) was: import server_pickup_test
        t0, t1, log = spt.short_push(pos()["ZP"], SHORT_PUSH_S, SHORT_PUSH_ZP)
        deepest = pos()["ZP"]
        d = {"deepest_zp": deepest, "push": log[0], "push_s": round(t1 - t0, 2), "seated_min": seated_min}
        if deepest < seated_min:
            if a.no_seat_check:               # ADDED 2026-11-05 16:1x (user: "ignore the safety check and just drive")
                d["warning"] = f"not seated by the check (deepest ZP {deepest} < {seated_min}); --no-seat-check: going on"
            else:
                d["error"] = f"not seated: deepest ZP {deepest} < {seated_min}"
        return d

    run.tips_on = True                    # from here on, assume something may be on the nozzles
    p = run.step(f"tips_r{rack}c{col}_push", "ZP", push_to, push, check=False)
    run.seat_zp = p["ZP"]
    run.tip = (rack, col)
    ensure_drives()                       # the push can leave ZP unpowered
    run.step(f"tips_r{rack}c{col}_raise", "ZP", TRAVEL, lambda: _axis("ZP", TRAVEL, DESCENT_SPEED))
    act("PICKUP", f"pipette locations: tips{rack} col {col} seated at ZP {run.seat_zp}")
    camera_check(run, f"tips_r{rack}c{col}_pickup", "tips")     # ADDED 2026-11-10 (user: camera validation)


# ADDED 2026-11-10 (user: "make sure youre using the camera for validation"): after the pickup and after the eject the
# head goes to the reference spot (tips0 col0 eject X = col0 X + swap_tips_rack1.EJECT_X_OFFSET, col0 Y, ZP 0; both
# from log.db), where the detector's references were recorded, and runs the detector on the whole user-drawn region.
# One retry on "unsure"; any verdict other than the expected one stops the run (the detector is ground truth).
def camera_check(run, label, expected):
    from oslhs.motion import camera_tipcheck as ctc
    x, y = round(TIP_WAYPOINTS[0][0][0] + sw.EJECT_X_OFFSET, 3), TIP_WAYPOINTS[0][0][1]
    raise_all(run)
    run.step(f"{label}_camspot_xy", "XY", (x, y), lambda: _xy(x, y, TIP_XY_SPEED))

    def chk():
        res = {}
        for i in range(2):
            res = ctc.check(save_dir=os.path.join(run.out, "tipcheck"), label=label + ("_retry" if i else ""))
            if res.get("verdict") in ("tips", "empty"):
                break
        d = {"verdict": res.get("verdict"), "expected": expected, "result": ctc.describe(res),
             "frame": res.get("saved")}
        if res.get("verdict") != expected:
            d["error"] = f"camera at tips0 col0: {ctc.describe(res)}; expected {expected}"
        return d
    run.step(f"{label}_camera", "camera", None, chk, check=False)


def eject_tips(run):
    rack, col = run.tip
    x, y, zj = tip_target(rack, col)
    ez = round(zj - EJECT_ABOVE, 3)
    bb(f"\n### Eject into tips{rack} col {col} (X {x} Y {y} ZP {ez})\n")
    raise_all(run)
    run.step(f"eject_r{rack}c{col}_xy", "XY", (x, y), lambda: _xy(x, y, TIP_XY_SPEED))
    run.step(f"eject_r{rack}c{col}_lower", "ZP", ez, lambda: _axis("ZP", ez, 30.0))
    run.step(f"eject_r{rack}c{col}", "pipettor", None, pipettor.eject_tips)
    time.sleep(0.5)
    # run.tips_on = False   # ORIGINAL here; CHANGED 2026-11-10: only once the camera has seen the nozzles empty
    run.step(f"eject_r{rack}c{col}_raise", "ZP", TRAVEL, lambda: _axis("ZP", TRAVEL, 30.0))
    camera_check(run, f"eject_r{rack}c{col}", "empty")          # ADDED 2026-11-10 (user: camera validation)
    run.tips_on = False


def visit_columns(run, a, plate, cols, man):
    bb(f"\n### Columns of {site(plate)}: {cols} (ZP offset {a.zp_offset:+} mm, hold {a.hold} s)\n")   # CHANGED 2026-11-10: site()
    first = True
    for col in cols:
        x, y, zw = pipette_target(plate, col)
        zt = round(zw + a.zp_offset, 3)
        t0 = time.time()
        row = dict(plate=plate, col=col, target_x=x, target_y=y, target_zp=zt, hold_s=a.hold, t_start=t0,
                   seat_zp=run.seat_zp, tip_rack=run.tip[0] if run.tip else None,
                   tip_col=run.tip[1] if run.tip else None, tag=f"{TAG}/{run.stamp}")
        try:
            raise_all(run)
            run.step(f"col{col}_xy", "XY", (x, y), lambda: _precise(x, y, f"{site(plate)} col {col}"), check=False)
            row["xy_tries"] = sw.XY_LOG[-1]["try"] if sw.XY_LOG else None
            if first:
                pause(a, f"first descent: {site(plate)} col {col} to ZP {zt}")
                first = False
            run.step(f"col{col}_down", "ZP", zt, lambda: _axis("ZP", zt, ZP_DOWN_SPEED))
            time.sleep(a.hold)
            p = pos()
            row.update(x=p["X"], y=p["Y"], zp=p["ZP"], dx=round(p["X"] - x, 4), dy=round(p["Y"] - y, 4),
                       dzp=round(p["ZP"] - zt, 4))
            bad = [f"{k} {row[k]:+.3f}" for k, lim in (("dx", XY_ACCEPT), ("dy", XY_ACCEPT), ("dzp", TOL_MM))
                   if abs(row[k]) > lim]
            row["ok"] = int(not bad)
            row["error"] = ("off at depth: " + ", ".join(bad)) if bad else None
            bb(f"- {site(plate)} col {col}: target X {x} Y {y} ZP {zt} -> X {p['X']} ({row['dx']:+.3f}) Y {p['Y']} "
               f"({row['dy']:+.3f}) ZP {p['ZP']} ({row['dzp']:+.3f}) -> {'ok' if not bad else row['error']}")
            run.step(f"col{col}_up", "ZP", TRAVEL, lambda: _axis("ZP", TRAVEL))
        except Stop as e:
            row.update(ok=0, error=str(e))
            raise
        finally:
            row["dur_s"] = round(time.time() - t0, 2)
            cdb.piploc_column(row)
            with open(man, "a", encoding="utf-8") as f:
                f.write(f"| {col} | {time.strftime('%H:%M:%S', time.localtime(t0))} | {x} | {y} | {zt} | "
                        f"{row.get('dx', '')} | {row.get('dy', '')} | {row.get('dzp', '')} | "
                        f"{'ok' if row.get('ok') else row.get('error')} |\n")
        if bad:
            cdb.transfer_event("column_off", row["error"] + f" (col {col})")


def health(run):
    rows, lines = [], []
    try:
        diag = {d.axis: d for d in g.get_status().axes}
        p = pos()
    except Exception as e:
        raise Stop(f"flat server not answering: {e.details() if hasattr(e, 'details') else e}")
    for ax, d in diag.items():
        ok = d.referenced and d.operation_enabled and not d.fault_present
        detail = {k: getattr(d, k) for k in ("referenced", "operation_enabled", "fault_present", "current_fault_code",
                                             "current_fault_name", "last_fault_buffer_code", "last_fault_buffer_name")}
        rows.append(("drive", ax, ok, p.get(ax), detail))
        lines.append(f"{ax} {'ok' if ok else 'NOT OK'} at {p.get(ax)} (fault {d.current_fault_code})")
    cdb.transfer_health(rows)
    bb("- health: " + "; ".join(lines))
    if not all(r[2] for r in rows):
        try:
            ensure_drives()
        except SystemExit as e:
            raise Stop(f"drives could not be re-enabled: {e}")


# ---------------------------------------------------------------- report
def write_report(out, run_id):
    import sqlite3
    try:
        db = sqlite3.connect(f"file:{cdb.DB}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        run = db.execute("SELECT * FROM transfer_runs WHERE run_id = ?", (run_id,)).fetchone()
        cols = db.execute("SELECT * FROM piploc_columns WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        fails = db.execute("SELECT * FROM transfer_steps WHERE run_id = ? AND ok = 0", (run_id,)).fetchall()
        f3 = lambda v: "" if v is None else f"{v:+.3f}"  # noqa: E731
        L = [f"# Pipetting locations — {run['stamp']}", "", f"run_id {run_id} (`transfer_runs`, part {PART}) in "
             f"`{cdb.DB}`; {run['ts_start']} to {run['ts_end']}", f"- settings: {run['settings']}",
             f"- plan: {run['plan']}", f"- stop reason: **{run['stop_reason']}**; steps ok {run['n_ok']}/{run['n_steps']}",
             "", "No liquid moved: X/Y and ZP read back with the tips at each column's pipetting depth.", "",
             "## Columns", "", "| col | target X | Y | ZP | dX | dY | dZP | X/Y tries | result |",
             "|---|---|---|---|---|---|---|---|---|"]
        for c in cols:
            L.append(f"| {c['col']} | {c['target_x']} | {c['target_y']} | {c['target_zp']} | {f3(c['dx'])} | "
                     f"{f3(c['dy'])} | {f3(c['dzp'])} | {c['xy_tries'] or ''} | {'ok' if c['ok'] else c['error']} |")
        if fails:
            L += ["", "## Failed steps", ""] + [f"- {s['idx']} {s['step']}: {s['error']}" for s in fails]
        L += ["", "## How the script drives the robot", "", "Flat server gRPC (localhost:50051): "
              "`GantryClient.move_to` (absolute ZP / ZG / X+Y moves; the tip push is a 4 mm/s ZP move ended by its "
              "time limit), `swap_tips_rack1.precise_xy` / `correct_after_descent` for every X/Y the tips go down at, "
              "`GripperClient.grip` / `release` for the cover, `PipettorClient.eject_tips`. Motion-recorder tags "
              f"`{TAG}/<stamp>/<idx>_<step>`.", "", "## Data", "", "```sql",
              f"SELECT * FROM piploc_columns WHERE run_id = {run_id} ORDER BY id;",
              f"SELECT * FROM transfer_steps WHERE run_id = {run_id} ORDER BY id;",
              f"SELECT * FROM transfer_events WHERE run_id = {run_id};", "```"]
        path = os.path.join(out, "REPORT.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(L) + "\n")
        return path
    except Exception as e:
        print(f"report failed: {type(e).__name__}: {e}", flush=True)
        return None


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # ap.add_argument("--plate", type=int, required=True, help="deep-well plate 0..3 (2 / 3: derived, not jogged)")  # ORIGINAL
    ap.add_argument("--plate", required=True, help="deep-well plate 0..3, or shaker0 / shaker1 (CHANGED 2026-11-10)")
    ap.add_argument("--order", choices=("plate-first", "tips-first"), default="plate-first")
    ap.add_argument("--tip-rack", type=int, choices=(0, 1), default=None, help="default: the plate's own (0 / 1)")
    ap.add_argument("--tip-col", type=int, default=0)
    ap.add_argument("--cols", type=int, nargs="+", default=list(range(12)))
    ap.add_argument("--zp-offset", type=float, default=0.0, help="mm added to every pipetting ZP (negative = higher)")
    ap.add_argument("--hold", type=float, default=1.0)
    ap.add_argument("--covers", default="1,1", help="covers on the plate, adjacent plate now (default 1,1)")
    ap.add_argument("--leave-cover-off", action="store_true")
    ap.add_argument("--keep-tips", action="store_true")
    ap.add_argument("--pause", action="store_true", help="ask before the tip push and the first column descent")
    ap.add_argument("--from-shaker", action="store_true", help="move to the shaker X/Y (at travel height) first, "
                    "so the tip approach starts from there")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-seat-check", action="store_true", help="ADDED 2026-11-05: log a short push, never stop on it")
    ap.add_argument("--push", choices=("short", "server"), default="short", help="ADDED 2026-11-05: short = fast short (client 2 s push to 98.5); server = the server blind drive (pickup_tips)")
    ap.add_argument("--eject-only", action="store_true", help="ADDED 2026-11-06: tips already on the head (from "
                    "--tip-rack / --tip-col): eject them back there and stop; no cover moves")
    ap.add_argument("--pickup-only", action="store_true", help="ADDED 2026-11-05: cover (if needed) + tip pickup only")
    a = ap.parse_args()
    a.plate = int(a.plate) if a.plate.isdigit() else a.plate      # ADDED 2026-11-10: 0..3 or shaker0 / shaker1
    shaker = isinstance(a.plate, str)

    if a.plate not in PIPETTE_WAYPOINTS:
        raise SystemExit(f"--plate {a.plate}: no pipetting waypoints in log.db (have {sorted(map(str, PIPETTE_WAYPOINTS))}); "
                         f"jog {site(a.plate)} col 0 and col 11 first")
    if any(not 0 <= c <= 11 for c in a.cols) or not 0 <= a.tip_col <= 11:
        raise SystemExit("columns are 0..11")
    # plate, adj = a.plate, ADJACENT[a.plate]   # ORIGINAL
    plate, adj = a.plate, (None if shaker else ADJACENT[a.plate])   # CHANGED 2026-11-10: shaker plates have no cover move
    # rack = plate if a.tip_rack is None else a.tip_rack   # ORIGINAL
    rack = (0 if shaker else plate) if a.tip_rack is None else a.tip_rack
    try:
        cp, ca = (int(v) for v in a.covers.split(","))
    except ValueError:
        raise SystemExit("--covers: two numbers, e.g. 1,1")
    # ADDED 2026-11-05: --covers 0,2 = the cover is already off (stacked on the adjacent plate): skip that move
    cover_already_off = cp == 0 and ca == 2
    if shaker:                                   # ADDED 2026-11-10: the shaker cover is handled outside this script
        cover_already_off, a.leave_cover_off = True, True
    if not cover_already_off and (cp < 1 or not 0 <= ca <= 1):
        raise SystemExit(f"--covers {a.covers}: the plate needs a cover to take off and the adjacent plate at most one "
                         "(a stack of two is the most it can hold); 0,2 = already moved")

    tx, ty, tz = tip_target(rack, a.tip_col)
    cover_off = [] if cover_already_off else [f"cover deep{plate} -> deep{adj}"]
    plan = (cover_off + [f"tips{rack} col {a.tip_col}"] if a.order == "plate-first" else
            [f"tips{rack} col {a.tip_col}"] + cover_off)
    plan += [f"{site(plate)} cols {a.cols}"] + ([] if a.keep_tips else [f"eject tips{rack} col {a.tip_col}"]) + \
            ([] if a.leave_cover_off else [f"cover deep{adj} -> deep{plate}"])
    print("plan: " + " | ".join(plan))
    print(f"tips{rack} col {a.tip_col}: X {tx} Y {ty}; approach ZP {min(tz, 91.5):.3f} at {DESCENT_SPEED} "   # CHANGED 2026-11-10 (was tz - TIP_APPROACH_ABOVE)
          f"mm/s, short push to {SHORT_PUSH_ZP} ({SHORT_PUSH_S} s), seated >= {tz - SEATED_BELOW_JOG:.3f}, eject at "
          f"{tz - EJECT_ABOVE:.3f}")
    if not shaker:                               # CHANGED 2026-11-10: no cover line for the shaker plates
        print(f"cover: deep{plate} X/Y {COVER_XY[plate]} pick ZG {ZG_GRIP0 if cp == 1 else ZG_GRIP1S} -> deep{adj} "
              f"X/Y {COVER_XY[adj]} release ZG {ZG_GRIP1} ({'stack on its cover' if ca else 'bare'})")
    print(f"{site(plate)} columns (ZP offset {a.zp_offset:+}):")
    for c in a.cols:
        x, y, z = pipette_target(plate, c)
        print(f"  col {c:2d}: X {x:8.3f} Y {y:8.3f} ZP {z + a.zp_offset:7.3f}")
    if a.dry_run:
        return

    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    from oslhs.config import RUNS_DIR; out = os.path.join(RUNS_DIR, f"{stamp}_{PART}")  # (oslhs)
    os.makedirs(out, exist_ok=True)
    bbox.RUN_BB = os.path.join(out, "blackbox.md")
    man = os.path.join(out, "manifest.md")
    settings = (f"plate {site(plate)}, " + ("cover handled outside the script; " if shaker else
                                           f"cover -> deep{adj} (covers {cp},{ca}); ") + "order"   # CHANGED 2026-11-10
                + f" {a.order}; tips{rack} col "
                f"{a.tip_col}; cols {a.cols}; ZP offset {a.zp_offset}; hold {a.hold} s; pipetting waypoints "
                f"{PIPETTE_WAYPOINTS[plate]}; tip waypoints {TIP_WAYPOINTS[rack]} (pickup = method_compare 'new': X/Y "
                f"damped {DAMPED_PROFILE}, approach jogged -{TIP_APPROACH_ABOVE} at {DESCENT_SPEED} mm/s, short push "
                f"to {SHORT_PUSH_ZP} for {SHORT_PUSH_S} s, seated >= jogged - {SEATED_BELOW_JOG}; eject jogged -{EJECT_ABOVE}); "
                f"cover ZG pick {ZG_GRIP0}/{ZG_GRIP1S} release {ZG_GRIP1}; speeds Z {Z_SPEED}, into wells "
                f"{ZP_DOWN_SPEED}, X/Y cover {COVER_XY_SPEED} tips {TIP_XY_SPEED} (precise_xy final {sw.FINAL_SPEED}) "
                f"mm/s; tolerance Z {TOL_MM}, X/Y at depth {XY_ACCEPT} mm")
    cdb.transfer_start_run(stamp, "pipette_locations_test.py", PART, " ".join(sys.argv[1:]), settings,
                           " | ".join(plan), out)
    run_id = cdb.TRANSFER_RUN_ID
    with open(bbox.RUN_BB, "w", encoding="utf-8") as f:
        f.write(f"# Black box — pipetting locations {stamp}\n\n- run_id {run_id} (transfer_runs, part {PART})\n"
                f"- {settings}\n- plan: {' | '.join(plan)}\n\n## Run\n\n")
    with open(man, "w", encoding="utf-8") as f:
        f.write(f"# Manifest — pipetting locations {stamp}\n\n- run_id {run_id}\n- plan: {' | '.join(plan)}\n\n"
                "| col | time | target X | Y | ZP | dX | dY | dZP | result |\n|---|---|---|---|---|---|---|---|---|\n")
    act("STAGE", f"pipetting locations {stamp} started: {' | '.join(plan)}, run_id {run_id}",
        title="Pipetting locations started")
    sw.RUN_TAG = f"{TAG}/{stamp}"
    sw.XY_FAST_PROFILE = DAMPED_PROFILE
    sw.FAST_SPEED = FAST_XY_SPEED

    run = Run(stamp, out)
    run.covers = {} if shaker else {plate: cp, adj: ca}   # CHANGED 2026-11-10 (was {plate: cp, adj: ca})
    stop = "all steps done"
    try:
        ensure_drives()
        health(run)
        if a.eject_only:                      # ADDED 2026-11-06 (user): "eject the tips on the head"
            run.tip, run.tips_on = (rack, a.tip_col), True
            eject_tips(run)
            raise_all(run)
            raise Stop("eject only (--eject-only): tips ejected, stopped")
        if a.from_shaker:                     # ADDED 2026-11-05 (user): start the tip approach from the shaker X/Y
            raise_all(run)
            run.step("to_shaker_xy", "XY", SHAKER_XY, lambda: _xy(*SHAKER_XY, TIP_XY_SPEED))
        if a.order == "plate-first":
            if not cover_already_off:
                move_cover(run, plate, adj)
            pick_tips(run, a, rack, a.tip_col)
        else:
            pick_tips(run, a, rack, a.tip_col)
            if not cover_already_off:
                move_cover(run, plate, adj)
        if a.pickup_only:                     # ADDED 2026-11-05: stop after the pickup, tips kept, cover left off
            raise_all(run)
            raise Stop("pickup only (--pickup-only): stopped after the pickup")
        ensure_drives()                       # ADDED 2026-11-05: the server pickup powers X/Y off/on; Y was "drive
                                              # not ready" on the first column move after it (16:13 run)
        time.sleep(0.5)
        visit_columns(run, a, plate, a.cols, man)
        if not a.keep_tips:
            eject_tips(run)
        if not a.leave_cover_off:
            move_cover(run, adj, plate)
        raise_all(run)
    except Stop as e:
        stop = str(e)
        cdb.transfer_event("stop", stop)
        act("INCIDENT", f"pipetting locations {stamp} stopped: {e}" + (" -- GRIPPER HOLDING A COVER" if run.holding
                                                                       else "") + (" -- tips may be on the head"
                                                                                   if run.tips_on else ""),
            title="Pipetting locations stopped", priority=5, tags="rotating_light")
    except BaseException as e:
        stop = f"aborted: {type(e).__name__}: {e}"
        bb("\n```\n" + traceback.format_exc() + "```")
        cdb.transfer_event("abort", traceback.format_exc())
    finally:
        set_tag(None)
        try:                                     # straight up: ZP first (tips may be in a well), then ZG; no release
            p = pos()
            if p["ZP"] > 0.1:
                ensure_drives()
                _axis("ZP", TRAVEL)
            if p["ZG"] > 0.1:
                _axis("ZG", TRAVEL)
            p = pos()
            bb(f"\n- end position X {p['X']} Y {p['Y']} ZP {p['ZP']} ZG {p['ZG']}")
        except BaseException as e:
            bb(f"- end: could not raise ZP / ZG: {type(e).__name__}: {e}")
        state = (f"covers {run.covers}; tips {'ON the head (' + str(run.tip) + ')' if run.tips_on else 'off'}"
                 + ("; GRIPPER HOLDING A COVER" if run.holding else ""))
        cdb.transfer_event("end_state", state)
        cdb.transfer_end_run(stop, run.idx, run.n_ok, run.last_ok)
        with open(man, "a", encoding="utf-8") as f:
            f.write(f"\n**{time.strftime('%Y-%m-%d %H:%M:%S')}** {stop}; steps ok {run.n_ok}/{run.idx}; {state}\n")
        act("STAGE", f"pipetting locations {stamp} ended ({stop}): {state}", title="Pipetting locations ended",
            tags="white_check_mark" if stop == "all steps done" else "warning")
        rep = write_report(out, run_id)
        print(f"\ndone: {stop}; steps ok {run.n_ok}/{run.idx}; {state}\nrun folder: {out}"
              + (f"\nreport: {rep}" if rep else ""), flush=True)


if __name__ == "__main__":
    main()
