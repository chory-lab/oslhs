"""Client-side tip-seating push and the optimized motion constants (extracted 2026-11-19 from server_pickup_test.py,
the pickup campaign script, so the production pickup path does not import the campaign code)."""
import time
from collections import deque

from oslhs.motion import swap_tips_rack1 as sw

OPT_SPEED, OPT_PROFILE = 150.0, {"acc_pct": 25, "dec_pct": 25}   # optimized X/Y motion profile (2026-11-06)
RAMP_TRAVEL_MM = 12.0         # default push target = start ZP + this (as the server's blind drive)
RAMP_SPEED = 4.0              # mm/s
SHORT_BLIND_S = 2             # default push duration (whole seconds: MoveTo timeout)


def short_push(start_zp, seconds=SHORT_BLIND_S, target_zp=None):
    """Blind ZP drive at 4 mm/s to start + 12 mm (or the absolute target_zp), ended by the MoveTo timeout after
    `seconds` (the ZP torque limit holds the nozzles in the tips meanwhile). Returns (t0, t1, log)."""
    target = start_zp + RAMP_TRAVEL_MM if target_zp is None else target_zp
    t0 = time.time()
    try:
        sw.g.move_to(deque([{"ZP": {"position": round(target, 3), "velocity": RAMP_SPEED,
                                    "position_type": "absolute"}}]), timeout=seconds)
        ended = "reached (no tips?)" if target_zp is None else "reached (depth limit)"
    except RuntimeError:                      # timed out short of the target: the normal end of the push
        ended = "held"
    return t0, time.time(), [f"target {target:.2f} {ended} at {sw.pos()['ZP']:.2f} ({time.time() - t0:.1f} s)"]
