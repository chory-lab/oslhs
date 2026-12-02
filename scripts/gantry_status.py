"""Gantry position and drive state (ADDED 2026-11-18 from the session's where_tmp.py; user: keep the rig utilities).
Read-only: prints machine X / Y / ZP / ZG and, per axis, referenced / enabled / current fault.

    py -3.11 gantry_status.py
"""
import sys
from oslhs.scale_cal.rig import AXES, LOCATION_ORDER
from application_services.client.gantry_client import GantryClient

g = GantryClient("localhost", "50051", AXES)
print({n: round(c.position, 3) for n, c in zip(LOCATION_ORDER, g.get_location().coordinates)})
for a in g.get_status().axes:
    print(a.axis, "ref", a.referenced, "en", a.operation_enabled, "fault", repr(a.current_fault_name))
