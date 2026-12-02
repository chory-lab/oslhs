"""
Single-channel vs all-8-open opening-time sweep on the scale, -20 mbar (ADDED 2026-11-14, user: "lets re-run a scale
test again. Pick up tips 1 column 10 ... then I will manually move the pipettor head so the tips are submerged in the
liquid. Then you can just run a grid sweep on different variations of opening times and so on varying them per
channel to get a fit" + "Dont do single channel only do also multi channel with varying volumes so we can pull out the
impact of multi channel (dont do less than 8, all multi channel should be 8 open)" + "also naturally we have to
measure and account for scale noise").

Goal: per-channel f(t) = V at -20 mbar, (a) one valve open, (b) all 8 open, on ONE tip set, so the multi-channel
effect can be fitted out.

Opening times: the booked M2 refit (models/hydro_m2_grad.json) time for each channel at LEVELS_UL (20 .. 200 uL), so
every channel spans the same nominal volume range whatever its flow. The fit uses the weighed volume vs the time
actually fired, not the model.

Cycle kinds (blocked + randomized, seed fixed; each block holds every kind below once per level):
  S  single: ch1..ch8 in random order, each fires ALONE at its own level -> weighed per shot; then the clear
  M  all-8: all 8 valves open together, each channel at its own level (independent per-channel permutations, so the
     8 channels' times are uncorrelated across M shots) -> ONE weighing (the scale sees the total); then the clear.
     The per-channel all-8 curves come from regressing the totals on the per-channel times (with the S curves as the
     reference).
  B  blank: lower, hold, lift, settle, no valve -> the weighing noise (offset + spread) the fit accounts for
Start: purge, IDLE_S of scale logging with the tips up (drift), N_BLANK_START blanks. Every block also holds
BLANKS_PER_BLOCK blanks spread among its cycles.
Clear: +100 mbar 400 ms all 8 (as gradient.py / run.py); if it returns less than drawn - CLEAR_RESIDUAL_UL, a second
clear (weighed) once.
Stops like gradient.py when the scale total falls more than 300 mg + 40 mg/min below the start (liquid going into the
pneumatics or a leaking tip).
Setup (user): tips on (tips1 col 10), head moved by hand so the tips are submerged in the scale reservoir; ZP must
be >= 50 mm so the 50 mm lift stays above ZP 0. Only ZP moves (rig.ZLift).

    python sweep_1v8.py --dry           plan, opening-time table, time estimate (no rig)
    python sweep_1v8.py [--blocks 5]
Writes data/<stamp>_sweep_1v8/: plan.json, readings.csv, trials.csv (every weighing), sweep_shots.csv,
sweep_cycles.csv, drift.csv. Import into unittests.db afterwards: python ../unittests_db.py
"""

import argparse
import csv
import json
import os
import random
import sys
import time
from collections import deque

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, HERE)
from oslhs.scale_cal.rig import ABS_ASPIRATE_OT_MS, AXES, LOCATION_ORDER, MAX_LIFT_MM, WATER_DENSITY  # noqa: E402
from oslhs.scale_cal.gradient import m2_ot  # noqa: E402

PRESSURE = -20
LEVELS_UL = (20, 50, 80, 110, 140, 170, 200)
LIFT_MM = 50.0
IDLE_S = 120
N_BLANK_START = 10
BLANKS_PER_BLOCK = 3
CLEAR_RESIDUAL_UL = 30.0
# ADDED 2026-11-14 (user: "Theres physically liquid in the tips. So you should purge" / "purging with an excess
# dispense would surely help"): purge and clears use an excess push, repeated; one unweighed wetting dip before the
# blanks so the first weighed dip does not start on dried tips (first blank read -20..-29 uL in every run)
CLEAR_MBAR, CLEAR_OT_MS = 100, 800
PURGE_REPEATS, CLEAR_REPEATS = 3, 2
LOSS_BASE_MG, LOSS_PER_MIN_MG = 300.0, 40.0
SEC_PER_FIRE = 10.8
SEED = 20261114
MIN_OT = 5


