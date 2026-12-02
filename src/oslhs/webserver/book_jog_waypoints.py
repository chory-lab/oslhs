"""ADDED 2026-11-18 (user: "added new waypoints for tips0. find them in the jog server and update them in the db in the
waypoints table").

Books waypoints the user saved in the jog server (jog_server.py "save waypoint" -> a {"type": "waypoint", "label": ...}
line in sandbox/local/jog_sessions/<session>.jsonl) into log.db TB waypoints through deck_db.save: X / Y / ZP from the
newest save of each label, ZG kept from the current row, status "jogged". log.db is backed up first
(sandbox/local/backups/). Without --write it only prints what it would change.

    py -3.11 book_jog_waypoints.py tips0.col0.seat tips0.col11.seat            # dry run (newest session file)
    py -3.11 book_jog_waypoints.py tips0.col0.seat tips0.col11.seat --write    # back up log.db, then write
    ... --session <path to .jsonl>   (default: the newest file in sandbox/local/jog_sessions)
    ... --keep-zp                    (X / Y only; ZP kept from the current row)
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, os.path.join(HERE, "..", "..", "protocols"))
from oslhs.deck import deck_db  # noqa: E402

from oslhs.config import JOG_SESSIONS as SESSIONS, BACKUPS_DIR as BACKUPS  # (oslhs)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="+", help="waypoint labels as saved in the jog server (= log.db names)")
    ap.add_argument("--session", default=None, help="jog session .jsonl (default: newest)")
    ap.add_argument("--layout", default="TB")
    ap.add_argument("--keep-zp", action="store_true", help="book X / Y only")
    ap.add_argument("--write", action="store_true", help="back up log.db and write (default: dry run)")
    a = ap.parse_args()
    sess = a.session or max(glob.glob(os.path.join(SESSIONS, "*.jsonl")), key=os.path.getmtime)
    saves = {}
    with open(sess, encoding="utf-8") as f:
        for line in f:
            if '"waypoint"' not in line:
                continue
            r = json.loads(line)
            if r.get("type") == "waypoint" and r.get("label") in a.names:
                saves[r["label"]] = r                       # newest save of each label wins
    cur = deck_db.load(a.layout)
    pts = {}
    print(f"session {os.path.abspath(sess)}")
    for name in a.names:
        if name not in saves:
            print(f"{name}: not saved in this session -> left alone")
            continue
        r, m = saves[name], saves[name]["machine"]
        old = cur.get(name)
        if old is None:
            print(f"{name}: not in log.db {a.layout} -> left alone (new names are not created by this script)")
            continue
        x, y = round(m["X"], 3), round(m["Y"], 3)
        zp = old["ZP"] if a.keep_zp else round(m["ZP"], 3)
        pts[name] = {"X": x, "Y": y, "ZP": zp, "ZG": old["ZG"], "status": "jogged",
                     "source": f"jog server save {r['ts']} ({os.path.basename(sess)}){'; ZP kept' if a.keep_zp else ''}; "
                               f"ZG kept | was id {old['id']} X {old['X']} Y {old['Y']} ZP {old['ZP']}"}
        print(f"{name}: X {old['X']} -> {x} ({x - old['X']:+.3f})  Y {old['Y']} -> {y} ({y - old['Y']:+.3f})  "
              f"ZP {old['ZP']} -> {zp}  ZG {old['ZG']} (kept)  [saved {r['ts']}]")
    if not a.write or not pts:
        print("(dry run; --write backs up log.db and writes these)" if pts else "nothing to write")
        return
    os.makedirs(BACKUPS, exist_ok=True)
    bk = os.path.join(BACKUPS, f"log.before_jog_waypoints_{time.strftime('%m%d_%H%M')}.db")
    shutil.copy2(deck_db.DB, bk)
    print("backup", os.path.abspath(bk))
    print("saved (added, unchanged):", deck_db.save(a.layout, pts, added_by="book_jog_waypoints.py"))


if __name__ == "__main__":
    main()
