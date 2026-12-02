"""
Physics-based aspiration model, fitted to the existing calibration data (read-only on calibration.sqlite).

Every aspirate in the DB is one 8-channel shot: valve opening times OT_ch (ms) at a supply pressure P (mbar), and
one scale reading V_meas (uL, total for all channels). Each model predicts V_pred = sum_ch V_ch(OT_ch, P) and is
fitted by least squares on V_pred - V_meas (soft-L1 loss, 30 uL scale, so a few bad shots don't steer the fit).

Models (Q = flow per channel in uL/ms, dP = |P| in mbar, t = OT in ms):

  B0  per-pressure linear   V_ch = s_ch,P * t                          (what the campaign fits now: 8 slopes per
                                                                        pressure; cannot predict an unseen pressure)
  B1  power law             V_ch = k_ch * dP^n * t                     (empirical, 8 k + shared n)
  M1  Stokes + threshold    Q_ch = (dP - Pc) / a_ch                    (low-Re slippery-drop regime: flow is linear in
                            V_ch = Q_ch * max(t - t0, 0)                the pressure above a capillary/hydrostatic
                                                                        threshold Pc; a_ch = viscous resistance;
                                                                        t0 = valve dead time)
  M2  M1 + inertial loss    dP - Pc = a_ch Q + b Q^2                   (b Q^2 = orifice / entrance loss, rho/(2 Cd^2 A^2);
                            Q = 2 (dP - Pc) / (a_ch + sqrt(a_ch^2 + 4 b (dP - Pc)))     needed once Re >> 1)
  M3  M1 + rising column    dV/dt = (dP - Pc - beta V) / a_ch          (the column of liquid drawn into the tip pushes
                            V = (dP - Pc)/beta * (1 - exp(-beta (t - t0) / a_ch))       back by rho g h(V) ~ beta V)
  M4  M2 + rising column    dP - Pc - beta V = a_ch Q + b Q^2, integrated numerically (RK2, 10 ms steps)

  M5  M2 + shared supply   dP - Pc - R_s * sum(Q of the open channels) = a_ch Q + b Q^2
                            (the supply pressure sags with the total flow, so a channel draws more when fewer are
                            open -- user-confirmed 2026-10-12). Solved per shot piecewise between valve closings
                            (fixed-point on the total flow in each piece).

Tests: fit on all four pressures; leave-one-pressure-out (fit three, predict the fourth); and a learning curve for
-10 mbar: physics model fitted on -20/-50/-100 plus the first N shots of -10, vs B0 fitted on the same N shots,
both scored on the remaining -10 shots.

    python hydro_model.py            -> results/<stamp>_hydro_model/ (report.json, *.png); prints a summary
"""

import json
import os
import sqlite3
import time

import numpy as np
from scipy.optimize import least_squares, nnls

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs.config import CAL_DB as DB  # (oslhs)
PRESSURES = (-10, -20, -50, -100)
BAD_TIP_SETS = (0, 2, 5, 6)          # calibration_ok = 0 in tip_sets (leaking / hold tests only / hand-seated)
LABEL_OK = ("adaptive_", "reference", "dripcheck", "single_ch", "single", "validate_", "newtips_random",
            "tipcheck_random", "all8", "grad_ch")         # grad_ch: gradient.py single-channel aspirates
LOSS_SCALE = 30.0


def load():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = con.execute(
        "select t.run_dir, t.trial, t.label, t.pressure_mbar, t.ot0,t.ot1,t.ot2,t.ot3,t.ot4,t.ot5,t.ot6,t.ot7, "
        "t.volume_ul, t.t_start, r.tip_set_id from trials t join runs r using(run_dir) "
        "where t.kind='aspirate' and t.volume_ul is not null order by t.t_start").fetchall()
    keep = [r for r in rows if r[3] in PRESSURES and r[14] not in BAD_TIP_SETS
            and r[2] and r[2].startswith(LABEL_OK) and not r[2].startswith("warmup")]
    P = np.array([abs(r[3]) for r in keep], float)
    OT = np.array([[r[4 + c] or 0 for c in range(8)] for r in keep], float)
    V = np.array([r[12] for r in keep], float)
    ok = (OT.sum(1) > 0) & (V > -20)
    return P[ok], OT[ok], V[ok], [k for k, o in zip(keep, ok) if o]


