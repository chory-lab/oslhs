"""
Pressure x volume gradient, single channel: aspirate and dispense, every shot weighed on its own.

Goal: shot-to-shot spread (and bias) as a function of aspirate pressure and target volume on ONE tip set, so the
noise model in hydro_opt.py can pick the lowest-spread pressure for a target volume.

Grid: aspirate -10, -20, -50, -100 mbar x targets 45, 55, ... 95 uL x 10 trials = 240 cycles. The order is
blocked and randomized: each block of 24 cycles holds every (pressure, target) cell once, in random order (seed
fixed), so drift and reservoir level are spread evenly over the cells.

One cycle (one pressure, one target), for ch1..ch8 in turn:
    aspirate that channel alone, OT from the M2 model (models/hydro_m2.json)              -> weighed
    dispense that channel alone at +50 mbar, half of what it actually drew,
        OT from models/disp_fit_50mbar.json (8-open campaign dispenses)                    -> weighed
then one clear (+100 mbar 400 ms, all 8) returning the rest -> weighed.
8 blank cycles at the start and 1 every 24 cycles measure the weighing noise (lower/lift/settle, no valve).
Stops if the scale total falls more than 300 mg + 40 mg per minute since the (re)start: the baseline drifts
~20-30 mg/min (evaporation from the open reservoir, scale creep), while liquid pulled into the pneumatics or a
leaking tip would lose far faster. (Was 300 mg + 60 mg/cycle as in singlech.py, too tight for 3 min cycles.)
drift.csv logs the scale total per cycle (elapsed minutes, cumulative mg, net mg of the cycle's own shots).
Plots of the data so far are redrawn in the data folder every 12 cycles and at the end.

    python gradient.py --dry                 plan only (OT table, time estimate)
    python gradient.py [--trials 10]
    python gradient.py --resume data/<dir>   continue an interrupted run (same plan, skips finished cycles)
    python gradient.py --pressures -20 -50 --targets 50 60 70 80 90 100 --name m2validate         --m2 models/hydro_m2_grad.json --disp models/disp_single_50mbar.json      (validation round, same procedure)
Writes data/<stamp>_gradient/: plan.json, trials.csv, readings.csv, gradient_shots.csv, gradient_cycles.csv, *.png
"""

import argparse
import csv
import json
import os
import random
import sys
import time

import numpy as np

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, HERE)
from oslhs.scale_cal.rig import ABS_ASPIRATE_OT_MS, MAX_DISPENSE_OT_MS, WATER_DENSITY  # noqa: E402

PRESSURES = (-10, -20, -50, -100)
TARGETS = (45, 55, 65, 75, 85, 95)
DISP_PRESSURE = 50
DISP_FRACTION = 0.5
MIN_OT = 5                   # ms, shortest valve command used
N_BLANK = 8
BLANK_EVERY = 24
PLOT_EVERY = 12
SEC_PER_FIRE = 10.8
LOSS_BASE_MG = 300.0
LOSS_PER_MIN_MG = 40.0          # measured on the singlech runs
SHOT_FIELDS = ["cycle", "block", "pressure_mbar", "target_ul", "trial", "channel", "asp_ot_ms", "asp_actual_ul",
               "asp_error_ul", "disp_target_ul", "disp_ot_ms", "disp_actual_ul", "disp_error_ul", "t_asp", "t_disp"]


def m2_ot(m2, ch, p, vol):
    from oslhs.scale_cal.hydro_model import q_m2
    th = m2["params"]
    q = q_m2(np.array([max(abs(p) - th["Pc"], 0.0)]), th[f"a{ch + 1}"], th["b"])[0]
    return vol / q + th["t0"]


def disp_ot(df, ch, vol):
    return vol / df["s_ul_per_ms"][ch] + df["t0_ms"]


def make_plan(trials, seed=20261012):
    rnd = random.Random(seed)
    cells = [(p, v) for p in PRESSURES for v in TARGETS]
    plan = []
    for blk in range(trials):
        order = cells[:]
        rnd.shuffle(order)
        plan += [{"block": blk, "pressure": p, "target": v, "trial": blk} for p, v in order]
    return plan


