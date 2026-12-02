"""Simulated Festo PGVA-1 pressure / vacuum generator (Modbus TCP), as festo-pgva 0.1.22 and 0.2.1 drive it.

Both driver versions use the same registers and the same sequences (pgva/registers.py is identical); neither
passes the configured unit id, so every request carries pymodbus' default unit id 1.

Input registers (FC 4; also readable with FC 3):
    256 / 257 / 258  vacuum / pressure / output sensor, raw counts (chambers: mbar = raw x -0.277 / x 0.5543)
    259..261         firmware version, sub-version, build. The drivers skip the pump-enable check only for 2.1.3.
    262              status word: bit 0 busy, bits 1-2 pump (0 off, 1 building pressure, vacuum code see quirks),
                     bit 3 pressure tank below threshold, bit 4 vacuum tank below threshold, bit 5 EEPROM write
                     pending, bit 6 target output pressure reached, bit 7 actuation valve (trigger) open,
                     bit 10 exhaust valve management enabled, bit 11 exhaust valve open
    263 / 264        dispense valve open time (ms, high / low word) of the last trigger
    265..268         pump / PGVA life counters (hours, high / low)
    269 / 270 / 271  vacuum chamber / pressure chamber / output pressure in mbar, 16-bit two's complement
    272..274         DAC increments (calibration), 275 last Modbus error word, 278 external sensor,
    281 warning word, 282 error word (bit 2 = a Modbus error happened, read 275)
Holding registers (FC 3 / 6 / 16):
    4096  actuation valve time, ms: writing it opens the output (actuation) valve for that long at once. The drivers
          accept 5..65534; the device rejects outside 5..65535 (last-Modbus-error bit 0, not executed).
    4097 / 4098  vacuum / pressure threshold, raw (driver: mbar / -0.277, mbar / 0.5543)
    4099  output pressure, raw DAC (stored only)
    4108 TCP port, 4109 unit id, 4110 / 4111 vacuum / pressure threshold in mbar
    4112  output pressure setpoint, mbar, two's complement, -450..450 (last-Modbus-error bit 3 outside)
    4113 manual trigger, 4115 DHCP, 4116 external sensor on, 4118 exhaust valve enable, 4119 exhaust volume
    4120  pump enable (0/1): set_output_pressure() reads it first and silently does nothing when it is not 1
    4196  store to EEPROM (EEPROM-pending bit for `eeprom_write_s`), 4197..4199, 4296..4299, 5096..5103, 12288..12298
Write sequence of both drivers (`_set_data`): FC 6 write, then FC 4 reads of the status word until bit 0 is clear
(0.1.22 polls without a sleep or timeout; 0.2.1 the same but gives up after 30 s with TimeoutError).

Behaviour modelled: output pressure follows the setpoint with a first-order lag (`tau_s`), clamped to the chamber
pressures, plus seeded Gaussian noise on every reading; `pressure_setpoint` events; every actuation-valve trigger is
an `actuation_open` / `actuation_close` pair with its duration. Rejected writes set the last-Modbus-error word, as
the driver's messages describe ("The Modbus command was not executed"), unless the quirk says to answer with a
Modbus exception. The last-Modbus-error bit order beyond bit 0 follows the driver's message table (assumed).
"""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass

from .modbus import ModbusDevice, ModbusError
from .trace import Trace
from .wakeup import Wakeup

REG_VACUUM_RAW, REG_PRESSURE_RAW, REG_OUTPUT_RAW = 256, 257, 258
REG_FW, REG_FW_SUB, REG_FW_BUILD, REG_STATUS = 259, 260, 261, 262
REG_DISPENSE_HI, REG_DISPENSE_LO = 263, 264
REG_VACUUM_MBAR, REG_PRESSURE_MBAR, REG_OUTPUT_MBAR = 269, 270, 271
REG_LAST_MODBUS_ERROR, REG_EXT_SENSOR, REG_WARNING, REG_ERROR = 275, 278, 281, 282
INPUT_RANGE = range(256, 283)

