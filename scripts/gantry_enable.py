"""Acknowledge faults and enable the drives WITHOUT homing (ADDED 2026-11-18 from the session's enable_tmp.py; user:
keep the rig utilities). Use after an E-stop reset / STO fault: if every axis is referenced, home(force=False) only
acknowledges and enables (no motion). Refuses if an axis is not referenced (that needs a real homing).

    py -3.11 gantry_enable.py
"""
import sys, time
from oslhs.scale_cal.rig import AXES, LOCATION_ORDER
from application_services.client.gantry_client import GantryClient

g = GantryClient("localhost", "50051", AXES)


def show(tag):
    print(tag, {n: round(c.position, 3) for n, c in zip(LOCATION_ORDER, g.get_location().coordinates)}, flush=True)
    for a in g.get_status().axes:
        print("  ", a.axis, "ref", a.referenced, "en", a.operation_enabled, "fault", repr(a.current_fault_name), flush=True)


show("before")
if not all(g.is_referenced().values()):
    sys.exit("an axis is not referenced -- home it first (this script never homes)")
t = time.time()
st = g.home(force=False)
print(f"home(force=False) [all referenced: acknowledge + enable only] code {st.code} {st.message!r} {time.time() - t:.1f} s", flush=True)
show("after")