def plots(d):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    path = os.path.join(d, "gradient_shots.csv")
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return
    fig, axs = plt.subplots(2, 2, figsize=(14, 9))
    colors = {-10: "#2a78d6", -20: "#1a9e5a", -50: "#d4880f", -100: "#b03a8c"}
    for p in PRESSURES:
        for kind, ax_m, ax_s, key, tkey in (("aspirate", axs[0, 0], axs[0, 1], "asp_actual_ul", "target_ul"),
                                            ("dispense", axs[1, 0], axs[1, 1], "disp_actual_ul", "disp_target_ul")):
            xs, mean_err, sds = [], [], []
            for v in TARGETS:
                rr = [r for r in rows if int(r["pressure_mbar"]) == p and int(r["target_ul"]) == v and r[key]]
                if len(rr) < 2:
                    continue
                err = np.array([float(r[key]) - float(r[tkey]) for r in rr])
                # spread per channel (removes the fixed per-channel bias), pooled over channels
                by_ch = {}
                for r, e in zip(rr, err):
                    by_ch.setdefault(r["channel"], []).append(e)
                pooled = [np.var(x, ddof=1) for x in by_ch.values() if len(x) > 1]
                xs.append(v)
                mean_err.append(err.mean())
                sds.append(np.sqrt(np.mean(pooled)) if pooled else np.nan)
            if xs:
                ax_m.plot(xs, mean_err, "o-", color=colors[p], label=f"{p} mbar")
                ax_s.plot(xs, sds, "o-", color=colors[p], label=f"{p} mbar")
    for ax, t in ((axs[0, 0], "Aspirate: mean error vs target"), (axs[0, 1], "Aspirate: within-channel sd"),
                  (axs[1, 0], "Dispense (+50 mbar, half): mean error vs target"),
                  (axs[1, 1], "Dispense: within-channel sd")):
        ax.set_title(t)
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
        ax.set_xlabel("aspirate target, uL")
    axs[0, 0].set_ylabel("uL")
    axs[0, 1].set_ylabel("uL")
    axs[1, 0].set_ylabel("uL")
    axs[1, 1].set_ylabel("uL")
    fig.suptitle(f"Gradient run: {len(rows)} channel shots so far ({time.strftime('%H:%M')})")
    fig.tight_layout()
    fig.savefig(os.path.join(d, "gradient_progress.png"), dpi=100)
    plt.close(fig)


