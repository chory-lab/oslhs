"""
Pressure sweep on the scale: -20 / -40 / -60 mbar, single-channel + all-8 + leak/drip, tips changed every 30 rounds
(ADDED 2026-11-18, user: "run a calibration sweep on the digital scale like we did on saturday ... sweeps over
different pressures like -40 and -60 ... measure dripping ... cycle to a new set of tips every ~30 aspirate and dispense
rounds" + "I dont think we need to collect quite that much data"; singles: user picked "Small single set").

Opening times (nominal levels only; the fit uses the time actually fired vs the weighed volume): the booked production
n-channel aspirate model (n_channel_slope_equations 2026-11-14), slope(n) = m*n + b at -20 mbar, scaled 20/|P| for
the pressure (draw ~ linear in pressure: 11-18 col6/col7 76 -> 151 uL for -20 -> -40), intercept t0 unchanged:
    t = (m*n + b) * 20/|P| * V + t0          n = 1 (single) or 8 (all-8)

Per pressure (totals over the run):
  S     6 single cycles: every channel fires ALONE (random order), each at 50/100/200 uL twice per pressure -> 48 shots
  M     15 all-8 shots, each channel at its own level from 30/60/100/150/200 (independent permutations)
  LEAK  3 x all-8 100 uL, tips held SUBMERGED 10 s after the valves close, scale read during the hold (leak back)
  DRIP  3 x all-8 100 uL, lifted at once, then held in air 30 s, settled weight before vs after (drips)
  B     3 blanks (lower / hold / lift, no valve)
  every round ends with the clear (+100 mbar 800 ms all 8, x2, weighed); a short third clear if it returned < drawn - 30
Tip sets: 3 blocks, one fresh tip column each (tips1 col 0, 1, 2 by default), 10 rounds per pressure per block = 30
rounds per tip set, pressures interleaved in random order within a block (so tip set and pressure are not confounded).
Start of each block: pick up (10 s push to 100.5), move to the trough spot, lower to the depth, Rig (ZP-only 50 mm lift),
3 purges, idle, wetting dip, blanks; end: tips lifted, ZP 0, eject back into the same column.

    py -3.11 -u sweep_pressure.py --dry                    plan + opening-time tables + time estimate (no rig)
    py -3.11 -u sweep_pressure.py [--cols 0,1,2] [--at X,Y,ZP] [--start-block N]
Needs: flat server up, head EMPTY at ZP 0, the scale (COM7) free (stop scale_stream.py first).
Writes data/<stamp>_sweep_pressure/: plan.json, shots.csv, rounds.csv, block<N>/ (Rig readings.csv, trials.csv).
"""
import argparse
import csv
import json
import os
import random
import subprocess
import sys
import time

from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path[:0] =[HERE, TESTS]
from oslhs.scale_cal import rig as RIG  # noqa: E402
from oslhs.scale_cal.rig import WATER_DENSITY  # noqa: E402

PRESSURES = (-20, -40, -60)
S_LEVELS = (50, 100, 200)
M_LEVELS = (30, 60, 100, 150, 200)
BLOCKS = 3
S_PER_BLOCK, M_PER_BLOCK = 2, 5            # per pressure per block (+1 LEAK, 1 DRIP, 1 B) -> 10 rounds
LEAK_HOLD_S, DRIP_HOLD_S, TEST_UL = 10.0, 30.0, 100
BATH = (365.579, 281.459, 53.332)           # 11-18 trough spot (aspirate_bath_100 --at)
LIFT_MM = 50.0
IDLE_S = (60, 20)                           # first block, later blocks
N_BLANK_START = (5, 2)
CLEAR_MBAR, CLEAR_OT_MS, CLEAR_REPEATS, PURGE_REPEATS = 100, 800, 2, 3
CLEAR_RESIDUAL_UL = 30.0
LOSS_BASE_MG, LOSS_PER_MIN_MG = 300.0, 40.0
SEC_PER_WEIGH = 10.8
SEED = 20261118
MIN_OT = 5
# hard OT caps per |mbar| for this run (rig.ABS_ASPIRATE_OT_MS has no 40 / 60)
CAPS = {20: 1500, 40: 1000, 60: 800}
# booked production aspirate model (festo-pipettor n_channel_slope_equations, 2026-11-14), -20 mbar
_M = [-0.032678, -0.066277, -0.031572, -0.029736, -0.031615, -0.033718, -0.035879, -0.031907]
_B = [2.812000, 5.703256, 2.716857, 2.558820, 2.720510, 2.901513, 3.087451, 2.745641]
_T0 = [16.2, 91.0, 64.0, 51.8, 20.2, 46.8, 24.8, 46.8]
PUSH_ARGS = ["--push-s", "10", "--push-zp", "100.5"]


