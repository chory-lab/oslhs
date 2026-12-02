"""
Fit of a sweep_1v8.py run (ADDED 2026-11-14, user: per-channel f(t) = V at -20 mbar from the scale, single channel and
multi-channel, accounting for scale noise).

Inputs: data/<run>/sweep_shots.csv (+ plan.json for the skipped channels).
Noise model from the run's blanks (kind B, sign = "aspirated"): offset = mean of the blanks, sd = their sd. The first
start blank is reported but left out (it follows the idle period; every run's first blank read -20..-29 uL).
  single (S): V_meas - offset = Q_c * (t - t0_c) per channel, least squares; per-level means +- se;
              R2 of the shots and of the level means; compared with the booked M2 refit time for the same volume
  multi (M):  total_meas - offset = sum_c k * V1_c(t_c)  (one shared factor k), and
              total_meas - offset = sum_c k_c * V1_c(t_c) (per-channel factors, least squares, se from the residuals)
              V1_c = the single-channel fit; k < 1 = channels draw less when the others are open
Writes models/sweep_fit_<run>.json and plots/sweep_fit_<run>.png.

    python fit_sweep_1v8.py [data/<run dir>]       (default: newest *_sweep_1v8 with shots)
"""
import glob
import json
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))


def pick_run():
    for d in sorted(glob.glob(os.path.join(config.RUNS_DIR, "*_sweep_1v8")), reverse=True):
        f = os.path.join(d, "sweep_shots.csv")
        if os.path.exists(f) and (pd.read_csv(f).kind == "S").any():
            return d
    sys.exit("no sweep_1v8 run with shots")


def m2_v(m2, c, t, p=20.0):
    th = m2["params"]
    a, b = th[f"a{c + 1}"], th["b"]
    dp = max(p - th["Pc"], 0.0)
    q = (-a + np.sqrt(a * a + 4 * b * dp)) / (2 * b)
    return q * (np.asarray(t, float) - th["t0"]), q


