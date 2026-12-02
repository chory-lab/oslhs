"""ADDED 2026-11-11 (user: "probe at 2mm depth across the grid and find what gives you the lowest torque. It should be
very simple"; "run it then and see what we get").

Tip column centring by a grid of shallow probes (no tips on the head; none picked up):
  per grid point (dx, dy) around the TB waypoint: X/Y to the point at HOVER_ZP (precise_xy, direct landing), ZP down to
  PROBE_ZP at PROBE_SPEED, back up to HOVER_ZP. Score = mean ZP torque (motion recorder, PNU 11070) over ZP
  SCORE_ZP_LO..SCORE_ZP_HI. Off-centre points ride the rim and their torque ramps from ~90.5 (today's stalls averaged
  0.02-0.055 at ZP 91-91.5, clean pickups 0.001-0.015); the rim jam is at 92.6+ and the tip collar ~93.3, so PROBE_ZP
  91.5 never jams or picks up tips.
  centre = score-weighted centroid of the points within LOW_BAND of the lowest score (the clean window is ~0.6 mm wide,
  so the single minimum is set by noise). If those points touch the grid edge, the grid is moved to the centre and
  probed again (up to MAX_REGRIDS).
Data: calibration.sqlite grid_probe_runs / grid_probe_points (catalogued), motion recorder (tags
gridprobe/<stamp>/g<grid>/k<k>/...), data/<stamp>_gridprobe/ (manifest.md, blackbox.md, points.csv, heatmap png).
Does NOT change log.db.  Usage: py -3.11 grid_probe.py --rack 1 --col 0   (RIG_WHY set, launched detached)
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import sqlite3
import sys
import time
from collections import deque

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, os.path.join(HERE, "scale_cal"))
pass  # (oslhs) removed: sys.path.insert(0, os.path.join(HERE, "..", "..", "protocols"))

from oslhs.motion import swap_tips_rack1 as sw  # noqa: E402
from oslhs.records import bbox  # noqa: E402
from oslhs.records.bbox import act  # noqa: E402
from application_services.client.tagging import set_tag  # noqa: E402
from oslhs.deck import deck_db  # noqa: E402

from oslhs.config import CAL_DB as CAL, RUNS_DIR as DATA  # (oslhs)
MOTION = os.path.join(config.MOTION_DIR, "{}.sqlite")  # (oslhs)

HOVER_ZP = 89.5          # X/Y moves here (the pickup's post-descent correction height); contact starts ~90.2+
PROBE_ZP = 91.5          # 2 mm down; rim jam 92.6+, collar ~93.3
PROBE_SPEED = 2.0        # mm/s: ~1 torque reading per 0.15 mm
PROBE_TIMEOUT_S = 3      # int (MoveTo timeout field); 2 mm at 2 mm/s = 1 s
# SCORE_ZP_LO, SCORE_ZP_HI = 90.5, 91.5   # ORIGINAL (run 2026-11-11_181256: contact began ~91.0, the band diluted it)
SCORE_ZP_LO, SCORE_ZP_HI = 91.2, 91.55    # CHANGED 2026-11-11: the last 0.3 mm plus the hold at the bottom
DWELL_S = 0.4            # ADDED 2026-11-11: hold at PROBE_ZP; resting on the rim reads ~0.045-0.05 N m, free ~0
SPAN, STEP = 0.5, 0.25   # grid +/-SPAN in X and Y, STEP apart (5 x 5)
LOW_BAND = 0.005         # N m above the lowest score that still counts as "low"
MAX_REGRIDS = 1
PROBE_XY_TOL = 0.08      # ADDED 2026-11-11: precise_xy aim for probes (pickups 0.04); 1/3 of 0.04 landings took a
                         # second ~1 s try; the 0.25 lattice doesn't need it and land_dx/land_dy record where it landed
DIRECT = {"speed": 150.0, "profile": {"acc_pct": 50, "dec_pct": 50}}

TABLES = {
    "grid_probe_runs": ("grid_probe.py: one row per column centring run", [
        ("run_id", "", "run id"), ("stamp", "", "run stamp (data folder)"), ("rack", "", "tip rack"),
        ("col", "", "column"), ("wp_x", "mm machine", "TB waypoint X"), ("wp_y", "mm machine", "TB waypoint Y"),
        ("why", "", "RIG_WHY"), ("settings", "JSON", "HOVER_ZP / PROBE_ZP / speed / score band / grid"),
        ("t_start", "s unix", "start"), ("t_end", "s unix", "end (0 = not written)"), ("stop_reason", "", "how it ended"),
        ("n_points", "", "probes done"), ("n_grids", "", "grids probed (re-centred grids count)"),
        ("center_dx", "mm", "centre X - waypoint (last grid)"), ("center_dy", "mm", "centre Y - waypoint"),
        ("min_score", "N m", "lowest score (last grid)"), ("n_low", "", "points within LOW_BAND of the lowest"),
        ("edge", "", "1 = the low points touch the last grid's edge (centre may lie outside)"),
        ("suggested_x", "mm machine", "wp_x + center_dx"), ("suggested_y", "mm machine", "wp_y + center_dy")]),
    "grid_probe_points": ("grid_probe.py: one row per probe", [
        ("id", "", "row id"), ("run_id", "", "grid_probe_runs.run_id"), ("grid", "", "grid number (1 = on the waypoint)"),
        ("k", "", "probe number in the run"), ("t", "s unix", "probe start (ZP leaving HOVER_ZP)"),
        ("off_dx", "mm", "commanded X offset from the waypoint"), ("off_dy", "mm", "commanded Y offset"),
        ("land_dx", "mm", "X - waypoint after landing (at HOVER_ZP)"), ("land_dy", "mm", "Y - waypoint"),
        ("deepest_zp", "mm", "deepest ZP of the probe"), ("score", "N m", "mean ZP torque over SCORE_ZP_LO..HI"),
        ("n_readings", "", "torque readings in the score band"), ("max_nm", "N m", "largest ZP torque in the probe"),
        ("x_nm_d", "N m", "X torque at the bottom - at HOVER_ZP before"), ("y_nm_d", "N m", "Y torque at the bottom - before"),
        ("tag", "", "motion recorder tag")]),
}
DDL = {
    "grid_probe_runs": "run_id INTEGER PRIMARY KEY, stamp TEXT, rack INTEGER, col INTEGER, wp_x REAL, wp_y REAL, why TEXT, "
                       "settings TEXT, t_start REAL, t_end REAL, stop_reason TEXT, n_points INTEGER, n_grids INTEGER, "
                       "center_dx REAL, center_dy REAL, min_score REAL, n_low INTEGER, edge INTEGER, suggested_x REAL, "
                       "suggested_y REAL",
    "grid_probe_points": "id INTEGER PRIMARY KEY, run_id INTEGER, grid INTEGER, k INTEGER, t REAL, off_dx REAL, off_dy REAL, "
                         "land_dx REAL, land_dy REAL, deepest_zp REAL, score REAL, n_readings INTEGER, max_nm REAL, "
                         "x_nm_d REAL, y_nm_d REAL, tag TEXT",
}


def db_init():
    with sqlite3.connect(CAL) as c:
        for t, ddl in DDL.items():
            c.execute(f"CREATE TABLE IF NOT EXISTS {t} ({ddl})")
            desc, cols = TABLES[t]
            c.execute("INSERT OR REPLACE INTO catalog_tables VALUES (?,?,?,?)", (t, "gridprobe", "grid_probe.py", desc))
            for name, unit, d in cols:
                c.execute("INSERT OR REPLACE INTO catalog_columns VALUES (?,?,?,?)", (t, name, unit, d))


def db(sql, args=()):
    try:
        with sqlite3.connect(CAL, timeout=5) as c:
            return c.execute(sql, args).lastrowid
    except Exception as e:
        print(f"   (db write failed: {type(e).__name__}: {e})", flush=True)


def torque_rows(axis, t0, t1):
    try:
        m = sqlite3.connect(f"file:{MOTION.format(dt.date.today().isoformat())}?mode=ro", uri=True, timeout=2)
        v = m.execute("SELECT t, torque_nm, pos_mm FROM torque WHERE axis=? AND t BETWEEN ? AND ? ORDER BY t",
                      (axis, t0, t1)).fetchall()
        m.close()
        return v
    except sqlite3.Error:
        return []


def mean(v):
    return sum(v) / len(v) if v else float("nan")


def centre(points):
    """points: [{off_dx, off_dy, score}] -> (cx, cy, min_score, low_points)."""
    ok = [p for p in points if not math.isnan(p["score"])]
    lo = min(p["score"] for p in ok)
    low = [p for p in ok if p["score"] <= lo + LOW_BAND]
    w = [LOW_BAND * 1.5 - (p["score"] - lo) for p in low]           # lowest weigh most, all > 0
    cx = sum(wi * p["land_dx"] for wi, p in zip(w, low)) / sum(w)
    cy = sum(wi * p["land_dy"] for wi, p in zip(w, low)) / sum(w)
    return cx, cy, lo, low


def plot(points, out, title, cx, cy):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6.4, 5.6))
    xs = [p["land_dx"] for p in points]
    ys = [p["land_dy"] for p in points]
    sc = ax.scatter(xs, ys, c=[p["score"] for p in points], cmap="Reds", s=420, marker="s", edgecolor="#52514e",
                    lw=0.5, vmin=0.0, vmax=max(0.03, max(p["score"] for p in points)))
    for p in points:
        ax.annotate(f"{p['score'] * 1000:.0f}", (p["land_dx"], p["land_dy"]), ha="center", va="center", fontsize=7,
                    color="#0b0b0b")
    ax.plot([cx], [cy], marker="+", ms=18, mew=2.2, color="#2a78d6", label=f"centre {cx:+.3f} / {cy:+.3f}")
    ax.axhline(0, color="#52514e", lw=0.6)
    ax.axvline(0, color="#52514e", lw=0.6)
    ax.set_aspect("equal")
    ax.set_xlabel("X - waypoint (mm)")
    ax.set_ylabel("Y - waypoint (mm)")
    ax.set_title(title, loc="left", fontsize=10)
    fig.colorbar(sc, ax=ax, label=f"mean ZP torque, ZP {SCORE_ZP_LO}-{SCORE_ZP_HI} (N m); labels in mN m")
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(out, dpi=130)
    plt.close(fig)


class Probe:
    def __init__(self, run_id, stamp, wx, wy):
        self.run_id, self.stamp, self.wx, self.wy, self.k, self.rows = run_id, stamp, wx, wy, 0, []

    def one(self, grid, dx, dy):
        self.k += 1
        tw = time.time()                                 # ADDED 2026-11-11: per-probe wall time (latency work)
        tag = f"gridprobe/{self.stamp}/g{grid}/k{self.k}"
        # sw.ensure_drives()   # ORIGINAL: every probe (0.17 s); CHANGED 2026-11-11 (user: "the latency between steps is
        if self.k == 1 or self.k % 10 == 0:              # slow") -> first probe, every 10th, and after a failed move
            sw.ensure_drives()
        set_tag(tag + "/xy")
        if abs(sw.pos()["ZP"] - HOVER_ZP) > 0.2:
            sw.move({"ZP": HOVER_ZP}, 10.0)
        sw.precise_xy(self.wx + dx, self.wy + dy, f"g{grid} k{self.k} {dx:+.2f}/{dy:+.2f}")
        land = sw.pos()
        # time.sleep(0.25)   # ORIGINAL; REMOVED 2026-11-11: precise_xy already settles XY_SETTLE_S before its read-back
        t0 = time.time()
        set_tag(tag + "/probe")
        try:
            sw.g.move_to(deque([{"ZP": {"position": PROBE_ZP, "velocity": PROBE_SPEED, "position_type": "absolute"}}]),
                         timeout=PROBE_TIMEOUT_S)
        except RuntimeError as e:
            print(f"   probe move ended early: {e}", flush=True)
            sw.ensure_drives()                           # ADDED 2026-11-11 (no longer called every probe)
        time.sleep(DWELL_S)                              # ADDED 2026-11-11: resting torque at the bottom
        t1 = time.time()
        deep = sw.pos()["ZP"]
        set_tag(tag + "/up")
        sw.move({"ZP": HOVER_ZP}, 10.0)
        # time.sleep(0.3)   # ORIGINAL                   # let the recorder's torque reads land
        time.sleep(0.08)                                 # CHANGED 2026-11-11: reads up to t1 + 0.05 are in by now
        zq = torque_rows("ZP", t0, t1 + 0.05)
        band = [v for _, v, z in zq if z is not None and SCORE_ZP_LO <= z <= SCORE_ZP_HI]
        if len(band) < 3:                                # ADDED 2026-11-11: recorder behind -> wait and read again
            time.sleep(0.4)
            zq = torque_rows("ZP", t0, t1 + 0.05)
            band = [v for _, v, z in zq if z is not None and SCORE_ZP_LO <= z <= SCORE_ZP_HI]
        xb, yb = torque_rows("X", t0 - 0.6, t0), torque_rows("Y", t0 - 0.6, t0)
        xe, ye = torque_rows("X", t1 - 0.3, t1 + 0.05), torque_rows("Y", t1 - 0.3, t1 + 0.05)
        row = {"run_id": self.run_id, "grid": grid, "k": self.k, "t": t0, "off_dx": round(dx, 3), "off_dy": round(dy, 3),
               "land_dx": round(land["X"] - self.wx, 3), "land_dy": round(land["Y"] - self.wy, 3),
               "deepest_zp": deep, "score": round(mean(band), 4) if band else float("nan"), "n_readings": len(band),
               "max_nm": round(max((v for _, v, _ in zq), default=float("nan")), 4),
               "x_nm_d": round(mean([v for _, v, _ in xe]) - mean([v for _, v, _ in xb]), 4),
               "y_nm_d": round(mean([v for _, v, _ in ye]) - mean([v for _, v, _ in yb]), 4), "tag": tag}
        row["id"] = db(f"INSERT INTO grid_probe_points ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                       tuple(row.values()))
        self.rows.append(row)
        line = (f"g{grid} k{self.k} {dx:+.2f}/{dy:+.2f} (landed {row['land_dx']:+.3f}/{row['land_dy']:+.3f}): score "
                f"{row['score']:.4f} N m ({len(band)} readings), max {row['max_nm']:.3f}, deepest {deep:.2f}, "
                f"side X {row['x_nm_d']:+.3f} Y {row['y_nm_d']:+.3f}")
        line += f", {time.time() - tw:.2f} s"            # ADDED 2026-11-11
        print("== " + line, flush=True)
        act("PROBE", line)
        return row

    def grid(self, grid, cx0, cy0):
        n = int(round(SPAN / STEP))
        offs = [i * STEP for i in range(-n, n + 1)]
        pts = []
        for j, oy in enumerate(offs):                      # serpentine: short X/Y moves
            xs = offs if j % 2 == 0 else offs[::-1]
            for ox in xs:
                pts.append(self.one(grid, round(cx0 + ox, 3), round(cy0 + oy, 3)))
        return pts


# ADDED 2026-11-11 (user: "make it adaptive ... if the grid minimum is too far towards a side just do another search
# around that ... its basically minesweeper"): flood fill on a STEP lattice. Clear = score < CLEAR_NM (bottom-hold score:
# clear ~0 +/- 0.007, rim 0.03-0.05 in run 2026-11-11_181734). From a clear start, every clear point's 4 neighbours are
# probed until the clear region is closed by rim points; then each side's edge is bisected through the middle of the
# region (N_BISECT probes) and the centre = mid of the X edges / mid of the Y edges.
CLEAR_NM = 0.015
MAX_PROBES = 80          # new probes per run (seeded ones not counted)
MAX_R = 2.0              # mm from the waypoint, per axis
N_BISECT = 2             # per edge: 0.25 -> 0.0625 mm
# N_DESCENT = 12          # ORIGINAL: rim start: steps toward the lowest-scoring neighbour (a step that re-probed nothing still
#                           counted, and the walk could bounce between two points: 2026-11-18 tips0 col0 gave up after 27)
# CHANGED 2026-11-18 (user: "make those changes to the search"): the downhill walk
#   - spends a budget of NEW probes (DESCENT_PROBES), never revisits a point it has stood on;
#   - uses the side torque as a direction hint: on 2026-11-11's centred runs the X / Y side torque points toward the centre
#     (Spearman -0.25 X / -0.66 Y vs offset from centre, n 249; 87 % of |side X| > 0.05 point the right way), so a
#     neighbour in the sign(side) direction gets SIDE_BONUS off its score when |side| >= SIDE_MIN;
#   - at a dead end (no neighbour lower than where it stands) probes the ring 2 lattice steps out (0.5 mm) and moves
#     there if anything is lower, else stops ("local minimum").
DESCENT_PROBES = 40      # new probes the downhill walk may spend
SIDE_MIN = 0.015         # N m: side torque that counts as a direction hint
SIDE_BONUS = 0.005       # N m off a neighbour's score per hinted axis it moves along


def flood(pr, a, out, upd, wx, wy):
    known = {}                                                # lattice (i, j) -> row
    key = lambda dx, dy: (round(dx / STEP), round(dy / STEP))  # noqa: E731
    if a.seed_run:
        with sqlite3.connect(CAL) as c:
            rid = c.execute("SELECT run_id FROM grid_probe_runs WHERE stamp=? AND rack=? AND col=?",
                            (a.seed_run, a.rack, a.col)).fetchone()
            rows = c.execute("SELECT off_dx, off_dy, land_dx, land_dy, score FROM grid_probe_points WHERE run_id=?",
                             (rid[0],)).fetchall() if rid else []
        for dx, dy, lx, ly, s in rows:
            if s is not None:
                known[key(dx, dy)] = {"off_dx": dx, "off_dy": dy, "land_dx": lx, "land_dy": ly, "score": s, "seed": 1}
        print(f"seeded {len(known)} points from {a.seed_run}", flush=True)
    new = [0]

    def probe(i, j):
        if (i, j) in known:
            return known[(i, j)]
        if new[0] >= MAX_PROBES:
            raise RuntimeError(f"MAX_PROBES ({MAX_PROBES}) reached")
        dx, dy = round(i * STEP, 3), round(j * STEP, 3)
        if abs(dx) > MAX_R or abs(dy) > MAX_R:
            return None
        new[0] += 1
        known[(i, j)] = pr.one(2, dx, dy)
        return known[(i, j)]

    clear = lambda r: r is not None and not math.isnan(r["score"]) and r["score"] < CLEAR_NM  # noqa: E731
    cur = key(a.start_dx, a.start_dy)
    seeds = [k for k, r in known.items() if clear(r)]
    if seeds:
        cur = min(seeds, key=lambda k: known[k]["score"])
    else:
        def hint(r):                                               # side torque points toward the centre
            hx = r.get("x_nm_d") if r else None
            hy = r.get("y_nm_d") if r else None
            sx = (1 if hx > 0 else -1) if hx is not None and not math.isnan(hx) and abs(hx) >= SIDE_MIN else 0
            sy = (1 if hy > 0 else -1) if hy is not None and not math.isnan(hy) and abs(hy) >= SIDE_MIN else 0
            return sx, sy

        def ring(c, rad):
            return [(c[0] + di, c[1] + dj) for di in range(-rad, rad + 1) for dj in range(-rad, rad + 1)
                    if max(abs(di), abs(dj)) == rad]

        stood = set()
        n0 = new[0]
        r = probe(*cur)
        while not clear(r):
            if new[0] - n0 >= DESCENT_PROBES:
                raise RuntimeError(f"no clear point found within {DESCENT_PROBES} new probes "
                                   f"(lowest {min(v['score'] for v in known.values() if v):.4f} N m)")
            stood.add(cur)
            hx, hy = hint(r)
            nb = [n for n in ring(cur, 1) if n not in stood]
            scored = [(probe(*n), n) for n in nb]
            scored = [(rr, n) for rr, n in scored if rr is not None and not math.isnan(rr["score"])]
            hit = [n for rr, n in scored if clear(rr)]
            if hit:
                cur = min(hit, key=lambda n: known[n]["score"])
                break
            adj = lambda rr, n: rr["score"] - SIDE_BONUS * (hx * (n[0] - cur[0]) + hy * (n[1] - cur[1]))  # noqa: E731
            best = min(scored, key=lambda t: adj(*t)) if scored else None
            how = f"side hint ({hx:+d},{hy:+d})"
            if best is None or best[0]["score"] >= r["score"]:        # dead end: look 0.5 mm out
                far = [(probe(*n), n) for n in ring(cur, 2) if n not in stood]
                far = [(rr, n) for rr, n in far if rr is not None and not math.isnan(rr["score"])]
                hit = [n for rr, n in far if clear(rr)]
                if hit:
                    cur = min(hit, key=lambda n: known[n]["score"])
                    break
                lower = [(rr, n) for rr, n in far if rr["score"] < r["score"]]
                if not lower:
                    raise RuntimeError(f"no clear point found: local minimum {r['score']:.4f} N m at "
                                       f"{cur[0] * STEP:+.2f}/{cur[1] * STEP:+.2f} (nothing lower within 0.5 mm)")
                best = min(lower, key=lambda t: adj(*t))
                how += ", dead end -> 0.5 mm ring"
            print(f"   walk: {cur[0] * STEP:+.2f}/{cur[1] * STEP:+.2f} ({r['score']:.4f}) -> "
                  f"{best[1][0] * STEP:+.2f}/{best[1][1] * STEP:+.2f} ({best[0]['score']:.4f}); {how}; "
                  f"{new[0] - n0} new probes", flush=True)
            cur, r = best[1], best[0]
    queue = [k for k, r in known.items() if clear(r)] or [cur]
    seen = set()
    while queue:                                                   # flood fill
        k = queue.pop(0)
        if k in seen:
            continue
        seen.add(k)
        for n in ((k[0] + 1, k[1]), (k[0] - 1, k[1]), (k[0], k[1] + 1), (k[0], k[1] - 1)):
            r = probe(*n)
            if clear(r) and n not in seen:
                queue.append(n)
    cl = [k for k, r in known.items() if clear(r)]
    ci = sorted(i for i, _ in cl)[len(cl) // 2]                    # middle column / row of the clear region
    cj = sorted(j for _, j in cl)[len(cl) // 2]
    edges = {}
    for name, axis, sign in (("+X", 0, 1), ("-X", 0, -1), ("+Y", 1, 1), ("-Y", 1, -1)):
        line = [k for k in cl if (k[1] == cj if axis == 0 else k[0] == ci)]
        if not line:
            continue
        last = max(line, key=lambda k: sign * k[axis])
        lo, hi = last[axis] * STEP, (last[axis] + sign) * STEP     # clear .. rim along this axis
        for _ in range(N_BISECT):
            mid = (lo + hi) / 2
            dx, dy = (mid, cj * STEP) if axis == 0 else (ci * STEP, mid)
            new[0] += 1
            r = pr.one(3, round(dx, 4), round(dy, 4))
            lo, hi = (mid, hi) if clear(r) else (lo, mid)
        edges[name] = (lo + hi) / 2
    cx = (edges["+X"] + edges["-X"]) / 2
    cy = (edges["+Y"] + edges["-Y"]) / 2
    pts = list(known.values()) + [r for r in pr.rows if r["grid"] == 3]
    plot(pts, os.path.join(out, "flood.png"), f"rack {a.rack} col {a.col} flood ({len(cl)} clear)", cx, cy)
    line = (f"rack {a.rack} col {a.col}: centre {cx:+.3f}/{cy:+.3f} mm from the waypoint -> X {wx + cx:.3f} Y {wy + cy:.3f}; "
            f"clear X {edges['-X']:+.3f}..{edges['+X']:+.3f} ({edges['+X'] - edges['-X']:.3f} wide), "
            f"Y {edges['-Y']:+.3f}..{edges['+Y']:+.3f} ({edges['+Y'] - edges['-Y']:.3f} wide); {len(cl)} clear lattice "
            f"points, {new[0]} new probes")
    print("RESULT " + line, flush=True)
    act("STAGE", "grid probe " + line)
    with open(os.path.join(out, "manifest.md"), "a", encoding="utf-8") as f:
        f.write(f"\n**Result:** {line}\n")
    upd.update(n_grids=0, center_dx=round(cx, 3), center_dy=round(cy, 3), n_low=len(cl), edge=0,
               min_score=min(known[k]["score"] for k in cl), suggested_x=round(wx + cx, 3), suggested_y=round(wy + cy, 3))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rack", type=int, default=1, choices=[0, 1])
    ap.add_argument("--col", type=int, default=0, choices=range(12))
    ap.add_argument("--start-dx", type=float, default=0.0, help="first grid centred this far from the waypoint (mm)")
    ap.add_argument("--start-dy", type=float, default=0.0)                                  # ADDED 2026-11-11
    ap.add_argument("--mode", choices=["flood", "grid"], default="flood")                    # ADDED 2026-11-11
    ap.add_argument("--seed-run", default=None, metavar="STAMP",
                    help="flood: reuse the probes of this earlier grid_probe run (same rack/col, same score band)")
    a = ap.parse_args()
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out = os.path.join(DATA, f"{stamp}_gridprobe")
    os.makedirs(out, exist_ok=True)
    bbox.RUN_BB = os.path.join(out, "blackbox.md")
    wx, wy, _ = deck_db.DeckLayout("TB").tip_column(a.rack, a.col)
    settings = {k: globals()[k] for k in ("HOVER_ZP", "PROBE_ZP", "PROBE_SPEED", "PROBE_TIMEOUT_S", "SCORE_ZP_LO",
                                          "SCORE_ZP_HI", "DWELL_S", "SPAN", "STEP", "LOW_BAND", "MAX_REGRIDS", "DIRECT", "PROBE_XY_TOL",
                                          "CLEAR_NM", "MAX_PROBES", "MAX_R", "N_BISECT")}
    why = os.environ.get("RIG_WHY", "(no RIG_WHY given)")
    db_init()
    run_id = db("INSERT INTO grid_probe_runs (stamp, rack, col, wp_x, wp_y, why, settings, t_start, t_end, stop_reason, "
                "n_points, n_grids) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (stamp, a.rack, a.col, wx, wy, why, json.dumps(settings), time.time(), 0.0, "running", 0, 0))
    with open(os.path.join(out, "manifest.md"), "w", encoding="utf-8") as f:
        f.write(f"# Grid probe {stamp}\n\nWhy: {why}\n\nrack {a.rack} col {a.col}, TB waypoint X {wx} Y {wy}\n\n"
                f"settings {json.dumps(settings)}\n\n")
    bbox.write(f"# Blackbox {stamp} grid probe\n\nsettings {json.dumps(settings)}\n")
    act("STAGE", f"grid probe start: rack {a.rack} col {a.col} (X {wx} Y {wy})")
    print(f"grid probe {stamp}: rack {a.rack} col {a.col} waypoint X {wx} Y {wy}", flush=True)
    sw.DIRECT_LANDING = dict(DIRECT)
    sw.XY_TOL = PROBE_XY_TOL                             # ADDED 2026-11-11 (latency): fewer re-landings; landing logged
    pr = Probe(run_id, stamp, wx, wy)
    upd = {"stop_reason": "done"}
    allpts = []
    try:
        sw.ensure_drives()
        set_tag(f"gridprobe/{stamp}/travel")
        sw.move({"ZP": 0.0}, 30.0)
        sw.precise_xy(wx, wy, "start (ZP 0)")
        sw.move({"ZP": 80.0}, 30.0)
        sw.move({"ZP": HOVER_ZP}, 5.0)
        cx0, cy0 = a.start_dx, a.start_dy                     # CHANGED 2026-11-11 (was 0, 0)
        if a.mode == "flood":                                  # ADDED 2026-11-11
            flood(pr, a, out, upd, wx, wy)
            return
        for g in range(1, MAX_REGRIDS + 2):
            pts = pr.grid(g, cx0, cy0)
            allpts += pts
            cx, cy, lo, low = centre(pts)
            n = int(round(SPAN / STEP))
            edge_x = {round(cx0 + i * STEP, 3) for i in (-n, n)}
            edge_y = {round(cy0 + i * STEP, 3) for i in (-n, n)}
            edge = any(p["off_dx"] in edge_x or p["off_dy"] in edge_y for p in low)
            msg = (f"grid {g} (around {cx0:+.2f}/{cy0:+.2f}): lowest {lo:.4f} N m, {len(low)} low points, centre "
                   f"{cx:+.3f}/{cy:+.3f}{' -- low points on the grid edge' if edge else ''}")
            print("## " + msg, flush=True)
            act("CENTRE", msg)
            plot(pts, os.path.join(out, f"grid{g}.png"), f"rack {a.rack} col {a.col} grid {g} ({stamp})", cx, cy)
            upd.update(n_grids=g, center_dx=round(cx, 3), center_dy=round(cy, 3), min_score=lo, n_low=len(low),
                       edge=int(edge), suggested_x=round(wx + cx, 3), suggested_y=round(wy + cy, 3))
            if not edge:
                break
            cx0, cy0 = round(cx / STEP) * STEP, round(cy / STEP) * STEP
        line = (f"rack {a.rack} col {a.col}: centre {upd['center_dx']:+.3f}/{upd['center_dy']:+.3f} mm from the waypoint "
                f"-> X {upd['suggested_x']:.3f} Y {upd['suggested_y']:.3f} ({upd['n_low']} low points, lowest "
                f"{upd['min_score']:.4f} N m{', ON THE GRID EDGE' if upd['edge'] else ''})")
        print("RESULT " + line, flush=True)
        act("STAGE", "grid probe " + line)
        with open(os.path.join(out, "manifest.md"), "a", encoding="utf-8") as f:
            f.write(f"\n**Result:** {line}\n")
    except BaseException as e:
        upd["stop_reason"] = f"aborted: {type(e).__name__}: {e}"
        print(upd["stop_reason"], flush=True)
        act("INCIDENT", f"grid probe {stamp}: {upd['stop_reason']}")
    finally:
        try:
            set_tag(None)
            sw.move({"ZP": 0.0}, 20.0)
        except BaseException as e2:
            print(f"ZP up failed: {e2}", flush=True)
        upd.update(t_end=time.time(), n_points=pr.k)
        db(f"UPDATE grid_probe_runs SET {', '.join(k + '=?' for k in upd)} WHERE run_id=?", (*upd.values(), run_id))
        if pr.rows:
            with open(os.path.join(out, "points.csv"), "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(pr.rows[0]))
                w.writeheader()
                w.writerows(pr.rows)
        print(f"done: {upd['stop_reason']}; {pr.k} probes -> {out}", flush=True)


if __name__ == "__main__":
    main()