REG_ACTUATION, REG_VAC_THRESHOLD, REG_PRESS_THRESHOLD, REG_OUTPUT_DAC = 4096, 4097, 4098, 4099
REG_TCP_PORT, REG_UNIT_ID, REG_VAC_THRESHOLD_MBAR, REG_PRESS_THRESHOLD_MBAR = 4108, 4109, 4110, 4111
REG_OUTPUT_SETPOINT, REG_MANUAL_TRIGGER, REG_DHCP, REG_EXT_SENSOR_ON = 4112, 4113, 4115, 4116
REG_EXHAUST_ENABLE, REG_EXHAUST_VOLUME, REG_PUMP_ENABLE, REG_STORE_EEPROM = 4118, 4119, 4120, 4196
HOLDING = set(range(4096, 4103)) | set(range(4108, 4114)) | {4115, 4116, 4118, 4119, 4120} | \
    set(range(4196, 4200)) | set(range(4296, 4300)) | set(range(5096, 5104)) | set(range(12288, 12299))

# last-Modbus-error word bits (driver message table order; only bit 0 is decoded by the drivers)
MBERR_ACTUATION, MBERR_PRESS_THRESHOLD, MBERR_VAC_THRESHOLD, MBERR_OUTPUT = 0x001, 0x002, 0x004, 0x008
MBERR_UNIT_ID, MBERR_REGISTER = 0x010, 0x100
ERR_MODBUS = 0x04

PRESSURE_FACTOR, VACUUM_FACTOR = 0.5543, -0.277  # mbar per raw count


@dataclass
class PgvaQuirks:
    """Real-device behaviour we have not measured. Each field says what it decides."""

    # Output pressure time constant (s): 0 -> -20 mbar is within the stack's 3 mbar tolerance after ~2 tau.
    tau_s: float = 0.08
    # Dead time (s) before the output starts to follow a new setpoint.
    dead_time_s: float = 0.0
    # Standard deviation (mbar) of the noise on each output pressure reading (seeded; readings are rounded).
    noise_mbar: float = 0.4
    # |output - setpoint| (mbar) inside which status bit 6 "target pressure achieved" is set.
    target_window_mbar: float = 2.0
    # Seconds the busy bit (status bit 0) stays set after any accepted write. Both drivers poll it right after
    # every write (0.1.22 without a sleep).
    busy_after_write_s: float = 0.002
    # Busy stays set while the actuation valve is open, so trigger_actuation_valve() blocks for the trigger time
    # (the drivers have the sleep after the trigger commented out). False: it returns at once.
    busy_during_actuation: bool = True
    # Busy stays set until the output pressure is inside target_window_mbar after a setpoint write (False: the
    # stack's own get_output_pressure() poll is what waits).
    busy_until_pressure_reached: bool = False
    # What a trigger written while the actuation valve is still open does: "restart" (the new time counts from now)
    # or "ignore". With busy_during_actuation the drivers never do this.
    retrigger: str = "restart"
    # Pump status code (bits 1-2) while building vacuum: 0.1.22 decodes 3, 0.2.1 decodes 2; the other one raises
    # KeyError in get_status_word(). Shown only while a chamber is refilling.
    pump_vacuum_code: int = 2
    # Firmware (major, minor, build). Anything but 2.1.3 makes the drivers read PUMP_ENABLE before set_output_pressure.
    firmware: tuple = (2, 0, 45)
    # Rejected writes: False = accepted on the wire, not executed, last-Modbus-error bit set (driver messages);
    # True = Modbus exception 3 (illegal data value).
    reject_with_exception: bool = False
    # Unit ids answered (both drivers send 1 whatever their config says).
    unit_ids: tuple = (0, 1)
    # Chamber refill time constant (s) after a threshold change or when the output draws on it.
    chamber_tau_s: float = 1.0
    # Seconds the EEPROM-pending bit stays set after a store.
    eeprom_write_s: float = 0.2


