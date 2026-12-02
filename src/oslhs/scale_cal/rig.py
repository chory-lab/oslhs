"""
Gravimetric pipettor calibration rig: raw pipettor commands + continuous scale logging.

The reservoir sits on the scale with all 8 tips submerged. Aspirating lowers the
reservoir weight, dispensing raises it. Mass in mg ~= volume in uL (water).

Talks to the pipettor service directly through PipettorClient. The only gantry motion
allowed is the ZP axis lifting the tips straight up out of the reservoir and back down
to where they started (ZLift); no other axis is ever commanded.
"""

import csv
import os
import statistics
import sys
import threading
import time
from dataclasses import dataclass

from oslhs.config import DIGITAL_SCALE_DIR, SCALE_PORT; sys.path.insert(0, DIGITAL_SCALE_DIR)  # (oslhs)

from collections import deque

from application_services.client.gantry_client import GantryClient
from application_services.client.pipettor_client import PipettorClient
from ussolid_scale import USSolidScale

pass  # (oslhs) removed: sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oslhs.records.bbox import act, fmt_list  # noqa: E402

WATER_DENSITY = 0.997  # g/mL at ~25 C; uL = mg / density

# Hard limits. Long aspirates at low vacuum can lift water past the tip into the valve.
MAX_ASPIRATE_OT_MS = {10: 1600, 20: 1000, 50: 600, 100: 400}   # |pressure| mbar -> max ms (global)
# With model-based per-channel caps (rig.channel_caps) a channel may go up to these hard limits.
ABS_ASPIRATE_OT_MS = {10: 2600, 20: 1500, 50: 1000, 100: 600}   # -10: ch2 needs ~2.8 s for 300 uL
MAX_DISPENSE_OT_MS = 1500
MAX_MEAN_ASPIRATE_UL = 500   # abort if the mean per-channel aspirate exceeds this

# Weighing (from 2026-10-07 14:30; before: 25-reading mean, no drift check, every 'before' re-weighed)
SETTLE_AVERAGE = 15          # readings averaged for a settled weight (~3 s at 4.9 Hz)
MAX_DRIFT_G_PER_S = 0.003    # a window still drifting faster than this is not settled (slow drip / creep)
REUSE_S = 3.0                # a settled weight this recent, with no motion since, serves as the next 'before'


class RigError(RuntimeError):
    pass


@dataclass
class Settled:
    value_g: float
    t: float
    spread_g: float


AXES = {
    "X": {"ip": "192.168.0.100", "unique_id": None},
    "Y": {"ip": "192.168.0.101", "unique_id": None},
    "ZG": {"ip": "192.168.0.102", "unique_id": None},
    "ZP": {"ip": "192.168.0.103", "unique_id": None},
}
# GetLocation returns positions in the *server's* axis order (flat-server/main.py):
# ZP, ZG, X, Y. The proto carries no names, so this must match that config.
LOCATION_ORDER = ("ZP", "ZG", "X", "Y")
MAX_LIFT_MM = 60
VERIFY_MM = 2.0


class ZLift:
    """Moves only ZP, between the starting (submerged) position and `lift_mm` above it.

    Machine ZP increases downward (world z = 223 - ZP), so up is a smaller ZP. No target
    is ever allowed below (greater than) the starting position. The first move is a small
    lift that checks only the ZP reading changed, and by the expected amount and sign.
    """

    def __init__(self, host, port, lift_mm=50.0, up_speed=30.0, down_speed=15.0):
        if not 0 < lift_mm <= MAX_LIFT_MM:
            raise RigError(f"Lift {lift_mm} mm outside 0-{MAX_LIFT_MM} mm")
        self.gantry = GantryClient(host, port, AXES)
        self.lift_mm = lift_mm
        self.up_speed = up_speed
        self.down_speed = down_speed
        self.z_down = self.zp()
        self.z_up = self.z_down - lift_mm
        if self.z_up < 0:
            raise RigError(f"Lift would go above ZP 0 (start {self.z_down:.2f})")
        self.is_up = False
        self.verified = False

    def positions(self):
        coords = self.gantry.get_location().coordinates
        if len(coords) != len(LOCATION_ORDER):
            raise RigError(f"Expected {len(LOCATION_ORDER)} axis positions, got {len(coords)}")
        return {name: c.position for name, c in zip(LOCATION_ORDER, coords)}

    def zp(self):
        return self.positions()["ZP"]

    def _move(self, target, speed):
        if target > self.z_down + 0.05:
            raise RigError(f"Refusing ZP target {target:.2f}: below the submerged start {self.z_down:.2f}")
        if target < self.z_up - 0.05:
            raise RigError(f"Refusing ZP target {target:.2f}: above the lift height {self.z_up:.2f}")
        status = self.gantry.move_to(deque([{"ZP": {"position": target, "velocity": speed,
                                                     "position_type": "absolute"}}]))
        if getattr(status, "code", 0) != 0:
            raise RigError(f"ZP move failed: {status.message}")
        now = self.zp()
        if abs(now - target) > 0.5:
            raise RigError(f"ZP at {now:.2f}, expected {target:.2f}")

    def verify(self):
        """Lift VERIFY_MM and confirm only ZP moved, upward, by that amount; then go back."""
        before = self.positions()
        self._move(self.z_down - VERIFY_MM, self.up_speed)
        after = self.positions()
        for name in LOCATION_ORDER:
            moved = after[name] - before[name]
            expected = -VERIFY_MM if name == "ZP" else 0.0
            if abs(moved - expected) > 0.3:
                raise RigError(f"Verify failed: {name} moved {moved:+.2f} mm, expected {expected:+.2f}. "
                               f"before={before} after={after}")
        self._move(self.z_down, self.down_speed)
        self.verified = True
        print(f"ZP verified: start {self.z_down:.2f}, lift target {self.z_up:.2f}")

    def up(self):
        if not self.verified:
            self.verify()
        self._move(self.z_up, self.up_speed)
        self.is_up = True

    def down(self):
        self._move(self.z_down, self.down_speed)
        self.is_up = False


