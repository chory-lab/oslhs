"""Simulated Festo CPX-E remote I/O (Modbus TCP, as festo-cpx-io drives it) with a 2-position digital gripper.

cpx_io does not discover CPX-E modules: the client is told the module list (`CpxE(modules=[...])`) and derives every
register address from it, so the simulator must be configured with the same list in the same order. The layout below
is what cpx_io 0.11.1 / 0.11.2 compute (`cpx_e/cpx_e_modbus_registers.py`, each module's `_configure`). Addresses are
the raw Modbus register numbers cpx_io puts on the wire (it sends 40001 as address 40001, not as "holding 0").

Register map (holding registers, FC 3 read, FC 6 / FC 16 write; all data little-endian bytes packed into words)
    40001             EP: function-number control word (bit 15 execute, bit 13 write, bits 0..12 function number)
    40002             EP: function-number data to write
    40003...          process outputs of the following modules, in module order:
                        8DO   1 word  (low byte = DO0..DO7)
                        4IOL  4 x address_space/2 words (default address_space 2 -> 4 words)
                        4AO   4 words;  1CI 1 word;  16DI and 4AI none
    45367..45369      module configuration: one bit per module present (cpx_io module_count() counts the bits)
    45383..45385      fault detection: one bit per module with a fault (always 0 here)
    45391             status: bit 11 write-protected, bit 15 force active (always 0 here)
    45392             EP: function-number status (bit 15 set when the request in 40001 has been executed)
    45393             EP: function-number data read
    45394             EP: third input word (unused)
    45395...          process inputs of the following modules, in module order:
                        16DI  2 words (DI0..DI15, module status)
                        8DO   2 words (echo of the output byte, module status) -- write_channel() reads the echo
                              and writes the whole byte back (read-modify-write)
                        4IOL  4 x a/2 input words, 4 x a/2 echo-output words, 1 diagnosis word
                        4AI 5 words; 4AO 5 words; 1CI 8 words
    46100             Modbus timeout (watchdog) in ms; 0 = off. cpx_io `CpxE(timeout=t)` writes int(t*1000) here
                      with FC 6 (values 1..99 are raised to 100 by the client) and reads it back with FC 3.
    60..250           IO-Link ISDU mailbox: 60 command (write) / status (read; 0 = done), 61 module, 62 channel,
                      63 index, 64 subindex, 65 length (bytes), 66.. data. Command 50 read, 51 write.
    FC 43/14          device identification (read codes 1 and 2: vendor, product code, revision, url, name, model).

Function numbers (EP mailbox): the client writes the value to 40002, 0 to 40001, then 0x8000 | (0x2000 if writing) |
number to 40001, polls 45392 until bit 15 is set and (read) reads 45393. Module parameters are at
4828 + 64 * module_position + n. The table is a plain dict, seeded with the 16DI defaults the cpx_io docs state.

The rig (both stacks): modules [CpxEEp, CpxE16Di, CpxE8Do, CpxE4Iol] -> 8DO outputs at 40003, its echo at 45397;
16DI inputs at 45395. Gripper on the 8DO (module 2): grip = DO1, release = DO0, no position sensor.

What each stack sends
    at connect   OLD (flat-server, cpx_io 0.11.1, `CpxE(..., timeout=0)`): TCP connect, FC 6 46100 := 0, FC 3 46100 x1.
                 NEW (festo-dev-gripper bootstrap, cpx_io 0.11.2, no `timeout`): TCP connect only -- nothing is read
                 or written, so the watchdog keeps whatever value the device had.
    per grip / release (both, identical): ~150 ms idle; write_channel(release, v): FC 3 45397 x1 then FC 16 40003
                 [byte]; write_channel(grip, not v): the same; ~1.0 s idle (no traffic at all); reset_channel(release)
                 and reset_channel(grip): read-modify-write each -> both outputs low. The NEW library resets in
                 `finally`; a sensor-configured NEW gripper then reads 45395 twice (one FC 3 per input channel).

Behaviour modelled
    Every change of an output bit is a `do_set` event (module, channel, value, why). The `Gripper` model hangs on two
    DO channels: jaw position 0 (open) .. 1 (closed), moving at 1 / `travel_s` per second; events `gripper_move`,
    `gripper_closed` / `gripper_open` / `gripper_blocked` (jaws stopped by a held part, `block_at`) and
    `gripper_stopped` (motion ended mid-stroke), each stamped with the exact simulated time it happened.
    Optional end-of-stroke switches on a DI module (`GripperSensors`; off by default, as on our rig).
    Watchdog: with a non-zero timeout, if the client does not write for longer than the timeout, all process outputs
    drop to 0 (`watchdog_drop` event, `do_set` with why="watchdog"), stamped at the moment the timeout ran out.
    Time is integrated lazily (on each request, on `state()`, and on disconnect), so nothing runs in the background.

Unmeasured real-device behaviour is a named setting (`CpxQuirks`, `GripperQuirks`); each field says what it decides.

cpx_io 0.11.1 vs 0.11.2 on the wire (diff of the installed packages; pymodbus is pinned to 3.11.3 by both):
    CPX-E: no difference at all (cpx_e/*, cpx_base.py, cpx_module.py are byte-identical), so both stacks put the same
    frames on the wire for the same calls; what differs is only what the calling code calls (timeout=0 or not).
    CPX-AP only (not on our rig): `ApModule.write_channel` for a non-IO-Link channel whose bit offset is >= 16 merged
    the read-back register bytes at byte offset `output_index` instead of `output_index * 2` in 0.11.1, so the word
    written back could carry wrong neighbouring output bits; 0.11.2 writes the correct bytes. (The other 0.11.2 change
    is docstring-only.)
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .modbus import ModbusDevice, ModbusError
from .trace import Trace

REG_OUT_BASE = 40001          # EP function-number control word; module outputs start at 40003
REG_IN_BASE = 45392           # EP function-number status; module inputs start at 45395
REG_FN_CONTROL, REG_FN_WRITE = 40001, 40002
REG_FN_STATUS, REG_FN_READ = 45392, 45393
REG_MODULE_CONFIG, REG_FAULT_DETECTION, REG_STATUS = 45367, 45383, 45391
REG_TIMEOUT = 46100
REG_ISDU_COMMAND, REG_ISDU_MODULE, REG_ISDU_CHANNEL, REG_ISDU_INDEX = 60, 61, 62, 63
REG_ISDU_SUBINDEX, REG_ISDU_LENGTH, REG_ISDU_DATA, ISDU_DATA_WORDS = 64, 65, 66, 185
FN_EXECUTE, FN_WRITE = 1 << 15, 1 << 13
ISDU_READ, ISDU_WRITE = 50, 51

# module kind -> (output words, input words) exactly as cpx_io's _configure advances next_*_register
_FIXED_SIZES = {"EP": (2, 3), "16DI": (0, 2), "8DO": (1, 2), "4AI": (0, 5), "4AO": (4, 5), "1CI": (1, 8)}
_CPX_IO_CLASS = {"EP": "CpxEEp", "16DI": "CpxE16Di", "8DO": "CpxE8Do", "4IOL": "CpxE4Iol", "4AI": "CpxE4AiUI",
                 "4AO": "CpxE4AoUI", "1CI": "CpxE1Ci"}
RIG_MODULES = ("EP", "16DI", "8DO", "4IOL")


@dataclass
class Module:
    """One module of the simulated CPX-E. `address_space` only matters for 4IOL (DIL switch: 2, 4, 8, 16, 32;
    cpx_io's CpxE4Iol(address_space=...) must match)."""

    kind: str
    address_space: int = 2
    position: int = 0
    out_addr: int = 0
    in_addr: int = 0
    out_words: int = 0
    in_words: int = 0
    outputs: list = field(default_factory=list)   # output words as last written
    inputs: list = field(default_factory=list)    # raw input words (DI bits, IO-Link inputs, analog values)

    def sizes(self) -> tuple[int, int]:
        if self.kind == "4IOL":
            per = self.address_space // 2
            return per * 4, per * 4 + per * 4 + 1
        return _FIXED_SIZES[self.kind]


@dataclass
class CpxQuirks:
    """CPX-E behaviour we have not measured. Defaults are our best guess; flip them to test the stacks."""

    # Watchdog timeout (ms) the device has before any client writes 46100. The NEW stack never writes it, so this
    # decides whether a NEW-stack gripper pulse (1 s without traffic) gets cut short. Real factory value unknown.
    power_on_timeout_ms: int = 0
    # What feeds the watchdog: "write" (only write requests, FC 6/16/23) or "any" (every request, reads included).
    # Irrelevant for the gripper pulse (no traffic at all during the 1 s hold), relevant for clients that poll.
    watchdog_fed_by: str = "write"
    # Does closing the TCP connection drop the outputs at once (True), or only through the watchdog (False)?
    drop_outputs_on_disconnect: bool = False


@dataclass
class GripperQuirks:
    """Gripper/valve behaviour we have not measured (the rig's actuator type is not confirmed)."""

    # Full stroke time, open <-> closed (s).
    travel_s: float = 0.15
    # True: double-solenoid (bistable) valve -- the last coil energised alone keeps driving the jaws after both
    # outputs drop, so the 1 s pulse then "reset both" leaves the gripper where it went (what the rig shows).
    # False: the jaws move only while exactly one output is on and stop where they are otherwise (closed-centre valve).
    latching: bool = True
    # Both outputs on: "hold" (latching: the spool stays where it was; non-latching: jaws stop), "grip" or "release"
    # (that coil wins).
    both_on: str = "hold"
    # Jaw position at simulator start: "open" or "closed".
    start: str = "open"


@dataclass
class GripperSensors:
    """End-of-stroke switches wired to a DI module (our rig has none). `module` is the position in the module list."""

    module: int = 1
    grip_channel: int = 0       # on when the jaws are fully closed
    release_channel: int = 1    # on when the jaws are fully open
    tolerance: float = 0.02     # fraction of the stroke from the end at which a switch reads on


class Gripper:
    """2-position digital gripper on two DO channels. Position 0 = open, 1 = closed."""

    def __init__(self, name: str = "gripper", do_module: int = 2, grip_channel: int = 1, release_channel: int = 0,
                 quirks: GripperQuirks | None = None, sensors: GripperSensors | None = None,
                 block_at: float | None = None):
        if grip_channel == release_channel:
            raise ValueError("grip and release channels must differ")
        self.name = name
        self.do_module = do_module
        self.grip_channel = grip_channel
        self.release_channel = release_channel
        self.q = quirks or GripperQuirks()
        self.sensors = sensors
        self.block_at = block_at     # a held part stops the closing jaws here (fraction of the stroke), e.g. 0.6
        self.pos = 1.0 if self.q.start == "closed" else 0.0
        self.drive = 0               # +1 closing, -1 opening, 0 no force
        self.latched = 0             # last direction commanded by a single coil (bistable valve memory)
        self.grip_on = self.release_on = False
        self.last_pc = None
        self.trace: Trace | None = None
        self.dev_name = name

    # -- outputs -> drive -----------------------------------------------------------------------------------
    def set_outputs(self, grip: bool, release: bool, pc: float) -> None:
        """Apply the two output levels at perf_counter time `pc` (the model must already be advanced to `pc`)."""
        self.grip_on, self.release_on = grip, release
        if grip and not release:
            drive = self.latched = 1
        elif release and not grip:
            drive = self.latched = -1
        elif grip and release:
            if self.q.both_on == "grip":
                drive = self.latched = 1
            elif self.q.both_on == "release":
                drive = self.latched = -1
            else:
                drive = self.latched if self.q.latching else 0
        else:
            drive = self.latched if self.q.latching else 0
        if drive != self.drive:
            was_moving = self._moving()
            self.drive = drive
            if self._moving():
                self._event("gripper_move", pc, {"direction": "close" if drive > 0 else "open",
                                                  "from_pos": round(self.pos, 4)})
            elif was_moving:
                self._event("gripper_stopped", pc, {"pos": round(self.pos, 4)})

    def _end(self) -> float:
        if self.drive > 0:
            return min(1.0, self.block_at) if self.block_at is not None else 1.0
        return 0.0

    def _moving(self) -> bool:
        return self.drive != 0 and (self._end() - self.pos) * self.drive > 1e-9

    def advance(self, pc: float) -> None:
        last, self.last_pc = self.last_pc, pc
        if last is None or pc <= last or not self._moving():
            return
        end = self._end()
        rate = 1.0 / max(self.q.travel_s, 1e-6)
        step = (pc - last) * rate
        if step >= abs(end - self.pos):
            t_arrive = last + abs(end - self.pos) / rate
            self.pos = end
            if self.drive > 0:
                kind = "gripper_blocked" if self.block_at is not None and end < 1.0 else "gripper_closed"
            else:
                kind = "gripper_open"
            self._event(kind, t_arrive, {"pos": round(self.pos, 4)})
        else:
            self.pos += self.drive * step

    def switches(self) -> tuple[bool, bool]:
        """(closed switch, open switch) as the end-of-stroke sensors would read them."""
        tol = self.sensors.tolerance if self.sensors else 0.02
        return self.pos >= 1.0 - tol, self.pos <= tol

    def _event(self, kind, pc, detail):
        if self.trace is not None:
            self.trace.event(self.dev_name, kind, {"gripper": self.name, **detail}, t=pc - self.trace.t0)

    def state(self) -> dict:
        closed, opened = self.switches()
        return {"pos": round(self.pos, 4), "state": "closed" if closed else ("open" if opened else
                ("blocked" if self.block_at is not None and abs(self.pos - self.block_at) < 1e-9 else "between")),
                "moving": self._moving(), "drive": self.drive, "grip_out": self.grip_on,
                "release_out": self.release_on}


class CpxEDevice(ModbusDevice):
    def __init__(self, name: str = "CPX-E", trace: Trace | None = None, modules=RIG_MODULES,
                 grippers: list[Gripper] | None = None, quirks: CpxQuirks | None = None):
        self.name = name
        self.trace = trace or Trace(None)
        self.q = quirks or CpxQuirks()
        self.lock = threading.RLock()
        self.modules: list[Module] = []
        for i, m in enumerate(modules):
            mod = Module(m) if isinstance(m, str) else m
            if mod.kind not in _CPX_IO_CLASS:
                raise ValueError(f"unknown CPX-E module kind {mod.kind!r}")
            if (i == 0) != (mod.kind == "EP"):
                raise ValueError("the EP bus module must be first (and only first): cpx_io derives all addresses from it")
            mod.position = i
            self.modules.append(mod)
        out_addr, in_addr = REG_OUT_BASE, REG_IN_BASE
        for mod in self.modules:
            mod.out_words, mod.in_words = mod.sizes()
            mod.out_addr, mod.in_addr = out_addr, in_addr
            mod.outputs = [0] * mod.out_words
            mod.inputs = [0] * mod.in_words
            out_addr += mod.out_words
            in_addr += mod.in_words
        self.out_end, self.in_end = out_addr, in_addr
        self.grippers = list(grippers or [])
        for g in self.grippers:
            if self.modules[g.do_module].kind != "8DO":
                raise ValueError(f"gripper {g.name}: module {g.do_module} is not an 8DO")
            if g.sensors and self.modules[g.sensors.module].kind != "16DI":
                raise ValueError(f"gripper {g.name}: sensor module {g.sensors.module} is not a 16DI")
            g.trace, g.dev_name = self.trace, self.name
        self.timeout_ms = int(self.q.power_on_timeout_ms)
        self.last_feed = time.perf_counter()
        self.watchdog_tripped = False
        self.fn_table: dict[int, int] = {}
        for mod in self.modules:  # 16DI defaults per the cpx_io docstrings: diagnostics on, power reset on,
            if mod.kind == "16DI":  # debounce 3 ms (1), signal extension 15 ms (1)
                base = 4828 + 64 * mod.position
                self.fn_table[base] = 0x01
                self.fn_table[base + 1] = 0x01 | (1 << 4) | (1 << 6)
        self.fn_status = self.fn_read = self.fn_control = self.fn_write = 0
        self.isdu_regs = [0] * (REG_ISDU_DATA + ISDU_DATA_WORDS - REG_ISDU_COMMAND)
        self.isdu_store: dict[tuple, bytes] = {}
        self.isdu_status = 0
        now = time.perf_counter()
        for g in self.grippers:
            g.last_pc = now

    # -- helpers --------------------------------------------------------------------------------------------
    def module_named(self, kind: str, nth: int = 0) -> Module:
        return [m for m in self.modules if m.kind == kind][nth]

    def do_bits(self, module: int) -> list[bool]:
        word = self.modules[module].outputs[0]
        return [bool(word >> i & 1) for i in range(8)]

    def set_di(self, module: int, channel: int, value: bool) -> None:
        """Drive a DI input from the test (e.g. a sensor that is not a gripper switch)."""
        with self.lock:
            mod = self.modules[module]
            mod.inputs[0] = (mod.inputs[0] | 1 << channel) if value else (mod.inputs[0] & ~(1 << channel))

    def _now_t(self, pc: float) -> float:
        return pc - self.trace.t0

    # -- time -----------------------------------------------------------------------------------------------
    def advance(self, pc: float | None = None) -> None:
        pc = time.perf_counter() if pc is None else pc
        if self.timeout_ms > 0 and not self.watchdog_tripped:
            deadline = self.last_feed + self.timeout_ms / 1000.0
            if pc > deadline:
                self.watchdog_tripped = True
                for g in self.grippers:
                    g.advance(deadline)
                if any(any(m.outputs) for m in self.modules if m.kind != "EP"):
                    self.trace.event(self.name, "watchdog_drop", {
                        "timeout_ms": self.timeout_ms, "silent_s": round(deadline - self.last_feed, 4),
                        "outputs": {m.position: list(m.outputs) for m in self.modules if m.kind != "EP" and any(m.outputs)}},
                        t=self._now_t(deadline))
                    self._clear_outputs(deadline, "watchdog")
        for g in self.grippers:
            g.advance(pc)

    def _feed(self, pc: float) -> None:
        self.last_feed = pc
        self.watchdog_tripped = False

    def _clear_outputs(self, pc: float, why: str) -> None:
        for mod in self.modules:
            if mod.kind != "EP" and any(mod.outputs):
                self._set_module_outputs(mod, [0] * mod.out_words, pc, why)

    def _set_module_outputs(self, mod: Module, words: list[int], pc: float, why: str) -> None:
        old = mod.outputs
        mod.outputs = list(words)
        if mod.kind == "8DO":
            changed = [(ch, bool(words[0] >> ch & 1)) for ch in range(8) if (old[0] ^ words[0]) >> ch & 1]
            for ch, v in changed:
                self.trace.event(self.name, "do_set", {"module": mod.position, "kind": mod.kind, "channel": ch,
                                                       "value": v, "why": why}, t=self._now_t(pc))
            if changed:
                for g in self.grippers:
                    if g.do_module == mod.position:
                        g.advance(pc)
                        g.set_outputs(bool(words[0] >> g.grip_channel & 1), bool(words[0] >> g.release_channel & 1),
                                      pc)
                self.trace.sample(self.name, self.state_unlocked(), t=self._now_t(pc))
        elif old != mod.outputs:
            self.trace.event(self.name, "outputs", {"module": mod.position, "kind": mod.kind, "words": mod.outputs,
                                                    "why": why}, t=self._now_t(pc))

    # -- Modbus ---------------------------------------------------------------------------------------------
    def device_identification(self):
        # Strings unmeasured (no capture of the real CPX-E-EP's answer yet).
        return {0: b"Festo AG & Co. KG", 1: b"CPX-E-EP", 2: b"V1.0", 3: b"www.festo.com", 4: b"CPX-E (rigsim)",
                5: self.name.encode(), 6: b"rigsim"}

    def on_disconnect(self, peer):
        with self.lock:
            pc = time.perf_counter()
            self.advance(pc)
            if self.q.drop_outputs_on_disconnect:
                self._clear_outputs(pc, "disconnect")

    def read_holding(self, address, count):
        with self.lock:
            pc = time.perf_counter()
            self.advance(pc)
            if self.q.watchdog_fed_by == "any":
                self._feed(pc)
            return [self._read_word(a) for a in range(address, address + count)]

    def read_input(self, address, count):  # cpx_io never uses FC 4 on a CPX-E; answer like FC 3
        return self.read_holding(address, count)

    def _read_word(self, a: int) -> int:
        if REG_OUT_BASE <= a < self.out_end:
            if a == REG_FN_CONTROL:
                return self.fn_control
            if a == REG_FN_WRITE:
                return self.fn_write
            mod, i = self._module_at(a, out=True)
            return mod.outputs[i]
        if REG_IN_BASE <= a < self.in_end:
            mod, i = self._module_at(a, out=False)
            return self._input_word(mod, i)
        if REG_MODULE_CONFIG <= a < REG_MODULE_CONFIG + 3:
            bits = (1 << len(self.modules)) - 1
            return bits >> (16 * (a - REG_MODULE_CONFIG)) & 0xFFFF
        if REG_FAULT_DETECTION <= a < REG_FAULT_DETECTION + 3 or a == REG_STATUS:
            return 0
        if a == REG_TIMEOUT:
            return self.timeout_ms & 0xFFFF
        if REG_ISDU_COMMAND <= a < REG_ISDU_COMMAND + len(self.isdu_regs):
            return self.isdu_status if a == REG_ISDU_COMMAND else self.isdu_regs[a - REG_ISDU_COMMAND]
        raise ModbusError(2, f"read of unmapped register {a}")

    def _module_at(self, a: int, out: bool) -> tuple[Module, int]:
        for mod in self.modules:
            base, n = (mod.out_addr, mod.out_words) if out else (mod.in_addr, mod.in_words)
            if base <= a < base + n:
                return mod, a - base
        raise ModbusError(2, f"register {a} not mapped")

    def _input_word(self, mod: Module, i: int) -> int:
        if mod.kind == "EP":
            return (self.fn_status, self.fn_read, 0)[i]
        if mod.kind == "16DI" and i == 0:
            word = mod.inputs[0]
            for g in self.grippers:
                if g.sensors and g.sensors.module == mod.position:
                    closed, opened = g.switches()
                    for ch, on in ((g.sensors.grip_channel, closed), (g.sensors.release_channel, opened)):
                        word = (word | 1 << ch) if on else (word & ~(1 << ch))
            return word
        if mod.kind == "8DO" and i == 0:
            return mod.outputs[0] & 0xFF
        if mod.kind == "4IOL":
            per = mod.address_space // 2 * 4
            if per <= i < 2 * per:
                return mod.outputs[i - per]
        return mod.inputs[i]

    def write_registers(self, address, values):
        with self.lock:
            pc = time.perf_counter()
            self.advance(pc)
            self._feed(pc)
            end = address + len(values)
            if REG_OUT_BASE <= address and end <= self.out_end:
                for a, v in zip(range(address, end), values):
                    if a == REG_FN_WRITE:
                        self.fn_write = v
                    elif a == REG_FN_CONTROL:
                        self._function_number(v)
                # process outputs: apply per module so a multi-module write is one change per module
                for mod in self.modules:
                    if mod.kind == "EP" or not mod.out_words:
                        continue
                    lo, hi = max(address, mod.out_addr), min(end, mod.out_addr + mod.out_words)
                    if lo < hi:
                        words = list(mod.outputs)
                        for a in range(lo, hi):
                            words[a - mod.out_addr] = values[a - address] & 0xFFFF
                        self._set_module_outputs(mod, words, pc, "client")
                return
            if address == REG_TIMEOUT and len(values) == 1:
                prev, self.timeout_ms = self.timeout_ms, values[0]
                self.trace.event(self.name, "timeout_set", {"ms": self.timeout_ms, "previous_ms": prev})
                return
            if REG_ISDU_COMMAND <= address and end <= REG_ISDU_COMMAND + len(self.isdu_regs):
                for a, v in zip(range(address, end), values):
                    self.isdu_regs[a - REG_ISDU_COMMAND] = v
                if address == REG_ISDU_COMMAND:
                    self._isdu(values[0])
                return
            raise ModbusError(2, f"write to unmapped registers {address}+{len(values)}")

    def _function_number(self, control: int) -> None:
        self.fn_control = control
        if not control & FN_EXECUTE:
            self.fn_status = 0
            return
        number = control & 0x1FFF
        if control & FN_WRITE:
            value = self.fn_write
            self.fn_table[number] = value
            self.trace.event(self.name, "function_number_write", {"number": number, "value": value})
        else:
            self.trace.event(self.name, "function_number_read", {"number": number,
                                                                 "value": self.fn_table.get(number, 0)})
        self.fn_read = self.fn_table.get(number, 0)
        self.fn_status = FN_EXECUTE | number

    def _isdu(self, command: int) -> None:
        r = self.isdu_regs
        key = tuple(r[i] for i in (1, 2, 3, 4))  # module, channel, index, subindex
        if command == ISDU_READ:
            data = self.isdu_store.get(key, b"")
            padded = data + b"\x00" * (len(data) % 2)
            r[REG_ISDU_LENGTH - REG_ISDU_COMMAND] = len(data)
            for i in range(0, len(padded), 2):
                r[REG_ISDU_DATA - REG_ISDU_COMMAND + i // 2] = int.from_bytes(padded[i:i + 2], "little")
        elif command == ISDU_WRITE:
            n = r[REG_ISDU_LENGTH - REG_ISDU_COMMAND]
            raw = b"".join(r[REG_ISDU_DATA - REG_ISDU_COMMAND + i].to_bytes(2, "little") for i in range((n + 1) // 2))
            self.isdu_store[key] = raw[:n]
        self.isdu_status = 0
        self.trace.event(self.name, "isdu", {"command": command, "module": key[0], "channel": key[1],
                                             "index": key[2], "subindex": key[3]})

    # -- state ----------------------------------------------------------------------------------------------
    def state_unlocked(self) -> dict:
        return {"timeout_ms": self.timeout_ms, "watchdog_tripped": self.watchdog_tripped,
                "outputs": {m.position: list(m.outputs) for m in self.modules if m.out_words and m.kind != "EP"},
                "grippers": {g.name: g.state() for g in self.grippers}}

    def state(self) -> dict:
        with self.lock:
            self.advance()
            return self.state_unlocked()

    @staticmethod
    def cpx_io_classes(modules=RIG_MODULES) -> list[str]:
        """The cpx_io class names a client must pass, in order, for this module list."""
        return [_CPX_IO_CLASS[m if isinstance(m, str) else m.kind] for m in modules]
