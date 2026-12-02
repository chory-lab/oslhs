"""
Full single-cycle test: read one plate on the Byonoy while diluting the other,
with random dilution volumes (20-200 uL), tip wash, and lid handling.

plate_0 gets diluted, plate_1 gets read.
"""

import asyncio
import random
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96
from oslhs.turbidostat.turbidostat import (
    setup_deck, prepare_byonoy_read, cleanup_byonoy_read,
    read_plate_with_byonoy, dilute_plate, num_plates
)
from oslhs.turbidostat.washer import FestoWasher


async def test_full_cycle():
    lh, res = await setup_deck(simulating=False)

    plates        = res["plates"]
    media_plates  = res["media_plates"]
    tip_racks     = res["tip_racks"]
    byonoy        = res["byonoy"]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]
    plate_holders = res["plate_holders"]

    # Random dilution volumes 20-200 uL for all 96 wells
    dilution_volumes = [random.uniform(20, 200) for _ in range(96)]
    print(f"Dilution volumes (first 8): {[round(v, 1) for v in dilution_volumes[:8]]}")

    reader = ByonoyAbsorbance96()
    print("Initializing Byonoy reader...")
    await reader.setup()

    plate_idx  = 0   # plate being diluted
    reader_idx = 1   # plate being read (plates[(0+1)%2])
    reader_plate = plates[reader_idx]
    plate_holder_idx = reader_idx * 4

    with FestoWasher(port='COM3', unit=2, simulating=False) as washer_pumps:
        print("\n--- Preparing Byonoy read ---")
        await prepare_byonoy_read(lh, byonoy, reader_plate)

        print("\n--- Starting dilution (concurrent with read) ---")
        dilute_task = asyncio.create_task(
            dilute_plate(
                lh, plates, media_plates, tip_racks,
                plate_idx=plate_idx,
                cycle_idx=0,
                plate_holders=plate_holders,
                dilution_volumes=dilution_volumes,
                washer_pumps=washer_pumps,
                bleach_washer=bleach_washer,
                water_washers=water_washers,
            )
        )

        print("\n--- Reading plate ---")
        od_values = await read_plate_with_byonoy(reader=reader)

        print("\nOD values (first 8 wells):")
        print([round(v, 3) for v in od_values[:8]])

        print("\n--- Waiting for dilution to finish ---")
        await asyncio.gather(dilute_task)

        print("\n--- Cleanup Byonoy read ---")
        await cleanup_byonoy_read(lh, byonoy, reader_plate, plate_holder_idx)

    await reader.stop()
    print("\nFull cycle complete.")


if __name__ == "__main__":
    asyncio.run(test_full_cycle())
