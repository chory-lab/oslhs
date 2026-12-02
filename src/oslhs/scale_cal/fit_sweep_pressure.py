"""Fit the sweep_pressure.py run (ADDED 2026-11-18): per-channel single-shot lines per pressure, the all-8 factor per
pressure, pressure scaling, tip-set effects, leak (re-computed from the raw readings) and drip.

    py -3.11 fit_sweep_pressure.py data/<stamp>_sweep_pressure
Writes models/sweep_pressure_fit_<stamp>.json and plots/<stamp>_*.png; prints a summary.

Single model, per channel c and pressure P:   V = Q_cP * (t - t0_cP)      (V blank-offset corrected, t = fired ms)
All-8 model per pressure P:   total = k_P * sum_c Q_cP * (t_c - t0_cP)    (single lines as the reference; k = all-8 factor)
Leak: tips held submerged after the valves close; the scale lags ~1.5 s, so the hold is read from te + 4 s to te + 9.5 s
(te = valve close = lift start - hold), as a slope, reported per tip over the 10 s hold.
"""
import csv
import glob
import json
import os
import sqlite3
import statistics as st
import sys

import numpy as np

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
MOTION = None  # (oslhs) was hard-coded to 2026-11-18; now the run date (main)


def load(d):
    rows = list(csv.DictReader(open(os.path.join(d, "shots.csv"))))
    for r in rows:
        for k in r:
            if k not in ("kind",) and r[k] != "":
                r[k] = float(r[k])
    return rows


def readings(d):
    out = []
    for f in glob.glob(os.path.join(d, "block*", "readings.csv")):
        for r in csv.reader(open(f)):
            if r and r[0][:1].isdigit():
                out.append((float(r[0]), float(r[1])))
    out.sort()
    return np.array(out)


def linfit(x, y):
    A = np.vstack([x, np.ones_like(x)]).T
    (a, b), res, *_ = np.linalg.lstsq(A, y, rcond=None)
    pred = A @ [a, b]
    resid = y - pred
    n = len(x)
    s = float(np.sqrt((resid ** 2).sum() / max(n - 2, 1)))
    sa = s / np.sqrt(((x - x.mean()) ** 2).sum())
    return float(a), float(b), s, float(sa)