class ScaleLogger:
    """Reads the scale continuously in a background thread and logs every reading."""

    def __init__(self, port, csv_path):
        self.scale = USSolidScale(port)
        self.readings = []  # (t, grams)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # append when the file exists (a resumed run): mode "w" here once wiped a run's first readings
        new = not (os.path.exists(csv_path) and os.path.getsize(csv_path) > 0)
        self._csv = open(csv_path, "w" if new else "a", newline="")
        self._writer = csv.writer(self._csv)
        if new:
            self._writer.writerow(["t", "grams"])
        self._error = None

    def start(self):
        self.scale.open()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.wait_for_readings(5, timeout=10)

    def _run(self):
        try:
            for r in self.scale.stream():
                if self._stop.is_set():
                    break
                with self._lock:
                    self.readings.append((r.timestamp, r.value))
                self._writer.writerow([f"{r.timestamp:.3f}", r.value])
                self._csv.flush()   # ADDED 2026-11-14: every reading on disk at once (a killed run lost its unflushed tail)
        except Exception as e:  # surfaced to the main thread on the next query
            self._error = e

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
        self.scale.close()
        self._csv.close()

    def _check(self):
        if self._error:
            raise RigError(f"Scale logger died: {self._error!r}")

    def since(self, t0):
        self._check()
        with self._lock:
            return [r for r in self.readings if r[0] >= t0]

    def wait_for_readings(self, n, timeout):
        t0 = time.time()
        while len(self.since(t0)) < n:
            if time.time() - t0 > timeout:
                raise RigError("No scale readings; is the scale on and in continuous mode?")
            time.sleep(0.05)

    def settled(self, after, window=15, tolerance=0.02, timeout=60.0):
        """Mean of `average` readings starting at the first `window` consecutive readings after
        `after` that span <= tolerance.

        The scale reads in 0.01 g steps but its readings dither across steps, so a mean resolves
        below the step size where a median would snap to it. A window that still trends (a slow
        drift that stays inside the tolerance) is skipped.
        """
        average = max(window, SETTLE_AVERAGE)
        deadline = time.time() + timeout
        while time.time() < deadline:
            rs = self.since(after)
            for i in range(len(rs) - window + 1):
                vals = [v for _, v in rs[i:i + window]]
                if max(vals) - min(vals) > tolerance:
                    continue
                if len(rs) < i + average:
                    break  # settled; wait for the rest of the averaging window
                vals = [v for _, v in rs[i:i + average]]
                ts = [t for t, _ in rs[i:i + average]]
                tm, vm = statistics.fmean(ts), statistics.fmean(vals)
                sxx = sum((t - tm) ** 2 for t in ts)
                slope = sum((t - tm) * (v - vm) for t, v in zip(ts, vals)) / sxx if sxx > 0 else 0.0
                if abs(slope) > MAX_DRIFT_G_PER_S:
                    continue
                if max(vals) - min(vals) <= tolerance + 0.01:
                    return Settled(statistics.fmean(vals), rs[i + average - 1][0], max(vals) - min(vals))
            time.sleep(0.1)
        raise RigError(f"Scale did not settle within {timeout}s (tolerance {tolerance} g)")




