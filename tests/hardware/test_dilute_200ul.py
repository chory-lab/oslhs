"""
Test a full dilution cycle with 200uL to every well on plate 0.
Exercises the complete dilute_plate path including lid handling.

Usage:
    python test_dilute_200ul.py
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, dilute_plate
from oslhs.turbidostat.washer import FestoWasher


async def main():
    lh, res = await setup_deck(simulating=False)

    plates = res["plates"]
    media_plates = res["media_plates"]
    tip_racks = res["tip_racks"]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]
    plate_holders = res["plate_holders"]

    dilution_volumes = [200.0] * 96

    with FestoWasher(port='COM3', unit=2) as washer_pumps:
        print("Running 200uL dilution on plate 0...")
        await dilute_plate(
            lh,
            plates,
            media_plates,
            tip_racks,
            plate_idx=1,
            cycle_idx=0,
            plate_holders=plate_holders,
            dilution_volumes=dilution_volumes,
            washer_pumps=washer_pumps,
            bleach_washer=bleach_washer,
            water_washers=water_washers,
        )

    print("Done.")


asyncio.run(main())
