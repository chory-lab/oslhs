"""ADDED 2026-11-11 (user: "how clean are these grids can you plot a heatmap ... is the pattern fairly clear and like
cleanly elliptical"). 2x2 heatmap of the latest flood run per tip-rack corner (seed runs merged), with the clear/rim
boundary points (midway between a clear lattice point and a rim neighbour, plus the bisection edges) and a least-squares
ellipse fit through them. Reads calibration.sqlite grid_probe_*; writes the PNG and prints the fit."""
import math, os, sqlite3, sys
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Ellipse

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs.config import CAL_DB as CAL, RUNS_DIR  # (oslhs)
CLEAR, STEP = 0.015, 0.25
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(RUNS_DIR, "2026-11-11_gridprobe_corners", "corners_heatmap.png")


def load(c, rack, col):
    runs = c.execute("SELECT run_id, stamp, wp_x, wp_y, center_dx, center_dy FROM grid_probe_runs WHERE rack=? AND col=? "
                     "AND n_points > 0 ORDER BY t_start", (rack, col)).fetchall()
    flood = [r for r in runs if c.execute("SELECT n_grids FROM grid_probe_runs WHERE run_id=?", (r[0],)).fetchone()[0] == 0]
    last = flood[-1]
    pts = []
    for rid, _, wx, wy, _, _ in runs:                 # merge earlier runs at the same waypoint (seeded points)
        if abs(wx - last[2]) > 0.002 or abs(wy - last[3]) > 0.002:
            continue
        pts += c.execute("SELECT off_dx, off_dy, land_dx, land_dy, score, grid FROM grid_probe_points WHERE run_id=? AND "
                         "score IS NOT NULL", (rid,)).fetchall()
    return last, pts


def fit_ellipse(x, y):
    """General conic a x^2 + b xy + c y^2 + d x + e y = 1 -> centre, semi-axes, angle."""
    A = np.c_[x * x, x * y, y * y, x, y]
    a, b, c_, d, e = np.linalg.lstsq(A, np.ones_like(x), rcond=None)[0]
    M = np.array([[a, b / 2], [b / 2, c_]])
    ctr = np.linalg.solve(2 * M, [-d, -e])
    k = 1 + ctr @ M @ ctr
    w, v = np.linalg.eigh(M / k)
    if np.any(w <= 0):
        return None
    ax = 1 / np.sqrt(w)
    ang = math.degrees(math.atan2(v[1, 0], v[0, 0]))
    # residual: radial distance of each point from the ellipse
    res = []
    for px, py in zip(x, y):
        q = np.array([px, py]) - ctr
        r = np.linalg.norm(q)
        rr = 1 / math.sqrt((q @ (M / k) @ q) / (r * r))
        res.append(r - rr)
    return ctr, ax, ang, float(np.sqrt(np.mean(np.square(res))))


fig, axs = plt.subplots(2, 2, figsize=(11, 10.5))
fig.subplots_adjust(left=0.07, right=0.86, bottom=0.08, top=0.96, wspace=0.22, hspace=0.22)
with sqlite3.connect(CAL) as c:
    for ax, (rack, col) in zip(axs.flat, [(0, 0), (0, 11), (1, 0), (1, 11)]):
        (rid, stamp, wx, wy, cdx, cdy), pts = load(c, rack, col)
        lat = {}
        for dx, dy, lx, ly, s, g in pts:
            if g != 3:
                lat[(round(dx / STEP), round(dy / STEP))] = (lx, ly, s)
        bis = [(lx, ly, s) for dx, dy, lx, ly, s, g in pts if g == 3]
        sc = ax.scatter([v[0] for v in lat.values()], [v[1] for v in lat.values()], c=[v[2] for v in lat.values()],
                        cmap="Reds", vmin=0, vmax=0.055, s=330, marker="s", edgecolor="#52514e", lw=0.4)
        ax.scatter([v[0] for v in bis], [v[1] for v in bis], c=[v[2] for v in bis], cmap="Reds", vmin=0, vmax=0.055,
                   s=60, marker="o", edgecolor="#0b0b0b", lw=0.6)
        # boundary points: midpoints clear <-> rim along the lattice, bisection pairs
        bx, by = [], []
        for (i, j), (lx, ly, s) in lat.items():
            if s >= CLEAR:
                continue
            for n in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if n in lat and lat[n][2] >= CLEAR:
                    bx.append((lx + lat[n][0]) / 2); by.append((ly + lat[n][1]) / 2)
        f = fit_ellipse(np.array(bx), np.array(by)) if len(bx) >= 6 else None
        ax.scatter(bx, by, s=14, marker="x", color="#2a78d6", lw=1, label="clear/rim boundary (midpoints)")
        txt = f"{stamp}\n{len(lat)} lattice + {len(bis)} bisection (circles) probes"
        if f:
            ctr, axes_, ang, rms = f
            ax.add_patch(Ellipse(ctr, 2 * axes_[0], 2 * axes_[1], angle=ang, fill=False, color="#2a78d6", lw=1.6,
                                 label="least-squares ellipse through the boundary"))
            txt += (f"\nellipse ctr {ctr[0]:+.2f}/{ctr[1]:+.2f}, axes {2 * max(axes_):.2f} x {2 * min(axes_):.2f} mm,\n"
                    f"major axis {ang if axes_[0] > axes_[1] else ang + 90:.0f} deg")
            print(f"r{rack}c{col}: flood centre {cdx:+.3f}/{cdy:+.3f}; ellipse centre {ctr[0]:+.3f}/{ctr[1]:+.3f}, "
                  f"full axes {2 * axes_[0]:.2f}/{2 * axes_[1]:.2f} at {ang:.0f} deg, rms {rms:.3f} mm, {len(bx)} boundary pts")
        ax.plot([cdx], [cdy], marker="+", ms=16, mew=2, color="#0b0b0b", label="booked centre (flood edge midpoints)")
        ax.axhline(0, color="#a3a29f", lw=0.6); ax.axvline(0, color="#a3a29f", lw=0.6)
        ax.set_aspect("equal"); ax.set_xlim(-1.3, 2.0); ax.set_ylim(-1.9, 0.9)
        ax.set_title(f"tips{rack} col {col}   booked {cdx:+.2f}/{cdy:+.2f}" + (f", ellipse rms {f[3]:.3f} mm" if f else ""), loc="left", fontsize=9.5)
        ax.text(0.02, 0.02, txt, transform=ax.transAxes, fontsize=7.5, va="bottom", color="#52514e")
        ax.set_xlabel("X - old waypoint (mm)"); ax.set_ylabel("Y - old waypoint (mm)")
h, l = axs.flat[0].get_legend_handles_labels()
fig.legend(h, l, loc="lower center", ncol=3, fontsize=8.5, frameon=False)
fig.colorbar(sc, cax=fig.add_axes([0.89, 0.3, 0.018, 0.45]), label="mean ZP torque at ZP 91.2-91.55 (N m); clear < 0.015")
fig.savefig(OUT, dpi=120)
print(OUT)
