"""
Volume sweep: aspirate and dispense increasing volumes across columns of a plate.
Volumes: 20, 40, 60, 80, 100, 120, 140, 160, 180, 200 uL
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def test_volume_sweep(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    media_plate = res["media_plates"][3]
    plate = res["plates"][0]

    volumes = list(range(20, 220, 20))  # [20, 40, 60, ..., 200]

    tips = tip_rack[0:8]
    await lh.pick_up_tips(tips)

    for i, vol in enumerate(volumes):
        print(f"Column {i}: aspirating {vol} uL")
        await lh.aspirate(media_plate[0:8], vols=[vol] * 8, liquid_height=[1] * 8)
        print(f"Column {i}: dispensing {vol} uL")
        await lh.dispense(plate[i * 8:(i + 1) * 8], vols=[vol] * 8, liquid_height=[2] * 8)

    await lh.drop_tips(tips)
    print("Volume sweep complete.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_volume_sweep(simulating=simulating))
