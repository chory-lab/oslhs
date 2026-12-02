"""
Tip rack 1 pickup positions from jogged waypoints.

Two waypoints jogged by hand with the nozzles at the pickup position (row A, no tips attached,
hovering), jog session local/jog_sessions/2026-10-07T09-06-31.jsonl:

    "tips1, col0"   09:10:24  machine X 256.169  Y 130.649  ZP 91.195   world (256.419, 268.951, 131.805)
    "tips1, col11"  09:12:01  machine X 354.449  Y 131.129  ZP 91.680   world (354.699, 268.471, 131.320)

Confirmed 2026-10-07 ~11:50: the head lined up by hand on col 10 at X 345.449 Y 131.069
(interpolated here: X 345.515 Y 131.085); a straight pickup from there (approach ZP 91.5 =
tip z + 2, 8 s blind push) seated the tips at ZP 98.064 with no drift.

Superseded and reverted (2026-10-07 10:05-11:05): positions taken with the nozzles pushed into
tips by hand, col 0 X 256.619 Y 132.030 and col 11 X 354.449 Y 132.719 / X 355.409 Y 133.319.
Their Y was ~1.4-1.6 mm too large (probably displaced by the hand push): pickups from them caught
on the tip rims (stalls at ZP ~91.7, X/Y drift).

The other columns are linearly interpolated between the two (0-based column index, A1..A12 =
col 0..11), so each column has its own X/Y/Z. World coordinates: x = X + 0.25, y = 399.6 - Y,
z = 223 - ZP. ZP is the jogged pickup height (about tip z + 2).

Use from a test:
    from oslhs.deck.tip_rack1_waypoints import machine_position, world_position
    world_position(10)    -> (x, y, z) world pipettor coordinates for column 10
    machine_position(10)  -> {"X": ..., "Y": ..., "ZP": ...}

    python tip_rack1_waypoints.py      prints the table for all 12 columns
"""

# Re-jogged 2026-10-08 16:39 / 16:41 ("tips1, col0", "tips 1, col11") after start-up pickups at the 2026-10-07
# waypoints caught on the rims (col 3, col 2). Previous: col0 X 256.169 Y 130.649 ZP 91.195, col11 X 354.449
# Y 131.129 ZP 91.680. As for tip rack 0, the approach is capped at APPROACH_MAX_ZP before the blind push.
# Re-jogged again 2026-10-13 11:30 / 11:31 ("tips1, col0" / "tips1, col11", jog session
# local/jog_sessions/2026-10-13T11-28-48.jsonl) after the random pickup test caught rims at cols 7 and 9 (pushed
# +0.32/+0.34 mm X). The rack had moved: both ends +0.27 mm in X, Y now level (col0 +0.18, col11 -0.48 mm).
# Previous (2026-10-08): col0 X 256.049 Y 130.500 ZP 91.212, col11 X 354.269 Y 131.160 ZP 93.499.
# Re-jogged 2026-10-14 17:34 / 17:35 (jog session local/jog_sessions/2026-10-14T17-31-47.jsonl, "Tipsn1 column 0" /
# "Tips 1 column 11"; columns 1 and 10 were jogged too and sit -0.30 / +0.37 mm off this line, taken as jog error).
# X/Y only (the jogged ZPs were hover heights); ZP kept from 2026-10-13. Y is +0.15..+0.33 mm vs the deckfit model
# that seated 21/24 on 2026-10-14, consistent with the +Y push seen on every pickup that day.
# Previous (2026-10-13): col0 X 256.319 Y 130.679, col11 X 354.539 Y 130.679.
# Rack moved on the deck 2026-10-27 (~-84 mm in X, as rack 0); re-jogged 15:31 / 15:32 (jog session
# local/jog_sessions/2026-10-27T15-27-04.jsonl, "tips1, col0" / "tips1, col11", nozzles bare). Pitch 98.490/11 =
# 8.954 mm, Y level. Each waypoint followed an e-stop recovery that moved ZP by +0.07 / +0.12 mm; the col 11 ZP
# (93.196) is deeper than the approach cap anyway. Same values as FestoDeck rack 1.
# Previous (2026-10-14): col0 X 256.379 Y 131.189 ZP 92.251, col11 X 354.779 Y 131.099 ZP 93.252.
# Rack moved back on the deck 2026-10-28 (~+84 mm in X, as rack 0); re-jogged 14:29 / 14:30 (jog session
# local/jog_sessions/2026-10-28T14-25-39.jsonl, "tips1, col0" / "tips1, col11", nozzles bare, 1 mm ZP steps).
# Pitch 98.401/11 = 8.946 mm, Y level. Same values as FestoDeck rack 1.
# Previous (2026-10-27): col0 X 172.019 Y 130.979 ZP 91.072, col11 X 270.509 Y 130.979 ZP 93.196.
WAYPOINTS = {
    0: {"machine": {"X": 256.199, "Y": 130.979, "ZP": 92.496}, "world": (256.449, 268.621, 130.504)},
    11: {"machine": {"X": 354.600, "Y": 130.980, "ZP": 91.544}, "world": (354.850, 268.620, 131.456)},
}
APPROACH_MAX_ZP = 91.5
N_COLUMNS = 12
ROW_PITCH = 9.0               # mm between rows A..H (Festo1000uLTipRack item_dy); machine Y grows from A to H


