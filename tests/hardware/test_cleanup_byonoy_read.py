"""
Test the cleanup_byonoy_read sequence in isolation:
lid off reader -> park, plate back to holder, lid back on reader.

Run after test_prepare_byonoy_read.py, or manually place the plate in the reader first.
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, cleanup_byonoy_read


async def test_cleanup_byonoy_read(simulating=False):
    lh, res = await setup_deck(simulating=simulating)

    plate = res["plates"][0]
    byonoy = res["byonoy"]
    plate_holder_idx = 7  # plates[0] lives at plate_holder_positions[7]

    print(f"Cleaning up Byonoy read for {plate.name}...")
    await cleanup_byonoy_read(lh, byonoy, plate, plate_holder_idx)
    print("Done.")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(test_cleanup_byonoy_read(simulating=simulating))
