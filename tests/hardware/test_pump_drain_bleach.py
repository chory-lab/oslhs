"""
Test pump cycle: drain waste (60s) then add bleach (30s), both at high speed.
Connects to FestoWasher on COM3 unit 2.
"""

import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.washer import FestoWasher


def test_pump_drain_bleach():
    print("Connecting to FestoWasher on COM3, unit 2...")
    with FestoWasher(port='COM3', unit=2, simulating=False) as washer:
        print("Connected. Running drain_waste_and_add_bleach()...")
        washer.drain_waste_and_add_bleach()
        print("Done.")


if __name__ == "__main__":
    test_pump_drain_bleach()