def main():
    d = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else pick_run()
    run = os.path.basename(d)
    plan = json.load(open(os.path.join(d, "plan.json")))
    skip = {c - 1 for c in plan.get("skip_channels", [])}
    use = [c for c in range(8) if c not in skip]
    m2 = plan["m2"]
    s = pd.read_csv(os.path.join(d, "sweep_shots.csv"))
    B = s[s.kind == "B"].measured_ul.values
    Bf = B[1:] if len(B) > 1 else B
    off, sd_b = float(np.mean(Bf)), float(np.std(Bf, ddof=1)) if len(Bf) > 1 else float("nan")
    out = dict(run=run, skip_channels=sorted(c + 1 for c in skip), n_blanks=int(len(B)),
               blank_first_ul=float(B[0]) if len(B) else None, blank_offset_ul=round(off, 2),
               blank_sd_ul=round(sd_b, 2), blanks_ul=[round(float(x), 1) for x in B],
               note="measured volumes have the blank offset subtracted; offset sign = apparent aspirate with no valve",
               single={}, multi={})
    S = s[(s.kind == "S") & s.channel.isin([c + 1 for c in use])].copy()
    S["ot"] = [r[f"ot{int(r.channel)}_ms"] for _, r in S.iterrows()]
    S["v"] = S.measured_ul - off
    fits = {}
    for c in use:
        g = S[S.channel == c + 1]
        if len(g) < 3:
            continue
        A = np.polyfit(g.ot, g.v, 1)
        r = g.v - np.polyval(A, g.ot)
        lv = g.groupby("nominal_ul").agg(t=("ot", "median"), v=("v", "mean"), sd=("v", "std"), n=("v", "size"))
        rl = lv.v - np.polyval(A, lv.t)
        m2v, q2 = m2_v(m2, c, lv.t)
        fits[c] = A
        out["single"][str(c + 1)] = dict(
            n=int(len(g)), q_ul_per_ms=round(A[0], 4), t0_ms=round(-A[1] / A[0], 1), intercept_ul=round(A[1], 2),
            r2_shots=round(1 - r.var() / g.v.var(), 3), resid_sd_ul=round(r.std(ddof=2), 1),
            r2_level_means=round(1 - rl.var() / lv.v.var(), 3) if len(lv) > 2 else None,
            m2_q_ul_per_ms=round(float(q2), 4), ratio_to_m2=round(float(A[0] / q2), 3),
            levels={f"{k:g}": dict(t_ms=float(x.t), mean_ul=round(x.v, 1), sd_ul=round(x.sd, 1) if x.n > 1 else None,
                                   n=int(x.n), m2_ul=round(float(mv), 1))
                    for (k, x), mv in zip(lv.iterrows(), m2v)})
    M = s[s.kind == "M"].copy()
    if len(M) and fits:
        X = np.array([[np.polyval(fits[c], r[f"ot{c + 1}_ms"]) for c in use if c in fits] for _, r in M.iterrows()])
        y = (M.measured_ul - off).values
        k1 = float((X.sum(1) @ y) / (X.sum(1) @ X.sum(1)))
        r1 = y - k1 * X.sum(1)
        out["multi"]["n_shots"] = int(len(M))
        out["multi"]["n_open"] = int(M.n_open.iloc[0])
        out["multi"]["shared_k"] = round(k1, 4)
        out["multi"]["shared_resid_sd_ul"] = round(float(r1.std(ddof=1)), 1)
        if len(M) > X.shape[1] + 2:
            kc, *_ = np.linalg.lstsq(X, y, rcond=None)
            rc = y - X @ kc
            s2 = rc @ rc / (len(y) - X.shape[1])
            se = np.sqrt(np.diag(s2 * np.linalg.inv(X.T @ X)))
            out["multi"]["per_channel_k"] = {str(c + 1): dict(k=round(float(k), 3), se=round(float(e), 3))
                                             for c, k, e in zip([c for c in use if c in fits], kc, se)}
            out["multi"]["per_channel_resid_sd_ul"] = round(float(np.sqrt(s2)), 1)
    os.makedirs(config.MODELS_DIR, exist_ok=True)
    os.makedirs(config.PLOTS_DIR, exist_ok=True)
    mf = os.path.join(config.MODELS_DIR, f"sweep_fit_{run}.json")
    json.dump(out, open(mf, "w"), indent=1)
    # plot
    n = len(fits)
    fig, ax = plt.subplots(2, 4, figsize=(17, 8))
    for i, c in enumerate(fits):
        a = ax.flat[i]
        g = S[S.channel == c + 1]
        a.scatter(g.ot, g.v, s=12, alpha=0.6, label="shots")
        lv = g.groupby("nominal_ul").agg(t=("ot", "median"), v=("v", "mean"), n=("v", "size"), sd=("v", "std"))
        a.errorbar(lv.t, lv.v, yerr=lv.sd / np.sqrt(lv.n), fmt="o", color="k", ms=4, label="level mean +- se")
        tt = np.linspace(0, g.ot.max() * 1.05, 50)
        a.plot(tt, np.polyval(fits[c], tt), "r-", label="fit")
        a.plot(tt, m2_v(m2, c, tt)[0], "g--", label="M2 refit")
        f = out["single"][str(c + 1)]
        a.set_title(f"ch{c + 1}: V={f['q_ul_per_ms']:.3f}(t-{f['t0_ms']:.0f}) R2 {f['r2_shots']:.2f} / means "
                    f"{f['r2_level_means']}", fontsize=9)
        a.set_xlabel("opening time ms")
        a.set_ylabel("uL (blank offset removed)")
        if i == 0:
            a.legend(fontsize=7)
    if len(M) and fits:
        a = ax.flat[n] if n < 8 else ax.flat[7]
        pred = k1 * X.sum(1)
        a.scatter(X.sum(1), y, s=14)
        lim = [0, max(X.sum(1).max(), y.max()) * 1.05]
        a.plot(lim, lim, "k:", lw=0.8, label="= single-channel sum")
        a.plot(lim, [k1 * x for x in lim], "r-", label=f"k = {k1:.3f}")
        a.set_title(f"{out['multi']['n_open']}-open shots: measured vs sum of single fits", fontsize=9)
        a.set_xlabel("sum of single-channel predictions uL")
        a.set_ylabel("measured total uL")
        a.legend(fontsize=7)
    for j in range(n + 1, 8):
        ax.flat[j].axis("off")
    fig.suptitle(f"{run}: blank offset {off:+.1f} uL, blank sd {sd_b:.1f} uL ({len(Bf)} blanks)")
    fig.tight_layout()
    pf = os.path.join(config.PLOTS_DIR, f"sweep_fit_{run}.png")
    fig.savefig(pf, dpi=95)
    print(json.dumps({k: v for k, v in out.items() if k not in ("single",)}, indent=1))
    for c, f in out["single"].items():
        print(f"ch{c}: n {f['n']}, V = {f['q_ul_per_ms']:.4f}*(t - {f['t0_ms']}) R2 shots {f['r2_shots']}, "
              f"means {f['r2_level_means']}, resid sd {f['resid_sd_ul']} uL, Q vs M2 x{f['ratio_to_m2']}")
    print("wrote", mf, pf)


if __name__ == "__main__":
    main()
