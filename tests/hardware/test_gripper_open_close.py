"""
Loop gripper open and close 10 times to test release reliability.

Usage:
    python test_gripper_open_close.py
    python test_gripper_open_close.py --cycles 20
"""

import asyncio
import sys
import time
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def main(cycles=10):
    lh, res = await setup_deck(simulating=False)

    print(f"Running {cycles} open/close cycles...")

    for i in range(cycles):
        print(f"  Cycle {i+1}/{cycles}: releasing...")
        lh.backend.release()
        time.sleep(0.5)
        print(f"  Cycle {i+1}/{cycles}: gripping...")
        lh.backend.grip()
        time.sleep(0.5)
        print(f"  Cycle {i+1}/{cycles}: done.")

    print("\nFinal state: releasing.")
    lh.backend.release()
    print("Done.")


if __name__ == "__main__":
    cycles = 10
    for i, arg in enumerate(sys.argv):
        if arg == '--cycles' and i + 1 < len(sys.argv):
            cycles = int(sys.argv[i + 1])

    asyncio.run(main(cycles=cycles))
