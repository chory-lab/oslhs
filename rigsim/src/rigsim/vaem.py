"""Simulated Festo VAEM 8-valve controller (Modbus TCP), as festo-vaem 0.0.10 (flat-server) and 0.3.x drive it.

Register map (both drivers, vaem_communication.py `_transfer`): one 7-word window at holding register 0, accessed
with FC 23 (write 7 words at 0, then read 7 words at 0). FC 16 + FC 3 on the same window work the same way.
    request  (written)  word 0  access << 8 | data type     access 0 read, 1 write; type 1 u8, 2 u16, 3 u32, 4 u64
                        word 1  parameter index
                        word 2  sub-index << 8 | error (0)  sub-index = valve - 1 for per-valve parameters
                        word 3..6  transfer value, u64 big-endian (struct ">BBHBBQ")
    response (read)     the same layout: echo of access / type / index / sub-index, error code in the low byte of
                        word 2, value = the parameter's value (reads) or the value written (writes).

Parameters (index: type, sub-index, meaning):
    0x01 u16  0     control word. bit 0 start the selected valves (rising edge), bit 2 stop (close all now),
                    bit 3 reset errors. Drivers: 0.0.10 open = 0x09, 0x08, 0x08; 0.3.x open = 0x01 (0x09 when
                    error handling is off), 0x00. Close: 0x04 then 0x08 (0.0.10) / 0x08, 0x00 (0.3.x).
    0x02 u16  0     status word (read only): bit 0 Status (a valve is open), bit 3 Error, bit 4 Readiness
                    (1 = ready, 0 = busy timing valves), bits 6-7 operating mode, bits 8-15 valve 1..8
    0x04 u16  v-1   nominal voltage, mV, 8000..24000
    0x05 u16  v-1   inrush current, mA, 20..1000
    0x06 u16  v-1   holding current, mA, 20..400
    0x07 u32  v-1   switching (opening) time, counts of 0.2 ms (drivers send int(ms / 0.2))
    0x08 u32  v-1   pickup time, counts of 0.2 ms, 1..500 ms (0.3.0 client limit; 0.3.1 checks 1..100)
    0x09 u8   0     operating mode: 0 = start by control word (both drivers write 0 at init), 1/2 = 24 V input
    0x0B / 0x11 u32 save parameters to EEPROM, value 99999 (0.3.x uses 0x0B, 0.0.10 uses 0x11)
    0x13 u8   0     selected valves, bit mask (valve n = bit n-1). Drivers read it (the request's value is the
                    valve's bit and is ignored), OR / AND-NOT their valve, write it back.
    0x16 u32  v-1   delay time (start -> valve opens), counts of 0.2 ms
    0x2D u8   0     error handling: 0 = active, 1 = off (0.3.x writes `not activate`; 0.0.10 never touches it)
    0x2E u32  v-1   current reduction time (0.0.10: "hit and hold"), counts of 0.2 ms

Error codes in the response (our convention, not measured): 1 unknown index, 2 sub-index out of range, 3 value out
of range, 4 data type does not match the index, 5 parameter is read only, 6 start refused (error pending).

Behaviour modelled: a start edge opens every selected valve with a non-zero switching time, at start + delay time,
for its switching time; Readiness goes 0 while any valve of that start is still timing and back to 1 when the
longest has closed; stop closes them all at once. Every valve's actual open interval is an event (`valve_open`,
`valve_close` with t_open, t_close, duration_ms), stamped with the exact modelled time, not the time it was polled;
a sleeping wake-up thread flushes the close events even if nobody polls. Unit ids are recorded (`unit_id` event).
"""

from __future__ import annotations

import struct
import threading
import time
from dataclasses import dataclass

from .modbus import ModbusDevice, ModbusError
from .trace import Trace
from .wakeup import Wakeup

WINDOW = 7
READ, WRITE = 0, 1
U8, U16, U32, U64 = 1, 2, 3, 4
IDX_CONTROL, IDX_STATUS, IDX_VOLTAGE, IDX_INRUSH, IDX_HOLDING = 0x01, 0x02, 0x04, 0x05, 0x06
IDX_SWITCHING, IDX_PICKUP, IDX_OPMODE, IDX_SAVE_NEW, IDX_SAVE_OLD = 0x07, 0x08, 0x09, 0x0B, 0x11
IDX_SELECT, IDX_DELAY, IDX_ERROR_HANDLING, IDX_REDUCTION = 0x13, 0x16, 0x2D, 0x2E
CW_START, CW_STOP, CW_RESET = 0x01, 0x04, 0x08
ERR_INDEX, ERR_SUBINDEX, ERR_RANGE, ERR_TYPE, ERR_READ_ONLY, ERR_START_REFUSED = 1, 2, 3, 4, 5, 6
COUNT_MS = 0.2  # one switching / delay / pickup time count