class Pgva(ModbusDevice):
    def __init__(self, name: str, trace: Trace, quirks: PgvaQuirks | None = None, seed: int = 0,
                 pressure_threshold_mbar: float = 500.0, vacuum_threshold_mbar: float = -500.0,
                 pump_enabled: bool = True, start_mbar: float = 0.0):
        self.name = name
        self.trace = trace
        self.q = quirks or PgvaQuirks()
        self.rng = random.Random(seed)
        self.lock = threading.RLock()
        self.setpoint = start_mbar
        self.out = start_mbar
        self.follow_from = time.perf_counter()
        self.press_threshold = pressure_threshold_mbar
        self.vac_threshold = vacuum_threshold_mbar
        self.press_chamber = pressure_threshold_mbar
        self.vac_chamber = vacuum_threshold_mbar
        self.pump = pump_enabled
        self.holding: dict[int, int] = {a: 0 for a in HOLDING}
        self.holding[REG_PUMP_ENABLE] = int(pump_enabled)
        self.holding[REG_TCP_PORT] = 502
        self.holding[REG_UNIT_ID] = 1
        self.holding[REG_PRESS_THRESHOLD_MBAR] = int(pressure_threshold_mbar) & 0xFFFF
        self.holding[REG_VAC_THRESHOLD_MBAR] = int(vacuum_threshold_mbar) & 0xFFFF
        self.last_modbus_error = 0
        self.busy_until = 0.0
        self.wait_pressure = False
        self.eeprom_until = 0.0
        self.actuation = None            # {"t_open", "t_close", "ms", "n"}
        self.triggers: list[dict] = []   # every closed actuation (also in the trace)
        self.setpoints: list[dict] = []
        self.unit_id = None
        self.last_t = time.perf_counter()
        self._n_trig = 0
        self._wakeup = Wakeup(self.lock, self.advance, name)

    def _t(self, perf: float) -> float:
        return perf - self.trace.t0

    # -- physics ---------------------------------------------------------------------------------------------
    def advance(self, now: float | None = None):
        now = time.perf_counter() if now is None else now
        dt = max(0.0, now - self.last_t)
        self.last_t = now
        # chambers: pump refills toward the thresholds; without the pump they slowly leak toward 0
        k = 1 - math.exp(-dt / self.q.chamber_tau_s)
        if self.pump:
            self.press_chamber += (self.press_threshold - self.press_chamber) * k
            self.vac_chamber += (self.vac_threshold - self.vac_chamber) * k
        else:
            leak = 1 - math.exp(-dt / 60.0)
            self.press_chamber -= self.press_chamber * leak
            self.vac_chamber -= self.vac_chamber * leak
        # output: first-order lag after the dead time, limited by what the chambers hold
        target = min(max(self.setpoint, self.vac_chamber), self.press_chamber)
        t_follow = max(self.last_t - dt, self.follow_from)
        if now > t_follow:
            self.out = target + (self.out - target) * math.exp(-(now - t_follow) / self.q.tau_s)
        # actuation valve
        a = self.actuation
        if a is not None and now >= a["t_close"]:
            self._close_actuation(a["t_close"])
        if self.wait_pressure and abs(self.out - self.setpoint) <= self.q.target_window_mbar:
            self.wait_pressure = False

    def _close_actuation(self, at):
        a, self.actuation = self.actuation, None
        detail = {"trigger": a["n"], "t_open": round(self._t(a["t_open"]), 6), "t_close": round(self._t(at), 6),
                  "duration_ms": round(1000 * (at - a["t_open"]), 3), "commanded_ms": a["ms"],
                  "output_mbar": round(self.out, 2)}
        self.triggers.append(detail)
        self.trace.event(self.name, "actuation_close", detail, t=self._t(at))

    def output_reading(self) -> int:
        return int(round(self.out + self.rng.gauss(0.0, self.q.noise_mbar))) if self.q.noise_mbar else int(round(self.out))

    # -- Modbus ----------------------------------------------------------------------------------------------
    def device_identification(self):
        return {0: b"Festo AG & Co. KG", 1: b"PGVA-1", 2: ".".join(map(str, self.q.firmware)).encode(),
                4: b"PGVA-1 (rigsim)", 5: self.name.encode()}

    def on_unit_id(self, uid: int):
        if uid != self.unit_id:
            self.trace.event(self.name, "unit_id", {"unit_id": uid, "accepted": uid in self.q.unit_ids})
        self.unit_id = uid
        if uid not in self.q.unit_ids:
            raise ModbusError(11, f"unit id {uid} not answered")

    def read_input(self, address, count):
        return self._read(address, count)

    def read_holding(self, address, count):
        return self._read(address, count)

    def _read(self, address, count):
        with self.lock:
            now = time.perf_counter()
            self.advance(now)
            out = []
            for a in range(address, address + count):
                if a in INPUT_RANGE:
                    out.append(self._input(a, now) & 0xFFFF)
                elif a in HOLDING:
                    out.append(self.holding[a] & 0xFFFF)
                else:
                    raise ModbusError(2, f"read of unmapped register {a}")
            if address <= REG_OUTPUT_MBAR < address + count or address <= REG_STATUS < address + count:
                self.trace.sample(self.name, self.state(now))
            return out

    def _input(self, a, now) -> int:
        if a == REG_OUTPUT_MBAR:
            return self.output_reading()
        if a == REG_PRESSURE_MBAR:
            return int(round(self.press_chamber))
        if a == REG_VACUUM_MBAR:
            return int(round(self.vac_chamber))
        if a == REG_OUTPUT_RAW:
            return int(round(2048 + self.out * 4))
        if a == REG_PRESSURE_RAW:
            return int(round(self.press_chamber / PRESSURE_FACTOR))
        if a == REG_VACUUM_RAW:
            return int(round(self.vac_chamber / VACUUM_FACTOR))
        if a in (REG_FW, REG_FW_SUB, REG_FW_BUILD):
            return int(self.q.firmware[a - REG_FW])
        if a == REG_STATUS:
            return self.status_word(now)
        if a in (REG_DISPENSE_HI, REG_DISPENSE_LO):
            ms = self.triggers[-1]["commanded_ms"] if self.triggers else 0
            return (ms >> 16) if a == REG_DISPENSE_HI else ms & 0xFFFF
        if a == REG_LAST_MODBUS_ERROR:
            return self.last_modbus_error
        if a == REG_ERROR:
            return ERR_MODBUS if self.last_modbus_error else 0
        return 0  # life counters, DAC increments, external sensor, warning word

    def status_word(self, now) -> int:
        word = 0
        busy = now < self.busy_until or self.wait_pressure or \
            (self.q.busy_during_actuation and self.actuation is not None)
        word |= int(busy)
        pump_code = 0
        if self.pump and self.press_chamber < 0.95 * self.press_threshold:
            pump_code = 1
        elif self.pump and self.vac_chamber > 0.95 * self.vac_threshold:
            pump_code = self.q.pump_vacuum_code
        word |= pump_code << 1
        word |= int(self.press_chamber < 0.95 * self.press_threshold) << 3
        word |= int(self.vac_chamber > 0.95 * self.vac_threshold) << 4
        word |= int(now < self.eeprom_until) << 5
        word |= int(abs(self.out - self.setpoint) <= self.q.target_window_mbar) << 6
        word |= int(self.actuation is not None) << 7
        word |= int(bool(self.holding[REG_EXHAUST_ENABLE])) << 10
        return word

    def write_registers(self, address, values):
        with self.lock:
            now = time.perf_counter()
            self.advance(now)
            for i, v in enumerate(values):
                self._write(address + i, v, now)

    def _reject(self, a, value, bit, why):
        self.last_modbus_error |= bit
        self.trace.event(self.name, "write_rejected", {"register": a, "value": value, "why": why, "bit": bit})
        if self.q.reject_with_exception:
            raise ModbusError(3, why)

    def _write(self, a, value, now):
        signed = value - 0x10000 if value & 0x8000 else value
        if a not in HOLDING:
            self.last_modbus_error |= MBERR_REGISTER
            raise ModbusError(2, f"write to unmapped register {a}")
        if a == REG_ACTUATION:
            if not 5 <= value <= 65535:
                return self._reject(a, value, MBERR_ACTUATION, "actuation time outside 5..65535 ms")
            self._trigger(value, now)
        elif a == REG_OUTPUT_SETPOINT:
            if not -450 <= signed <= 450:
                return self._reject(a, signed, MBERR_OUTPUT, "output pressure outside -450..450 mbar")
            detail = {"mbar": signed, "previous_mbar": self.setpoint, "output_mbar": round(self.out, 2),
                      "pump": self.pump, "unit_id": self.unit_id}
            self.setpoint = float(signed)
            self.follow_from = now + self.q.dead_time_s
            self.wait_pressure = self.q.busy_until_pressure_reached
            self.setpoints.append({"t": round(self._t(now), 6), **detail})
            self.trace.event(self.name, "pressure_setpoint", detail, t=self._t(now))
        elif a in (REG_PRESS_THRESHOLD, REG_PRESS_THRESHOLD_MBAR):
            mbar = value * PRESSURE_FACTOR if a == REG_PRESS_THRESHOLD else signed
            if not 200 <= mbar <= 1000:
                return self._reject(a, value, MBERR_PRESS_THRESHOLD, "pressure threshold outside 200..1000 mbar")
            self.press_threshold = mbar
            self.trace.event(self.name, "pressure_threshold", {"mbar": round(mbar, 1), "register": a, "raw": value})
        elif a in (REG_VAC_THRESHOLD, REG_VAC_THRESHOLD_MBAR):
            mbar = value * VACUUM_FACTOR if a == REG_VAC_THRESHOLD else signed
            if not -900 <= mbar <= -200:
                return self._reject(a, value, MBERR_VAC_THRESHOLD, "vacuum threshold outside -900..-200 mbar")
            self.vac_threshold = mbar
            self.trace.event(self.name, "vacuum_threshold", {"mbar": round(mbar, 1), "register": a, "raw": value})
        elif a == REG_PUMP_ENABLE:
            if value not in (0, 1):
                return self._reject(a, value, MBERR_REGISTER, "pump enable is 0/1")
            if bool(value) != self.pump:
                self.trace.event(self.name, "pump", {"enabled": bool(value)})
            self.pump = bool(value)
        elif a == REG_UNIT_ID and not 1 <= value <= 247:
            return self._reject(a, value, MBERR_UNIT_ID, "unit id outside 1..247")
        elif a == REG_STORE_EEPROM:
            self.eeprom_until = now + self.q.eeprom_write_s
            self.trace.event(self.name, "store_eeprom", {"value": value})
        else:
            self.trace.event(self.name, "register_write", {"register": a, "value": value})
        self.holding[a] = value
        self.busy_until = max(self.busy_until, now + self.q.busy_after_write_s)

    def _trigger(self, ms, now):
        if self.actuation is not None:
            self.trace.event(self.name, "retrigger", {"action": self.q.retrigger, "ms": ms,
                                                      "trigger": self.actuation["n"]}, t=self._t(now))
            if self.q.retrigger == "ignore":
                return
            self.actuation["t_close"] = now + ms / 1000
            self.actuation["ms"] = ms
        else:
            self._n_trig += 1
            self.actuation = {"t_open": now, "t_close": now + ms / 1000, "ms": ms, "n": self._n_trig}
            self.trace.event(self.name, "actuation_open", {"trigger": self._n_trig, "ms": ms,
                                                           "output_mbar": round(self.out, 2),
                                                           "setpoint_mbar": self.setpoint}, t=self._t(now))
        self._wakeup.at(self.actuation["t_close"])

    def state(self, now: float | None = None) -> dict:
        now = time.perf_counter() if now is None else now
        return {"output_mbar": round(self.out, 3), "setpoint_mbar": self.setpoint,
                "pressure_chamber_mbar": round(self.press_chamber, 1), "vacuum_chamber_mbar": round(self.vac_chamber, 1),
                "pump": self.pump, "actuation_open": self.actuation is not None,
                "busy": bool(self.status_word(now) & 1), "last_modbus_error": self.last_modbus_error}
