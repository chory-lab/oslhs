"""ADDED 2026-11-11 (user: "Do it on all the corner columns now ... and then book that into the calibrated deck layout").

Writes the latest grid_probe.py flood centre of each tip-rack corner (tips0/tips1 col 0 and col 11) into log.db TB
waypoints through deck_db.save: X / Y = grid_probe_runs.suggested_x / suggested_y, ZP / ZG kept. Backs up log.db
first (sandbox/local/backups/). --dry-run prints only.   Usage: py -3.11 book_gridprobe_corners.py [--dry-run]
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, os.path.join(HERE, "..", "..", "protocols"))
from oslhs.deck import deck_db  # noqa: E402

from oslhs.config import CAL_DB as CAL, BACKUPS_DIR  # (oslhs)
CORNERS = [(0, 0), (0, 11), (1, 0), (1, 11)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cur = deck_db.load("TB")
    pts = {}
    with sqlite3.connect(CAL) as c:
        for rack, col in CORNERS:
            r = c.execute("SELECT stamp, suggested_x, suggested_y, center_dx, center_dy, wp_x, wp_y FROM grid_probe_runs "
                          "WHERE rack=? AND col=? AND n_grids=0 AND suggested_x IS NOT NULL AND t_end > 0 "
                          "ORDER BY t_start DESC LIMIT 1", (rack, col)).fetchone()
            name = f"tips{rack}.col{col}.seat"
            if not r:
                print(f"{name}: no finished flood run -> left alone")
                continue
            stamp, sx, sy, dx, dy, wx, wy = r
            old = cur[name]
            if abs(old["X"] - wx) > 0.002 or abs(old["Y"] - wy) > 0.002:
                print(f"{name}: waypoint changed since run {stamp} (run wp {wx}/{wy}, now {old['X']}/{old['Y']}) -> skipped")
                continue
            pts[name] = {"X": round(sx, 3), "Y": round(sy, 3), "ZP": old["ZP"], "ZG": old["ZG"], "status": "probed",
                         "source": f"grid_probe flood {stamp}: centre {dx:+.3f}/{dy:+.3f} from {wx}/{wy} (user: \"book "
                                   f"that into the calibrated deck layout\"); ZP kept | was id {old['id']}"}
            print(f"{name}: {old['X']:.3f}/{old['Y']:.3f} -> {sx:.3f}/{sy:.3f} ({dx:+.3f}/{dy:+.3f}), ZP {old['ZP']}")
    if a.dry_run or not pts:
        return
    bk = os.path.join(BACKUPS_DIR, f"log.before_gridprobe_corners_{time.strftime('%m%d_%H%M')}.db")
    os.makedirs(os.path.dirname(bk), exist_ok=True)
    shutil.copy2(deck_db.DB, bk)
    print("backup", os.path.abspath(bk))
    print("saved (added, unchanged):", deck_db.save("TB", pts, added_by="book_gridprobe_corners.py"))


if __name__ == "__main__":
    main()
