"""
Test the dilute_plate sequence for a single column (column 0 by default).
Runs the full aspirate -> dispense -> waste -> tip wash loop for 8 wells.

Usage:
    python test_dilute_single_column.py [--simulating] [--column N] [--volume V]
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, wash_tips
from oslhs.turbidostat.washer import FestoWasher
from pylabrobot.resources.coordinate import Coordinate


async def test_dilute_single_column(simulating=False, column=0, volume=100.0):
    lh, res = await setup_deck(simulating=simulating)

    plate = res["plates"][0]
    media_plate = res["media_plates"][0]
    tip_rack = res["tip_racks"][0]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]
    plate_holders = res["plate_holders"]

    column_volumes = [volume] * 8
    tips = tip_rack[column * 8:(column + 1) * 8]

    print(f"Picking up tips for column {column}...")
    await lh.pick_up_tips(tips)

    print(f"Aspirating {volume} uL media from {media_plate.name} column {column}...")
    await lh.aspirate(media_plate[column * 8:(column + 1) * 8], vols=column_volumes, liquid_height=[1] * 8)
    await lh.aspirate(media_plate[column * 8:(column + 1) * 8], vols=[20] * 8, liquid_height=[35] * 8)

    total_dispense_vols = [v + 20 for v in column_volumes]
    print(f"Dispensing {total_dispense_vols[0]} uL to {plate.name} column {column}...")
    await lh.dispense(plate[column * 8:(column + 1) * 8], vols=total_dispense_vols, liquid_height=[2] * 8)

    print(f"Aspirating {volume} uL waste from {plate.name}...")
    await lh.aspirate(plate[column * 8:(column + 1) * 8], vols=column_volumes, liquid_height=[3.7] * 8)

    total_waste_vols = [v + 100 for v in column_volumes]
    print(f"Dispensing waste ({total_waste_vols[0]} uL) to waste washer...")
    with FestoWasher(port='COM3', unit=2, simulating=simulating) as washer_pumps:
        await lh.dispense([lh.deck.get_resource("waste_washer")] * 8, vols=total_waste_vols, spread='tight', liquid_height=[10.5] * 8)
        washer_pumps.drain_waste_and_add_bleach()

        print("Washing tips...")
        await wash_tips(lh, bleach_washer, water_washers)

    print("Dropping tips...")
    await lh.drop_tips(tips)
    print("Done.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv

    column = 0
    volume = 100.0
    for i, arg in enumerate(sys.argv):
        if arg == "--column" and i + 1 < len(sys.argv):
            column = int(sys.argv[i + 1])
        if arg == "--volume" and i + 1 < len(sys.argv):
            volume = float(sys.argv[i + 1])

    asyncio.run(test_dilute_single_column(simulating=simulating, column=column, volume=volume))