def ot(ch, n, p, v):
    return int(round((_M[ch] * n + _B[ch]) * 20.0 / abs(p) * v + _T0[ch]))


def make_plan(seed=SEED):
    rnd = random.Random(seed)
    s_lv = {p: [rnd.sample(list(S_LEVELS) * 2, 6) for _ in range(8)] for p in PRESSURES}
    m_lv = {p: [[rnd.sample(M_LEVELS, 5) for _ in range(8)] for _ in range(BLOCKS)] for p in PRESSURES}
    blocks = []
    for b in range(BLOCKS):
        cyc = []
        for p in PRESSURES:
            cyc += [{"kind": "S", "p": p, "levels": [s_lv[p][c][b * S_PER_BLOCK + j] for c in range(8)],
                     "order": rnd.sample(range(8), 8)} for j in range(S_PER_BLOCK)]
            cyc += [{"kind": "M", "p": p, "levels": [m_lv[p][b][c][j] for c in range(8)]} for j in range(M_PER_BLOCK)]
            cyc += [{"kind": "LEAK", "p": p}, {"kind": "DRIP", "p": p}, {"kind": "B", "p": 0}]
        rnd.shuffle(cyc)
        blocks.append(cyc)
    return blocks


def estimate_s(blocks):
    w = {"S": 8 + CLEAR_REPEATS, "M": 1 + CLEAR_REPEATS, "LEAK": 1 + CLEAR_REPEATS, "DRIP": 1 + CLEAR_REPEATS, "B": 1}
    t = sum(w[c["kind"]] * SEC_PER_WEIGH for bl in blocks for c in bl)
    t += sum(LEAK_HOLD_S if c["kind"] == "LEAK" else DRIP_HOLD_S if c["kind"] == "DRIP" else 0 for bl in blocks for c in bl)
    t += BLOCKS * (150 + (PURGE_REPEATS + 1) * SEC_PER_WEIGH) + IDLE_S[0] + IDLE_S[1] * (BLOCKS - 1)
    t += (N_BLANK_START[0] + N_BLANK_START[1] * (BLOCKS - 1)) * SEC_PER_WEIGH
    return t


