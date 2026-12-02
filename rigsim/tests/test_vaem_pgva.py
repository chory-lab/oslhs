"""The VAEM and PGVA simulators answer the real Festo drivers: festo-vaem 0.3.0 / festo-pgva 0.2.1 (installed in
this env's dev group) in-process, and festo-vaem 0.0.10 / festo-pgva 0.1.22 from flat-server's venv in a subprocess
(scripts/check_old_drivers.py), skipped when that venv is not on this PC."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pgva.pgva import PGVA
from pgva.pgva_config import PGVATCPConfig
from vaem.vaem import VAEM
from vaem.vaem_config import VAEMTCPConfig

from rigsim.pgva import Pgva, PgvaQuirks
from rigsim.trace import Trace
from rigsim.unit_id import serve
from rigsim.vaem import Vaem, VaemQuirks

ROOT = Path(__file__).resolve().parents[1]
OLD_PYTHON = Path(r"C:\Users\ChoryLab\liquid-handling-application-service\flat-server\.venv\Scripts\python.exe")
TIMES_MS = [20, 35, 50, 65, 80, 95, 110, 125]  # valves 1..8

_next_ip = iter(range(200, 251))


def _ip():
    return f"127.0.0.{next(_next_ip)}"


@pytest.fixture
def trace(tmp_path):
    tr = Trace(tmp_path / "trace.sqlite", {"test": "vaem_pgva"})
    yield tr
    tr.close()


@pytest.fixture
def servers():
    started = []
    yield started
    for s in started:
        s.shutdown()
        s.server_close()


def _serve(servers, device, trace):
    ip = _ip()
    servers.append(serve(device, ip, 502, trace))
    return ip


# -- PGVA ----------------------------------------------------------------------------------------------------
def test_pgva_set_pressure_and_wait(trace, servers):
    sim = Pgva("PGVA", trace, seed=1)
    pg = PGVA(PGVATCPConfig(interface="tcp/ip", ip=_serve(servers, sim, trace), port=502))
    assert pg._backend.version == list(sim.q.firmware)
    t0 = time.perf_counter()
    pg.set_output_pressure(pressure=-20)
    while abs(pg.get_output_pressure() + 20) > 3:  # Pipettor._wait_output_pressure (plus a sleep)
        time.sleep(0.002)
    reach = time.perf_counter() - t0
    assert 0.05 < reach < 0.6, reach  # a few hundred ms at most
    assert sim.setpoints[-1]["mbar"] == -20 and sim.unit_id == 1  # the driver never sends its configured unit id
    time.sleep(0.3)
    status = pg.get_status_word()
    assert status["Status"] == "Idle" and status["TargetPressure"] == "Target pressure achieved"
    assert -24 <= pg.get_output_pressure() <= -16
    # pump off -> set_output_pressure is silently skipped by the driver
    pg.toggle_pump(False)
    pg.set_output_pressure(pressure=100)
    assert sim.setpoint == -20 and not sim.pump


def test_pgva_actuation_trigger(trace, servers):
    sim = Pgva("PGVA", trace, seed=2)
    pg = PGVA(PGVATCPConfig(interface="tcp/ip", ip=_serve(servers, sim, trace), port=502))
    t0 = time.perf_counter()
    pg.trigger_actuation_valve(60)  # busy_during_actuation: the driver's busy poll blocks for the trigger
    call = time.perf_counter() - t0
    assert 0.055 < call < 0.3, call
    time.sleep(0.01)
    assert len(sim.triggers) == 1 and abs(sim.triggers[0]["duration_ms"] - 60) <= 5
    sim.q.busy_during_actuation = False
    t0 = time.perf_counter()
    pg.trigger_actuation_valve(1000)  # tip eject; returns at once with the quirk off
    assert time.perf_counter() - t0 < 0.2
    assert pg.get_status_word()["Trigger"] == "Trigger is open"
    with pytest.raises(ValueError):
        pg.trigger_actuation_valve(2)  # driver's own range check


def test_pgva_rejects_out_of_range_write(trace, servers):
    from pymodbus.client import ModbusTcpClient

    sim = Pgva("PGVA", trace, quirks=PgvaQuirks(reject_with_exception=False))
    c = ModbusTcpClient(_serve(servers, sim, trace))
    c.connect()
    c.write_register(4112, 600)  # 600 mbar: accepted on the wire, not executed
    assert sim.setpoint == 0.0
    assert c.read_input_registers(275, count=1).registers[0] & 0x08
    assert c.read_input_registers(282, count=1).registers[0] & 0x04
    c.close()


# -- VAEM ----------------------------------------------------------------------------------------------------
def _vaem(servers, trace, quirks=None, unit_id=1):
    sim = Vaem("VAEM", trace, quirks)
    va = VAEM(VAEMTCPConfig(ip=_serve(servers, sim, trace), port=502, unit_id=unit_id))
    return sim, va


def _check_intervals(sim, times_ms, start_n=None):
    got = {d["valve"]: d for d in sim.intervals if start_n is None or d["start"] == start_n}
    assert sorted(got) == list(range(1, 1 + len(times_ms)))
    for v, ms in enumerate(times_ms, start=1):
        assert abs(got[v]["duration_ms"] - ms) <= 5, (v, got[v])
    t_opens = [d["t_open"] for d in got.values()]
    assert max(t_opens) - min(t_opens) < 0.001  # one start opens them together
    return got


def test_vaem_select_time_open_readiness(trace, servers):
    sim, va = _vaem(servers, trace)
    assert sim.opmode == 0 and sim.unit_id == 1
    assert va.get_error_handling_status() == 1
    for v, ms in enumerate(TIMES_MS, start=1):
        va.select_valve(v)
        va.set_valve_switching_time(v, ms)
    assert sim.selected == 0xFF
    assert [va.get_valve_switching_time(v) for v in range(1, 9)] == [int(int(ms / 0.2) * 0.2) for ms in TIMES_MS]
    # the stack's loop: open until Readiness shows busy, wait the longest time, poll until ready
    t0 = time.perf_counter()
    loops = 0
    while True:
        loops += 1
        va.open_selected_valves()
        st = va.get_status()
        if st["Readiness"] == 0:
            break
    assert loops == 1 and st["Status"] == 1 and st["Valve8"] == 1
    while va.get_status()["Readiness"] != 1:
        time.sleep(0.002)
    ready_after = time.perf_counter() - t0
    assert max(TIMES_MS) / 1000 <= ready_after < max(TIMES_MS) / 1000 + 0.1
    got = _check_intervals(sim, TIMES_MS)
    assert max(d["t_close"] for d in got.values()) == got[8]["t_close"]
    assert sim.starts == 1
    for v in range(1, 9):
        va.deselect_valve(v)
    assert sim.selected == 0
    st = va.get_status()
    assert st["Readiness"] == 1 and st["Error"] == 0 and st["Status"] == 0


def test_vaem_open_valves_helper_and_close(trace, servers):
    sim, va = _vaem(servers, trace, unit_id=0)
    assert sim.unit_ids_seen == {0}
    va.open_valves({2: 30, 5: 400})
    time.sleep(0.06)
    va.close_valves()  # stop: valve 5 closes early
    time.sleep(0.01)
    by_valve = {d["valve"]: d for d in sim.intervals}
    assert abs(by_valve[2]["duration_ms"] - 30) <= 5 and not by_valve[2]["stopped"]
    assert by_valve[5]["stopped"] and 50 < by_valve[5]["duration_ms"] < 150
    assert va.get_status()["Readiness"] == 1


def test_vaem_busy_delay_makes_stack_loop_restart(trace, servers):
    """With Readiness slow to show busy, the stack's open loop sends extra starts; `ignore` keeps the intervals."""
    sim, va = _vaem(servers, trace, VaemQuirks(busy_delay_s=0.15, restart_while_busy="ignore"))
    for v, ms in ((1, 250), (2, 300)):
        va.select_valve(v)
        va.set_valve_switching_time(v, ms)
    loops = 0
    while True:
        loops += 1
        va.open_selected_valves()
        if va.get_status()["Readiness"] == 0:
            break
        time.sleep(0.002)
    while va.get_status()["Readiness"] != 1:
        time.sleep(0.002)
    assert loops > 1 and sim.starts == 1
    _check_intervals(sim, [250, 300])


