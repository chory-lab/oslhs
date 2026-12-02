"""Autocalibration force maps (ADDED 2026-11-19, user: "It would be excellent to have autocalibration force heatmaps").

One panel per completed grid-probe run (calibration.sqlite grid_probe_runs / grid_probe_points): every probe at its
landed offset from the run's fitted centre, coloured by the ZP torque score (mean torque at ZP 91.2-91.55, N m:
~0 = nozzle inside the tip mouth, 0.03-0.06 = on the rim), arrows = side torque change at the bottom of the probe
(x_nm_d, y_nm_d: X/Y torque at the bottom minus before), clear threshold 0.015 N m outlined, fitted centre marked.
    py -3.11 plot_autocal_force_maps.py [out.png] [--arrows]
"""
import os
import sqlite3
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, Normalize
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs.config import CAL_DB as DB, PLOTS_DIR  # (oslhs)
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
ARROWS = "--arrows" in sys.argv   # side-torque arrows: noise-level at ZP 91.5 probes, off by default
OUT = ARGS[0] if ARGS else os.path.join(PLOTS_DIR, "autocal_force_maps.png")
CLEAR_NM = 0.015
# sequential blue ramp (dataviz reference palette, steps 100 -> 700)
SEQ = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
CMAP = LinearSegmentedColormap.from_list("seq_blue", SEQ)
INK, MUTED, GRID = "#1f1f1d", "#6b6a66", "#d9d8d4"

con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
runs = con.execute("select run_id, stamp, rack, col, wp_x, wp_y, center_dx, center_dy from grid_probe_runs "
                   "where stop_reason = 'done' and run_id >= 3 order by rack, col, stamp").fetchall()
pts = {r[0]: np.array(con.execute("select land_dx, land_dy, score, x_nm_d, y_nm_d from grid_probe_points "
                                  "where run_id = ? and score is not null", (r[0],)).fetchall(), dtype=float)
       for r in runs}
vmax = 0.06
norm = Normalize(0, vmax)
n = len(runs)
cols = 5
rows = int(np.ceil(n / cols))
fig, axs = plt.subplots(rows, cols, figsize=(3.6 * cols, 3.2 * rows + 0.8), squeeze=False)
for ax, (rid, stamp, rack, col, wx, wy, cdx, cdy) in zip(axs.flat, runs):
    p = pts[rid]
    x, y = p[:, 0] - cdx, p[:, 1] - cdy
    clear = p[:, 2] < CLEAR_NM
    from matplotlib.patches import Rectangle
    for xi, yi, sc, cl in zip(x, y, p[:, 2], clear):
        ax.add_patch(Rectangle((xi - 0.11, yi - 0.11), 0.22, 0.22, facecolor=CMAP(norm(min(sc, vmax))),
                               edgecolor=INK if cl else "none", lw=1.0))
    if ARROWS:
        ax.quiver(x, y, p[:, 3], p[:, 4], angles="xy", scale_units="xy", scale=0.05, width=0.008, color="#c2410c",
                  alpha=0.9, zorder=3)
    ax.plot(0, 0, marker="+", ms=14, mew=2, color=INK)
    ax.set_title(f"tips{rack} col {col}, {stamp[5:10]} {stamp[11:13]}:{stamp[13:15]}\n"
                 f"{len(p)} probes; centre {cdx:+.2f}/{cdy:+.2f} mm", fontsize=8.5, color=INK)
    ax.set_xlim(-1.3, 1.3)
    ax.set_ylim(-1.0, 1.0)
    ax.set_aspect("equal")
    ax.grid(True, color=GRID, lw=0.6)
    ax.tick_params(labelsize=7, colors=MUTED)
    for s in ax.spines.values():
        s.set_color(GRID)
for ax in axs.flat[n:]:
    ax.axis("off")
for ax in axs[-1]:
    ax.set_xlabel("X from fitted centre (mm)", fontsize=8, color=MUTED)
for ax in axs[:, 0]:
    ax.set_ylabel("Y from fitted centre (mm)", fontsize=8, color=MUTED)
cb = fig.colorbar(plt.cm.ScalarMappable(norm=norm, cmap=CMAP), ax=axs, shrink=0.6, pad=0.01)
cb.set_label("ZP torque score at ZP 91.2-91.55 (N m)", fontsize=9, color=INK)
cb.ax.axhline(CLEAR_NM, color=INK, lw=1.5)
fig.suptitle("Tip-rack autocalibration force maps\n"
             f"colour: ZP torque per probe (0.25 mm lattice, landed position); outlined: clear (< {CLEAR_NM} N m); "
             "+: fitted centre" + ("; arrows: X/Y side torque change (0.01 N m = 0.2 mm)" if ARROWS else ""), fontsize=10.5, color=INK, x=0.45)
os.makedirs(os.path.dirname(OUT), exist_ok=True)
fig.savefig(OUT, dpi=150, bbox_inches="tight", facecolor="white")
print(OUT)