# index -> (data type, per valve, min, max, default, name). Limits are in device units.
PARAMS = {
    IDX_VOLTAGE: (U16, True, 8000, 24000, 24000, "nominal_voltage_mv"),
    IDX_INRUSH: (U16, True, 20, 1000, 300, "inrush_current_ma"),
    IDX_HOLDING: (U16, True, 20, 400, 100, "holding_current_ma"),
    IDX_SWITCHING: (U32, True, 0, 0xFFFFFFFF, 0, "switching_time_counts"),
    IDX_PICKUP: (U32, True, 5, 2500, 25, "pickup_time_counts"),
    IDX_DELAY: (U32, True, 0, 0xFFFFFFFF, 0, "delay_time_counts"),
    IDX_REDUCTION: (U32, True, 0, 0xFFFFFFFF, 0, "current_reduction_counts"),
}


@dataclass
class VaemQuirks:
    """Real-device behaviour we have not measured. Each field says what it decides."""

    # Seconds from the start edge until Readiness shows 0. The stacks loop `open_valve(); get_status()` until
    # Readiness == 0, so with a delay > 0 they send extra start commands (see `restart_while_busy`), and a valve set
    # shorter than the delay is started again and again (Readiness never shows 0 to them).
    busy_delay_s: float = 0.0
    # What a start edge does while valves of an earlier start are still timing: "ignore" (they keep their interval)
    # or "restart" (each selected valve's interval restarts from this edge, i.e. it stays open longer).
    restart_while_busy: str = "ignore"
    # Start is triggered by a "edge" (0 -> 1 of control word bit 0) or "level" (every write with bit 0 set).
    start_trigger: str = "edge"
    # Seconds from the start edge to the valves physically opening (before any per-valve delay time).
    open_latency_s: float = 0.0
    # Status bits 8-15 show the valves that are "open" now, or the "selected" mask.
    status_valve_bits: str = "open"
    # Unit ids the device answers; any other gets Modbus exception 11. flat-server uses 0, Festo's examples 1.
    unit_ids: tuple = (0, 1)
    # A start with no valve selected sets the Error bit (when error handling is active).
    error_on_empty_start: bool = True
    # While Error is set and error handling is active, a start without bit 3 (reset) in the same word is refused
    # (errorRet 6, no valve opens). 0.3.x with error handling on sends 0x01 alone; 0.0.10 always sends 0x09.
    refuse_start_on_error: bool = True
    # Indices that save parameters: 0x0B (0.3.x) and/or 0x11 (0.0.10). Any other is an unknown index.
    save_indices: tuple = (IDX_SAVE_NEW, IDX_SAVE_OLD)
    # Check that the request's data type matches the index (errorRet 4 if not).
    check_data_type: bool = True