# ---------------------------------------------------------------- models: predict(params, P, OT) -> V_total
def q_m2(dp, a, b):
    """Positive root of a Q + b Q^2 = dp (dp >= 0), written in the cancellation-free form."""
    return 2 * dp / (a + np.sqrt(a * a + 4 * b * dp))


def v_ch(model, th, P, OT):
    dP = P[:, None]
    if model == "B1":
        k, n = th[:8], th[8]
        return k * 1e-3 * dP ** n * OT
    a, pc, t0 = th[:8], th[8], th[9]
    ex = np.clip(dP - pc, 0, None)
    t = np.clip(OT - t0, 0, None) * (OT > 0)
    if model == "M1":
        return ex / a * t
    if model == "M2":
        return q_m2(ex, a, th[10]) * t
    if model == "M3":
        beta = th[10]
        return ex / beta * (1 - np.exp(-beta * t / a))
    if model == "M5":
        b, rs = th[10], th[11]
        on = t > 0
        ts = np.sort(t, axis=1)
        v = np.zeros_like(t)
        prev = np.zeros((len(P), 1))
        for k in range(8):
            cur = ts[:, k:k + 1]
            dur = np.clip(cur - prev, 0, None)
            open_ = on & (t > prev)                          # channels still open in (prev, cur]
            qt = np.zeros((len(P), 1))
            for _ in range(25):                              # damped fixed point on the total flow
                q = q_m2(np.clip(dP - pc - rs * qt, 0, None), a, b) * open_
                qt = 0.5 * qt + 0.5 * q.sum(1, keepdims=True)
            v += q * dur
            prev = np.maximum(prev, cur)
        return v
    if model == "M4":
        b, beta = th[10], th[11]
        v = np.zeros_like(OT)
        dt, tmax = 20.0, t.max()
        s = 0.0
        while s < tmax:
            h = np.clip(t - s, 0, dt)                       # each channel stops at its own opening time
            f = lambda vv: q_m2(np.clip(dP - pc - beta * vv, 0, None), a, b)
            k1 = f(v)
            k2 = f(v + h * k1)
            v = v + h * 0.5 * (k1 + k2)
            s += dt
        return v
    raise ValueError(model)


def predict(model, th, P, OT):
    return v_ch(model, th, P, OT).sum(1)


START = {"B1": ([30.0] * 8 + [0.7], [1e-3] * 8 + [0.2], [1e4] * 8 + [1.5]),
         "M1": ([60.0] * 8 + [2.0, 10.0], [1.0] * 8 + [-20.0, -100.0], [1e5] * 8 + [9.0, 300.0]),
         "M2": ([40.0] * 8 + [2.0, 10.0, 200.0], [0.1] * 8 + [-20.0, -100.0, 0.0], [1e5] * 8 + [9.0, 300.0, 1e6]),
         "M3": ([60.0] * 8 + [2.0, 10.0, 0.01], [1.0] * 8 + [-20.0, -100.0, 0.0], [1e5] * 8 + [9.0, 300.0, 1.0]),
         "M5": ([40.0] * 8 + [2.0, 10.0, 200.0, 2.0], [0.1] * 8 + [-20.0, -100.0, 0.0, 0.0],
                [1e5] * 8 + [9.0, 300.0, 1e6, 200.0]),
         "M4": ([40.0] * 8 + [2.0, 10.0, 200.0, 0.01], [0.1] * 8 + [-20.0, -100.0, 0.0, 0.0],
                [1e5] * 8 + [9.0, 300.0, 1e6, 1.0])}