def test_vaem_short_valve_is_opened_twice_when_busy_shows_late(trace, servers):
    """The stack's `while Readiness != 0: open` loop re-opens a valve whose time is shorter than the delay before
    busy shows (or than any stall before its first status read): a second dose."""
    sim, va = _vaem(servers, trace, VaemQuirks(busy_delay_s=0.05))
    va.select_valve(1)
    va.set_valve_switching_time(1, 20)
    for _ in range(40):  # the stack loops without limit
        va.open_selected_valves()
        if va.get_status()["Readiness"] == 0:
            break
        time.sleep(0.005)
    assert sim.starts > 1
    assert all(abs(d["duration_ms"] - 20) <= 5 for d in sim.intervals)


def test_vaem_rejects_what_the_device_would(trace, servers):
    sim, va = _vaem(servers, trace)
    va._backend.send_command({"access": 1, "dataType": 3, "paramIndex": 0x04, "paramSubIndex": 0, "errorRet": 0,
                              "transferValue": 12000})  # voltage sent as u32 -> data type error
    assert sim.response[2] & 0xFF == 4
    resp = va._backend.send_command({"access": 1, "dataType": 2, "paramIndex": 0x04, "paramSubIndex": 0,
                                     "errorRet": 0, "transferValue": 30000})  # 30 V
    assert resp["errorRet"] == 3 and sim.params[0x04][0] == 24000
    # start with nothing selected -> Error; 0.3.0 with error handling on then gets its start refused
    va.open_selected_valves()
    assert va.get_status()["Error"] == 1
    va.select_valve(1)
    va.set_valve_switching_time(1, 20)
    va.open_selected_valves()
    assert sim.starts == 0
    va.clear_error()
    va.open_selected_valves()
    assert sim.starts == 1


