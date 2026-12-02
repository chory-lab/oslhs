"""Tip-rack autocalibration by shallow torque probes. ADDED 2026-11-11 (user: "capture this as like a script on the top
level of the repo like near jog server ... and documentation for using it"). Guide: tip_autocal.md.

For each tip-rack corner column (tips0 / tips1, col 0 / col 11) runs tests/grid_probe.py --mode flood (no tips on the
head; ZP never below 91.5, so no tip is picked up and nothing jams), prints the centre found for each, and with --book
writes the centres into log.db TB waypoints (tests/book_gridprobe_corners.py -> deck_db.save, log.db backed up first).
Columns 1-10 are interpolated from the corners by deck_db.DeckLayout.tip_column, so booking the 4 corners calibrates
every column.

Usage (system Python 3.11, flat server running, head empty, RIG_WHY set):
  py -3.11 tip_autocal.py                      # all 4 corners, report only
  py -3.11 tip_autocal.py --book               # all 4 corners, then write them to log.db
  py -3.11 tip_autocal.py r1c0 r1c11 --book    # some corners
  py -3.11 tip_autocal.py --book-only          # write the latest finished results without probing
  py -3.11 tip_autocal.py r1c11 --start r1c11=0.5,-0.75   # start the search off the waypoint
"""
import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ALL = ["r0c0", "r0c11", "r1c0", "r1c11"]


def run(args):
    print(">>", " ".join(args), flush=True)
    return subprocess.run([sys.executable, "-u", "-m", "oslhs.autocal." + args[0].removesuffix(".py")] + args[1:]).returncode  # (oslhs) was: cwd=tests


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corners", nargs="*", default=ALL, help="r<rack>c<col>, col 0 or 11 (default: all four)")
    ap.add_argument("--book", action="store_true", help="write the centres to log.db TB waypoints afterwards")
    ap.add_argument("--book-only", action="store_true", help="no probing; book the latest finished results")
    ap.add_argument("--start", nargs="+", default=[], metavar="rRcC=DX,DY",
                    help="start the search at this offset (mm) from the waypoint instead of 0,0")
    a = ap.parse_args()
    if not os.environ.get("RIG_WHY"):
        sys.exit('set RIG_WHY first, e.g.  $env:RIG_WHY = "tip rack autocalibration (<why>)"')
    starts = {}
    for s in a.start:
        k, v = s.split("=")
        starts[k] = [float(x) for x in v.split(",")]
    results = {}
    if not a.book_only:
        # ADDED 2026-11-18 RULE (2026-11-12, user: "make a new rule that has the shakers lock as the first step when the
        # run starts"): both shaker clamps locked before any probe moves the head
        pass  # (oslhs) removed: sys.path.insert(0, os.path.join(TESTS, "scale_cal"))
        from oslhs.motion.shakers import lock_shakers  # (oslhs) was: from gradient_scale1
        print("shakers", lock_shakers(), flush=True)
        for c in a.corners:
            m = re.fullmatch(r"r([01])c(0|11)", c)
            if not m:
                sys.exit(f"bad corner {c!r}: use r0c0 r0c11 r1c0 r1c11")
            dx, dy = starts.get(c, (0.0, 0.0))
            rc = run(["grid_probe.py", "--rack", m[1], "--col", m[2], "--start-dx", str(dx), "--start-dy", str(dy)])
            results[c] = "ok" if rc == 0 else f"FAILED (exit {rc})"
            if rc != 0:
                print(f"{c}: grid_probe failed (exit {rc}); stopping", flush=True)
                break
        print("probes:", results, flush=True)
    if a.book or a.book_only:
        if any(v != "ok" for v in results.values()):
            sys.exit("not booking: a probe failed (fix it, then --book-only to book the finished corners)")
        sys.exit(run(["book_gridprobe_corners.py"]))
    run(["book_gridprobe_corners.py", "--dry-run"])
    print("(report only; --book-only writes these to log.db)")


if __name__ == "__main__":
    main()
