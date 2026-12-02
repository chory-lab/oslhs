"""
Serial dilution test using raw aspirate commands for calibration.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from dataclasses import dataclass
from typing import Optional

from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.liquid_handling.backends.festo.festo_backend import FestoLiquidHandler
from pylabrobot.resources.festo.festo_deck import FestoDeck
from pylabrobot.resources.coordinate import Coordinate

from oslhs.turbidostat.turbidostat import setup_deck


@dataclass
class CalibrationOp:
    resource: any
    offset: Coordinate
    liquid_height: Optional[float] = None


async def test_serial_dilution_raw(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    media_plate = res["media_plates"][3]
    plate = res["plates"][0]

    opening_times = list(range(30, 330, 30))  # 10 values
    # Dispense volumes: 20, 40, 60, 80, 100, 120, 140, 160, 180, 200 uL
    dispense_volumes = list(range(30, 220, 20))

    use_channels = list(range(8))
    tips = tip_rack[0:8]
    await lh.pick_up_tips(tips)

    for i, (opening_time, disp_vol) in enumerate(zip(opening_times, dispense_volumes)):
        source_wells = media_plate[0:8]
        target_wells = plate[i * 8:(i + 1) * 8]


        # Raw aspirate at -70 mbar with variable opening time
        print(f"Raw aspirating at -70 mbar for {opening_time} ms from media_plate_0 column 0")
        aspirate_ops = [
            CalibrationOp(resource=well, offset=Coordinate(0, 0, 0), liquid_height=1)
            for well in source_wells
        ]
        await lh.backend.aspirate_calibration(
            aspirate_ops,
            use_channels,
            pressure=-20,
            opening_time=opening_time,
        )

        # Air post-aspiration (same as before)
        await lh.aspirate(media_plate[0:8], vols=[10] * 8, liquid_height=[35] * 8)

        # Normal dispense with volume + air gap
        print(f"Dispensing {disp_vol + 20} uL to culture_plate_0 column {i}")
        await lh.dispense(target_wells, vols=[disp_vol + 20] * 8, liquid_height=[2] * 8)

    await lh.drop_tips(tips)

    print("\nSerial dilution complete.")
    print(f"Opening times tested: {opening_times} ms")
    print(f"Dispense volumes: {dispense_volumes} uL")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_serial_dilution_raw(simulating=simulating))
