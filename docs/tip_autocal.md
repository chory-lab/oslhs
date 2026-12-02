# Tip-rack autocalibration (`tip_autocal.py`)

ADDED 2026-11-11. Finds the true centre of each tip-rack corner column by touch, then (optionally) books it into the
TB deck layout. About 3 minutes per corner, ~12 minutes for all four. No tips are picked up.

## Quick start

```powershell
cd C:\Users\ChoryLab\oslhs-protocol-testing\sandbox
$env:RIG_WHY = "tip rack autocalibration (<why>)"
py -3.11 tip_autocal.py              # probe all 4 corners, print the centres (log.db unchanged)
py -3.11 tip_autocal.py --book-only  # then write those results to log.db
# or in one go:
py -3.11 tip_autocal.py --book
```

Before you start:
- the flat server is running and the drives are referenced;
- the head is empty (no tips);
- both tip racks are full at the corner columns (col 0 and col 11);
- use the system Python 3.11 and launch long runs detached.

Other forms:
- `py -3.11 tip_autocal.py r1c0 r1c11 --book` runs only some corners (`r<rack>c<col>`, col 0 or 11).
- `--start r1c11=0.5,-0.75` starts the search off the waypoint. Use it when the waypoint is known to be far off; it
  saves the downhill walk.
- Columns 1-10 are interpolated linearly from col 0 and col 11 (`deck_db.DeckLayout.tip_column`), so booking the four
  corners re-calibrates every column.

## How it works

Each probe:
1. moves X/Y to a point at ZP 89.5;
2. lowers ZP to 91.5 (2 mm) at 2 mm/s and holds 0.4 s;
3. goes back up.

The score is the mean ZP torque over ZP 91.2-91.55, the end of the descent plus the hold. The nozzle never goes
below 91.5: the rim jam is at 92.6+ and the tip collar at ~93.3, so a probe can't jam or pick up a tip.

| | score (N·m) |
|---|---|
| clear (nozzle inside the tip mouth) | ~0 ± 0.007 |
| on the rim | 0.03-0.06 |
| threshold (`CLEAR_NM`) | 0.015 |

The search ("minesweeper" flood fill on a 0.25 mm lattice):
1. **Find a clear point.** Start at the waypoint (or `--start`). If that is on the rim, walk toward the
   lowest-scoring neighbour until a point reads clear.
2. **Flood fill.** Probe the 4 neighbours of every clear point until the clear region is closed by rim points on
   every side.
3. **Refine the edges.** Along the middle row and column of the region, bisect each edge twice (to ~0.06 mm).
4. **Centre** = midpoint of the ±X edges, midpoint of the ±Y edges.

Caps: 80 new probes, 2 mm from the waypoint. Earlier probes of the same column can be reused with
`tests/grid_probe.py --seed-run <stamp>`.

## Files and data

| What | Where |
|---|---|
| Wrapper (corners, booking) | `sandbox/tip_autocal.py` |
| One column's probe | `tests/grid_probe.py --rack R --col C [--mode flood\|grid] [--start-dx --start-dy] [--seed-run STAMP]` |
| Booking into log.db | `tests/book_gridprobe_corners.py [--dry-run]`: latest finished flood run per corner, X/Y only (ZP kept), via `deck_db.save`; backs up log.db to `sandbox/local/backups/` first; skips a corner whose waypoint changed since its run |
| Heatmap of the 4 corners | `tests/plot_gridprobe_corners.py [out.png]` (boundary points + ellipse fit) |
| Per-run folder | `tests/scale_cal/data/<stamp>_gridprobe/` (manifest.md, blackbox.md, points.csv, flood.png) |
| Database | `calibration.sqlite` `grid_probe_runs` (one row per column; `suggested_x/y` = the centre) and `grid_probe_points` (one row per probe); motion-recorder tags `gridprobe/<stamp>/g<grid>/k<k>/{xy,probe,up}` |

## Reading the result

Each run prints a line like:
`RESULT rack 1 col 0: centre +0.750/-0.812 mm from the waypoint -> X 257.490 Y 9.627; clear X -0.031..+1.531 (1.562 wide), Y -1.281..-0.344 (0.938 wide)`.

- The clear window is elongated in X: about 1.6-1.8 mm in X and 0.7-1.0 mm in Y on every corner. The likely cause is
  that the X axis gives way when the nozzle touches the rim on an X side (the same X compliance as the +X push during
  seating), so less force reaches ZP. The window is still symmetric, so the X centre holds.
- The probe is more sensitive than a pickup: light rim contact reads as "rim" here, while a real pickup can still
  seat at that offset. The centre is the safest point, not the only one that works.
- If a corner's clear region looks irregular (2026-11-11: tips0 col 11, ellipse rms 0.22 mm against 0.06-0.10
  elsewhere), check the heatmap. One tip in the column may be tilted.

## First results (2026-11-11)

Centres relative to the waypoints at that time:

| corner | centre (mm) | booked X / Y |
|---|---|---|
| tips0 col0 | +0.00 / -0.06 | 106.849 / 10.097 |
| tips0 col11 | +0.03 / -0.44 | 205.400 / 9.961 |
| tips1 col0 | +0.75 / -0.81 | 257.490 / 9.627 |
| tips1 col11 | +0.50 / -0.75 | 355.850 / 9.689 |

- The user's eyeballed jogs (saved above the rim) were short by +0.5 to +0.75 X and high by +0.3 to +0.8 Y on every
  corner.
- Column pitch: rack 0 8.959 mm, rack 1 8.942 mm (nominal 9.000; -0.45 / -0.65 %).
- Y across a rack: rack 0 -0.14 mm, rack 1 +0.06 mm.
- Rack 1 sits 0.27-0.47 mm lower in Y than rack 0.