# -- old drivers (flat-server venv) --------------------------------------------------------------------------
@pytest.mark.skipif(not OLD_PYTHON.exists(), reason="flat-server venv (old drivers) not on this PC")
def test_old_drivers(trace, servers):
    vaem_sim = Vaem("VAEM", trace)
    pgva_sim = Pgva("PGVA", trace, seed=3)
    vaem_ip, pgva_ip = _serve(servers, vaem_sim, trace), _serve(servers, pgva_sim, trace)
    proc = subprocess.run([str(OLD_PYTHON), str(ROOT / "scripts" / "check_old_drivers.py"), "--vaem", vaem_ip,
                           "--pgva", pgva_ip, "--times", ",".join(map(str, TIMES_MS))],
                          capture_output=True, text=True, timeout=120, cwd=ROOT / "scripts")
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "flat-server" in out["vaem_module"] and "flat-server" in out["pgva_module"]
    # PGVA
    assert out["pgva_reach_ms"] < 600 and pgva_sim.unit_id == 1
    assert [s["mbar"] for s in pgva_sim.setpoints] == [-20, 1]
    assert len(pgva_sim.triggers) == 1 and abs(pgva_sim.triggers[0]["duration_ms"] - 40) <= 5
    assert out["pgva_trigger_call_ms"] >= 35
    # VAEM (unit id 0 as flat-server configures it)
    assert vaem_sim.unit_ids_seen == {0}
    assert out["open_loops"] == 1 and vaem_sim.starts == 1
    _check_intervals(vaem_sim, TIMES_MS)
    assert out["vaem_ready_after_ms"] >= max(TIMES_MS)
    assert vaem_sim.selected == 0 and vaem_sim.saves == 1
    assert vaem_sim.control_word == 0x08  # 0.0.10 leaves the reset-errors bit set
