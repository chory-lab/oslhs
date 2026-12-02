"""
Test one full turbidostat cycle for a single plate:
prepare read -> read ODs -> compute dilution volumes -> dilute -> cleanup read.

Useful for verifying the read/dilute interleaving before running the full loop.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import (
    setup_deck,
    prepare_byonoy_read,
    cleanup_byonoy_read,
    reinitialize_byonoy,
    dilute_plate,
    read_plate_with_byonoy,
)
from oslhs.turbidostat.byonoy import ByonoyInitRequiredError
from oslhs.turbidostat.washer import FestoWasher
from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def test_full_cycle_single_plate(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    plates = res["plates"]
    media_plates = res["media_plates"]
    tip_racks = res["tip_racks"]
    byonoy = res["byonoy"]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]
    plate_holders = res["plate_holders"]

    plate_idx = 0       # plate to dilute
    reader_plate_idx = 1  # plate to read (must be different)
    cycle_idx = 0


    reader = None
    plate_sim = None
    if not simulating:
        reader = ByonoyAbsorbance96()
        await reader.setup()
    else:
        from oslhs.turbidostat.simulation_model import PlateSimulator
        plate_sim = PlateSimulator()

    print(f"Preparing Byonoy read for {plates[reader_plate_idx].name}...")
    await prepare_byonoy_read(lh, byonoy, plates[reader_plate_idx])

    print("Reading ODs...")
    plate_in_reader = True
    for reinit_attempt in range(10):
        try:
            od_values = await read_plate_with_byonoy(
                reader=reader,
                simulating=simulating,
                plate_sim=plate_sim,
                delta_hours=25/60,
            )
            break
        except ByonoyInitRequiredError:
            if reinit_attempt == 9:
                raise
            print(f"Byonoy init required (attempt {reinit_attempt+1}/10) — reinitializing...")
            plate_holder_idx = plate_idx * 4
            try:
                await reinitialize_byonoy(lh, byonoy, reader, plates[plate_idx], plate_holder_idx, plate_in_reader=plate_in_reader)
                plate_in_reader = True
            except ByonoyInitRequiredError:
                plate_in_reader = False
                continue
    print(f"OD values (first 8): {[round(v, 3) for v in od_values[:8]]}")

    dilution_volumes = [200.0] * 96
    print(f"Using fixed 200uL dilution volumes.")

    with FestoWasher(port='COM3', unit=2, simulating=simulating) as washer_pumps:
        print("Diluting plate...")
        await dilute_plate(
            lh, plates, media_plates, tip_racks,
            plate_idx, cycle_idx, plate_holders,
            dilution_volumes, washer_pumps, bleach_washer, water_washers,
        )

    print("Cleaning up Byonoy read...")
    plate_holder_idx = reader_plate_idx * 4
    await cleanup_byonoy_read(lh, byonoy, plates[reader_plate_idx], plate_holder_idx)

    if reader is not None:
        await reader.stop()

    print("Full cycle complete.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_full_cycle_single_plate(simulating=simulating))
