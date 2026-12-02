"""Deck waypoints in SQLite, per deck layout (ADDED 2026-11-06).

Table waypoints in log.db (top of oslhs-protocol-testing; CHANGED 2026-11-06 from deck_waypoints in
calibration.sqlite): one row per waypoint version. The deck layout
(e.g. "TB") is the deck_layout column; a script names its layout at init and gets that layout's current waypoints:

    from oslhs.deck.deck_db import DeckLayout
    deck = DeckLayout("TB")            # read once from SQLite, held in memory for the whole run
    x, y = deck.xy("deep0.cover.grip")
    zg = deck["deep0.cover.grip"]["ZG"]
    x, y, zp = deck.column(0, 5)        # deep0 column 5, row A

Saving a changed point does not overwrite: the old row gets superseded_at and a new row is added, so every run can
record which waypoint rows (ids) it used (deck.ids). If the database cannot be read, layout "TB" falls back to the
snapshot in deck_waypoints.py (deck.source says which one was used).

    python deck_db.py --seed TB         # write deck_waypoints.DECK as layout TB (only changed points get new rows)
    python deck_db.py --show TB         # print the current waypoints of a layout
"""

import argparse
import datetime
import os
import sqlite3
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
pass  # (oslhs) removed: sys.path.insert(0, ROOT)
from oslhs.records import logdb  # noqa: E402

DB = logdb.DB              # CHANGED 2026-11-06: log.db (was sandbox/tests/scale_cal/calibration.sqlite)

# schema, table / column descriptions: logdb.SCHEMA / logdb.CATALOG ("waypoints")


def _connect(db=DB):
    return logdb.init(db)


def save(deck_layout, points, added_by="deck_db.py", db=DB):
    """Write {name: {X, Y, ZP, ZG, status, source}} as deck_layout. Unchanged points are left alone; a changed point
    supersedes its current row. Returns (added, unchanged)."""
    now = datetime.datetime.now().isoformat(timespec="seconds")
    added = unchanged = 0
    with _connect(db) as c:
        for name, p in points.items():
            new = (p.get("X"), p.get("Y"), p.get("ZP"), p.get("ZG"), p.get("status"), p.get("source"))
            cur = c.execute("SELECT id, x, y, zp, zg, status, source FROM waypoints "
                            "WHERE deck_layout=? AND name=? AND superseded_at IS NULL", (deck_layout, name)).fetchone()
            if cur and tuple(cur[1:]) == new:
                unchanged += 1
                continue
            if cur:
                c.execute("UPDATE waypoints SET superseded_at=? WHERE id=?", (now, cur[0]))
            parts = (name.split(".") + [None, None, None])[:3]
            c.execute("INSERT INTO waypoints (deck_layout, name, site, feature, action, x, y, zp, zg, status, "
                      "source, valid_from, added_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (deck_layout, name, *parts, *new, now, added_by))
            added += 1
    return added, unchanged


def load(deck_layout, db=DB):
    """Current waypoints of deck_layout: {name: {X, Y, ZP, ZG, status, source, id}}."""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        rows = c.execute("SELECT name, x, y, zp, zg, status, source, id FROM waypoints "
                         "WHERE deck_layout=? AND superseded_at IS NULL ORDER BY id", (deck_layout,)).fetchall()
    finally:
        c.close()
    return {n: {"X": x, "Y": y, "ZP": zp, "ZG": zg, "status": s, "source": src, "id": i}
            for n, x, y, zp, zg, s, src, i in rows}


def layouts(db=DB):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        return [r[0] for r in c.execute("SELECT DISTINCT deck_layout FROM waypoints WHERE superseded_at IS NULL")]
    finally:
        c.close()


class DeckLayout:
    """One deck layout's waypoints, read once at init and held in memory."""

    def __init__(self, deck_layout, db=DB, fallback=True):
        self.deck_layout = deck_layout
        try:
            self.points = load(deck_layout, db)
            self.source = f"sqlite {db}"
        except sqlite3.Error as e:
            if not (fallback and deck_layout == "TB"):
                raise
            from oslhs.deck import deck_waypoints
            self.points = {k: dict(v, id=None) for k, v in deck_waypoints.DECK.items()}
            self.source = f"snapshot deck_waypoints.py (database not read: {e})"
        if not self.points:
            raise KeyError(f"deck layout {deck_layout!r} has no waypoints in {db} (layouts there: {layouts(db)})")
        self.ids = sorted(p["id"] for p in self.points.values() if p["id"] is not None)

    def __getitem__(self, name):
        return self.points[name]

    def __contains__(self, name):
        return name in self.points

    def xy(self, name):
        p = self.points[name]
        return p["X"], p["Y"]

    def _line(self, a, b, col):
        a, b, f = self.points[a], self.points[b], col / 11.0
        return tuple(round(a[k] + (b[k] - a[k]) * f, 3) for k in ("X", "Y", "ZP"))

    def column(self, plate, col):
        """Row A pipetting X / Y / ZP for deep<plate> column 0..11 (linear between col0 and col11)."""
        return self._line(f"deep{plate}.col0.pipette", f"deep{plate}.col11.pipette", col)

    def tip_column(self, rack, col):
        """Row A tip seat X / Y / ZP for tips<rack> column 0..11 (linear between col0 and col11)."""
        return self._line(f"tips{rack}.col0.seat", f"tips{rack}.col11.seat", col)

    def find(self, prefix="", status=None):
        return [k for k, v in self.points.items() if k.startswith(prefix) and (status is None or v["status"] == status)]

    def describe(self):
        """One line for a run's log / blackbox: layout, where it was read from, row ids."""
        return f"deck layout {self.deck_layout}: {len(self.points)} waypoints from {self.source}; ids {self.ids}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", metavar="LAYOUT", help="write deck_waypoints.DECK as this deck layout")
    ap.add_argument("--show", metavar="LAYOUT", help="print a layout's current waypoints")
    a = ap.parse_args()
    if a.seed:
        from oslhs.deck import deck_waypoints
        print("added %d, unchanged %d" % save(a.seed, deck_waypoints.DECK, added_by="deck_db.py --seed"))
    if a.show:
        d = DeckLayout(a.show)
        print(d.describe())
        for k, v in d.points.items():
            print(f"  {v['id']!s:>4} {k:30s} X {v['X']!s:>9} Y {v['Y']!s:>8} ZP {v['ZP']!s:>7} ZG {v['ZG']!s:>6}  {v['status']}")
    if not (a.seed or a.show):
        print("layouts:", layouts())


if __name__ == "__main__":
    main()
