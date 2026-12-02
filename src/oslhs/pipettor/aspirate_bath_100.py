"""2026-11-17 user: "aspirate 100uL into each channel" (source: scale bath; times: 11-14 scale sweep single-channel fits;
user moved the head into the bath first). Tips already on the head (tips1 col0). Bath X/Y -> ZP 55.843 -> ch1..ch8 one at a time at -20 mbar with
OT below -> settle -> ZP 0. Liquid stays in the tips (no dispense, no blowout).
    py -3.11 -u aspirate_bath_100.py [--dry-run]"""
import os, sys, time
pass  # (oslhs) removed: sys.path[:0] =[HERE, os.path.join(HERE, "scale_cal")]
from oslhs.pipettor import commands as R  # (oslhs) was: import resazurin_photometric_run
PL = R.PL

BATH = (368.909, 282.659, 55.843)                       # resazurin_bath_lle_run.BATH
# ADDED 2026-11-18: --at X,Y,ZP = aspirate there instead of the bath centre (bath area, above the floor ~60.5)
if "--at" in sys.argv:
    BATH = tuple(float(v) for v in sys.argv[sys.argv.index("--at") + 1].split(","))
    assert 360 < BATH[0] < 378 and 274 < BATH[1] < 292 and 45 < BATH[2] < 59.5, BATH
# OT = [352, 592, 287, 384, 294, 262, 291, 259]         # ORIGINAL: resazurin_bath_lle_run.LLE_MS[100], ch1..ch8
# CHANGED 2026-11-17 (user: "use the calibration from the scale run on saturday"): single-channel fits of
# scale_cal/models/sweep_fit_2026-11-14_164820_sweep_1v8.json, t = t0 + 100/Q; ch8 (no tip in the sweep) = the booked
# provisional production value (slope(1) 2.7137 ms/uL, t0 46.8)
OT = [294, 655, 333, 305, 289, 334, 330, 318]
# ADDED 2026-11-17 20:4x (user: "do a 100uL aspirate (all at once please not one at a time)"): --all8 = one raw command
# with all 8 valves, times from the booked 11-14 production model at n = 8 (slope(8) = m*8 + b, intercept t0)
ALL8 = "--all8" in sys.argv
if ALL8:
    OT = [271, 608, 310, 284, 267, 310, 305, 296]
# ADDED 2026-11-18 (user: "then do 200"): --ul V with --all8 = times from the booked 11-14 model at n = 8:
# t = (m*8 + b) * V + t0 (n_channel_slope_equations aspirate slope / intercept coefficients)
# if "--ul" in sys.argv:   # ORIGINAL (2026-11-18): booked 11-14 production n-channel model, hard-coded
#     assert ALL8, "--ul needs --all8"
#     UL = float(sys.argv[sys.argv.index("--ul") + 1])
#     _M = [-0.032678, -0.066277, -0.031572, -0.029736, -0.031615, -0.033718, -0.035879, -0.031907]
#     _B = [2.812000, 5.703256, 2.716857, 2.558820, 2.720510, 2.901513, 3.087451, 2.745641]
#     _T0 = [16.2, 91.0, 64.0, 51.8, 20.2, 46.8, 24.8, 46.8]
#     OT = [round((m * 8 + b) * UL + t0) for m, b, t0 in zip(_M, _B, _T0)]
#     assert max(OT) < 1500, OT
# CHANGED 2026-11-19 (user: "this table should be referenced by the code such that the aspirate and dispense methods
# use that model"): --all8 times come from log.db timing_model (timing_model.py), kind aspirate, at its pressure;
# --ul V (default 100) = volume per channel
from oslhs.pipettor import timing_model as TM
if ALL8:
    UL = float(sys.argv[sys.argv.index("--ul") + 1]) if "--ul" in sys.argv else 100.0
    OT = TM.times("aspirate", UL)
    R.ASP_PRESSURE = int(TM.pressure("aspirate"))
    print(f"aspirate times: {TM.describe('aspirate')}", flush=True)
elif "--ul" in sys.argv:
    sys.exit("--ul needs --all8")