class Vaem(ModbusDevice):
    def __init__(self, name: str, trace: Trace, quirks: VaemQuirks | None = None):
        self.name = name
        self.trace = trace
        self.q = quirks or VaemQuirks()
        self.lock = threading.RLock()
        self.params = {idx: [spec[4]] * 8 for idx, spec in PARAMS.items()}
        self.control_word = 0
        self.selected = 0
        self.opmode = 0
        self.error = False
        self.error_handling_off = 0      # register value: 0 active, 1 off
        self.response = [0] * WINDOW
        self.unit_id = None
        self.unit_ids_seen: set[int] = set()
        self.run = None                  # current start: {"t_start", "busy_from", "end", "valves": {v: rec}}
        self.starts = 0
        self.saves = 0
        self._wakeup = Wakeup(self.lock, self.advance, name)
        self.intervals: list[dict] = []  # every closed valve interval (also in the trace), for tests and scripts

    # -- time ------------------------------------------------------------------------------------------------
    def _t(self, perf: float) -> float:
        return perf - self.trace.t0

    def advance(self, now: float | None = None):
        """Emit the valve opens / closes and the end of busy that have happened up to `now`."""
        now = time.perf_counter() if now is None else now
        run = self.run
        if run is None or run.get("done"):
            return
        for v, rec in sorted(run["valves"].items(), key=lambda kv: kv[1]["open_at"]):
            if not rec["opened"] and rec["open_at"] <= now:
                rec["opened"] = True
                self.trace.event(self.name, "valve_open", {
                    "valve": v, "t_open": round(self._t(rec["open_at"]), 6), "commanded_ms": rec["commanded_ms"],
                    "switching_counts": rec["counts"], "delay_ms": rec["delay_ms"], "start": run["n"]},
                    t=self._t(rec["open_at"]))
        for v, rec in sorted(run["valves"].items(), key=lambda kv: kv[1]["close_at"]):
            if rec["opened"] and not rec["closed"] and rec["close_at"] <= now:
                self._emit_close(v, rec, rec["close_at"], stopped=False)
        if all(r["closed"] for r in run["valves"].values()) and now >= run["end"]:
            run["done"] = True
            self.trace.event(self.name, "ready", {"start": run["n"], "busy_ms": round(1000 * (run["end"] - run["t_start"]), 3)},
                             t=self._t(run["end"]))
            self.trace.sample(self.name, self.state(now))

    def _emit_close(self, v, rec, at, stopped):
        rec["closed"] = True
        rec["close_at"] = at
        detail = {"valve": v, "t_open": round(self._t(rec["open_at"]), 6), "t_close": round(self._t(at), 6),
                  "duration_ms": round(1000 * (at - rec["open_at"]), 3), "commanded_ms": rec["commanded_ms"],
                  "stopped": stopped, "start": self.run["n"]}
        self.intervals.append(detail)
        self.trace.event(self.name, "valve_close", detail, t=self._t(at))

    # -- Modbus ----------------------------------------------------------------------------------------------
    def device_identification(self):
        return {0: b"Festo AG & Co. KG", 1: b"VAEM-L1-S-8-PT", 2: b"rigsim", 4: b"VAEM (rigsim)",
                5: self.name.encode()}

    def on_unit_id(self, uid: int):
        if uid not in self.unit_ids_seen or uid != self.unit_id:
            self.trace.event(self.name, "unit_id", {"unit_id": uid, "accepted": uid in self.q.unit_ids})
        self.unit_ids_seen.add(uid)
        self.unit_id = uid
        if uid not in self.q.unit_ids:
            raise ModbusError(11, f"unit id {uid} not answered")

    def read_holding(self, address, count):
        with self.lock:
            self.advance()
            if address == 0 and 1 <= count <= WINDOW:
                return self.response[:count]
            raise ModbusError(2, f"read of unmapped registers {address}+{count}")

    def write_registers(self, address, values):
        with self.lock:
            now = time.perf_counter()
            self.advance(now)
            if address != 0 or len(values) != WINDOW:
                raise ModbusError(2, f"write of {len(values)} words at {address}: the VAEM takes 7 words at 0")
            raw = b"".join(int(w).to_bytes(2, "big") for w in values)
            access, dtype, index, sub, _err, value = struct.unpack(">BBHBBQ", raw)
            err, out = self._request(access, dtype, index, sub, value, now)
            self.response = list(struct.unpack(">7H", struct.pack(">BBHBBQ", access, dtype, index, sub, err, out)))

    # -- parameter requests ----------------------------------------------------------------------------------
    def _request(self, access, dtype, index, sub, value, now) -> tuple[int, int]:
        """Returns (error code, value for the response)."""
        if access not in (READ, WRITE):
            return self._reject(ERR_INDEX, access, index, sub, value, "bad access")
        if index == IDX_STATUS:
            if access == WRITE:
                return self._reject(ERR_READ_ONLY, access, index, sub, value, "status word is read only")
            if self.q.check_data_type and dtype != U16:
                return self._reject(ERR_TYPE, access, index, sub, value, "status word is u16")
            word = self.status_word(now)
            self.trace.sample(self.name, self.state(now))
            return 0, word
        if index == IDX_CONTROL:
            if self.q.check_data_type and dtype != U16:
                return self._reject(ERR_TYPE, access, index, sub, value, "control word is u16")
            if access == READ:
                return 0, self.control_word
            if value > 0xFFFF:
                return self._reject(ERR_RANGE, access, index, sub, value, "control word > 16 bit")
            return self._control(value, now), value
        if index == IDX_SELECT:
            if self.q.check_data_type and dtype != U8:
                return self._reject(ERR_TYPE, access, index, sub, value, "selection is u8")
            if access == READ:
                return 0, self.selected
            if value > 0xFF:
                return self._reject(ERR_RANGE, access, index, sub, value, "selection mask > 8 bit")
            if value != self.selected:
                self.trace.event(self.name, "select", {"mask": value, "valves": _valves(value),
                                                       "added": _valves(value & ~self.selected),
                                                       "removed": _valves(self.selected & ~value)})
            self.selected = value
            return 0, value
        if index == IDX_OPMODE:
            if self.q.check_data_type and dtype != U8:
                return self._reject(ERR_TYPE, access, index, sub, value, "operating mode is u8")
            if access == READ:
                return 0, self.opmode
            if value > 2:
                return self._reject(ERR_RANGE, access, index, sub, value, "operating mode 0..2")
            self.trace.event(self.name, "operating_mode", {"mode": value, "previous": self.opmode})
            self.opmode = value
            return 0, value
        if index == IDX_ERROR_HANDLING:
            if self.q.check_data_type and dtype != U8:
                return self._reject(ERR_TYPE, access, index, sub, value, "error handling is u8")
            if access == READ:
                return 0, self.error_handling_off
            if value > 1:
                return self._reject(ERR_RANGE, access, index, sub, value, "error handling 0/1")
            self.trace.event(self.name, "error_handling", {"active": value == 0, "register": value})
            self.error_handling_off = value
            return 0, value
        if index in (IDX_SAVE_NEW, IDX_SAVE_OLD):
            if index not in self.q.save_indices:
                return self._reject(ERR_INDEX, access, index, sub, value, "save index not honoured (quirk)")
            if access == WRITE:
                self.saves += 1
                self.trace.event(self.name, "save_parameters", {"index": index, "value": value,
                                                                "driver": "0.3.x" if index == IDX_SAVE_NEW else "0.0.10"})
            return 0, value
        if index in PARAMS:
            ptype, _per_valve, lo, hi, _default, pname = PARAMS[index]
            if self.q.check_data_type and dtype != ptype:
                return self._reject(ERR_TYPE, access, index, sub, value, f"{pname} is type {ptype}")
            if sub > 7:
                return self._reject(ERR_SUBINDEX, access, index, sub, value, "sub-index is valve - 1 (0..7)")
            if access == READ:
                return 0, self.params[index][sub]
            if not lo <= value <= hi:
                return self._reject(ERR_RANGE, access, index, sub, value, f"{pname} limits {lo}..{hi}")
            self.params[index][sub] = value
            detail = {"valve": sub + 1, pname: value}
            if index in (IDX_SWITCHING, IDX_DELAY, IDX_PICKUP, IDX_REDUCTION):
                detail["ms"] = round(value * COUNT_MS, 3)
            self.trace.event(self.name, "switching_time" if index == IDX_SWITCHING else "param_write", detail)
            return 0, value
        return self._reject(ERR_INDEX, access, index, sub, value, "unknown index")

    def _reject(self, err, access, index, sub, value, why):
        self.trace.event(self.name, "param_rejected", {"error": err, "access": access, "index": index, "sub": sub,
                                                       "value": value, "why": why})
        return err, value

    # -- control word ----------------------------------------------------------------------------------------
    def _control(self, cw, now) -> int:
        prev, self.control_word = self.control_word, cw
        self.trace.event(self.name, "control_word", {"value": cw, "previous": prev}, t=self._t(now))
        err = 0
        if cw & CW_RESET and self.error:
            self.error = False
            self.trace.event(self.name, "error_cleared", {}, t=self._t(now))
        if cw & CW_STOP:
            self._stop(now)
        rising = bool(cw & CW_START) and not (prev & CW_START)
        if (rising if self.q.start_trigger == "edge" else bool(cw & CW_START)):
            err = self._start(now)
        return err

    def _stop(self, now):
        run = self.run
        if run is None or run.get("done"):
            return
        for v, rec in run["valves"].items():
            if rec["opened"] and not rec["closed"]:
                self._emit_close(v, rec, now, stopped=True)
            elif not rec["opened"]:
                rec["opened"] = rec["closed"] = True
                rec["close_at"] = rec["open_at"] = now
        run["end"] = now
        self.trace.event(self.name, "stop", {"start": run["n"]}, t=self._t(now))
        self.advance(now)

    def _start(self, now) -> int:
        active = not self.error_handling_off
        if self.opmode != 0:
            self.trace.event(self.name, "start_ignored", {"why": f"operating mode {self.opmode}"}, t=self._t(now))
            return 0
        if self.error and active and self.q.refuse_start_on_error:
            self.trace.event(self.name, "start_refused", {"why": "error pending"}, t=self._t(now))
            return ERR_START_REFUSED
        valves = _valves(self.selected)
        if not valves and self.q.error_on_empty_start and active:
            self.error = True
            self.trace.event(self.name, "error_set", {"why": "start with no valve selected"}, t=self._t(now))
            return 0
        busy = self.run is not None and not self.run.get("done")
        if busy:
            self.trace.event(self.name, "start_while_busy", {"action": self.q.restart_while_busy,
                                                            "start": self.run["n"]}, t=self._t(now))
            if self.q.restart_while_busy == "ignore":
                return 0
            self.run["restarted"] = True
        self.starts += 1
        recs = {}
        old = self.run["valves"] if busy else {}
        for v in valves:
            counts = self.params[IDX_SWITCHING][v - 1]
            if counts == 0:
                continue
            delay = self.params[IDX_DELAY][v - 1] * COUNT_MS / 1000
            open_at = now + self.q.open_latency_s + delay
            prev = old.get(v)
            if prev is not None and prev["opened"] and not prev["closed"]:
                open_at = prev["open_at"]   # restart: the valve stays open, its close moves out
                close_at = now + self.q.open_latency_s + delay + counts * COUNT_MS / 1000
            else:
                close_at = open_at + counts * COUNT_MS / 1000
            recs[v] = {"open_at": open_at, "close_at": close_at, "counts": counts,
                       "commanded_ms": round(counts * COUNT_MS, 3), "delay_ms": round(delay * 1000, 3),
                       "opened": prev is not None and prev["opened"] and not prev["closed"], "closed": False}
        for v, prev in old.items():  # valves of the earlier start that are not restarted keep running
            if v not in recs:
                recs[v] = prev
        end = max([r["close_at"] for r in recs.values()], default=now)
        self.run = {"n": self.starts, "t_start": now, "busy_from": now + self.q.busy_delay_s, "end": end,
                    "valves": recs}
        self.trace.event(self.name, "start", {
            "start": self.starts, "selected": valves, "mask": self.selected, "restart": busy,
            "times_ms": {v: r["commanded_ms"] for v, r in recs.items()},
            "longest_ms": round(1000 * (end - now), 3), "unit_id": self.unit_id}, t=self._t(now))
        self.advance(now)
        self._wakeup.at(end)
        return 0

    # -- status ----------------------------------------------------------------------------------------------
    def open_valves(self, now: float) -> list[int]:
        run = self.run
        if run is None:
            return []
        return sorted(v for v, r in run["valves"].items() if r["open_at"] <= now < r["close_at"] and not
                      (r["closed"] and r["close_at"] <= now))

    def busy(self, now: float) -> bool:
        run = self.run
        return run is not None and not run.get("done") and run["busy_from"] <= now < run["end"]

    def status_word(self, now: float) -> int:
        open_now = self.open_valves(now)
        word = 0
        if open_now:
            word |= 0x01
        if self.error:
            word |= 0x08
        if not self.busy(now):
            word |= 0x10
        word |= (self.opmode & 0x3) << 6
        mask = sum(1 << (v - 1) for v in open_now) if self.q.status_valve_bits == "open" else self.selected
        return word | (mask << 8)

    def state(self, now: float | None = None) -> dict:
        now = time.perf_counter() if now is None else now
        return {"selected": _valves(self.selected), "open": self.open_valves(now), "busy": self.busy(now),
                "error": self.error, "opmode": self.opmode, "control_word": self.control_word,
                "switching_ms": [round(c * COUNT_MS, 3) for c in self.params[IDX_SWITCHING]],
                "error_handling_active": not self.error_handling_off, "unit_id": self.unit_id}


def _valves(mask: int) -> list[int]:
    return [v for v in range(1, 9) if mask & (1 << (v - 1))]
