"""The simulated CPX-E answers the real festo-cpx-io (0.11.2, wire-identical to 0.11.1 for CPX-E) the way both
stacks use it, and the 2-position gripper model follows the DO pulses they send."""

import json
import sqlite3
import time
from pathlib import Path

import pytest
from cpx_io.cpx_system.cpx_e.cpx_e import CpxE
from cpx_io.cpx_system.cpx_e.e4iol import CpxE4Iol
from cpx_io.cpx_system.cpx_e.e8do import CpxE8Do
from cpx_io.cpx_system.cpx_e.e16di import CpxE16Di
from cpx_io.cpx_system.cpx_e.eep import CpxEEp

from rigsim.cpx import CpxEDevice, CpxQuirks, Gripper, GripperQuirks, GripperSensors
from rigsim.modbus import serve
from rigsim.trace import Trace

GRIP, RELEASE = 1, 0          # rig: grip = DO1, release = DO0 on the 8DO (module 2)
_next_ip = iter(range(150, 200))
_GRIPPER_CONFIG = Path(__import__("gripper").__file__).parent / "data" / "gripper-config.json"


def rig_modules():
    return [CpxEEp(), CpxE16Di(), CpxE8Do(), CpxE4Iol()]


class Rig:
    def __init__(self, tmp_path, gripper=None, quirks=None):
        self.db = tmp_path / "trace.sqlite"
        self.trace = Trace(self.db, {"test": "cpx"})
        self.gripper = gripper or Gripper()
        self.dev = CpxEDevice("CPX-E", self.trace, grippers=[self.gripper], quirks=quirks)
        self.ip = f"127.0.0.{next(_next_ip)}"
        self.srv = serve(self.dev, self.ip, 502, self.trace)
        self.clients = []

    def cpx(self, **kw):
        c = CpxE(ip_address=self.ip, modules=rig_modules(), **kw)
        self.clients.append(c)
        return c

    def events(self, kind=None):
        self.dev.state()  # integrate up to now (lazy model)
        self.trace.close()
        rows = sqlite3.connect(self.db).execute("SELECT t, kind, detail FROM events ORDER BY t").fetchall()
        return [(t, k, json.loads(d) if d else None) for t, k, d in rows if kind is None or k == kind]

    def close(self):
        for c in self.clients:
            c.shutdown()
        self.srv.shutdown()
        self.srv.server_close()
        self.trace.close()


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.close()


def old_stack_pulse(e8do, to_open):
    """festo-gripper FestoGripper._set_gripper + grip()/release() (OG:129-150), verbatim timing."""
    for _ in range(15):
        time.sleep(0.01)
    e8do.write_channel(RELEASE, to_open)
    e8do.write_channel(GRIP, not to_open)
    for _ in range(100):
        time.sleep(0.01)
    e8do.reset_channel(RELEASE)
    e8do.reset_channel(GRIP)
    time.sleep(0.01)


def test_layout_matches_cpx_io(rig):
    cpx = rig.cpx(timeout=0)  # OLD stack constructor
    for mod, sim in zip(cpx.modules, rig.dev.modules):
        assert mod.system_entry_registers.outputs == sim.out_addr, (mod, sim)
        assert mod.system_entry_registers.inputs == sim.in_addr, (mod, sim)
    assert (cpx.modules[2].system_entry_registers.outputs, cpx.modules[2].system_entry_registers.inputs) == (40003, 45397)
    assert cpx.module_count() == 4
    assert not any(cpx.read_fault_detection())
    assert cpx.read_status() == (False, False)
    info = cpx.read_device_info()
    assert info["vendor_name"].startswith("Festo") and info["product_code"] == "CPX-E-EP"
    assert cpx.modules[1].read_channels() == [False] * 16
    assert cpx.modules[2].read_channels() == [False] * 8
    assert rig.dev.timeout_ms == 0
    assert [e[2] for e in rig.events("timeout_set")] == [{"ms": 0, "previous_ms": 0}]


def test_function_numbers_and_isdu(rig):
    cpx = rig.cpx()
    di = cpx.modules[1]
    di.configure_debounce_time(2)  # read fn 4892+1, write it back with bits 4..5 = 2
    assert rig.dev.fn_table[4828 + 64 + 1] == 0x01 | (2 << 4) | (1 << 6)
    cpx.modules[2].configure_diagnostics(short_circuit=True)
    assert rig.dev.fn_table[4828 + 128] & 0x02
    iol = cpx.modules[3]
    iol.write_isdu(b"\x12\x34", 0, 0x40)
    assert iol.read_isdu(0, 0x40) == b"\x12\x34"