def main():
    global PRESSURES, TARGETS
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--resume", default=None)
    ap.add_argument("--m2", default=os.path.join(config.MODELS_DIR, "hydro_m2.json"))
    ap.add_argument("--disp", default=os.path.join(config.MODELS_DIR, f"disp_fit_{DISP_PRESSURE}mbar.json"))
    ap.add_argument("--pressures", type=int, nargs="+", default=list(PRESSURES))
    ap.add_argument("--targets", type=int, nargs="+", default=list(TARGETS))
    ap.add_argument("--name", default="gradient", help="data dir suffix (build_db experiment key)")
    a = ap.parse_args()
    if a.resume:                       # the plan of the run being resumed decides the grid
        rd = a.resume if os.path.isabs(a.resume) else os.path.join(config.RUNS_DIR, os.path.basename(a.resume))
        pj = json.load(open(os.path.join(rd, "plan.json")))
        a.pressures, a.targets = pj["pressures"], pj["targets"]
    PRESSURES, TARGETS = tuple(a.pressures), tuple(a.targets)
    m2 = json.load(open(a.m2))
    df = json.load(open(a.disp))

    table, bad = {}, []
    for p in PRESSURES:
        for v in TARGETS:
            ots = [int(round(m2_ot(m2, c, p, v))) for c in range(8)]
            table[(p, v)] = ots
            hard = ABS_ASPIRATE_OT_MS[abs(p)]
            bad += [(p, v, c + 1, ot) for c, ot in enumerate(ots) if not MIN_OT <= ot <= hard]
    print("aspirate OT (ms) per channel 1..8, from M2:")
    for (p, v), ots in table.items():
        print(f"  {p:5d} mbar {v:3d} uL -> {ots}")
    print(f"dispense +{DISP_PRESSURE} mbar, OT for {DISP_FRACTION:.0%} of the targets: "
          + "; ".join(f"{v * DISP_FRACTION:.0f} uL {[max(MIN_OT, int(round(disp_ot(df, c, v * DISP_FRACTION)))) for c in range(8)]}"
                      for v in (TARGETS[0], TARGETS[-1])))
    if bad:
        sys.exit(f"OT outside [{MIN_OT}, cap] for (mbar, uL, ch, ms): {bad}")
    plan = make_plan(a.trials)
    fires = len(plan) * 17 + N_BLANK + len(plan) // BLANK_EVERY
    print(f"{len(plan)} cycles ({len(PRESSURES)} pressures x {len(TARGETS)} targets x {a.trials} trials), "
          f"{fires} weighed fires, ~{fires * SEC_PER_FIRE / 3600:.1f} h")
    if a.dry:
        return

    if a.resume:
        d = a.resume if os.path.isabs(a.resume) else os.path.join(config.RUNS_DIR, os.path.basename(a.resume))
        plan = json.load(open(os.path.join(d, "plan.json")))["plan"]
        with open(os.path.join(d, "gradient_cycles.csv"), newline="") as f:
            start = len(list(csv.DictReader(f)))
        print(f"resuming {d} at cycle {start}/{len(plan)}")
    else:
        d = os.path.join(config.RUNS_DIR, time.strftime("%Y-%m-%d_%H%M%S") + "_" + a.name)
        os.makedirs(d, exist_ok=True)
        json.dump({"plan": plan, "m2": m2, "disp": df, "name": a.name, "m2_file": a.m2, "disp_file": a.disp, "pressures": PRESSURES, "targets": TARGETS,
                   "disp_pressure": DISP_PRESSURE, "disp_fraction": DISP_FRACTION}, open(os.path.join(d, "plan.json"), "w"),
                  indent=1)
        start = 0
    new_files = start == 0
    sf = open(os.path.join(d, "gradient_shots.csv"), "a", newline="")
    sw = csv.writer(sf)
    cf = open(os.path.join(d, "gradient_cycles.csv"), "a", newline="")
    cw = csv.writer(cf)
    if new_files:
        sw.writerow(SHOT_FIELDS)
        cw.writerow(["cycle", "block", "pressure_mbar", "target_ul", "trial", "sum_asp_ul", "sum_disp_ul",
                     "clear_returned_ul", "cumulative_mg", "t_end"])

    from oslhs.records.bbox import act
    from oslhs.scale_cal.lowvol import lower_into_reservoir
    from oslhs.scale_cal.rig import Rig
    lower_into_reservoir()
    act("NOTE", f"gradient.py ({a.name}) {'resumed at cycle ' + str(start) if start else 'started'}: aspirate {PRESSURES} mbar x "
        f"{TARGETS} uL x {a.trials} trials, single channel, dispense {DISP_FRACTION:.0%} at +{DISP_PRESSURE} mbar -> {d}")
    drift_new = not os.path.exists(os.path.join(d, "drift.csv"))
    dfile = open(os.path.join(d, "drift.csv"), "a", newline="")
    dwr = csv.writer(dfile)
    if drift_new:
        dwr.writerow(["cycle", "session_start", "t", "elapsed_min", "cumulative_mg", "cycle_net_mg", "mg_per_min",
                      "limit_mg"])
    t0 = time.time()
    with Rig(d, lift_mm=50.0) as rig:
        rig.channel_caps = {c: ABS_ASPIRATE_OT_MS[10] for c in range(8)}   # per-pressure hard cap still applies
        rig.clear(-1, "purge")
        if True:                                      # blanks at every (re)start: weighing noise now
            for i in range(N_BLANK if start == 0 else 4):
                b = rig.blank(-1)
                print(f"blank {i}: {b / WATER_DENSITY:+.1f} uL", flush=True)
        for k in range(start, len(plan)):
            cyc = plan[k]
            p, v, t = cyc["pressure"], cyc["target"], cyc["trial"]
            tag = f"g{k}"
            if k and k % BLANK_EVERY == 0:
                b = rig.blank(tag)
                print(f"blank: {b / WATER_DENSITY:+.1f} uL", flush=True)
            asp, disp = [], []
            cyc_t0, cum0 = time.time(), rig.cumulative_mg()
            for c in range(8):
                ot = int(round(m2_ot(m2, c, p, v)))
                delta = rig.fire(p, {c: ot}, tag, "aspirate", f"grad_ch{c + 1}_{-p}mbar_{v}uL", expected={c: float(v)})
                got = -delta / WATER_DENSITY
                t_asp = rig._last.t
                dt = DISP_FRACTION * max(got, 0.0)
                dot = int(round(disp_ot(df, c, dt)))
                if dt < 5 or dot < MIN_OT:
                    dgot, dot, t_disp = None, 0, ""           # drew (almost) nothing: nothing to dispense
                else:
                    dot = min(dot, MAX_DISPENSE_OT_MS)
                    dd = rig.fire(DISP_PRESSURE, {c: dot}, tag, "dispense", f"grad_disp_ch{c + 1}_{-p}mbar_{v}uL",
                                  expected={c: round(dt, 1)})
                    dgot = dd / WATER_DENSITY
                    t_disp = f"{rig._last.t:.1f}"
                asp.append(got)
                disp.append(dgot or 0.0)
                sw.writerow([k, cyc["block"], p, v, t, c + 1, ot, f"{got:.1f}", f"{got - v:.1f}", f"{dt:.1f}", dot,
                             "" if dgot is None else f"{dgot:.1f}", "" if dgot is None else f"{dgot - dt:.1f}",
                             f"{t_asp:.1f}", t_disp])
                sf.flush()
            back = rig.clear(tag, f"grad_{-p}mbar_{v}uL") / WATER_DENSITY
            cum = rig.cumulative_mg()
            el = (time.time() - t0) / 60
            limit = LOSS_BASE_MG + LOSS_PER_MIN_MG * el
            dwr.writerow([k, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), f"{time.time():.1f}", f"{el:.2f}",
                          f"{cum:.0f}", f"{cum - cum0:.0f}", f"{(cum - cum0) / ((time.time() - cyc_t0) / 60):.1f}",
                          f"{limit:.0f}"])
            dfile.flush()
            cw.writerow([k, cyc["block"], p, v, t, f"{sum(asp):.1f}", f"{sum(disp):.1f}", f"{back:.1f}", f"{cum:.0f}",
                         f"{time.time():.1f}"])
            cf.flush()
            print(f"[{k + 1}/{len(plan)}] {p} mbar {v} uL: asp " + " ".join(f"{x:5.1f}" for x in asp)
                  + " | disp " + " ".join(f"{x:5.1f}" for x in disp) + f" | clear {back:6.1f} cum {cum:+.0f} mg "
                  f"(limit -{limit:.0f}, {el:.0f} min, drift {cum / max(el, 0.1):+.0f} mg/min)",
                  flush=True)
            if (k + 1) % PLOT_EVERY == 0:
                try:
                    plots(d)
                except Exception as e:
                    print("plot failed:", e, flush=True)
            if cum < -limit:
                act("STOP", f"gradient.py: water loss {cum:.0f} mg over the limit {limit:.0f} mg ({el:.0f} min) at "
                            f"cycle {k} -- stopped")
                print("Water loss over limit -- stopping.", flush=True)
                break
    sf.close()
    cf.close()
    dfile.close()
    plots(d)
    act("NOTE", f"gradient.py finished: {d}")
    print(f"data: {d}")


if __name__ == "__main__":
    main()
