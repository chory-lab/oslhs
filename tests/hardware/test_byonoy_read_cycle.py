"""
Test a single prepare -> read -> cleanup cycle on the Byonoy.

Usage:
    python test_byonoy_read_cycle.py
    python test_byonoy_read_cycle.py --plate 0   # plate index (default 0)
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck, prepare_byonoy_read, cleanup_byonoy_read, read_plate_with_byonoy
from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def main(plate_idx=0):
    lh, res = await setup_deck(simulating=False)

    plates = res["plates"]
    byonoy = res["byonoy"]
    plate = plates[plate_idx]
    plate_holder_idx = plate_idx * 4 + 7

    reader = ByonoyAbsorbance96()
    await reader.setup()

    print(f"Preparing Byonoy read for {plate.name}...")
    await prepare_byonoy_read(lh, byonoy, plate)

    print("Reading plate...")
    od_values = await read_plate_with_byonoy(reader=reader, simulating=False, lh=lh, byonoy=byonoy)

    print("\nOD values by column:")
    for col in range(12):
        col_ods = [round(od_values[col*8 + row], 3) for row in range(8)]
        print(f"  Col {col+1}: {col_ods}")

    print(f"\nCleaning up...")
    await cleanup_byonoy_read(lh, byonoy, plate, plate_holder_idx)

    await reader.stop()
    print("Done.")


if __name__ == "__main__":
    plate_idx = 0
    for i, arg in enumerate(sys.argv):
        if arg == '--plate' and i + 1 < len(sys.argv):
            plate_idx = int(sys.argv[i + 1])

    asyncio.run(main(plate_idx=plate_idx))