def run_tool(args, ok_marker):
    cmd = [sys.executable, "-u", "-m", "oslhs.pipettor.pickup_tips1_newrack"] + args  # (oslhs)
    print(">>", " ".join(args), flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    tail = [ln for ln in r.stdout.splitlines() if ln.startswith(("  - `", "   ", "done:", "deck state"))]
    print("\n".join(tail[-12:]), flush=True)
    if r.returncode != 0 or ok_marker not in r.stdout:
        print(r.stdout[-2000:], r.stderr[-2000:], flush=True)
        sys.exit(f"{args[0]} {args[1]} failed (exit {r.returncode}) -- sweep stopped")


def to_trough(PL, R, ensure_drives):
    ensure_drives()
    p = PL.pos()
    if p["ZP"] > 0.1:
        PL._axis("ZP", 0.0)
    d = PL._precise(BATH[0], BATH[1], "bath")
    if "error" in d:
        sys.exit(f"not lowering into the trough: {d['error']}")
    p = PL.pos()
    assert abs(p["X"] - BATH[0]) < 0.15 and abs(p["Y"] - BATH[1]) < 0.15, p
    PL._axis("ZP", BATH[2], R.ASP_DOWN_SPEED)
    print(f"tips in the trough: ZP {PL.pos()['ZP']:.3f}", flush=True)


def main():
    global BATH
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--cols", default="0,1,2", help="tips1 columns, one per block")
    ap.add_argument("--at", default=None, help="trough X,Y,ZP (default %s)" % (BATH,))
    ap.add_argument("--start-block", type=int, default=0)
    # ADDED 2026-11-18 19:0x (server I/O hang at b0 round 12): --resume RUN_DIR B R = continue block B at round R (0-based)
    # in RUN_DIR with the block's tips ALREADY ON the head (no pickup); the plan is re-made from the same seed
    ap.add_argument("--resume", nargs=3, metavar=("RUN_DIR", "BLOCK", "ROUND"))
    a = ap.parse_args()
    cols = [int(c) for c in a.cols.split(",")]
    assert len(cols) == BLOCKS, cols
    if a.at:
        BATH = tuple(float(v) for v in a.at.split(","))
    assert 360 < BATH[0] < 378 and 274 < BATH[1] < 292 and 50 <= BATH[2] < 59.5, BATH

    tabS = {p: {v: [ot(c, 1, p, v) for c in range(8)] for v in S_LEVELS + (TEST_UL,)} for p in PRESSURES}
    tabM = {p: {v: [ot(c, 8, p, v) for c in range(8)] for v in M_LEVELS} for p in PRESSURES}
    for p in PRESSURES:
        print(f"{p} mbar  single ms ch1-8: " + "; ".join(f"{v}:{tabS[p][v]}" for v in S_LEVELS))
        print(f"{p} mbar  all-8  ms ch1-8: " + "; ".join(f"{v}:{tabM[p][v]}" for v in M_LEVELS))
        bad = [(v, c + 1, t) for tab in (tabS[p], tabM[p]) for v, ts in tab.items() for c, t in enumerate(ts)
               if not MIN_OT <= t <= CAPS[abs(p)]]
        if bad:
            sys.exit(f"{p} mbar: opening time outside [{MIN_OT}, {CAPS[abs(p)]}] ms (uL, ch, ms): {bad}")
    blocks = make_plan()
    n = {k: sum(c["kind"] == k for bl in blocks for c in bl) for k in ("S", "M", "LEAK", "DRIP", "B")}
    print(f"{BLOCKS} tip sets (tips1 cols {cols}), {sum(map(len, blocks)) // BLOCKS} rounds each; per run: {n['S']} single "
          f"cycles ({n['S'] * 8} shots), {n['M']} all-8, {n['LEAK']} leak, {n['DRIP']} drip, {n['B']} blanks; "
          f"~{estimate_s(blocks) / 60:.0f} min")
    if a.dry:
        return

    os.environ.setdefault("RIG_WHY", "User 2026-11-18: scale sweep -20/-40/-60 mbar, singles + all-8 + leak/drip")
    RIG.ABS_ASPIRATE_OT_MS.update(CAPS)
    from oslhs.pipettor import commands as R  # (oslhs) was: import resazurin_photometric_run
    from oslhs.motion.pickup_tip_rack1 import ensure_drives
    from oslhs.records import deck_state as DS
    from oslhs.records.bbox import act
    PL = R.PL
    s = DS.load()
    res_b, res_r = (int(a.resume[1]), int(a.resume[2])) if a.resume else (None, 0)
    if a.resume:
        a.start_block = res_b
        t = s["head"]["tips"]
        if not t or (t["rack"], t["col"]) != (1, cols[res_b]):
            sys.exit(f"resume: deck state says head tips are {t}, expected tips1 col {cols[res_b]}")
    elif s["head"]["tips"]:
        sys.exit(f"deck state says tips are on the head ({s['head']['tips']}) -- start with an empty head")
    for c in cols[a.start_block + (1 if a.resume else 0):]:
        if DS.col_status(s, 1, c) != "fresh":
            sys.exit(f"tips1 col {c} is '{DS.col_status(s, 1, c)}', not fresh")

    d = a.resume[0] if a.resume else os.path.join(config.RUNS_DIR, time.strftime("%Y-%m-%d_%H%M%S") + "_sweep_pressure")
    os.makedirs(d, exist_ok=True)
    new_files = not os.path.exists(os.path.join(d, "shots.csv"))
    if a.resume:
        assert json.load(open(os.path.join(d, "plan.json")))["blocks"] == blocks, "plan differs from the run's plan.json"
    else:
        json.dump({"blocks": blocks, "cols": cols, "pressures": PRESSURES, "s_levels": S_LEVELS, "m_levels": M_LEVELS,
                   "ot_single": {str(p): {str(v): t for v, t in tabS[p].items()} for p in PRESSURES},
                   "ot_all8": {str(p): {str(v): t for v, t in tabM[p].items()} for p in PRESSURES},
                   "model": {"m": _M, "b": _B, "t0": _T0, "pressure_scaling": "slope x 20/|P|"},
                   "bath": BATH, "lift_mm": LIFT_MM, "leak_hold_s": LEAK_HOLD_S, "drip_hold_s": DRIP_HOLD_S,
                   "clear": [CLEAR_MBAR, CLEAR_OT_MS, CLEAR_REPEATS], "seed": SEED, "why": os.environ["RIG_WHY"]},
                  open(os.path.join(d, "plan.json"), "w"), indent=1)
    sf = open(os.path.join(d, "shots.csv"), "a", newline="")
    sw = csv.writer(sf)
    if new_files:
        sw.writerow(["block", "round", "kind", "pressure", "channel", "n_open", *[f"level{c + 1}_ul" for c in range(8)],
                 *[f"ot{c + 1}_ms" for c in range(8)], "nominal_ul", "measured_ul", "leak_ul", "drip_ul", "t"])
    rf = open(os.path.join(d, "rounds.csv"), "a", newline="")
    rw = csv.writer(rf)
    if new_files:
        rw.writerow(["block", "round", "kind", "pressure", "drawn_ul", "clear_ul", "clear_extra_ul", "cumulative_mg", "t"])
    act("NOTE", f"sweep_pressure.py started: {BLOCKS} tip sets {cols}, pressures {PRESSURES} -> {d}")
    print(f"data: {d}", flush=True)

    def shot(b, k, cy, ch, n_open, ots, nominal, got, leak="", drip=""):
        sw.writerow([b, k, cy["kind"], cy["p"], ch, n_open, *(cy.get("levels") or [0] * 8),
                     *[ots.get(c, 0) for c in range(8)], f"{nominal:.1f}", f"{got:.1f}",
                     leak if leak == "" else f"{leak:.1f}", drip if drip == "" else f"{drip:.1f}", f"{time.time():.1f}"])
        sf.flush()

    def clear(rig, tag, drawn):
        c1 = sum(rig.clear(tag, f"{tag}_clear{i + 1}", CLEAR_MBAR, CLEAR_OT_MS) for i in range(CLEAR_REPEATS)) / WATER_DENSITY
        c2 = ""
        if drawn > 0 and c1 < drawn - CLEAR_RESIDUAL_UL:
            c2 = rig.clear(tag, f"{tag}_clear_extra", CLEAR_MBAR, CLEAR_OT_MS) / WATER_DENSITY
        return c1, c2

    def mean_g(t0, t1):
        rs = [v for t, v in rig.scale.since(t0) if t <= t1]
        return sum(rs) / len(rs) if rs else float("nan")

    for b in range(a.start_block, BLOCKS):
        col = cols[b]
        resuming = a.resume and b == res_b
        if not resuming:
            run_tool(["pickup", str(col)] + PUSH_ARGS, "tips ON the head")
        ensure_drives()
        if not (resuming and abs(PL.pos()["ZP"] - BATH[2]) < 0.05 and abs(PL.pos()["X"] - BATH[0]) < 0.15
                and abs(PL.pos()["Y"] - BATH[1]) < 0.15):
            to_trough(PL, R, ensure_drives)
        bd = os.path.join(d, f"block{b}" + (f"_r{res_r}" if resuming else ""))
        t0 = time.time()
        with RIG.Rig(bd, lift_mm=LIFT_MM) as rig:
            rig.channel_caps = {c: CAPS[20] for c in range(8)}
            pur = [rig.clear(-1, f"purge{i + 1}", CLEAR_MBAR, CLEAR_OT_MS) / WATER_DENSITY for i in range(PURGE_REPEATS)]
            idle = IDLE_S[0 if b == a.start_block else 1]
            print(f"[block {b} tips1 col {col}] purge " + ", ".join(f"{x:+.1f}" for x in pur) + f" uL; idle {idle} s", flush=True)
            time.sleep(idle)
            rig.blank(-1, "wetting_dip")
            for i in range(N_BLANK_START[0 if b == a.start_block else 1]):
                bl = rig.blank(-1, "blank_start") / WATER_DENSITY
                shot(b, -1, {"kind": "B", "p": 0}, 0, 0, {}, 0.0, -bl)
                print(f"  blank {bl:+.1f} uL", flush=True)
            for k, cy in enumerate(blocks[b]):
                if resuming and k < res_r:
                    continue
                tag, p = f"b{b}r{k}", cy["p"]
                drawn, c1, c2 = 0.0, "", ""
                if cy["kind"] == "B":
                    bl = rig.blank(tag) / WATER_DENSITY
                    shot(b, k, cy, 0, 0, {}, 0.0, -bl)
                    msg = f"blank {bl:+.1f} uL"
                elif cy["kind"] == "S":
                    got = {}
                    for c in cy["order"]:
                        v = cy["levels"][c]
                        ots = {c: tabS[p][v][c]}
                        got[c] = -rig.fire(p, ots, tag, "aspirate", f"S_{p}_ch{c + 1}_{v}uL", expected={c: float(v)}) / WATER_DENSITY
                        shot(b, k, cy, c + 1, 1, ots, v, got[c])
                    drawn = sum(got.values())
                    msg = "single " + " ".join(f"ch{c + 1} {cy['levels'][c]}:{got[c]:.0f}" for c in range(8))
                elif cy["kind"] == "M":
                    ots = {c: tabM[p][cy["levels"][c]][c] for c in range(8)}
                    nominal = float(sum(cy["levels"]))
                    drawn = -rig.fire(p, ots, tag, "aspirate", f"M_{p}", expected={c: float(cy["levels"][c]) for c in range(8)}) / WATER_DENSITY
                    shot(b, k, cy, 0, 8, ots, nominal, drawn)
                    msg = f"all-8 {cy['levels']} nominal {nominal:.0f} -> {drawn:.1f} uL"
                elif cy["kind"] == "DRIP":
                    ots = {c: tabM[p][TEST_UL][c] for c in range(8)}
                    drawn = -rig.fire(p, ots, tag, "aspirate", f"DRIP_{p}") / WATER_DENSITY
                    w0 = rig._last
                    time.sleep(DRIP_HOLD_S)
                    w1 = rig.scale.settled(time.time())
                    rig._last = w1
                    drip = (w1.value_g - w0.value_g) * 1000 / WATER_DENSITY
                    shot(b, k, cy, 0, 8, ots, TEST_UL * 8.0, drawn, drip=drip)
                    drawn -= drip
                    msg = f"drip test: drew {drawn + drip:.1f} uL, {drip:+.1f} uL back in {DRIP_HOLD_S:.0f} s in air"
                else:  # LEAK: valves close, tips stay submerged LEAK_HOLD_S, scale read during the hold, then lift
                    ots = {c: tabM[p][TEST_UL][c] for c in range(8)}
                    rig._validate(p, ots)
                    before = rig._before()
                    rig.lift.down()
                    st = rig.pipettor.raw_command([{"channel": c, "pressure": p, "opening_time": t} for c, t in sorted(ots.items())])
                    te = time.time()
                    if st.code != 0:
                        raise RIG.RigError(f"raw_command failed: {st.message!r}")
                    time.sleep(LEAK_HOLD_S)
                    g_early, g_late = mean_g(te + 1.0, te + 3.0), mean_g(te + LEAK_HOLD_S - 2.0, te + LEAK_HOLD_S)
                    rig.lift.up()
                    after = rig.scale.settled(time.time())
                    rig._last = after
                    drawn = -(after.value_g - before.value_g) * 1000 / WATER_DENSITY
                    leak = (g_late - g_early) * 1000 / WATER_DENSITY
                    shot(b, k, cy, 0, 8, ots, TEST_UL * 8.0, drawn, leak=leak)
                    act("ASPIRATE", f"LEAK_{p} {tag}: {p:+d} mbar ms {[ots[c] for c in range(8)]}, held submerged "
                        f"{LEAK_HOLD_S:.0f} s: drew {drawn:+.1f} uL, {leak:+.1f} uL back during the hold")
                    msg = f"leak test: drew {drawn:.1f} uL after a {LEAK_HOLD_S:.0f} s submerged hold; {leak:+.1f} uL back during the hold (s 1-3 vs {LEAK_HOLD_S - 2:.0f}-{LEAK_HOLD_S:.0f})"
                if cy["kind"] != "B":
                    c1, c2 = clear(rig, tag, drawn)
                cum = rig.cumulative_mg()
                el = (time.time() - t0) / 60
                lim = LOSS_BASE_MG + LOSS_PER_MIN_MG * el
                rw.writerow([b, k, cy["kind"], p, f"{drawn:.1f}", c1 if c1 == "" else f"{c1:.1f}",
                             c2 if c2 == "" else f"{c2:.1f}", f"{cum:.0f}", f"{time.time():.1f}"])
                rf.flush()
                print(f"[b{b} {k + 1}/{len(blocks[b])}] {p:+d} {cy['kind']} {msg} | clear "
                      f"{c1 if c1 == '' else round(c1, 1)}{'' if c2 == '' else ' +' + str(round(c2, 1))} | cum {cum:+.0f} mg", flush=True)
                if cum < -lim:
                    act("STOP", f"sweep_pressure.py: water loss {cum:.0f} mg over {lim:.0f} mg (block {b} round {k})")
                    sys.exit("water loss over the limit -- stopped with the tips in the trough")
            rig.clear(f"b{b}end", "final_clear", CLEAR_MBAR, CLEAR_OT_MS)
            rig.lift.is_up = False      # leave the tips up (Rig.__exit__ would lower them back into the liquid)
        PL._axis("ZP", 0.0)
        run_tool(["eject", str(col)], "tips ejected")
        act("NOTE", f"sweep_pressure.py block {b} (tips1 col {col}) done")
    sf.close()
    rf.close()
    act("NOTE", f"sweep_pressure.py finished: {d}")
    print(f"done: {d}", flush=True)


if __name__ == "__main__":
    main()
