"""
X/Y drift check-and-correct at the waggle-start height.

Lowering the nozzles onto the tips can push the head sideways (seen: up to +0.5 mm X / +0.4 mm Y
on tip rack 1 col 11). Before waggling, compare X/Y with the target and re-command it until it is
within DRIFT_TOL_MM (up to DRIFT_TRIES times). If it is still more than DRIFT_ABORT_MM off, the
caller should stop before the waggle/push.
"""

import time
from collections import deque

DRIFT_TOL_MM = 0.05
DRIFT_ABORT_MM = 0.3
DRIFT_TRIES = 3
CORRECT_SPEED = 5.0  # mm/s


def correct_xy_drift(g, read_pos, target_x, target_y, log=print):
    """Return (ok, final_dx, final_dy). `g` is a GantryClient, `read_pos()` returns {"X","Y",...}."""
    p = read_pos()
    dx, dy = p["X"] - target_x, p["Y"] - target_y
    log(f"   drift at waggle-start height: X {dx:+.3f}  Y {dy:+.3f} mm")
    for attempt in range(1, DRIFT_TRIES + 1):
        if abs(dx) <= DRIFT_TOL_MM and abs(dy) <= DRIFT_TOL_MM:
            return True, dx, dy
        g.move_to(deque([{"X": {"position": target_x, "velocity": CORRECT_SPEED, "position_type": "absolute"}},
                         {"Y": {"position": target_y, "velocity": CORRECT_SPEED, "position_type": "absolute"}}]))
        for _ in range(10):  # let it settle into position under load
            time.sleep(0.1)
            p = read_pos()
            dx, dy = p["X"] - target_x, p["Y"] - target_y
            if abs(dx) <= DRIFT_TOL_MM and abs(dy) <= DRIFT_TOL_MM:
                break
        log(f"   readjust {attempt}: X {dx:+.3f}  Y {dy:+.3f} mm")
    ok = abs(dx) <= DRIFT_ABORT_MM and abs(dy) <= DRIFT_ABORT_MM
    return ok, dx, dy
