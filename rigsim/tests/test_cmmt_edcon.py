"""The simulated CMMT-ST answers edcon (the version installed in this environment) the way the real drive does
for the basic sequence every stack uses: connect, acknowledge, enable, home, move, stop."""

import time

import pytest
from edcon.edrive.com_modbus import ComModbus
from edcon.edrive.motion_handler import MotionHandler

from rigsim.cmmt import CmmtDrive, DriveQuirks, Mechanics
from rigsim.modbus import serve
from rigsim.trace import Trace

# ZP drive (192.168.0.103) parameters from the FAS project FLATII (component 4b93a38e)
ZP_PARAMS = {11724: -6, 11725: -3, 834: 0, 835: 100_000, 11212: -0.1161892, 11213: 0.1161892,
             11151: 0.008, 11152: 0.05, 11153: 0.0006, 11147: 0.01, 11335: 15.0, 11336: 15.0}

_next_ip = iter(range(40, 200))


@pytest.fixture
def zp(tmp_path):
    trace = Trace(tmp_path / "trace.sqlite", {"test": "cmmt_edcon"})
    drive = CmmtDrive("ZP", trace, ZP_PARAMS, Mechanics(min_stop_mm=-0.5, max_stop_mm=105.0), start_mm=12.0)
    ip = f"127.0.0.{next(_next_ip)}"
    srv = serve(drive, ip, 502, trace)
    mh = MotionHandler(ComModbus(ip))
    yield drive, mh, trace
    mh.shutdown()
    srv.shutdown()
    srv.server_close()
    trace.close()


def test_enable_home_move(zp):
    drive, mh, _ = zp
    assert mh.acknowledge_faults()
    assert mh.enable_powerstage()
    assert drive.power == "enabled"
    assert mh.referencing_task(nonblocking=False)
    assert drive.referenced and abs(drive.pos) < 1e-6
    t0 = time.perf_counter()
    assert mh.position_task(50_000, 50, absolute=True, nonblocking=False)  # 50 mm at 50 mm/s
    elapsed = time.perf_counter() - t0
    assert abs(drive.pos - 50.0) <= 0.0006 * 1000
    assert 0.9 < elapsed < 3.0, elapsed  # ~1 s of travel + ramps + settling
    assert abs(mh.current_position() - 50_000) <= 600


def test_relative_move_and_stop_short(zp):
    drive, mh, _ = zp
    mh.acknowledge_faults()
    mh.enable_powerstage()
    mh.referencing_task()
    assert mh.position_task(5_000, 50, absolute=False)
    pos = drive.pos
    assert mh.position_task(20_000, 5, absolute=False, nonblocking=True)
    time.sleep(0.3)
    mh.stop_motion_task()  # 1.0.x waits for target_position_reached here
    assert drive.mode == "idle" and drive.pos < pos + 20


def test_stop_hangs_when_drive_does_not_set_trp(tmp_path):
    """With DriveQuirks(trp_after_stop=False) edcon 1.0.x stop_motion_task() never returns after a jog."""
    trace = Trace(None)
    drive = CmmtDrive("ZP", trace, ZP_PARAMS, quirks=DriveQuirks(trp_after_stop=False), start_mm=12.0,
                      referenced=True)
    ip = f"127.0.0.{next(_next_ip)}"
    srv = serve(drive, ip, 502, trace)
    mh = MotionHandler(ComModbus(ip))
    try:
        mh.acknowledge_faults()
        mh.enable_powerstage()
        import threading

        done = threading.Event()
        threading.Thread(target=lambda: (mh.jog_task(True, False, duration=0.2), done.set()), daemon=True).start()
        assert not done.wait(2.0), "jog_task returned although the drive never set target_position_reached"
    finally:
        srv.shutdown()
        srv.server_close()
