"""
Test the prepare_byonoy_read sequence in isolation:
lid off reader -> park, plate onto reader, lid back on reader.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, prepare_byonoy_read


async def test_prepare_byonoy_read(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    plate = res["plates"][0]
    byonoy = res["byonoy"]

    print(f"Preparing Byonoy read for {plate.name}...")
    await prepare_byonoy_read(lh, byonoy, plate)
    print("Done.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_prepare_byonoy_read(simulating=simulating))