def test_old_stack_grip_then_release(rig):
    cpx = rig.cpx(timeout=0)
    e8do = cpx.modules[2]
    old_stack_pulse(e8do, to_open=False)  # grip
    st = rig.dev.state()["grippers"]["gripper"]
    assert st["state"] == "closed" and not st["grip_out"] and not st["release_out"]  # bistable: holds when both low
    old_stack_pulse(e8do, to_open=True)  # release
    assert rig.dev.state()["grippers"]["gripper"]["state"] == "open"
    assert e8do.read_channels() == [False] * 8
    do = [(e[2]["channel"], e[2]["value"]) for e in rig.events("do_set")]
    assert do == [(GRIP, True), (GRIP, False), (RELEASE, True), (RELEASE, False)]
    ev = rig.events()
    t_on = next(t for t, k, d in ev if k == "do_set" and d["channel"] == GRIP and d["value"])
    t_closed = next(t for t, k, d in ev if k == "gripper_closed")
    assert abs((t_closed - t_on) - 0.15) < 0.005
    assert [k for _, k, _ in ev if k.startswith("gripper_")] == ["gripper_move", "gripper_closed", "gripper_move",
                                                                  "gripper_open"]
    assert not rig.events("watchdog_drop")


def test_watchdog_cuts_the_pulse(tmp_path):
    """A 300 ms watchdog drops the outputs during the 1 s hold; a non-latching valve then stops the jaws mid-stroke."""
    r = Rig(tmp_path, Gripper(quirks=GripperQuirks(travel_s=1.0, latching=False)))
    try:
        cpx = r.cpx(timeout=0.3)
        e8do = cpx.modules[2]
        e8do.write_channel(GRIP, True)
        time.sleep(0.6)
        st = r.dev.state()
        assert st["watchdog_tripped"] and st["outputs"][2] == [0]
        g = st["grippers"]["gripper"]
        assert g["state"] == "between" and abs(g["pos"] - 0.3) < 0.05 and not g["moving"]
        assert e8do.read_channels() == [False] * 8
        ev = r.events()
        drop = next((t, d) for t, k, d in ev if k == "watchdog_drop")
        t_on = next(t for t, k, d in ev if k == "do_set" and d["value"])
        assert abs(drop[0] - t_on - 0.3) < 0.02 and drop[1]["timeout_ms"] == 300
        assert any(k == "do_set" and d["why"] == "watchdog" and d["channel"] == GRIP for _, k, d in ev)
        assert any(k == "gripper_stopped" for _, k, _ in ev)
    finally:
        r.close()


# -- Festo's new gripper library (festo-dev-gripper, feature/standalone-config) on top of cpx_io 0.11.2 -----------
def example_config(sensor: bool):
    cfg = json.loads(_GRIPPER_CONFIG.read_text())
    comp = cfg["component_config"]["components"]["gripper_standalone"]
    if not sensor:
        del comp["sensor"]
    return cfg


def test_new_gripper_injected_no_sensor(rig):
    from gripper.gripper import Gripper as FestoGripper

    cpx = rig.cpx()  # NEW stack: no timeout argument -> 46100 untouched
    g = FestoGripper(cpx.modules[2], example_config(sensor=False), component_name="gripper_standalone",
                     sensor_control=cpx)
    g.grip()
    assert rig.dev.state()["grippers"]["gripper"]["state"] == "closed"
    assert g.get_status().code == 0
    g.release()
    assert rig.dev.state()["grippers"]["gripper"]["state"] == "open"
    assert not rig.events("timeout_set")


def test_new_gripper_example_sensor_config_on_sensorless_rig(rig):
    """The example config declares E16DI switches; our rig has none -> every status after a pulse is code 1."""
    from gripper.gripper import Gripper as FestoGripper

    cpx = rig.cpx()
    g = FestoGripper(cpx.modules[2], example_config(sensor=True), component_name="gripper_standalone",
                     sensor_control=cpx)
    g.grip()
    assert rig.dev.state()["grippers"]["gripper"]["state"] == "closed"
    assert g.get_status().code == 1


def test_new_gripper_bootstrap_with_sensors_and_power_on_watchdog(tmp_path):
    """Config-built gripper (bootstrap opens its own CpxE, never writes the timeout): with switches wired the
    status follows the jaws; a device that powered up with a 500 ms watchdog cuts every 1 s pulse."""
    from gripper.gripper import Gripper as FestoGripper

    r = Rig(tmp_path, Gripper(sensors=GripperSensors(module=1, grip_channel=0, release_channel=1)),
            quirks=CpxQuirks(power_on_timeout_ms=500))
    try:
        g = FestoGripper(config=example_config(sensor=True), component_name="gripper_standalone", ip_address=r.ip)
        try:
            g.grip()
            s = g.get_status()
            assert (s.code, s.position) == (0, "closed")
            g.release()
            s = g.get_status()
            assert (s.code, s.position) == (0, "open")
        finally:
            g.close()
        ev = r.events()
        assert not any(k == "timeout_set" for _, k, _ in ev)
        drops = [d for _, k, d in ev if k == "watchdog_drop"]
        assert len(drops) == 2 and all(d["timeout_ms"] == 500 for d in drops)
        # latching valve: the stroke finished in 150 ms, long before the watchdog dropped the coil
        assert [k for _, k, _ in ev if k in ("gripper_closed", "gripper_open")] == ["gripper_closed", "gripper_open"]
    finally:
        r.close()


def test_rejects_bad_module_lists():
    with pytest.raises(ValueError):
        CpxEDevice(modules=("16DI", "EP"))
    with pytest.raises(ValueError):
        CpxEDevice(grippers=[Gripper(do_module=1)])
    assert CpxEDevice.cpx_io_classes() == ["CpxEEp", "CpxE16Di", "CpxE8Do", "CpxE4Iol"]
