"""
Test drain and bleach pumps independently.

Usage:
    python test_pumps.py --drain 500        # drain 500mL
    python test_pumps.py --bleach 100       # add 100mL bleach
    python test_pumps.py --drain 500 --bleach 100  # both
"""

import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.washer import FestoWasher, Pump


def main():
    drain_vol = None
    bleach_vol = None

    for i, arg in enumerate(sys.argv):
        if arg == '--drain' and i + 1 < len(sys.argv):
            drain_vol = float(sys.argv[i + 1])
        if arg == '--bleach' and i + 1 < len(sys.argv):
            bleach_vol = float(sys.argv[i + 1])

    if drain_vol is None and bleach_vol is None:
        print("Usage: python test_pumps.py --drain <mL> [--bleach <mL>]")
        sys.exit(1)

    with FestoWasher(port='COM3', unit=2) as w:
        if drain_vol is not None:
            print(f"Draining {drain_vol}mL...")
            w.pump_by_number(Pump.DRAIN_WASTE.value, drain_vol, speed='high')
            print("Drain done.")

        if bleach_vol is not None:
            print(f"Adding {bleach_vol}mL bleach...")
            w.pump_by_number(Pump.ADD_BLEACH.value, bleach_vol, speed='high')
            print("Bleach done.")


if __name__ == "__main__":
    main()