class Rig:
    """Raw pipettor commands with gravimetric readout.

    With lift_mm set, every command runs as: (tips up) settle -> ZP down -> command -> ZP up -> settle,
    so both weights are read with the tips out of the water and buoyancy cancels. The rig starts
    with the tips submerged and returns them there on exit.
    """

    def __init__(self, out_dir, scale_port=SCALE_PORT, host="localhost", port="50051", lift_mm=None):
        os.makedirs(out_dir, exist_ok=True)
        self.out_dir = out_dir
        self.pipettor = PipettorClient(host, port)
        self.lift = ZLift(host, port, lift_mm) if lift_mm else None
        self.scale = ScaleLogger(scale_port, os.path.join(out_dir, "readings.csv"))
        tp = os.path.join(out_dir, "trials.csv")
        last = 0
        if os.path.exists(tp) and os.path.getsize(tp) > 0:      # resumed run: append, keep numbering going
            with open(tp, newline="") as f:
                last = max((int(r["trial"]) for r in csv.DictReader(f) if r.get("trial", "").isdigit()), default=0)
            self._trials = open(tp, "a", newline="")
            self._tw = csv.writer(self._trials)
        else:
            self._trials = open(tp, "w", newline="")
            self._tw = csv.writer(self._trials)
            self._tw.writerow(["trial", "cycle", "kind", "label", "pressure", "n_open",
                               *[f"ot{c}" for c in range(8)],
                               "t_start", "t_end", "before_g", "after_g", "delta_mg", "delta_ul",
                               "settle_s", "spread_g"])
        self.trial = last
        self.start_g = None

    def __enter__(self):
        self.scale.start()
        if self.lift:
            print(f"ZP submerged at {self.lift.z_down:.2f}, lift to {self.lift.z_up:.2f}")
            self.lift.up()
        self._last = self.scale.settled(time.time())
        self.start_g = self._last.value_g
        return self

    def _before(self):
        """Settled weight now: the last settled weight if it is recent (nothing has moved since
        each fire/blank ends with the tips up), else a fresh one."""
        last = getattr(self, "_last", None)
        if last is None or time.time() - last.t > REUSE_S:
            last = self.scale.settled(time.time())
            self._last = last
        return last

    def __exit__(self, *exc):
        try:
            if self.lift and self.lift.is_up:
                self.lift.down()
        finally:
            self.scale.stop()
            self._trials.close()

    def cumulative_mg(self):
        return (self._before().value_g - self.start_g) * 1000

    def _validate(self, pressure, ots):
        if not ots:
            raise RigError("No channels given")
        for ch, ot in ots.items():
            if not 0 <= ch <= 7:
                raise RigError(f"Bad channel {ch}")
            if ot <= 0:
                raise RigError(f"Opening time must be > 0 (omit closed channels), got {ot} on ch{ch}")
        if pressure < 0:
            caps = getattr(self, "channel_caps", None)
            if caps:
                hard = ABS_ASPIRATE_OT_MS.get(abs(pressure))
                if hard is None:
                    raise RigError(f"No aspirate OT cap defined for {pressure} mbar")
                for ch, ot in ots.items():
                    if ot > min(caps[ch], hard):
                        raise RigError(f"Aspirate OT {ot} ms on ch{ch} exceeds its cap {min(caps[ch], hard)} ms")
            else:
                cap = MAX_ASPIRATE_OT_MS.get(abs(pressure))
                if cap is None:
                    raise RigError(f"No aspirate OT cap defined for {pressure} mbar")
                if max(ots.values()) > cap:
                    raise RigError(f"Aspirate OT {max(ots.values())} ms exceeds cap {cap} ms at {pressure} mbar")
        elif max(ots.values()) > MAX_DISPENSE_OT_MS:
            raise RigError(f"Dispense OT exceeds cap {MAX_DISPENSE_OT_MS} ms")
        if not -450 <= pressure <= 450 or pressure == 0:
            raise RigError(f"Pressure {pressure} mbar out of range")

    def fire(self, pressure, ots, cycle=None, kind="", label="", expected=None):
        """Run one raw command and return the settled mass change in mg (negative = aspirated).
        expected: optional {channel: planned uL}, only for the blackbox action log."""
        self._validate(pressure, ots)
        before = self._before()
        if self.lift:
            self.lift.down()
        t_start = time.time()
        status = self.pipettor.raw_command(
            [{"channel": ch, "pressure": int(pressure), "opening_time": int(ot)} for ch, ot in sorted(ots.items())]
        )
        t_end = time.time()
        if status.code != 0:
            raise RigError(f"raw_command failed: code={status.code} message={status.message!r}")
        if self.lift:
            self.lift.up()
        after = self.scale.settled(time.time())
        self._last = after
        delta_mg = (after.value_g - before.value_g) * 1000
        self.trial += 1
        self._tw.writerow([self.trial, cycle, kind, label, pressure, len(ots),
                           *[ots.get(c, 0) for c in range(8)],
                           f"{t_start:.3f}", f"{t_end:.3f}", before.value_g, after.value_g,
                           round(delta_mg, 1), round(delta_mg / WATER_DENSITY, 1),
                           round(after.t - t_end, 2), after.spread_g])
        self._trials.flush()
        planned = ""
        if expected:
            planned = f", planned uL ch1-8 {fmt_list([expected.get(c) for c in range(8)])} (total {sum(expected.values()):.1f})"
        act((kind or "fire").upper(), f"{label} cycle {cycle}: {pressure:+d} mbar, valve ms ch1-8 "
            f"{fmt_list([ots.get(c, 0) for c in range(8)])}{planned}; measured {delta_mg / WATER_DENSITY:+.1f} uL "
            f"on the scale (settled {after.t - t_end:.1f} s)")
        return delta_mg

    def clear(self, cycle=None, label="", pressure=100, ot=400):
        return self.fire(pressure, {c: ot for c in range(8)}, cycle, "clear", label)

    def blank(self, cycle=None, label="blank", hold_s=1.5):
        """Lower, wait, lift and settle with no valve fired: measures handling/measurement noise."""
        before = self._before()
        if self.lift:
            self.lift.down()
        t_start = time.time()
        time.sleep(hold_s)
        t_end = time.time()
        if self.lift:
            self.lift.up()
        after = self.scale.settled(time.time())
        self._last = after
        delta_mg = (after.value_g - before.value_g) * 1000
        self.trial += 1
        act("BLANK", f"{label} cycle {cycle}: lower/lift, no valve; scale change {delta_mg / WATER_DENSITY:+.1f} uL")
        self._tw.writerow([self.trial, cycle, "blank", label, 0, 0, *[0] * 8,
                           f"{t_start:.3f}", f"{t_end:.3f}", before.value_g, after.value_g,
                           round(delta_mg, 1), round(delta_mg / WATER_DENSITY, 1),
                           round(after.t - t_end, 2), after.spread_g])
        self._trials.flush()
        return delta_mg

    def cycle(self, cycle, asp_pressure, asp_ots, disp_pressure=None, disp_ots=None, label="",
              balance_tol_mg=60, max_cumulative_loss_mg=300, loss_allowance_per_cycle_mg=60,
              asp_expected=None, disp_expected=None):
        """Aspirate, optional test dispense, then a clear dispense; check the water balances out.

        Returns (aspirate_ul, dispense_ul) as positive volumes (dispense_ul is None if no test dispense).
        """
        asp = self.fire(asp_pressure, asp_ots, cycle, "aspirate", label, expected=asp_expected)
        mean_ul = -asp / WATER_DENSITY / len(asp_ots)
        if mean_ul > MAX_MEAN_ASPIRATE_UL:
            self.clear(cycle, label)
            raise RigError(f"Mean aspirate {mean_ul:.0f} uL/channel exceeds {MAX_MEAN_ASPIRATE_UL}; aborting")
        disp = self.fire(disp_pressure, disp_ots, cycle, "dispense", label, expected=disp_expected) if disp_ots else None
        residual = asp + (disp or 0.0) + self.clear(cycle, label)
        if abs(residual) > balance_tol_mg:
            residual += self.clear(cycle, label)  # one more try
        # Clears blow air through submerged tips and splash a few mg out per cycle, so the
        # allowed loss grows with the number of cycles; a leak into the pneumatics would
        # lose far faster than the per-cycle allowance.
        self.cycles_done = getattr(self, "cycles_done", 0) + 1
        limit = max_cumulative_loss_mg + loss_allowance_per_cycle_mg * self.cycles_done
        cum = self.cumulative_mg()
        print(f"    cycle {cycle}: residual {residual:+.0f} mg, cumulative {cum:+.0f} mg (limit -{limit:.0f})")
        if cum < -limit:
            raise RigError(f"Cumulative water loss {cum:+.0f} mg exceeds {limit:.0f} mg")
        return -asp / WATER_DENSITY, (disp / WATER_DENSITY if disp is not None else None)
