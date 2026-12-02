"""The whole simulated rig over Modbus: ZP's resistance follows where X/Y put the head (clean seat, rim catch,
free travel). Drives are reached through edcon on the 127.0.10.N addresses, as a stack would."""

import time

import pytest
from edcon.edrive.com_modbus import ComModbus
from edcon.edrive.motion_handler import MotionHandler

from rigsim.profiles import sim_ip
from rigsim.rig import Rig


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    r = Rig(tmp_path_factory.mktemp("rig") / "trace.sqlite", meta={"test": "rig_pickup"}, prefix="127.0.11.").start()
    handlers = {}
    for real, name in r.real_ips.items():
        if name in ("X", "Y", "ZP"):
            mh = MotionHandler(ComModbus(sim_ip(real, "127.0.11.")))
            mh.acknowledge_faults()
            assert mh.enable_powerstage()
            handlers[name] = mh
    yield r, handlers
    for mh in handlers.values():
        mh.shutdown()
    r.stop()


def _go(mh, mm, v_mm_s=100):
    mh.position_task(int(mm * 1000), v_mm_s, absolute=True, nonblocking=True)
    t_end = time.monotonic() + 15
    while time.monotonic() < t_end and not (mh.target_position_reached() or mh.fault_present()):
        time.sleep(0.02)


def _press(rig, handlers, x, y, z=99.5):
    r = rig
    hx, hy, hz = handlers["X"], handlers["Y"], handlers["ZP"]
    _go(hz, 0)
    if hz.fault_present():
        hz.acknowledge_faults()
        hz.enable_powerstage()
        _go(hz, 0)
    _go(hx, x)
    _go(hy, y)
    _go(hz, z, v_mm_s=40)
    pos = r.devices["ZP"].pos
    hz.stop_motion_task() if not hz.fault_present() else None
    return pos


@pytest.mark.parametrize("dx, lo, hi", [(0.0, 98.2, 98.9), (1.5, 92.5, 93.3), (6.0, 99.3, 99.7)],
                         ids=["seat", "rim", "free"])
def test_zp_stops_where_the_deck_says(rig, dx, lo, hi):
    r, handlers = rig
    cx, cy = r.pickup.racks[0].column_xy(3)
    pos = _press(r, handlers, cx + dx, cy)
    assert lo <= pos <= hi, pos
