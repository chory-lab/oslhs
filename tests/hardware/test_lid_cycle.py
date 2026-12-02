"""
Loop the byonoy lid back and forth (reader -> park -> reader) N times.
Same gripper motion as the real read cycle, without the plate.

Usage:
    python test_lid_cycle.py
    python test_lid_cycle.py --cycles 5
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from pylabrobot.resources.coordinate import Coordinate
from oslhs.turbidostat.turbidostat import setup_deck


async def main(cycles=10):
    lh, res = await setup_deck(simulating=False)

    byonoy = res["byonoy"]
    byonoy_lid = byonoy.get_resource("byonoy_lid")
    byonoy_lid_pickup_height = 24.5
    byonoy_lid_position = Coordinate(x=244, y=-47, z=0)

    print(f"Running {cycles} lid cycles (reader -> park -> reader)...")

    for i in range(cycles):
        print(f"\n  Cycle {i+1}/{cycles}: picking up lid from reader...")
        await lh.pick_up_resource(byonoy_lid, offset=Coordinate(0, 0, byonoy_lid_pickup_height))

        print(f"  Cycle {i+1}/{cycles}: parking lid...")
        await lh.drop_resource(byonoy_lid_position, offset=Coordinate(0, 0, byonoy_lid_pickup_height))

        print(f"  Cycle {i+1}/{cycles}: picking up lid from park...")
        await lh.pick_up_resource(byonoy_lid, offset=Coordinate(0, 0, byonoy_lid_pickup_height))

        print(f"  Cycle {i+1}/{cycles}: dropping lid back on reader...")
        await lh.drop_resource(byonoy, offset=Coordinate(0, 0, byonoy._size_z + byonoy_lid_pickup_height - 5), speed=20)

        print(f"  Cycle {i+1}/{cycles}: done.")

    print("\nAll cycles complete.")


if __name__ == "__main__":
    cycles = 10
    for i, arg in enumerate(sys.argv):
        if arg == '--cycles' and i + 1 < len(sys.argv):
            cycles = int(sys.argv[i + 1])

    asyncio.run(main(cycles=cycles))
