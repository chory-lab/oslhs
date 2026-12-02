"""
Move all axes (X, Y, ZP, ZG) to machine-space zero using move_to.
This is NOT a homing routine (no limit switch seeking) — it simply
commands each axis to position 0.
"""

import asyncio
import sys
from collections import deque
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def go_to_zero(simulating=False):
    lh, _ = await setup_deck(simulating=simulating)
    backend = lh.backend

    # Retract both Z axes first before moving X/Y
    print("Retracting ZP and ZG...")
    backend._retract_z("ZP")
    backend._retract_z("ZG")

    # Move X and Y to zero
    print("Moving X and Y to zero...")
    xy_movements = deque([
        {"X": {"position": 0.0, "velocity": backend.rapid_velocity, "position_type": "absolute"}},
        {"Y": {"position": 0.0, "velocity": backend.rapid_velocity, "position_type": "absolute"}},
    ])
    backend.gantry.move_to(xy_movements)

    # Move ZP and ZG to zero
    print("Moving ZP and ZG to zero...")
    z_movements = deque([
        {"ZP": {"position": 0.0, "velocity": backend.rapid_velocity, "position_type": "absolute"}},
        {"ZG": {"position": 0.0, "velocity": backend.rapid_velocity, "position_type": "absolute"}},
    ])
    backend.gantry.move_to(z_movements)

    print("All axes at zero.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(go_to_zero(simulating=simulating))