DRY = "--dry-run" in sys.argv
# ADDED 2026-11-18 (user: "run the opening times for 100uL but at -40mbar"): --mbar P = aspirate pressure instead of
# R.ASP_PRESSURE (-20); the opening times are NOT rescaled (same --ul times, different pressure)
if "--mbar" in sys.argv:
    R.ASP_PRESSURE = int(sys.argv[sys.argv.index("--mbar") + 1])
    assert -60 <= R.ASP_PRESSURE <= -10, R.ASP_PRESSURE

p = PL.pos()
print(f"start: X {p['X']:.3f} Y {p['Y']:.3f} ZP {p['ZP']:.3f} ZG {p['ZG']:.3f}", flush=True)
print(f"plan ({'all 8 at once' if ALL8 else 'one at a time'}): bath X {BATH[0]} Y {BATH[1]} ZP {BATH[2]}; {R.ASP_PRESSURE} mbar, ms ch1-8 {OT}", flush=True)
assert 360 < BATH[0] < 378 and 274 < BATH[1] < 292 and 45 < BATH[2] < 60, BATH
if DRY:
    sys.exit(0)
from oslhs.records import deck_state as DS  # ADDED 2026-11-18: deck state (tips on the head, liquid in the tips)
DS.require_tips()

print("lock shakers:", R.lock_shakers(), flush=True)
from oslhs.motion.pickup_tip_rack1 import ensure_drives   # ADDED: hand move left X/Y/ZG in STO fault; re-enable, no motion
ensure_drives()
# ADDED 2026-11-18 (user placed the head in the trough by hand: "aspirate 100uL on each simultaneously"): --here =
# aspirate where the head is (no X/Y/ZP move), only if it is inside the bath area and above the trough floor (~60.5)
if "--here" in sys.argv:
    p = PL.pos()
    assert 360 < p["X"] < 378 and 274 < p["Y"] < 292 and 45 < p["ZP"] < 59.5 and p["ZG"] < 0.5, f"not in the bath: {p}"
    print(f"aspirating in place at X {p['X']:.3f} Y {p['Y']:.3f} ZP {p['ZP']:.3f}", flush=True)
else:
    if p["ZG"] > 0.1:
        PL._axis("ZG", 0.0)
    if p["ZP"] > 0.1:
        PL._axis("ZP", 0.0)
    d = PL._precise(BATH[0], BATH[1], "bath")
    print("bath xy:", d, flush=True)
    if "error" in d:
        sys.exit(f"not lowering: {d['error']}")
    p = PL.pos()
    assert abs(p["X"] - BATH[0]) < 0.15 and abs(p["Y"] - BATH[1]) < 0.15 and p["ZP"] < 0.5, p
    PL._axis("ZP", BATH[2], R.ASP_DOWN_SPEED)
    print(f"at aspirate depth ZP {PL.pos()['ZP']:.3f}", flush=True)
if ALL8:
    r = PL.pipettor.raw_command([{"channel": ch, "pressure": R.ASP_PRESSURE, "opening_time": OT[ch]} for ch in range(8)])
    print(f"  all 8 at once: {OT} ms -> {getattr(r, 'message', r)}", flush=True)
else:
    for ch in range(8):
        r = PL.pipettor.raw_command([{"channel": ch, "pressure": R.ASP_PRESSURE, "opening_time": OT[ch]}])
        print(f"  ch{ch + 1}: {OT[ch]} ms -> {getattr(r, 'message', r)}", flush=True)
# time.sleep(R.ASP_SETTLE_S)   # REMOVED 2026-11-18 (user: "It should lift up as soon as the valves close"): ZP lifts as soon as raw_command returns
PL._axis("ZP", 0.0, R.ASP_DOWN_SPEED)
p = PL.pos()
DS.on_aspirate(globals().get("UL", 100.0), f"trough X {BATH[0]} Y {BATH[1]} ZP {BATH[2]}")
print(f"done: {UL if 'UL' in globals() else 100:g} uL x 8 aspirated, tips held at X {p['X']:.3f} Y {p['Y']:.3f} ZP {p['ZP']:.3f}", flush=True)