def ot_table(m2):
    return {v: [int(round(m2_ot(m2, c, PRESSURE, v))) for c in range(8)] for v in LEVELS_UL}


def make_plan(blocks, seed=SEED):
    rnd = random.Random(seed)
    nl = len(LEVELS_UL)
    plan = []
    for b in range(blocks):
        s_perm = [rnd.sample(range(nl), nl) for _ in range(8)]      # per channel: level of S cycle j
        m_perm = [rnd.sample(range(nl), nl) for _ in range(8)]      # per channel: level of M cycle j
        cyc = [{"kind": "S", "levels": [LEVELS_UL[s_perm[c][j]] for c in range(8)],
                "order": rnd.sample(range(8), 8)} for j in range(nl)]
        cyc += [{"kind": "M", "levels": [LEVELS_UL[m_perm[c][j]] for c in range(8)]} for j in range(nl)]
        cyc += [{"kind": "B"} for _ in range(BLANKS_PER_BLOCK)]
        rnd.shuffle(cyc)
        for c in cyc:
            c["block"] = b
        plan += cyc
    return plan


def ready_axes():
    """After the user's manual head move: all axes referenced, faults acknowledged + enabled (no motion)."""
    from application_services.client.gantry_client import GantryClient
    g = GantryClient("localhost", "50051", AXES)
    st = {a.axis: (a.referenced, a.operation_enabled, a.current_fault_name) for a in g.get_status().axes}
    p = dict(zip(LOCATION_ORDER, [c.position for c in g.get_location().coordinates]))
    print("start", {k: round(v, 3) for k, v in p.items()}, st, flush=True)
    if not all(r for r, _, _ in st.values()):
        sys.exit("An axis is not referenced -- not moving.")
    if not all(e and not f for _, e, f in st.values()):
        g.home(force=False)        # all referenced: acknowledges faults and enables, no motion
    if p["ZP"] - LIFT_MM < 0:
        sys.exit(f"ZP {p['ZP']:.2f}: a {LIFT_MM:g} mm lift would go above ZP 0 -- lower the tips into the liquid first")
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blocks", type=int, default=5)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--m2", default=os.path.join(config.MODELS_DIR, "hydro_m2_grad.json"))
    # ADDED 2026-11-14 (user: "Lets just calibrate on all the channels besides that one for now"; ch8 has no tip):
    # skipped channels are never fired (not in S cycles, valve closed in the multi-channel shots); clears stay all 8
    ap.add_argument("--skip", default="", help="channels (1-8) to leave out, e.g. 8")
    a = ap.parse_args()
    skip = {int(x) - 1 for x in a.skip.split(",") if x.strip()}
    use = [c for c in range(8) if c not in skip]
    m2 = json.load(open(a.m2))
    tab = ot_table(m2)
    hard = ABS_ASPIRATE_OT_MS[abs(PRESSURE)]
    print(f"opening times (ms) per channel 1..8 at {PRESSURE} mbar, M2 refit ({os.path.basename(a.m2)}):")
    for v, ots in tab.items():
        print(f"  {v:3d} uL -> {ots}")
    bad = [(v, c + 1, ot) for v, ots in tab.items() for c, ot in enumerate(ots) if not MIN_OT <= ot <= hard]
    if bad:
        sys.exit(f"opening time outside [{MIN_OT}, {hard}] ms (uL, ch, ms): {bad}")
    plan = make_plan(a.blocks)
    nS, nM, nB = (sum(c["kind"] == k for c in plan) for k in "SMB")
    fires = nS * 9 + nM * 2 + nB + N_BLANK_START + 1
    big = max(sum(cy["levels"]) for cy in plan if cy["kind"] == "M")
    print(f"{a.blocks} blocks: {nS} single cycles ({nS * 8} single shots), {nM} all-8 shots, {nB} + "
          f"{N_BLANK_START} blanks; ~{fires} weighings, ~{(fires * SEC_PER_FIRE + IDLE_S) / 3600:.1f} h")
    print(f"largest all-8 draw (nominal): {big} uL from the reservoir in one shot; returned by the clear after it")
    if a.dry:
        return

    os.environ.setdefault("RIG_WHY", "User 2026-11-14: scale sweep single vs all-8 open, -20 mbar, tips1 col10")
    from oslhs.records.bbox import act
    from oslhs.scale_cal.rig import Rig
    ready_axes()
    d = os.path.join(config.RUNS_DIR, time.strftime("%Y-%m-%d_%H%M%S") + "_sweep_1v8")
    os.makedirs(d, exist_ok=True)
    json.dump({"plan": plan, "skip_channels": sorted(c + 1 for c in skip), "pressure": PRESSURE, "levels_ul": LEVELS_UL, "ot_table": {str(k): v for k, v in tab.items()},
               "m2_file": a.m2, "m2": m2, "lift_mm": LIFT_MM, "idle_s": IDLE_S, "n_blank_start": N_BLANK_START,
               "blanks_per_block": BLANKS_PER_BLOCK, "seed": SEED, "why": os.environ.get("RIG_WHY")},
              open(os.path.join(d, "plan.json"), "w"), indent=1)
    sf = open(os.path.join(d, "sweep_shots.csv"), "w", newline="")
    sw = csv.writer(sf)
    sw.writerow(["cycle", "block", "kind", "channel", "n_open", *[f"level{c + 1}_ul" for c in range(8)],
                 *[f"ot{c + 1}_ms" for c in range(8)], "nominal_ul", "measured_ul", "t"])
    cf = open(os.path.join(d, "sweep_cycles.csv"), "w", newline="")
    cw = csv.writer(cf)
    cw.writerow(["cycle", "block", "kind", "drawn_ul", "clear1_ul", "clear2_ul", "cumulative_mg", "t_end"])
    dfile = open(os.path.join(d, "drift.csv"), "w", newline="")
    dw = csv.writer(dfile)
    dw.writerow(["cycle", "t", "elapsed_min", "cumulative_mg", "limit_mg"])
    act("NOTE", f"sweep_1v8.py started: {a.blocks} blocks, {nS} single cycles, {nM} all-8 shots, {nB} blanks, "
        f"{PRESSURE} mbar, levels {LEVELS_UL} uL (M2 refit times) -> {d}")
    t0 = time.time()

    def shot_row(k, cy, ch, n_open, ots, nominal, got):
        lv = cy.get("levels") or [0] * 8
        sw.writerow([k, cy.get("block", -1), cy["kind"], ch, n_open, *lv, *[ots.get(c, 0) for c in range(8)],
                     f"{nominal:.1f}", f"{got:.1f}", f"{time.time():.1f}"])
        sf.flush()

    def do_clear(rig, tag, drawn):
        # c1 = rig.clear(tag, f"{tag}_clear") / WATER_DENSITY   # ORIGINAL: one +100 mbar 400 ms push
        c1 = sum(rig.clear(tag, f"{tag}_clear{i + 1}", CLEAR_MBAR, CLEAR_OT_MS) for i in range(CLEAR_REPEATS)) / WATER_DENSITY
        c2 = ""
        if drawn > 0 and c1 < drawn - CLEAR_RESIDUAL_UL:
            c2 = rig.clear(tag, f"{tag}_clear_extra", CLEAR_MBAR, CLEAR_OT_MS) / WATER_DENSITY
            act("NOTE", f"{tag}: first clear returned {c1:.1f} of {drawn:.1f} uL; second clear {c2:+.1f} uL")
        return c1, c2

    with Rig(d, lift_mm=LIFT_MM) as rig:
        rig.channel_caps = {c: hard for c in range(8)}
        # purge = rig.clear(-1, "purge") / WATER_DENSITY   # ORIGINAL: one +100 mbar 400 ms push
        pur = [rig.clear(-1, f"purge{i + 1}", CLEAR_MBAR, CLEAR_OT_MS) / WATER_DENSITY for i in range(PURGE_REPEATS)]
        print("purge " + ", ".join(f"{x:+.1f}" for x in pur) + f" uL; idle {IDLE_S} s with the tips up (drift)", flush=True)
        time.sleep(IDLE_S)
        wet = rig.blank(-1, "wetting_dip") / WATER_DENSITY     # ADDED: discarded (kind blank, label wetting_dip)
        print(f"wetting dip (not used): {wet:+.1f} uL", flush=True)
        for i in range(N_BLANK_START):
            b = rig.blank(-1, "blank_start") / WATER_DENSITY
            shot_row(-1, {"kind": "B"}, 0, 0, {}, 0.0, -b)
            print(f"blank {i}: {b:+.1f} uL", flush=True)
        for k, cy in enumerate(plan):
            tag = f"s{k}"
            drawn, c1, c2 = 0.0, "", ""
            if cy["kind"] == "B":
                b = rig.blank(tag) / WATER_DENSITY
                shot_row(k, cy, 0, 0, {}, 0.0, -b)
                msg = f"blank {b:+.1f} uL"
            elif cy["kind"] == "S":
                got_all = {}
                for c in [c for c in cy["order"] if c in use]:
                    v = cy["levels"][c]
                    ots = {c: tab[v][c]}
                    got = -rig.fire(PRESSURE, ots, tag, "aspirate", f"sweep_S_ch{c + 1}_{v}uL",
                                    expected={c: float(v)}) / WATER_DENSITY
                    shot_row(k, cy, c + 1, 1, ots, v, got)
                    got_all[c] = got
                drawn = sum(got_all.values())
                c1, c2 = do_clear(rig, tag, drawn)
                msg = "single " + " ".join(f"ch{c + 1} {cy['levels'][c]}:{got_all[c]:.1f}" for c in use)
            else:
                ots = {c: tab[cy["levels"][c]][c] for c in use}
                nominal = float(sum(cy["levels"][c] for c in use))
                drawn = -rig.fire(PRESSURE, ots, tag, "aspirate", f"sweep_M_{len(use)}open",
                                  expected={c: float(cy["levels"][c]) for c in use}) / WATER_DENSITY
                shot_row(k, cy, 0, len(use), ots, nominal, drawn)
                c1, c2 = do_clear(rig, tag, drawn)
                msg = f"{len(use)}-open levels {[cy['levels'][c] for c in use]} nominal {nominal:.0f} -> {drawn:.1f} uL"
            cum = rig.cumulative_mg()
            el = (time.time() - t0) / 60
            limit = LOSS_BASE_MG + LOSS_PER_MIN_MG * el
            cw.writerow([k, cy["block"], cy["kind"], f"{drawn:.1f}", c1 if c1 == "" else f"{c1:.1f}",
                         c2 if c2 == "" else f"{c2:.1f}", f"{cum:.0f}", f"{time.time():.1f}"])
            cf.flush()
            dw.writerow([k, f"{time.time():.1f}", f"{el:.2f}", f"{cum:.0f}", f"{limit:.0f}"])
            dfile.flush()
            print(f"[{k + 1}/{len(plan)}] {cy['kind']} {msg} | clear {c1 if c1 == '' else round(c1, 1)}"
                  f"{'' if c2 == '' else ' +' + str(round(c2, 1))} | cum {cum:+.0f} mg (limit -{limit:.0f}, "
                  f"{el:.0f} min)", flush=True)
            if cum < -limit:
                act("STOP", f"sweep_1v8.py: water loss {cum:.0f} mg over the limit {limit:.0f} mg at cycle {k} -- stopped")
                print("Water loss over limit -- stopping.", flush=True)
                break
    sf.close()
    cf.close()
    dfile.close()
    act("NOTE", f"sweep_1v8.py finished: {d}")
    print(f"data: {d}", flush=True)


if __name__ == "__main__":
    main()
