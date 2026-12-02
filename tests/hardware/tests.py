"""
Test scripts for turbidostat protocol functions.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.liquid_handling.backends.festo.festo_backend import FestoLiquidHandler
from pylabrobot.resources import Cor_96_wellplate_360ul_Fb
from pylabrobot.resources.festo.festo_deck import FestoDeck
from pylabrobot.resources.festo.festo_tips import Festo1000uLTipRack
from pylabrobot.resources.byonoy import ByonoyResource
from pylabrobot.resources.coordinate import Coordinate

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96
from oslhs.turbidostat.turbidostat import (
    setup_deck,
    dilute_plate,
    prepare_byonoy_read,
    read_plate_with_byonoy,
    cleanup_byonoy_read,
    wash_tips,
)


async def test_dilute_plate():
    # Call the generic setup
    lh, res = await setup_deck(simulating=False)

    # Pick specific resources to test (e.g., the first set)
    # Note: Using index 0 means using the plate at deck pos 4 and media at pos 3
    # as defined in the master setup.
    plates = res["plates"]
    media_plates = res["media_plates"]
    tip_racks = res["tip_racks"]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]
    plate_holders = res["plate_holders"]

    dilution_volumes = [200.0 for _ in range(96)]

    for i in range(2):
        await dilute_plate(lh, plates, media_plates, tip_racks, 0, 0, plate_holders, dilution_volumes, bleach_washer, water_washers)


async def test_read_plate_with_byonoy(simulating=False):
    # Call the generic setup
    lh, res = await setup_deck(simulating=simulating)

    plates = res["plates"]
    byonoy = res["byonoy"]

    print(f"Testing Byonoy read on {plates[0].name}...")
    await prepare_byonoy_read(lh, byonoy, plates[0])
    od_values = await read_plate_with_byonoy()
    print("Read OD values:", od_values)
    await cleanup_byonoy_read(lh, byonoy, plates[0])


async def test_wash_tips(simulating):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]

    tips = tip_rack[0:8]
    await lh.pick_up_tips(tips)
    await lh.dispense([lh.deck.get_resource("waste_washer")]*8, vols=[300]*8, spread = 'tight', liquid_height=[10.5]*8)
    await wash_tips(lh, bleach_washer, water_washers)


async def test_liquid_handling(simulating=False):
    lh = LiquidHandler(backend=FestoLiquidHandler(simulating=simulating, home_on_setup=False), deck=FestoDeck())
    await lh.setup()
    volumes = [500]*8
    use_channels = list(range(8))
    volumes = {use_channels[i]: volume for i, volume in enumerate(volumes)}
    import time
    #time.sleep(10)
    channel_params = [{'channel':idx, 'pressure':100, 'opening_time':300} for idx in range(8)]
    for _ in range(10):
        lh.backend.pipettor.raw_command(channel_params)
    #lh.backend._retract_z("ZP")


async def test_transfer_media_to_plate(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    media_plate = res["media_plates"][0]
    plate = res["plates"][0]

    tips = tip_rack[0:8]
    await lh.pick_up_tips(tips)

    await lh.aspirate(media_plate[0:8], vols=[150]*8, liquid_height=[1]*8)
    await lh.dispense(plate[24:32], vols=[150]*8, liquid_height=[2]*8)

    await lh.drop_tips(tips)


async def test_read_loop(simulating=False, n_cycles=5, plate_idx=0):
    lh, res = await setup_deck(simulating=simulating)

    plates = res["plates"]
    byonoy = res["byonoy"]
    plate = plates[plate_idx]
    plate_holder_idx = plate_idx * 4

    reader = None
    if not simulating:
        reader = ByonoyAbsorbance96()
        await reader.setup()

    for cycle in range(n_cycles):
        print(f"\n--- Cycle {cycle + 1}/{n_cycles} ---")

        await prepare_byonoy_read(lh, byonoy, plate)

        od_values = await read_plate_with_byonoy(
            reader=reader,
            simulating=simulating,
        )
        print(f"OD values (first 8): {[f'{v:.3f}' for v in od_values[:8]]}")

        await cleanup_byonoy_read(lh, byonoy, plate, plate_holder_idx)

    if reader is not None:
        await reader.stop()

    print("Read loop complete.")


async def test_serial_dilution(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    media_plate = res["media_plates"][3]
    plate = res["plates"][0]

    volumes = list(range(30, 130, 10))
    tips = tip_rack[0:8]
    await lh.pick_up_tips(tips)
    await lh.dispense(media_plate[0:8], vols=[300] * 8, liquid_height=[40] * 8)

    for i, vol in enumerate(volumes):
        print(f"Aspirating {vol} uL from media_plate_0 column 0")
        await lh.aspirate(media_plate[0:8], vols=[vol] * 8, liquid_height=[1] * 8)
        await lh.aspirate(media_plate[0:8], vols=[50] * 8, liquid_height=[35] * 8)
        print(f"Dispensing {vol + 30} uL to culture_plate_0 column {i}")
        await lh.dispense(plate[i * 8:(i + 1) * 8], vols=[vol + 50] * 8, liquid_height=[2] * 8)
    await lh.drop_tips(tips)


async def test_lid_pickup(simulating=False):
    lh, res = await setup_deck(simulating=simulating)
    plate = res["plates"][0]

    print(f"Picking up lid from {plate.name}...")
    await lh.pick_up_resource(plate.lid)
    print("Putting lid back...")
    await lh.drop_resource(plate)
    print("Done.")


async def test_plate_pickup(simulating=False):
    lh, res = await setup_deck(simulating=simulating)
    plate = res["plates"][0]
    plate_holder = res["plate_holders"][0]

    print(f"Picking up {plate.name}...")
    await lh.pick_up_resource(plate)
    print("Putting plate back...")
    await lh.drop_resource(plate_holder)
    print("Done.")


async def simple_transfer_demo(plate_movement_test=True, liquid_handling_test=True, byonoy_test=False, lid_test=False):
    """
    Demo test from original protocols.py for basic plate/tip/liquid operations.
    """
    lh = LiquidHandler(backend=FestoLiquidHandler(simulating=True), deck=FestoDeck())
    await lh.setup()
    await lh.backend.home()

    plates = [Cor_96_wellplate_360ul_Fb(f"test_plate_{i}", with_lid=False) for i in range(5)]
    tip_racks = [lh.deck.create_tip_rack(i, f"tip_rack_{i}") for i in range(2)]

    for i in range(5):
        lh.deck.assign_child_resource(plates[i], location=lh.deck.plate_holder_positions[i])

    byonoy = ByonoyResource("byonoy")
    lh.deck.assign_child_resource(byonoy, location=Coordinate(x=381, y=-45, z=13))

    if lid_test:
        print("\nPicking up lid from plate 0...")
        await lh.pick_up_resource(plates[0].lid)
        await lh.drop_resource(plates[1])

    if plate_movement_test:
        for i in range(5):
            await lh.pick_up_resource(plates[i])
            await lh.drop_resource(lh.deck.plate_holder_positions[i])

    if liquid_handling_test:
        tips = tip_racks[0][0:8]
        await lh.pick_up_tips(tips)
        print("\n")
        for i in range(1):
            wells = plates[i]["A1:H1"]
            await lh.aspirate(wells, vols=[100, 100, 100, 100, 100, 100, 100, 100])
            wells = plates[i]["A2:H2"]
            await lh.dispense(wells, vols=[100, 100, 100, 100, 100, 100, 100, 100])
            print("\n")

    print("TEST END\n\n")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_read_loop(simulating=simulating, n_cycles=1, plate_idx=0))