NAMES = {"B1": [f"k{c + 1}" for c in range(8)] + ["n"],
         "M1": [f"a{c + 1}" for c in range(8)] + ["Pc", "t0"],
         "M2": [f"a{c + 1}" for c in range(8)] + ["Pc", "t0", "b"],
         "M3": [f"a{c + 1}" for c in range(8)] + ["Pc", "t0", "beta"],
         "M4": [f"a{c + 1}" for c in range(8)] + ["Pc", "t0", "b", "beta"],
         "M5": [f"a{c + 1}" for c in range(8)] + ["Pc", "t0", "b", "Rs"]}


def fit(model, P, OT, V, x0=None):
    s0, lo, hi = START[model]
    r = least_squares(lambda th: predict(model, th, P, OT) - V, x0 if x0 is not None else s0, bounds=(lo, hi),
                      loss="soft_l1", f_scale=LOSS_SCALE, x_scale="jac", max_nfev=4000)
    return r.x


def fit_b0(P, OT, V):
    """Per-pressure, per-channel slopes through the origin (non-negative), as the campaign does."""
    return {p: nnls(OT[P == p], V[P == p])[0] for p in np.unique(P)}


def pred_b0(sl, P, OT):
    return np.array([OT[i] @ sl[P[i]] for i in range(len(P))])


def score(pred, V):
    e = pred - V
    return {"n": int(len(V)), "rmse_ul": round(float(np.sqrt(np.mean(e ** 2))), 1),
            "mad_ul": round(float(np.median(np.abs(e))), 1),
            "bias_pct": round(float(100 * e.sum() / V.sum()), 2)}


def main():
    P, OT, V, rows = load()
    out = os.path.join(config.RUNS_DIR, time.strftime("%Y-%m-%d_%H%M%S") + "_hydro_model")
    os.makedirs(out, exist_ok=True)
    rep = {"data": {int(p): int((P == p).sum()) for p in np.unique(P)}, "fits": {}, "lopo": {}, "learning_m10": {}}
    print("shots per |P|:", rep["data"])
    models = ["B1", "M1", "M2", "M3", "M4"]

    # 1. all pressures
    sl = fit_b0(P, OT, V)
    rep["fits"]["B0"] = {"params_per_pressure": {int(p): [round(x * 100, 2) for x in s] for p, s in sl.items()},
                         "units": "uL per 100 ms", "all": score(pred_b0(sl, P, OT), V),
                         "by_p": {int(p): score(pred_b0(sl, P[P == p], OT[P == p]), V[P == p]) for p in sl}}
    th_all = {}
    for m in models:
        th = fit(m, P, OT, V)
        th_all[m] = th
        pr = predict(m, th, P, OT)
        rep["fits"][m] = {"params": dict(zip(NAMES[m], [round(float(x), 4) for x in th])), "n_params": len(th),
                          "all": score(pr, V), "by_p": {int(p): score(pr[P == p], V[P == p]) for p in np.unique(P)}}
        print(f"{m}: {rep['fits'][m]['all']}  params {rep['fits'][m]['params']}")

    # 2. leave one pressure out
    for hold in np.unique(P):
        tr, te = P != hold, P == hold
        rep["lopo"][int(hold)] = {}
        for m in models:
            th = fit(m, P[tr], OT[tr], V[tr], x0=th_all[m])
            rep["lopo"][int(hold)][m] = score(predict(m, th, P[te], OT[te]), V[te])
        print(f"hold out -{hold:.0f}:", {m: (s["rmse_ul"], s["bias_pct"]) for m, s in rep["lopo"][int(hold)].items()})

    # 3. learning curve at -10: how many -10 shots does each approach need
    m10 = np.where(P == 10)[0]
    old = P != 10
    best = "M2"                     # M4's column term fits to ~0 and costs 50x the time; M2 is the same model
    rep["learning_m10"]["physics_model"] = best
    for n in (0, 8, 16, 32, 64, 128):
        if n >= len(m10) - 20:
            break
        tr = np.concatenate([np.where(old)[0], m10[:n]])
        te = m10[n:]
        th = fit(best, P[tr], OT[tr], V[tr], x0=th_all[best])
        r = {"physics": score(predict(best, th, P[te], OT[te]), V[te])}
        if n >= 8:
            s = nnls(OT[m10[:n]], V[m10[:n]])[0]
            r["B0_per_pressure"] = score(OT[te] @ s, V[te])
        rep["learning_m10"][n] = r
        print(f"-10 with {n:3d} shots:", {k: (v["rmse_ul"], v["bias_pct"]) for k, v in r.items()})

    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(rep, f, indent=1)
    plots(out, P, OT, V, sl, th_all, rep)
    print("->", out)


