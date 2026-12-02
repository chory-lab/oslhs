"""Simulated Festo CMMT-ST drive (PROFIdrive telegram 111 over Modbus TCP, as edcon drives it).

Register map (edcon/edrive/com_modbus.py):
    0..27     output data (56 bytes): telegram 111 outputs, bytes 0..21 (STW1, POS_STW1, POS_STW2, STW2, OVERRIDE,
              MDI_TARPOS, MDI_VELOCITY, MDI_ACC, MDI_DEC); the rest is extended process data, ignored
    100..127  input data (56 bytes): ZSW1, POS_ZSW1, POS_ZSW2, ZSW2, MELDW, XIST_A, NIST_B, FAULT_CODE, WARN_CODE
    400       Modbus timeout (ms), stored only
    500..504  parameter mailbox: PNU, subindex, element count, exec (1 read, 2 write, 3 error, 0x10 done), length
    510..     mailbox data (little-endian bytes packed into words)

Behaviour modelled (what edcon sets and waits on, edcon 0.15/1.0.x handler code):
    control_requested follows STW1.control_by_plc. Power stage: switching-on inhibited until ON is seen low, then
    ON high -> operation enabled after `enable_delay_s`; ON low -> power stage off at once (logged with position, so
    power-stage toggles of a loaded vertical axis show up). Fault -> power off; fault_ack edge clears it.
    MDI task: rising edge of STW1.activate_traversing_task with POS_STW1.activate_mdi -> traversing_task_ack, the
    setpoint runs a trapezoid (velocity x OVERRIDE, acc/dec x MDI_ACC/MDI_DEC of aLimitUser/dLimitUser) to the
    target (absolute or relative); target_position_reached once the actual position has stayed inside trxWindow
    (PNU 11153) for trSettlingTime (11152). STW1.do_not_reject_traversing_task low while moving -> stop on the
    deceleration ramp. Jog: STW1.jog1_on/jog2_on held -> constant jog velocity (+/-). Homing: rising edge of
    start_homing_procedure -> homing_active, travel to the home stop, set the position, home_position_set.
    Software limits (PNU 834/835) when POS_STW2.activate_software_limit_switch is set.
    Following error: setpoint - actual > fexWindow (11147) -> fault 126 "Position: following error".

Mechanics: `Mechanics` gives each axis hard stops and position-dependent resisting force (e.g. the ZP nozzles
pushing into a tip rack). When the force needed exceeds the drive's force limit the axis stalls while the setpoint
runs on, exactly the situation of a tip pickup push. Torque (PNU 11070, N m) = idle + force x torque_per_newton.

Unknown real-drive behaviour is a named, switchable setting (`DriveQuirks`) instead of a silent assumption, so a
stack can be tested against both answers until a bench test settles it. Each one says what it decides.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from dataclasses import dataclass, field

from edcon.edrive.parameter_mapping import PnuMap
from edcon.edrive.pnu_packing import PNU_TYPE_TO_FORMAT_CHAR
from edcon.profidrive.telegram111 import Telegram111

from .modbus import ModbusDevice, ModbusError
from .trace import Trace

REG_OUTPUT, REG_INPUT, REG_TIMEOUT, IO_WORDS = 0, 100, 400, 28
REG_MB_PNU, REG_MB_SUB, REG_MB_NUM, REG_MB_EXEC, REG_MB_LEN, REG_MB_DATA = 500, 501, 502, 503, 504, 510
EXEC_READ, EXEC_WRITE, EXEC_ERROR, EXEC_DONE = 0x01, 0x02, 0x03, 0x10

FAULT_FOLLOWING_ERROR = 126
FAULT_NEG_SW_LIMIT, FAULT_POS_SW_LIMIT = 109, 110
FAULT_HOMING_TIMEOUT = 57

PNU_TORQUE = 11070
PNU_FAULT_BUFFER = 947
PNU_PREFIX_POS, PNU_PREFIX_VEL = 11724, 11725
PNU_SW_NEG, PNU_SW_POS = 834, 835
PNU_TRX_WINDOW, PNU_TR_SETTLING, PNU_STX_WINDOW, PNU_FEX_WINDOW = 11153, 11152, 11151, 11147
PNU_A_LIMIT, PNU_D_LIMIT = 11335, 11336
PNU_V_MIN, PNU_V_MAX = 11212, 11213

STEP_S = 0.0005  # internal integration step


@dataclass
class DriveQuirks:
    """Real-drive behaviour we have not measured. Defaults are our best guess; flip them to test the stacks."""

    # After a move is stopped short of its target (stop_motion_task), or after a jog, does ZSW1.target_position_reached
    # come back once the axis stands still? edcon 1.0.x stop_motion_task() -> wait_for_stop() waits for exactly this
    # bit (0.15 waited for drive_stopped). If False, every 1.0.x stop after a jog or an interrupted move hangs.
    trp_after_stop: bool = True
    # After homing completes, is target_position_reached set? (1.0.x also calls stop_motion_task after homing.)
    trp_after_homing: bool = True
    # Does "home position set" (ZSW1) drop when a homing run starts? Assumed yes (unmeasured); with False an edcon
    # referencing_task sees the old flag, ends the homing at once and leaves the axis where it was.
    clear_referenced_on_homing: bool = True
    # Relative MDI targets are relative to "setpoint" (the last commanded target) or "actual" (encoder position).
    relative_base: str = "actual"
    # With software limits active: "target" rejects a task whose target lies outside the limits (fault before any
    # motion); "actual" lets it run and faults when the axis reaches the limit.
    sw_limit_check: str = "target"
    # Seconds the parameter mailbox stays busy after an exec write. edcon reads the exec register once; with a delay
    # > 0 its read returns None while our mailbox-lock helper (which polls) still succeeds.
    mailbox_delay_s: float = 0.0
    # Time from ON high (with enable_operation) to operation_enabled.
    enable_delay_s: float = 0.03


@dataclass
class Mechanics:
    """Hard stops (mm) and resisting force along the axis. `zones` are (start_mm, end_mm, force_at_start_N,
    force_at_end_N) ramps felt when moving in the positive direction (e.g. nozzles entering tips); `stops` are
    positions the axis cannot pass in the positive / negative direction."""

    min_stop_mm: float = -1e9
    max_stop_mm: float = 1e9
    zones: list = field(default_factory=list)
    force_limit_n: float = 1e9      # drive force limit: above this the axis stalls
    idle_torque_nm: float = 0.005
    torque_per_newton: float = 0.0015
    home_mm: float = 0.0            # position the homing run ends at (and sets as reference)
    # Optional callable returning the zones in effect right now (e.g. ZP's zones depend on where X/Y are: over a
    # tip column, on a rim, or over nothing). When set it replaces `zones`.
    zones_fn: object = None

    def current_zones(self) -> list:
        return list(self.zones_fn()) if self.zones_fn is not None else self.zones

    def force_at(self, pos_mm: float, direction: float) -> float:
        if direction <= 0:
            return 0.0
        f = 0.0
        for start, end, f0, f1 in self.current_zones():
            if start <= pos_mm <= end:
                frac = 0.0 if end == start else (pos_mm - start) / (end - start)
                f = max(f, f0 + frac * (f1 - f0))
        return f


class CmmtDrive(ModbusDevice):
    def __init__(self, name: str, trace: Trace, params: dict[int, float], mechanics: Mechanics | None = None,
                 quirks: DriveQuirks | None = None, start_mm: float = 0.0, referenced: bool = False,
                 jog_velocity_mm_s: float = 5.0, homing_velocity_mm_s: float = 20.0):
        self.name = name
        self.trace = trace
        self.q = quirks or DriveQuirks()
        self.mech = mechanics or Mechanics()
        self.pnu_map = PnuMap()
        self.params = dict(params)
        self.prefix_pos = int(self.params.get(PNU_PREFIX_POS, -6))
        self.prefix_vel = int(self.params.get(PNU_PREFIX_VEL, -3))
        self.jog_v = jog_velocity_mm_s
        self.homing_v = homing_velocity_mm_s
        self.out = Telegram111()
        self.inp = Telegram111()
        self.out_raw = [0] * IO_WORDS
        self.registers: dict[int, int] = {}
        self.lock = threading.RLock()
        # physical state (mm, mm/s)
        self.pos = start_mm
        self.setpoint = start_mm
        self.sp_vel = 0.0
        self.target = start_mm
        self.mode = "idle"          # idle | mdi | jog | homing | stopping
        self.jog_dir = 0
        self.referenced = referenced
        self.power = "switching_on_inhibited"   # -> ready_to_switch_on -> switched_on -> enabling -> enabled
        self.enable_at = None
        self.fault = 0
        self.fault_buffer = 0
        self.ack = False
        self.task_ack = False
        self.trp = True             # target_position_reached
        self.in_window_since = None
        self.task_done = True
        self.stopped_short = False
        self.torque = self.mech.idle_torque_nm
        self.stalled = False
        self.homing_active = False
        self.homing_started = None
        self.mb_busy_until = 0.0
        self.last_t = time.perf_counter()
        self._prev = {}
        self.registers[REG_MB_EXEC] = EXEC_DONE

    # -- units ----------------------------------------------------------------------------------------------
    def to_drive_pos(self, mm: float) -> int:
        return int(round(mm * 10 ** (-3 - self.prefix_pos)))

    def from_drive_pos(self, units: int) -> float:
        return units * 10 ** (self.prefix_pos + 3)

    def from_drive_vel(self, units: int) -> float:  # -> mm/s
        return units * 10 ** (self.prefix_vel + 3)

    @property
    def trx_window_mm(self):
        return float(self.params.get(PNU_TRX_WINDOW, 0.0006)) * 1000

    @property
    def fex_window_mm(self):
        return float(self.params.get(PNU_FEX_WINDOW, 0.01)) * 1000

    @property
    def settling_s(self):
        return float(self.params.get(PNU_TR_SETTLING, 0.05))

    @property
    def a_max(self):  # mm/s^2
        return float(self.params.get(PNU_A_LIMIT, 15.0)) * 1000

    @property
    def d_max(self):
        return float(self.params.get(PNU_D_LIMIT, 15.0)) * 1000

    def sw_limits_mm(self):
        neg = self.params.get(PNU_SW_NEG)
        pos = self.params.get(PNU_SW_POS)
        return (None if neg is None else self.from_drive_pos(int(neg)),
                None if pos is None else self.from_drive_pos(int(pos)))

    # -- Modbus ---------------------------------------------------------------------------------------------
    def device_identification(self):
        return {0: b"Festo AG & Co. KG", 1: b"CMMT-ST-C8-1C-MP-S0", 2: b"Rev02", 3: b"www.festo.com",
                4: b"CMMT-ST (rigsim)", 5: self.name.encode(), 6: b"rigsim"}

    def read_holding(self, address, count):
        with self.lock:
            self.advance()
            if REG_INPUT <= address and address + count <= REG_INPUT + IO_WORDS:
                words = self._input_words()
                self.trace.sample(self.name, self.state())
                return words[address - REG_INPUT: address - REG_INPUT + count]
            if REG_OUTPUT <= address and address + count <= REG_OUTPUT + IO_WORDS:
                return self.out_raw[address: address + count]
            if address == REG_MB_EXEC and count == 1:
                busy = time.perf_counter() < self.mb_busy_until
                return [EXEC_READ if busy else self.registers.get(REG_MB_EXEC, EXEC_DONE)]
            if address == REG_TIMEOUT or REG_MB_PNU <= address < REG_MB_DATA + 128:
                return [self.registers.get(a, 0) for a in range(address, address + count)]
            raise ModbusError(2, f"read of unmapped registers {address}+{count}")

    def write_registers(self, address, values):
        with self.lock:
            self.advance()
            if REG_OUTPUT <= address and address + len(values) <= REG_OUTPUT + IO_WORDS:
                for i, v in enumerate(values):
                    self.out_raw[address + i] = v
                raw =b"".join(w.to_bytes(2, "little") for w in self.out_raw)
                self._apply_outputs(_decode_outputs(raw))
                return
            if address == REG_TIMEOUT or REG_MB_PNU <= address < REG_MB_DATA + 128:
                for i, v in enumerate(values):
                    self.registers[address + i] = v
                if address <= REG_MB_EXEC < address + len(values):
                    self._mailbox_exec(self.registers[REG_MB_EXEC])
                return
            raise ModbusError(2, f"write to unmapped registers {address}+{len(values)}")

    # -- parameter mailbox ----------------------------------------------------------------------------------
    def _mailbox_exec(self, cmd):
        pnu = self.registers.get(REG_MB_PNU, 0)
        sub = self.registers.get(REG_MB_SUB, 0)
        self.mb_busy_until = time.perf_counter() + self.q.mailbox_delay_s
        try:
            fmt = self._pnu_format(pnu)
        except KeyError:
            self.registers[REG_MB_EXEC] = EXEC_ERROR
            self.trace.event(self.name, "pnu_unknown", {"pnu": pnu, "cmd": cmd})
            return
        if cmd == EXEC_READ:
            value = self._pnu_value(pnu, sub)
            data = struct.pack(fmt, value)
            self.registers[REG_MB_LEN] = len(data)
            padded = data + b"\x00" * (len(data) % 2)
            for i in range(0, len(padded), 2):
                self.registers[REG_MB_DATA + i // 2] = int.from_bytes(padded[i:i + 2], "little")
            self.registers[REG_MB_EXEC] = EXEC_DONE
            if pnu != PNU_TORQUE:  # torque is polled at 50 Hz; keep the event table readable
                self.trace.event(self.name, "pnu_read", {"pnu": pnu, "sub": sub, "value": value})
        elif cmd == EXEC_WRITE:
            n = self.registers.get(REG_MB_LEN, 0)
            raw = b"".join(self.registers.get(REG_MB_DATA + i, 0).to_bytes(2, "little") for i in range((n + 1) // 2))
            value = struct.unpack(fmt, raw[:struct.calcsize(fmt)])[0]
            self.params[pnu] = value
            self.registers[REG_MB_EXEC] = EXEC_DONE
            self.trace.event(self.name, "pnu_write", {"pnu": pnu, "sub": sub, "value": value})

    def _pnu_format(self, pnu):
        dt = self.pnu_map[pnu].data_type
        return "<" + PNU_TYPE_TO_FORMAT_CHAR[dt]

    def _pnu_value(self, pnu, sub):
        if pnu == PNU_TORQUE:
            return float(self.torque)
        if pnu == PNU_FAULT_BUFFER:
            return int(self.fault_buffer)
        v = self.params.get(pnu, 0)
        fmt = self._pnu_format(pnu)
        return float(v) if fmt[-1] in "fd" else (bool(v) if fmt[-1] == "?" else int(v))

    # -- control word handling ------------------------------------------------------------------------------
    def _apply_outputs(self, o: dict):
        prev, self._prev = self._prev, o
        t = self.trace.now()

        def rose(k):
            return o[k] and not prev.get(k, False)

        def fell(k):
            return prev.get(k, False) and not o[k]

        changed = {k: v for k, v in o.items() if prev.get(k) != v}
        if changed:
            self.trace.event(self.name, "outputs", changed, t=t)
        # fault acknowledge
        if rose("fault_ack") and self.fault:
            self.trace.event(self.name, "fault_cleared", {"code": self.fault}, t=t)
            self.fault = 0
            self.power = "switching_on_inhibited"
        # power stage
        coast_ok = o["no_coast_stop"] and o["no_quick_stop"]
        if self.fault:
            pass
        elif not coast_ok:
            self._power_off("coast/quick stop")
            self.power = "switching_on_inhibited"
        elif not o["on"]:
            if self.power in ("switched_on", "enabling", "enabled"):
                self._power_off("ON low")
            self.power = "ready_to_switch_on"
        elif o["on"] and self.power == "ready_to_switch_on":
            self.power = "enabling"
            self.enable_at = time.perf_counter() + self.q.enable_delay_s
        if self.power == "enabled" and not o["enable_operation"]:
            self._power_off("enable_operation low")
            self.power = "switched_on"
        # traversing task
        enabled = self.power == "enabled"
        if rose("activate_traversing_task") and enabled and o["activate_mdi"] and not o["activate_setup"]:
            self._start_mdi(o)
        if fell("activate_traversing_task") or not o["activate_traversing_task"]:
            self.task_ack = False
        if not o["do_not_reject_traversing_task"] and self.mode in ("mdi", "homing"):
            self._stop("task rejected (stop_motion_task)")
            self.homing_active = False   # an aborted homing run must not block later target-reached reports
        # jog
        jog = 1 if o["jog1_on"] else (-1 if o["jog2_on"] else 0)
        if jog and enabled and self.mode in ("idle", "stopping", "jog"):
            if self.mode != "jog" or jog != self.jog_dir:
                self.mode, self.jog_dir, self.task_done, self.trp = "jog", jog, False, False
                self.trace.event(self.name, "jog_start", {"dir": jog, "pos_mm": round(self.pos, 4)}, t=t)
        elif not jog and self.mode == "jog":
            self._stop("jog released")
        # homing
        if rose("start_homing_procedure") and enabled:
            self.mode, self.homing_active, self.task_done, self.trp = "homing", True, False, False
            if self.q.clear_referenced_on_homing:
                self.referenced = False
            self.homing_started = time.perf_counter()
            self.trace.event(self.name, "homing_start", {"pos_mm": round(self.pos, 4)}, t=t)
        if fell("start_homing_procedure") and self.mode == "homing":
            self._stop("homing aborted")
            self.homing_active = False
        self.sw_limits_active = o["activate_software_limit_switch"]
        self.override = o["override"] / 0x4000
        self.acc_frac = (o["mdi_acc"] / 0x4000) or 1.0
        self.dec_frac = (o["mdi_dec"] / 0x4000) or 1.0
        self.cmd_velocity = self.from_drive_vel(abs(o["mdi_velocity"]))

    def _start_mdi(self, o):
        target_units = o["mdi_tarpos"]
        if o["absolute_position"]:
            target = self.from_drive_pos(target_units)
        else:
            base = self.target if self.q.relative_base == "setpoint" else self.pos
            target = base + self.from_drive_pos(target_units)
        neg, pos = self.sw_limits_mm()
        detail = {"target_mm": round(target, 4), "from_mm": round(self.pos, 4),
                  "absolute": bool(o["absolute_position"]), "velocity_mm_s": self.from_drive_vel(abs(o["mdi_velocity"])),
                  "override_pct": round(100 * o["override"] / 0x4000, 2),
                  "acc_pct": round(100 * o["mdi_acc"] / 0x4000, 2), "dec_pct": round(100 * o["mdi_dec"] / 0x4000, 2)}
        self.task_ack = True
        if o["activate_software_limit_switch"] and self.referenced and self.q.sw_limit_check == "target":
            if neg is not None and target < neg - 1e-9:
                return self._set_fault(FAULT_NEG_SW_LIMIT, {"target_mm": target, "limit_mm": neg})
            if pos is not None and target > pos + 1e-9:
                return self._set_fault(FAULT_POS_SW_LIMIT, {"target_mm": target, "limit_mm": pos})
        self.target = target
        self.mode, self.task_done, self.trp, self.stopped_short = "mdi", False, False, False
        self.in_window_since = None
        self.trace.event(self.name, "mdi_start", detail)

    def _stop(self, why):
        if self.mode in ("mdi", "jog", "homing"):
            self.stopped_short = self.mode != "mdi" or abs(self.pos - self.target) > self.trx_window_mm
            self.mode = "stopping"
            self.trace.event(self.name, "stop", {"why": why, "pos_mm": round(self.pos, 4)})

    def _power_off(self, why):
        moving = abs(self.sp_vel) > 1e-6
        self.trace.event(self.name, "power_off", {"why": why, "pos_mm": round(self.pos, 4), "moving": moving,
                                                  "torque_nm": round(self.torque, 4)})
        self.mode = "idle"
        self.sp_vel = 0.0
        self.setpoint = self.pos

    def _set_fault(self, code, detail=None):
        self.fault = code
        self.fault_buffer = code
        self.trace.event(self.name, "fault", {"code": code, **(detail or {}), "pos_mm": round(self.pos, 4)})
        if self.power in ("enabling", "enabled", "switched_on"):
            self._power_off(f"fault {code}")
        self.power = "fault"
        self.task_done = True

    # -- physics --------------------------------------------------------------------------------------------
    def advance(self):
        now = time.perf_counter()
        dt_total = now - self.last_t
        self.last_t = now
        if self.power == "enabling" and now >= self.enable_at:
            self.power = "enabled"
            self.trace.event(self.name, "power_on", {"pos_mm": round(self.pos, 4)})
        steps = min(int(dt_total / STEP_S) + 1, 4000)
        dt = dt_total / steps
        for _ in range(steps):
            self._step(dt, now)

    def _step(self, dt, now):
        enabled = self.power == "enabled"
        if not enabled:
            self.sp_vel = 0.0
            self.torque = 0.0
            return
        vmax_cmd = getattr(self, "cmd_velocity", 0.0) * getattr(self, "override", 1.0)
        acc = self.a_max * getattr(self, "acc_frac", 1.0)
        dec = self.d_max * getattr(self, "dec_frac", 1.0)
        if self.mode == "mdi":
            self._ramp_to(self.target, vmax_cmd, acc, dec, dt)
            if abs(self.setpoint - self.target) < 1e-9 and abs(self.sp_vel) < 1e-9:
                self.task_done = True
        elif self.mode == "jog":
            self._ramp_vel(self.jog_dir * self.jog_v * getattr(self, "override", 1.0), acc, dec, dt)
        elif self.mode == "homing":
            self._ramp_vel(-self.homing_v, acc, dec, dt)
            if self.pos <= self.mech.min_stop_mm + 1e-6:
                offset = self.mech.home_mm - self.pos
                self.pos += offset
                self.setpoint = self.target = self.pos
                self.sp_vel = 0.0
                self.referenced, self.homing_active, self.mode, self.task_done = True, False, "idle", True
                self.trp = self.q.trp_after_homing
                self.trace.event(self.name, "homing_done", {"pos_mm": round(self.pos, 4)})
            elif now - self.homing_started > 60:
                self._set_fault(FAULT_HOMING_TIMEOUT)
        elif self.mode == "stopping":
            self._ramp_vel(0.0, acc, dec, dt)
            if abs(self.sp_vel) < 1e-9:
                self.mode = "idle"
                self.setpoint = self.target = self.pos
                if self.stopped_short:
                    self.trp = self.q.trp_after_stop
                self.trace.event(self.name, "stopped", {"pos_mm": round(self.pos, 4), "trp": self.trp})
        # actual position follows the setpoint unless the mechanics block it
        direction = math.copysign(1.0, self.setpoint - self.pos) if self.setpoint != self.pos else 0.0
        new = self.setpoint
        force = self.mech.force_at(self.pos, direction)
        if direction > 0:
            new = min(new, self.mech.max_stop_mm)
            # stall where the resisting force reaches the drive's limit
            for start, end, f0, f1 in self.mech.current_zones():
                if f1 > self.mech.force_limit_n and start <= new and self.pos <= end:
                    frac = (self.mech.force_limit_n - f0) / (f1 - f0) if f1 != f0 else 0.0
                    stall_at = start + max(0.0, min(1.0, frac)) * (end - start)
                    new = min(new, max(self.pos, stall_at))
        elif direction < 0:
            new = max(new, self.mech.min_stop_mm)
        self.stalled = direction != 0 and abs(new - self.setpoint) > 1e-6
        if self.stalled:
            force = max(force, self.mech.force_limit_n)
        self.pos = new
        self.torque = self.mech.idle_torque_nm + force * self.mech.torque_per_newton
        # following error
        if abs(self.setpoint - self.pos) > self.fex_window_mm:
            self._set_fault(FAULT_FOLLOWING_ERROR, {"setpoint_mm": round(self.setpoint, 4)})
            return
        # software limits on the actual position
        neg, pos = self.sw_limits_mm()
        if getattr(self, "sw_limits_active", False) and self.referenced:
            if neg is not None and self.pos < neg - 1e-9:
                self._set_fault(FAULT_NEG_SW_LIMIT, {"limit_mm": neg})
                return
            if pos is not None and self.pos > pos + 1e-9:
                self._set_fault(FAULT_POS_SW_LIMIT, {"limit_mm": pos})
                return
        # target reached (MDI)
        if self.mode in ("mdi", "idle") and not self.stopped_short and not self.homing_active:
            if abs(self.pos - self.target) <= self.trx_window_mm and abs(self.sp_vel) < 1e-9:
                self.in_window_since = self.in_window_since or now
                if now - self.in_window_since >= self.settling_s and not self.trp:
                    self.trp = True
                    if self.mode == "mdi":
                        self.mode = "idle"
                        self.trace.event(self.name, "target_reached", {"pos_mm": round(self.pos, 4)})
            else:
                self.in_window_since = None
                if self.mode == "mdi":
                    self.trp = False

    def _ramp_to(self, target, vmax, acc, dec, dt):
        dist = target - self.setpoint
        if abs(dist) < 1e-9 and abs(self.sp_vel) < 1e-6:
            self.setpoint, self.sp_vel = target, 0.0
            return
        direction = math.copysign(1.0, dist)
        v = self.sp_vel * direction  # speed toward the target
        stop_dist = v * v / (2 * dec) if dec > 0 else 0.0
        if abs(dist) <= stop_dist + 1e-9:
            v = max(0.0, v - dec * dt)
        else:
            v = min(vmax, v + acc * dt) if v < vmax else max(vmax, v - dec * dt)
        step = v * dt
        if step >= abs(dist) or v <= 0.0:
            if v <= 0.0 and abs(dist) > 1e-6:
                v = min(vmax, acc * dt)  # creep the last bit
                step = min(v * dt, abs(dist))
                self.setpoint += direction * step
                self.sp_vel = direction * v
                return
            self.setpoint, self.sp_vel = target, 0.0
            return
        self.setpoint += direction * step
        self.sp_vel = direction * v

    def _ramp_vel(self, v_goal, acc, dec, dt):
        dv = v_goal - self.sp_vel
        rate = acc if abs(v_goal) > abs(self.sp_vel) else dec
        self.sp_vel += math.copysign(min(abs(dv), rate * dt), dv)
        self.setpoint += self.sp_vel * dt

    # -- status word ----------------------------------------------------------------------------------------
    def _input_words(self) -> list[int]:
        o = self._prev or {}
        enabled = self.power == "enabled"
        inp = Telegram111()
        z = inp.zsw1
        z.ready_to_switch_on = self.power in ("ready_to_switch_on", "switched_on", "enabling", "enabled")
        z.ready_to_operate = self.power in ("switched_on", "enabling", "enabled")
        z.operation_enabled = enabled
        z.fault_present = bool(self.fault)
        z.coast_stop_not_activated = bool(o.get("no_coast_stop", True))
        z.quick_stop_not_activated = bool(o.get("no_quick_stop", True))
        z.switching_on_inhibited = self.power == "switching_on_inhibited"
        z.following_error_within_tolerance_range = abs(self.setpoint - self.pos) <= self.fex_window_mm
        z.control_requested = bool(o.get("control_by_plc", False))
        z.target_position_reached = bool(self.trp)
        z.home_position_set = bool(self.referenced)
        z.traversing_task_ack = bool(self.task_ack)
        z.drive_stopped = abs(self.sp_vel) < 1e-6 and not self.stalled
        z.axis_accelerates = False
        z.axis_decelerates = self.mode == "stopping"
        p1 = inp.pos_zsw1
        p1.jogging_active = self.mode == "jog"
        p1.homing_active = bool(self.homing_active)
        p1.mdi_active = bool(o.get("activate_mdi", False))
        p2 = inp.pos_zsw2
        p2.axis_moves_forward = self.sp_vel > 1e-6
        p2.axis_moves_backward = self.sp_vel < -1e-6
        p2.fixed_stop_reached = self.stalled
        inp.zsw2.pulses_enabled = enabled
        inp.meldw.drive_ready = enabled
        inp.meldw.controller_enabled = enabled
        inp.meldw.pulses_enabled = enabled
        inp.xist_a.value = self.to_drive_pos(self.pos)
        vmax = abs(float(self.params.get(PNU_V_MAX, 0.1))) * 1000 or 1.0
        inp.nist_b.value = int(max(-1, min(1, self.sp_vel / vmax)) * 0x40000000)
        inp.fault_code.value = int(self.fault)
        data =b"".join(w.to_bytes() for w in inp.inputs())
        data = data + b"\x00" * (2 * IO_WORDS - len(data))
        return [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]

    def state(self) -> dict:
        return {"pos_mm": round(self.pos, 5), "setpoint_mm": round(self.setpoint, 5), "target_mm": round(self.target, 5),
                "v_mm_s": round(self.sp_vel, 4), "mode": self.mode, "power": self.power, "fault": self.fault,
                "trp": self.trp, "referenced": self.referenced, "torque_nm": round(self.torque, 5),
                "stalled": self.stalled}


def _decode_outputs(raw: bytes) -> dict:
    t = Telegram111()
    pos = 0
    vals = {}
    for w in t.outputs():
        n = w.byte_size
        obj = type(w).from_bytes(raw[pos:pos + n])
        pos += n
        name = type(w).__name__.lower().replace("_pm", "")
        if hasattr(obj, "to_boollist"):
            for f in obj.__dataclass_fields__:
                if not f.startswith("reserved"):
                    vals[f] = bool(getattr(obj, f))
        else:
            vals[name] = int(obj)
    return vals
