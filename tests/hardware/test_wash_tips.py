"""
Test the wash_tips sequence in isolation:
bleach wash followed by each water washer.

Picks up tips from tip_rack[0] column 0 first so the robot has something to wash.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, wash_tips
from oslhs.turbidostat.washer import FestoWasher


async def test_wash_tips(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    tip_rack = res["tip_racks"][0]
    bleach_washer = res["bleach_washer"]
    water_washers = res["water_washers"]

    tips = tip_rack[0:8]
    print("Picking up tips...")
    await lh.pick_up_tips(tips)

    print("Washing tips...")
    with FestoWasher(port='COM3', unit=2, simulating=simulating) as washer_pumps:
        await wash_tips(lh, bleach_washer, water_washers)

    print("Dropping tips...")
    await lh.drop_tips(tips)
    print("Done.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_wash_tips(simulating=simulating))
