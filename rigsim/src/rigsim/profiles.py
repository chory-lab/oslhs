"""Rig profiles: which simulated devices exist, their parameters, and the deck mechanics that couple them.

The Duke rig ("duke"):
    drives  X .100, Y .101, ZG .102, ZP .103 (CMMT-ST), parameters from the FAS project FLATII
            (Desktop/festo-automation-suite-configuration-main/FLATII/Components/*/DeviceParameters.csv; the
            project's saved values, which may differ from what is live in the drives)
    valves  VAEM .27, pressure PGVA .23, remote I/O CPX-E .41 (added when those simulators are present)
Real addresses 192.168.0.N are served on 127.0.10.N, same port (502), so a stack only needs its IPs swapped.

Tip pickup mechanics: ZP's resisting force depends on where X/Y are. Columns come from the booked TB waypoints
(log.db, superseded_at IS NULL, 2026-12-01): tips0 col0 X 105.093 Y 10.078, col11 X 203.526 Y 9.679; tips1 col0
X 255.441 Y 9.545, col11 X 354.180 Y 10.162. With the head within CAPTURE_MM of a column the nozzles enter the
tips (force ramps from CONTACT_MM to SEAT_MM, then rises steeply: the axis stalls just past the seat); between
CAPTURE_MM and RIM_MM off the column a nozzle lands on a tip rim and stalls at RIM_STALL (observed 92.6-93.3 on
2026-11-11); elsewhere ZP meets nothing until its mechanical stop. Torque at the measured scale: a clean push peaks
near 0.037 N m, a rim catch passes the 0.045 N m warning level (AGENT_NOTES / pipettor.py 2026-11-11).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .cmmt import CmmtDrive, DriveQuirks, Mechanics


def sim_ip(real_ip: str, prefix: str = "127.0.10.") -> str:
    """192.168.0.N -> 127.0.10.N (or <prefix>N, so a test rig can run beside a served one)"""
    return prefix + real_ip.rsplit(".", 1)[1]


# FAS project values per drive (PNU -> value in the PNU's own unit; positions in drive units)
FAS = {
    "X": {11724: -6, 11725: -3, 834: 0, 835: 500_000, 11212: -0.8714187, 11213: 0.8714187,
          11151: 0.008, 11152: 0.05, 11153: 0.00005, 11147: 0.01, 11335: 15.0, 11336: 15.0},
    "Y": {11724: -6, 11725: -3, 834: 0, 835: 500_000, 11212: -0.8714187, 11213: 0.8714187,
          11151: 0.008, 11152: 0.05, 11153: 0.0006, 11147: 0.01, 11335: 15.0, 11336: 15.0},
    "ZG": {11724: -3, 11725: -3, 834: -8, 835: 192, 11212: -0.1161892, 11213: 0.1161892,
           11151: 0.008, 11152: 0.05, 11153: 0.0006, 11147: 0.01, 11335: 15.0, 11336: 15.0},
    "ZP": {11724: -6, 11725: -3, 834: 0, 835: 100_000, 11212: -0.1161892, 11213: 0.1161892,
           11151: 0.008, 11152: 0.05, 11153: 0.0006, 11147: 0.01, 11335: 15.0, 11336: 15.0},
}
# tuning parameters from the server's startup dump (data/drive_params/latest.json, 2026-11-20), served on request
DUMP = {
    "X": {11080: 20.0, 11084: 0.015, 11085: 0.4, 11249: 1.0, 11250: 1.0, 11252: 0.000555, 11295: 6.0, 11033: False,
          11729: 100.0},
    "Y": {11080: 8.752276, 11084: 0.011797, 11085: 0.518984, 11249: 1.0, 11250: 1.0, 11252: 0.000555, 11295: 6.0,
          11033: False, 11729: 100.0},
    "ZG": {11080: 184.440125, 11084: 0.018087, 11085: 3.156532, 11249: 1.0, 11250: 1.0, 11252: 1.1e-05, 11295: 1.5,
           11033: False, 11729: 100.0},
    "ZP": {11080: 185.535828, 11084: 0.018087, 11085: 3.156532, 11249: 1.0, 11250: 1.0, 11252: 1.1e-05,
           11295: 1.5, 11033: False, 11729: 100.0},
}
IPS = {"X": "192.168.0.100", "Y": "192.168.0.101", "ZG": "192.168.0.102", "ZP": "192.168.0.103"}


@dataclass
class TipRack:
    name: str
    col0: tuple[float, float]
    col11: tuple[float, float]
    tips: set = field(default_factory=lambda: set(range(12)))  # columns that still hold tips

    def column_xy(self, k: int) -> tuple[float, float]:
        return (self.col0[0] + k * (self.col11[0] - self.col0[0]) / 11,
                self.col0[1] + k * (self.col11[1] - self.col0[1]) / 11)


@dataclass
class PickupMechanics:
    racks: list
    contact_mm: float = 94.5
    seat_mm: float = 98.3
    seat_hard_mm: float = 98.8
    capture_mm: float = 0.8
    rim_mm: float = 2.5
    rim_stall: tuple = (92.6, 93.2)
    clean_force_n: float = 21.0
    hard_force_n: float = 120.0
    rim_force_n: float = 120.0
    # Shallow rim contact (what tip autocalibration probes for): above the pickup depth, nozzles that are off a
    # column's centre start riding the rack's rims from `shallow_start_mm`; inside `shallow_clear_mm` of the centre
    # they pass freely. The real Duke racks: contact from ~ZP 90.5, a clear window ~0.6 mm wide, rim torque
    # 0.02-0.055 N m at ZP 91-91.5 against 0.001-0.015 when clear (grid_probe runs, 2026-11-11).
    shallow_start_mm: float = 90.5
    shallow_clear_mm: float = 0.2
    shallow_full_mm: float = 0.5      # off-centre distance at which the shallow force reaches shallow_force_n
    shallow_force_n: float = 60.0     # force at contact_mm (ZP 94.5) when fully on the rim: 15 N (0.0275 N m) at 91.5

    def zones_for(self, x: float, y: float) -> list:
        best = None
        for rack in self.racks:
            for k in rack.tips:
                cx, cy = rack.column_xy(k)
                d = math.hypot(x - cx, y - cy)
                if best is None or d < best[0]:
                    best = (d, rack, k)
        if best is None or best[0] > self.rim_mm:
            return []
        shallow = []
        if best[0] > self.shallow_clear_mm:
            frac = min(1.0, (best[0] - self.shallow_clear_mm) / (self.shallow_full_mm - self.shallow_clear_mm))
            shallow = [(self.shallow_start_mm, self.contact_mm, 0.0, frac * self.shallow_force_n)]
        if best[0] <= self.capture_mm:
            return shallow + [(self.contact_mm, self.seat_mm, 2.0, self.clean_force_n),
                              (self.seat_mm, self.seat_hard_mm, self.clean_force_n, self.hard_force_n)]
        return shallow + [(self.rim_stall[0], self.rim_stall[1], 10.0, self.rim_force_n)]

    def offset_racks(self, dx: float, dy: float) -> None:
        """Move every simulated rack by (dx, dy) mm: the deck's waypoints are then off by that much, as after a rack
        was put back slightly elsewhere (to test calibration against a known answer)."""
        for rack in self.racks:
            rack.col0 = (rack.col0[0] + dx, rack.col0[1] + dy)
            rack.col11 = (rack.col11[0] + dx, rack.col11[1] + dy)


def duke(trace, quirks: DriveQuirks | None = None, start: dict | None = None, referenced: bool = True):
    """Build the Duke rig's drives. Returns (devices by name, real-IP -> device name, the pickup mechanics)."""
    start = {"X": 150.0, "Y": 60.0, "ZG": 0.0, "ZP": 0.0, **(start or {})}
    racks = [TipRack("tips0", (105.093, 10.078), (203.526, 9.679)),
             TipRack("tips1", (255.441, 9.545), (354.180, 10.162))]
    pickup = PickupMechanics(racks)
    devices = {}
    for name in ("X", "Y", "ZG", "ZP"):
        params = {**FAS[name], **DUMP[name]}
        if name == "ZP":
            mech = Mechanics(min_stop_mm=-0.4, max_stop_mm=101.0, force_limit_n=40.0, idle_torque_nm=0.005,
                             torque_per_newton=0.0015,
                             zones_fn=lambda: pickup.zones_for(devices["X"].pos, devices["Y"].pos))
        elif name == "ZG":
            mech = Mechanics(min_stop_mm=-8.0, max_stop_mm=193.0)
        else:
            mech = Mechanics(min_stop_mm=-0.5, max_stop_mm=501.0)
        devices[name] = CmmtDrive(name, trace, params, mech, quirks=quirks, start_mm=start[name],
                                  referenced=referenced)
    return devices, {IPS[n]: n for n in devices}, pickup


def extra_devices(trace, drives: dict) -> dict:
    """Non-drive devices by real IP. CPX-E .41 (gripper on 8DO, grip DO1 / release DO0); VAEM .27 and PGVA .23 join
    once their simulators land."""
    out = {}
    from .cpx import CpxEDevice, Gripper

    out["192.168.0.41"] = CpxEDevice("CPX-E", trace, grippers=[Gripper()])
    from .pgva import Pgva
    from .vaem import Vaem

    out["192.168.0.27"] = Vaem("VAEM", trace)
    out["192.168.0.23"] = Pgva("PGVA", trace)
    return out


UNIT_ID_DEVICES = ("VAEM", "PGVA")  # served with rigsim.unit_id.serve (their replies depend on the unit id)