def main():
    d = sys.argv[1] if os.path.isabs(sys.argv[1]) or os.path.isdir(sys.argv[1]) else os.path.join(config.RUNS_DIR, os.path.basename(sys.argv[1]))
    stamp = os.path.basename(os.path.normpath(d)).replace("_sweep_pressure", "")
    rows = load(d)
    plan = json.load(open(os.path.join(d, "plan.json")))
    P = plan["pressures"]
    blanks = np.array([r["measured_ul"] for r in rows if r["kind"] == "B"])
    off = float(blanks.mean())
    out = {"run": d, "blank": {"n": len(blanks), "offset_ul": off, "sd_ul": float(blanks.std(ddof=1))}}

    # ---- singles
    single = {}
    for p in P:
        single[p] = {}
        for c in range(8):
            S = [r for r in rows if r["kind"] == "S" and r["pressure"] == p and int(r["channel"]) == c + 1]
            t = np.array([r[f"ot{c + 1}_ms"] for r in S])
            v = np.array([r["measured_ul"] for r in S]) - off
            q, b, s, sq = linfit(t, v)
            lv = {}
            for r, vv in zip(S, v):
                lv.setdefault(int(r["nominal_ul"]), []).append(float(vv))
            single[p][c] = {"n": len(S), "q_ul_per_ms": q, "q_se": sq, "t0_ms": -b / q, "resid_sd_ul": s,
                            "by_level": {k: [round(float(np.mean(x)), 1), round(float(np.std(x, ddof=1)), 1) if len(x) > 1 else None]
                                         for k, x in sorted(lv.items())},
                            "by_block": {int(bk): round(float(np.mean([vv - (q * r[f"ot{c + 1}_ms"] + b) for r, vv in zip(S, v) if r["block"] == bk])), 1)
                                         for bk in sorted({r["block"] for r in S})}}
    out["single"] = {str(p): {str(c + 1): single[p][c] for c in range(8)} for p in P}

    # ---- all-8 factor
    multi = {}
    for p in P:
        M = [r for r in rows if r["kind"] == "M" and r["pressure"] == p]
        pred = np.array([sum(single[p][c]["q_ul_per_ms"] * (r[f"ot{c + 1}_ms"] - single[p][c]["t0_ms"]) for c in range(8)) for r in M])
        meas = np.array([r["measured_ul"] for r in M]) - 8 * off
        nom = np.array([r["nominal_ul"] for r in M])
        k = float((pred * meas).sum() / (pred ** 2).sum())
        res = meas - k * pred
        s = float(np.sqrt((res ** 2).sum() / (len(M) - 1)))
        multi[p] = {"n": len(M), "k": k, "k_se": s / float(np.sqrt((pred ** 2).sum())), "resid_sd_ul": s,
                    "measured_over_nominal": float(meas.sum() / nom.sum()),
                    "by_block": {int(bk): round(float(np.mean([m / (k * pr) for r, m, pr in zip(M, meas, pred) if r["block"] == bk])), 3)
                                 for bk in sorted({r["block"] for r in M})},
                    "shots": [[float(a), float(b), float(c)] for a, b, c in zip(nom, pred, meas)]}
    out["all8"] = {str(p): multi[p] for p in P}

    # ---- pressure scaling (single Q relative to -20)
    out["q_ratio_vs_20"] = {str(p): {str(c + 1): single[p][c]["q_ul_per_ms"] / single[-20][c]["q_ul_per_ms"] for c in range(8)} for p in P}

    # ---- drip + leak
    R = readings(d)
    con = sqlite3.connect(config.motion_db(stamp[:10]))
    lifts = con.execute("select t_start from ops where axis='ZP' and target_mm < 10 and t_start > ? order by t_start",
                        (R[0, 0],)).fetchall()
    lifts = np.array([x[0] for x in lifts])
    hold = plan["leak_hold_s"]
    leak, drip = {}, {}
    for r in rows:
        if r["kind"] == "DRIP":
            drip.setdefault(r["pressure"], []).append(r["drip_ul"] / 8)
        if r["kind"] == "LEAK":
            lf = lifts[lifts < r["t"]]
            ls = lf[-1]
            te = ls - hold
            m = (R[:, 0] >= te + 4.0) & (R[:, 0] <= te + hold - 0.5)
            a, b, s, _ = linfit(R[m, 0] - te, R[m, 1])
            leak.setdefault(r["pressure"], []).append({"block": int(r["block"]), "drawn_ul": r["measured_ul"],
                                                         "leak_ul_per_tip_10s": a * 1000 / 0.997 * hold / 8,
                                                         "n_readings": int(m.sum())})
    out["drip_ul_per_tip_30s"] = {str(p): v for p, v in drip.items()}
    out["leak"] = {str(p): v for p, v in leak.items()}

    mf = os.path.join(config.MODELS_DIR, f"sweep_pressure_fit_{stamp}.json")
    json.dump(out, open(mf, "w"), indent=1)

    # ---- summary
    print(f"blanks n={len(blanks)} offset {off:+.1f} uL, sd {blanks.std(ddof=1):.1f} uL")
    for p in P:
        print(f"\n{p} mbar single (Q uL/ms +-se, t0 ms, resid sd uL):")
        for c in range(8):
            s_ = single[p][c]
            print(f"  ch{c + 1}: Q {s_['q_ul_per_ms']:.4f} +-{s_['q_se']:.4f}  t0 {s_['t0_ms']:6.1f}  sd {s_['resid_sd_ul']:5.1f}  "
                  f"levels {s_['by_level']}  block resid {s_['by_block']}")
        m = multi[p]
        print(f"  all-8: k {m['k']:.3f} +-{m['k_se']:.3f}, resid sd {m['resid_sd_ul']:.1f} uL, measured/nominal {m['measured_over_nominal']:.3f}, by block {m['by_block']}")
        print("  Q ratio vs -20: " + " ".join(f"{out['q_ratio_vs_20'][str(p)][str(c + 1)]:.2f}" for c in range(8)))
        print(f"  drip uL/tip/30 s: {[round(x, 2) for x in drip.get(p, [])]}")
        print(f"  leak uL/tip/10 s submerged: {[round(x['leak_ul_per_tip_10s'], 2) for x in leak.get(p, [])]} (blocks {[x['block'] for x in leak.get(p, [])]})")
    print(f"\n-> {mf}")


if __name__ == "__main__":
    main()