def plots(out, P, OT, V, sl, th_all, rep):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    col = {"B1": "#8a8a8a", "M1": "#2a78d6", "M2": "#1a9e5a", "M3": "#d4880f", "M4": "#b03a8c"}
    # flow per channel vs pressure: B0 slopes (points) and each model's steady flow at t = 1000 ms (lines)
    fig, axs = plt.subplots(2, 4, figsize=(15, 7), sharex=True)
    pg = np.linspace(5, 105, 120)
    for c, ax in enumerate(axs.flat):
        ps = sorted(sl)
        ax.plot([-p for p in ps], [sl[p][c] * 100 for p in ps], "ko", ms=6, label="per-pressure fit (B0)")
        for m, th in th_all.items():
            ot = np.zeros((len(pg), 8))
            ot[:, c] = 1000.0
            ax.plot(-pg, v_ch(m, th, pg, ot)[:, c] / 10, color=col[m], lw=2, label=m)
        ax.set_title(f"channel {c + 1}")
        ax.grid(alpha=0.3)
        if c % 4 == 0:
            ax.set_ylabel("uL per 100 ms (1 s opening)")
        if c >= 4:
            ax.set_xlabel("aspirate pressure, mbar")
    axs.flat[0].legend(fontsize=8)
    fig.suptitle("Flow vs pressure per channel: measured per-pressure slopes vs physics models (fit on all data)")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "flow_vs_pressure.png"), dpi=110)
    # leave-one-pressure-out error
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ms = list(th_all)
    holds = sorted(rep["lopo"])
    w = 0.8 / len(ms)
    for i, m in enumerate(ms):
        ax.bar([j + i * w for j in range(len(holds))], [rep["lopo"][h][m]["rmse_ul"] for h in holds], w,
               color=col[m], label=m)
    ax.set_xticks([j + 0.4 - w / 2 for j in range(len(holds))])
    ax.set_xticklabels([f"-{h} held out" for h in holds])
    ax.set_ylabel("shot RMSE on held-out pressure, uL")
    ax.set_yscale("log")
    ax.grid(alpha=0.3, axis="y")
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out, "leave_one_pressure_out.png"), dpi=110)
    # learning curve at -10
    lc = {k: v for k, v in rep["learning_m10"].items() if k != "physics_model"}
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ns = sorted(lc)
    ax.plot(ns, [lc[n]["physics"]["rmse_ul"] for n in ns], "o-", color=col[rep["learning_m10"]["physics_model"]],
            label=f"physics ({rep['learning_m10']['physics_model']}) + N shots at -10")
    nb = [n for n in ns if "B0_per_pressure" in lc[n]]
    ax.plot(nb, [lc[n]["B0_per_pressure"]["rmse_ul"] for n in nb], "s-", color="k", label="per-pressure fit, N shots")
    ax.set_xlabel("shots at -10 mbar used for fitting")
    ax.set_ylabel("RMSE on the other -10 shots, uL")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out, "learning_curve_m10.png"), dpi=110)


if __name__ == "__main__":
    main()
