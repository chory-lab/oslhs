"""
Pick up tips from column 0 of tip_rack_0, aspirate 200uL from column 0 of
media_plate_0, dispense 200uL back into the same column, then drop tips.

Usage:
    python test_aspirate_column.py
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def main():
    lh, res = await setup_deck(simulating=False)

    tip_rack = res["tip_racks"][0]
    media_plate = res["media_plates"][1]

    if media_plate.has_lid():
        media_plate.lid = None

    tips = tip_rack[0:8]  # column 0 (1st column)
    wells = media_plate[0:8]  # column 0, rows A-H

    print("Picking up tips from column 0 of tip_rack_0...")
    await lh.pick_up_tips(tips)

    print("Aspirating 200uL from column 0 of media_plate_0...")
    await lh.aspirate(wells, vols=[200]*8, liquid_height=[1]*8)

    print("Dispensing 200uL back into column 0 of media_plate_0...")
    await lh.dispense(wells, vols=[200]*8, liquid_height=[1]*8)

    print("Dropping tips...")
    await lh.drop_tips(tips)

    print("Done.")


asyncio.run(main())
