"""
Tip rack 0 pickup positions from jogged waypoints (same convention as tip_rack1_waypoints.py).

Waypoints jogged 2026-10-05 (jog session; row-A nozzle over the tips, hovering):
    "Tips0 col0"     15:33:26  machine X 106.199  Y 130.919  ZP 89.744
    "Tips0, col11"   15:35:44  machine X 204.809  Y 131.399  ZP 91.232
(Same session as "Tips1 col0" X 255.989 Y 130.680 / "Tips1 col11" X 354.299 Y 131.160, which agree with the rack 1
waypoints re-jogged 2026-10-07 to ~0.2-0.5 mm.) A later "Tip rack 0 col 0" (16:37) read X 106.229 Y 131.129
ZP 90.588. Other columns are linearly interpolated (col 0..11 = A1..A12).

    from oslhs.deck.tip_rack0_waypoints import machine_position
    python tip_rack0_waypoints.py      prints the table
"""

# Re-jogged 2026-10-08 16:17 / 16:19 after the rack was refilled ("tips 0, col0" / "tips 0, col11"):
#   col0  X 105.780 Y 130.980 ZP 94.000      col11 X 204.750 Y 131.039 ZP 92.532
# (the 2026-10-05 col0 waypoint caught on the rims: 0.42 mm off in X). The jogged ZPs are at/in the tip openings,
# so the pickup approach is capped at APPROACH_MAX_ZP (the proven hover height, ~tip z + 2) before the blind push.
# Re-jogged 2026-10-14 17:32 / 17:33 (jog session local/jog_sessions/2026-10-14T17-31-47.jsonl, "Tips 0 column 0" /
# "Tips 0 column 11"; "column 1" X 115.379 is 0.41 mm off this line, taken as jog error): X/Y only, the jogged ZPs
# were hover heights, so the 2026-10-08 ZPs are kept (approach capped at APPROACH_MAX_ZP anyway). The 2026-10-08 col 0
# position stalled on the rims 3x at ZP 92.62; this one seated 7/7 server pickups (cols 0, 4, 4, 8, 9, 10, 11).
# Previous (2026-10-08): col0 X 105.780 Y 130.980, col11 X 204.750 Y 131.039.
# Rack moved on the deck 2026-10-27 (~-84 mm in X, as rack 1); re-jogged 15:28 / 15:29 (jog session
# local/jog_sessions/2026-10-27T15-27-04.jsonl, "tips0, col0" / "tips0, col11", nozzles bare, before either e-stop
# recovery of that session). Pitch 98.190/11 = 8.926 mm, Y level. Same values as FestoDeck rack 0.
# Previous (2026-10-14): col0 X 106.019 Y 131.190 ZP 94.000, col11 X 204.479 Y 131.189 ZP 92.532.
# Rack moved back on the deck 2026-10-28 (~+84 mm in X, as rack 1); re-jogged 14:28 / 14:27 (jog session
# local/jog_sessions/2026-10-28T14-25-39.jsonl, "tips0, col0" / "tips0, col11", nozzles bare, 1 mm ZP steps).
# Pitch 98.911/11 = 8.992 mm, Y level. Same values as FestoDeck rack 0. The jogged ZPs (92.496 / 91.495) are below the
# approach cap, so every column approaches at APPROACH_MAX_ZP as before.
# Previous (2026-10-27): col0 X 22.229 Y 131.160 ZP 91.003, col11 X 120.419 Y 131.160 ZP 91.003.
WAYPOINTS = {
    0: {"machine": {"X": 106.199, "Y": 130.980, "ZP": 92.496}},
    11: {"machine": {"X": 205.110, "Y": 130.980, "ZP": 91.495}},
}
APPROACH_MAX_ZP = 91.5
N_COLUMNS = 12
ROW_PITCH = 9.0               # mm between rows A..H (Festo1000uLTipRack item_dy); machine Y grows from A to H


def machine_position(col: int, row: int = 0) -> dict:
    """Machine X / Y / ZP of the pickup position for column `col` (ZP larger = lower). The 8-channel head is
    referenced to row A (row 0, the default); row 1..7 (B..H) gives a single tip's position."""
    if not 0 <= col < N_COLUMNS:
        raise ValueError(f"tip rack 0 has columns 0-{N_COLUMNS - 1}, got {col}")
    if not 0 <= row < 8:
        raise ValueError(f"tip rack 0 has rows 0-7 (A-H), got {row}")
    f = col / 11.0
    a, b = WAYPOINTS[0]["machine"], WAYPOINTS[11]["machine"]
    p = {k: round(a[k] + f * (b[k] - a[k]), 3) for k in ("X", "Y", "ZP")}
    p["Y"] = round(p["Y"] + row * ROW_PITCH, 3)
    p["ZP"] = min(p["ZP"], APPROACH_MAX_ZP)
    return p


if __name__ == "__main__":
    for col in range(N_COLUMNS):
        m = machine_position(col)
        print(f"{col:>3} | X {m['X']:8.3f}  Y {m['Y']:8.3f}  ZP {m['ZP']:7.3f}")
