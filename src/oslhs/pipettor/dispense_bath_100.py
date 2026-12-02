"""2026-11-17 user: "Dispense back and then eject tips" (after aspirate_bath_100.py). Head at the bath X/Y, ZP 0 ->
ZP 55.843 -> ch1..ch8 one at a time at +20 mbar, 100 uL with the M2 refit dispense model (as resazurin_bath_lle_run)
-> +100 mbar 800 ms all 8 x2 (the bath blowout, empties the tips) -> settle -> ZP 0. Eject is done separately
(pickup_tips1_newrack.py eject 0).
    py -3.11 -u dispense_bath_100.py"""
import os, sys, time
pass  # (oslhs) removed: sys.path[:0] =[HERE, os.path.join(HERE, "scale_cal")]
from oslhs.pipettor import commands as R  # (oslhs) was: import resazurin_photometric_run
from oslhs.scale_cal.gradient import m2_ot
from oslhs.motion.pickup_tip_rack1 import ensure_drives
PL = R.PL

BATH = (368.909, 282.659, 55.843)
# ADDED 2026-11-18 (user: "Dispense back then do 200"): --at X,Y,ZP = dispense there instead of the bath centre (must
# be in the bath area, above the trough floor ~60.5); --ul V = volume per channel (default 100)
if "--at" in sys.argv:
    BATH = tuple(float(v) for v in sys.argv[sys.argv.index("--at") + 1].split(","))
    assert 360 < BATH[0] < 378 and 274 < BATH[1] < 292 and 45 < BATH[2] < 59.5, BATH
UL = float(sys.argv[sys.argv.index("--ul") + 1]) if "--ul" in sys.argv else 100.0
# M2 = R.load_m2("refit")   # ORIGINAL: single-channel M2 refit at +20 mbar, one valve at a time
# OT = [max(1, round(m2_ot(M2, ch, R.DISP_PRESSURE, UL))) for ch in range(8)]
# CHANGED 2026-11-18 (user: "never do single channel aspirations and dispenses again unless specifically asked for"):
# all 8 valves in one command, production 8-channel dispense model (n_channel_slope_equations 2026-05-25 round 3,
# OT = slope x V + intercept) at the production dispense pressure +100 mbar
# DISP_MBAR = 100   # ORIGINAL (2026-11-18): the same model, hard-coded
# _S = [0.7394, 1.3637, 0.6845, 0.7375, 0.6501, 0.7739, 0.7601, 0.6696]
# _I = [-11.6499, -11.5879, -3.5971, -4.4156, -0.3944, -6.9632, -6.9594, -3.4334]
# OT = [max(1, round(s * UL + i)) for s, i in zip(_S, _I)]
# CHANGED 2026-11-19 (user: the aspirate and dispense methods use the timing model table): times and pressure from
# log.db timing_model (timing_model.py), kind dispense
from oslhs.pipettor import timing_model as TM
DISP_MBAR = int(TM.pressure("dispense"))
OT = TM.times("dispense", UL)
print(f"dispense times: {TM.describe('dispense')}", flush=True)
print(f"dispense {UL:g} uL x 8 (all at once) at +{DISP_MBAR} mbar (production 8-ch model) at X {BATH[0]} Y {BATH[1]} "
      f"ZP {BATH[2]}: ms ch1-8 {OT}", flush=True)
assert max(OT) < 1500, OT
if "--dry-run" in sys.argv:          # ADDED 2026-11-18: plan only, no motion (a --dry-run without this ran live)
    sys.exit(0)
from oslhs.records import deck_state as DS  # ADDED 2026-11-18: deck state
DS.require_tips()

ensure_drives()
p = PL.pos()
if abs(p["X"] - BATH[0]) > 0.15 or abs(p["Y"] - BATH[1]) > 0.15:
    if p["ZP"] > 0.1:
        PL._axis("ZP", 0.0)
    d = PL._precise(BATH[0], BATH[1], "bath")
    if "error" in d:
        sys.exit(f"not lowering: {d['error']}")
p = PL.pos()
assert abs(p["X"] - BATH[0]) < 0.15 and abs(p["Y"] - BATH[1]) < 0.15, p
PL._axis("ZP", BATH[2], R.ASP_DOWN_SPEED)
print(f"at bath depth ZP {PL.pos()['ZP']:.3f}", flush=True)
r = PL.pipettor.raw_command([{"channel": ch, "pressure": DISP_MBAR, "opening_time": OT[ch]} for ch in range(8)])
print(f"  dispense all 8 at once: {OT} ms -> {getattr(r, 'message', r)}", flush=True)
time.sleep(R.DRAIN_S)
for i in range(2):
    r = PL.pipettor.raw_command([{"channel": ch, "pressure": 100, "opening_time": 800} for ch in range(8)])
    print(f"  blowout {i + 1}: +100 mbar 800 ms all 8 -> {getattr(r, 'message', r)}", flush=True)
time.sleep(R.ASP_SETTLE_S)
PL._axis("ZP", 0.0, R.ASP_DOWN_SPEED)
p = PL.pos()
DS.on_dispense(UL, f"trough X {BATH[0]} Y {BATH[1]} ZP {BATH[2]}", emptied=True)
print(f"done: dispensed back, tips empty at X {p['X']:.3f} Y {p['Y']:.3f} ZP {p['ZP']:.3f}", flush=True)