def _fraction(col: int) -> float:
    if not 0 <= col < N_COLUMNS:
        raise ValueError(f"tip rack 1 has columns 0-{N_COLUMNS - 1}, got {col}")
    return col / 11.0


def world_position(col: int) -> tuple:
    """World pipettor (x, y, z) of the row-A nozzle at the pickup position for column `col`."""
    f = _fraction(col)
    a, b = WAYPOINTS[0]["world"], WAYPOINTS[11]["world"]
    return tuple(round(a[i] + f * (b[i] - a[i]), 3) for i in range(3))


def machine_position(col: int, row: int = 0) -> dict:
    """Machine X / Y / ZP of the pickup position for column `col` (ZP larger = lower). The 8-channel head is
    referenced to row A (row 0, the default); row 1..7 (B..H) gives a single tip's position."""
    f = _fraction(col)
    if not 0 <= row < 8:
        raise ValueError(f"tip rack 1 has rows 0-7 (A-H), got {row}")
    a, b = WAYPOINTS[0]["machine"], WAYPOINTS[11]["machine"]
    p = {k: round(a[k] + f * (b[k] - a[k]), 3) for k in ("X", "Y", "ZP")}
    p["Y"] = round(p["Y"] + row * ROW_PITCH, 3)
    p["ZP"] = min(p["ZP"], APPROACH_MAX_ZP)
    return p


# Re-jogged 2026-10-14 13:23-13:29 (jog session local/jog_sessions/2026-10-14T13-19-57.jsonl), eight columns, nozzles
# bare. Kept separate from WAYPOINTS until a pickup sweep confirms them. Col 4 was saved at ZP 86.4 (one 5 mm step
# above the others), so only its X/Y are used; all ZP comes from machine_position() so only X/Y differ.
WAYPOINTS_2026_10_14 = {
    0: (256.379, 131.039), 1: (265.109, 131.039), 2: (273.720, 131.039), 3: (282.930, 131.039),
    4: (291.840, 130.529), 5: (300.839, 130.769), 8: (327.750, 130.769), 11: (354.659, 130.769),
}


def calc_machine_position(col: int) -> dict:
    """Machine X / Y / ZP for column `col` from the 2026-10-14 waypoints: a jogged column uses its own X/Y, the
    others (6, 7, 9, 10) are linearly interpolated between the nearest jogged columns on either side."""
    # ADDED 2026-10-27: the rack has moved ~84 mm since these were jogged; refuse rather than drive to the old spot
    raise RuntimeError("calc_machine_position uses the 2026-10-14 waypoints, from before the rack moved on 2026-10-27; "
                       "re-jog the columns (or use machine_position)")
    _fraction(col)
    pts = WAYPOINTS_2026_10_14
    if col in pts:
        x, y = pts[col]
    else:
        lo = max(c for c in pts if c < col)
        hi = min(c for c in pts if c > col)
        f = (col - lo) / (hi - lo)
        x = pts[lo][0] + f * (pts[hi][0] - pts[lo][0])
        y = pts[lo][1] + f * (pts[hi][1] - pts[lo][1])
    return {"X": round(x, 3), "Y": round(y, 3), "ZP": machine_position(col)["ZP"]}


if __name__ == "__main__":
    print("Tip rack 1 pickup positions (row A), from jogged waypoints col 0 and col 11:")
    print(f"{'col':>3} {'tips':>9} | {'machine X':>10} {'Y':>8} {'ZP':>7} | {'world x':>8} {'y':>8} {'z':>8}")
    for col in range(N_COLUMNS):
        m, w = machine_position(col), world_position(col)
        tag = "  (jogged)" if col in WAYPOINTS else ""
        print(f"{col:>3} {'A' + str(col + 1) + '-H' + str(col + 1):>9} | {m['X']:>10.3f} {m['Y']:>8.3f} "
              f"{m['ZP']:>7.3f} | {w[0]:>8.3f} {w[1]:>8.3f} {w[2]:>8.3f}{tag}")
